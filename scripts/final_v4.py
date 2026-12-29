"""The one final run of protocol 4. It refuses to start without the owner's approval.

It needs the SHA-256 of configs/ml-v4-final.json and docs/ml-v4-final-approval.json, committed in
HEAD, that names the same hash. The script cannot check who wrote or merged that file.
Code, environment, repository, data and training sets are compared with the manifest before any
model is fitted. Point 12 of the manifest holds the rules of the run and of its publication.

python -m scripts.final_v4 --manifest-sha256 HASH --data-dir data/ml-1m --output DIR
python -m scripts.final_v4 --report-from DIR           (report again from the stored rows)
python -m scripts.final_v4 --facts --data-dir data/ml-1m   (counts and digests, no model)
"""

import argparse
import hashlib
import json
import os
import pickle
import platform
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path

import numpy as np

from scripts.benchmark_v4 import CONFIG, Bench
from scripts.candidates_v4 import load_cohorts, score_users
from scripts.report_v4 import METRICS, SEEDS, column, interval, join_folds, macro
from scripts.report_v4 import summarize_rows, table
from src.candidates_v4 import ImplicitALS
from src.data import ROOT, cohort_digest
from src.protocol_v4 import assign_folds, background_events, paired_interval, success_verdict
from src.research_protocol import file_digest

MANIFEST = ROOT / "configs/ml-v4-final.json"
APPROVAL = "docs/ml-v4-final-approval.json"
PUBLISHED = ROOT / "reports/ml_v4_final.json"
LEDGER = ROOT / "data/ml-v4-final-attempts.jsonl"  # local: git ignores data/
DECISION = "run the final cohort once"
ROWS = "rows.final.pkl"
PACKAGES = ("numpy", "scipy", "pandas", "scikit-learn")
RUN = {
    "approved_on": "Approved on",
    "approval_sha256": "SHA-256 of the approval file",
    "manifest_sha256": "SHA-256 of the manifest",
    "commit": "Commit of the run",
    "starts": "Number of starts",
    "started": "Started",
    "finished": "Finished",
    "seconds": "Seconds",
}


def refuse(reason):
    raise SystemExit(f"Refused: {reason}.")


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today():
    return date.today().isoformat()


def environment():
    return {
        "python": platform.python_version(),
        "system": platform.system(),
        "machine": platform.machine(),
        **{name: version(name) for name in PACKAGES},
        "OPENBLAS_NUM_THREADS": os.environ.get("OPENBLAS_NUM_THREADS"),
    }


def loaded_project_files():
    """Every project module that this process has imported, as paths from the repository root."""
    files = {getattr(module, "__file__", None) for module in list(sys.modules.values())}
    paths = {Path(name).resolve() for name in files if name}
    own = {path.relative_to(ROOT).as_posix() for path in paths if path.is_relative_to(ROOT)}
    return {name for name in own if name.startswith(("src/", "scripts/", "app/"))}


def git_state():
    def git(*arguments):
        done = subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, check=True)
        return done.stdout.decode("utf-8").strip()

    return git("rev-parse", "HEAD"), git("status", "--porcelain")


def approval_in_head():
    """The committed bytes, or None. An untracked or only staged file does not count."""
    command = ["git", "cat-file", "blob", f"HEAD:{APPROVAL}"]
    done = subprocess.run(command, cwd=ROOT, capture_output=True)
    return None if done.returncode else done.stdout


def check_approval(raw, digest, written_on):
    """The date of the approval, or a refusal."""

    def once(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("a field is repeated")
        return dict(pairs)

    if raw is None:
        refuse(f"{APPROVAL} is not committed in HEAD")
    try:
        signed = json.loads(raw, object_pairs_hook=once)
    except ValueError:
        refuse(f"{APPROVAL} is not valid JSON with unique fields")
    expected = {
        "manifest_sha256": digest,
        "approved_by": "repository owner",
        "decision": DECISION,
    }
    if not isinstance(signed, dict) or set(signed) != {*expected, "approved_on"}:
        refuse(f"{APPROVAL} must have exactly four fields")
    if any(signed[name] != value for name, value in expected.items()):
        refuse(f"{APPROVAL} does not approve this manifest")
    day = signed["approved_on"]
    try:
        exact = date.fromisoformat(day).isoformat() == day
    except (TypeError, ValueError):
        exact = False
    if not exact:
        refuse("approved_on must be an ISO date such as 2026-12-31")
    if not written_on <= day <= today():
        refuse(f"approved_on {day} is before the manifest or in the future")
    return day


def ledger():
    if not LEDGER.exists():
        return []
    return [json.loads(line) for line in LEDGER.read_text(encoding="utf-8").splitlines()]


def record(event, **facts):
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps({"event": event, "time": now(), **facts}) + "\n")


def finished(entry):
    """Scoring is complete once its rows file exists, even if the ledger does not say so yet."""
    return entry["event"] == "metrics written" or Path(entry["output"], ROWS).exists()


def allowed(given, output):
    """The manifest and the facts of the run, or a refusal. Reads no ratings and fits nothing."""
    if not given:
        refuse("--manifest-sha256 is missing")
    digest = file_digest(MANIFEST)
    if given != digest:
        refuse(f"{given} is not the SHA-256 of {MANIFEST.name}")
    manifest, approval = json.loads(MANIFEST.read_text(encoding="utf-8")), approval_in_head()
    approved_on = check_approval(approval, digest, manifest["written_on"])
    if PUBLISHED.exists() or any(finished(row) for row in ledger()):
        refuse("the final run was already made")
    if output is None or output.resolve().is_relative_to(ROOT) or (output / ROWS).exists():
        refuse("--output must be a folder outside the repository without earlier results")
    for name, value in environment().items():
        if manifest["10_environment"].get(name) != value:
            refuse(f"{name} is {value}, the manifest has another value")
    listed = manifest["2_code"]["files_sha256"]
    for name, expected_digest in (listed | manifest["1_protocol"]["files_sha256"]).items():
        if file_digest(ROOT / name) != expected_digest:
            refuse(f"{name} differs from the manifest")
    for name in sorted(loaded_project_files() - set(listed)):
        refuse(f"{name} is not listed in the manifest")
    commit, changes = git_state()
    if changes:
        refuse("the repository has uncommitted changes")
    return manifest, {
        "manifest_sha256": digest,
        "approved_on": approved_on,
        "approval_sha256": hashlib.sha256(approval).hexdigest(),
        "commit": commit,
    }


def fold_backgrounds(events, locked, config):
    """Amendment c: training loses the scored fold only; every other user stays."""
    for users in assign_folds(locked, config["cohorts"]["final"]["folds"], fold_salt(config)):
        yield users, background_events(events, users, ())


def fold_salt(config):
    return config["cohorts"]["fold_salt"]


def events_digest(events):
    """SHA-256 of (user, film, rating, time) as little-endian int64, sorted by user and film."""
    rows = events[["user_id", "movie_id", "rating", "timestamp"]].to_numpy(dtype="<i8")
    return hashlib.sha256(rows[np.lexsort((rows[:, 1], rows[:, 0]))].tobytes()).hexdigest()


def fold_facts(events, locked, config):
    return [
        {
            "fold": number,
            "users": len(users),
            "user_ids_sha256": cohort_digest(users),
            "training_users": int(background.user_id.nunique()),
            "training_ratings": len(background),
            "training_sha256": events_digest(background),
        }
        for number, (users, background) in enumerate(fold_backgrounds(events, locked, config))
    ]


def score_fold(movies, background, own, users, config, manifest):
    """Two identical fits, then the chosen model and the four simple baselines."""
    bench, chosen = Bench(movies, background), manifest["5_final_model"]
    model, again = (
        ImplicitALS(**chosen["hyperparameters"]).fit(background, bench.ids) for _ in range(2)
    )
    if not np.array_equal(model.item_factors, again.item_factors):
        raise ValueError("two identical fits differ")
    names = [*manifest["7_comparison"]["references"], *manifest["7_comparison"]["reported_only"]]

    def score(seeds, uid):
        simple = bench.simple(seeds, uid)
        return {chosen["name"]: model.scores(seeds)} | {name: simple[name] for name in names}

    return score_users(bench, score, own, users, config, late=True), model.item_factors


def execute(movies, events, locked, config, manifest, workers):
    started, result = time.perf_counter(), {"rows": {}, "films": len(movies)}
    with ProcessPoolExecutor(workers) as pool:
        jobs = [
            pool.submit(
                score_fold,
                *(movies, background, events[events.user_id.isin(users)], users, config, manifest),
            )
            for users, background in fold_backgrounds(events, locked, config)
        ]
        parts = [waiting.result() for waiting in jobs]
    for fold, (rows, _) in enumerate(parts):
        result["rows"]["final", fold] = rows
    result["seconds"] = round(time.perf_counter() - started, 1)
    return result, [factors for _, factors in parts]


def build(result, config, manifest):
    rows, boot = join_folds(result["rows"]), config["bootstrap"]
    model, compared = manifest["5_final_model"]["name"], manifest["7_comparison"]
    references, extra = compared["references"], compared["reported_only"]

    def paired(a, b, level=0.95):
        return paired_interval(a, b, boot["resamples"], boot["seed"], level)

    def against(names, setting="tail"):
        return {
            name: {
                m: paired(macro(rows, setting, model, m), macro(rows, setting, name, m))
                for m in METRICS
            }
            for name in names
        }

    def means(setting):
        return {
            name: {m: float(macro(rows, setting, name, m).mean()) for m in METRICS}
            for name in [model, *references, *extra]
        }

    primary = against(references)
    return {
        "protocol_version": 4,
        "cohort": "final",
        "users": len(rows["tail", 3, model]),
        "model": model,
        "verdict": success_verdict(primary),
        "primary": primary,
        "reported_only": against(extra),
        "macro": means("tail"),
        "per_seed_count_98": {
            f"{n} seeds minus {name}": {
                m: paired(
                    column(rows, "tail", n, model, m),
                    column(rows, "tail", n, name, m),
                    1 - 0.05 / 3,
                )
                for m in METRICS
            }
            for n in SEEDS
            for name in references
        },
        "after_24_hours": {
            setting: {
                "users": len(rows[setting, 3, model]),
                "macro": means(setting),
                "minus": against([*references, *extra], setting),
            }
            for setting in ("late", "late hidden")
        },
        "results": [
            {"seeds": n, "algorithm": name} | summarize_rows(values, result["films"], name)
            for (setting, n, name), values in rows.items()
            if setting == "tail"
        ],
        **{name: result.get(name) for name in RUN},
        "model_sha256": result["model_sha256"],
    }


def markdown(doc, manifest):
    title = {"success": "success", "partial": "partial", "not_established": "not established"}

    def differences(cells):
        return table(
            ["Chosen model minus", "NDCG@10", "Recall@10"],
            [(name, interval(row["ndcg"]), interval(row["recall"])) for name, row in cells.items()],
        )

    def values(cells):
        return table(
            ["Model", "NDCG@10", "Recall@10"],
            [(name, *(f"{row[m]:.4f}" for m in METRICS)) for name, row in cells.items()],
        )

    out = [
        "# Protocol 4: final result",
        "",
        "Generated by `scripts/final_v4.py`. One run, published whatever the verdict.",
        "",
        f"## Verdict: {title[doc['verdict']]}",
        "",
        manifest["12_run_rules"]["wording"][doc["verdict"]],
        "",
        f"Model: **{doc['model']}**, {doc['users']} users who were never scored before. "
        "Mean over 3, 5 and 10 seeds, 95% paired bootstrap intervals:",
        "",
        *differences(doc["primary"]),
        *values(doc["macro"]),
        "## Reported only",
        "",
        "These baselines do not change the verdict.",
        "",
        *differences(doc["reported_only"]),
        "## Per seed count, 98.33%",
        "",
        *differences(doc["per_seed_count_98"]),
        "## The future after 24 hours",
        "",
        "Descriptive; it does not change the verdict.",
        "",
    ]
    names = {"late": "Usual candidates", "late hidden": "Films rated before the boundary hidden"}
    for setting, name in names.items():
        part = doc["after_24_hours"][setting]
        out += [f"### {name}: {part['users']} users", ""]
        out += [*differences(part["minus"]), *values(part["macro"])]
    out += ["## Every seed count", "", manifest["11_statistics"]["secondary_metrics"], ""]
    shown = ("ndcg@10", "recall@10", "precision@10", "coverage", "novelty_bits", "diversity")
    out += table(
        ["Seeds", "Model", *shown],
        [
            (row["seeds"], row["algorithm"], *(f"{row[m]:.4f}" for m in shown))
            for row in sorted(doc["results"], key=lambda r: (r["seeds"], -r["ndcg@10"]))
        ],
    )
    out += ["## Limits", "", *(f"- {line}" for line in manifest["12_run_rules"]["limits"]), ""]
    facts = [(label, doc[name]) for name, label in RUN.items()]
    hashes = [(f"Model of {name}", value) for name, value in doc["model_sha256"].items()]
    out += ["## Run", "", *table(["Field", "Value"], [*facts, *hashes])]
    return "\n".join(out)


def report(folder):
    """Both report files from the stored rows; safe to repeat because nothing is scored."""
    # The rows file is this project's own local output, never a download.
    result = pickle.loads((folder / ROWS).read_bytes())
    if result["manifest_sha256"] != file_digest(MANIFEST):
        refuse("the stored rows belong to another manifest")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    document = build(result, json.loads(CONFIG.read_text(encoding="utf-8")), manifest)
    text = json.dumps(document, indent=2, allow_nan=False) + "\n"
    for name, content in (("json", text), ("md", markdown(document, manifest))):
        path = folder / f"ml_v4_final.{name}"
        path.write_text(content, encoding="utf-8", newline="\n")
    print(f"Verdict by the frozen rule: {document['verdict']}. Report: {folder}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--report-from", type=Path)
    parser.add_argument("--facts", action="store_true")
    args = parser.parse_args(argv)
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    if args.report_from:
        return report(args.report_from)
    if args.facts:
        _, events, _, locked = load_cohorts(args.data_dir, config)
        files = {name: file_digest(ROOT / name) for name in sorted(loaded_project_files())}
        facts = {"folds": fold_facts(events, locked, config), "files_sha256": files}
        return print(json.dumps(facts | {"environment": environment()}, indent=2))
    manifest, facts = allowed(args.manifest_sha256, args.output)
    movies, events, _, locked = load_cohorts(args.data_dir, config)
    planned = manifest["8_training"]["folds"]
    for found, expected in zip(fold_facts(events, locked, config), planned, strict=True):
        if found != expected:
            refuse(f"the users or training data of fold {found['fold']} differ from the manifest")
    started = now()
    output = str(args.output.resolve())
    record("started", output=output, **facts)
    result, models = execute(movies, events, locked, config, manifest, args.workers)
    args.output.mkdir(parents=True, exist_ok=True)
    result["model_sha256"] = {}
    for fold, factors in enumerate(models):
        path = args.output / f"model-fold-{fold}.npy"
        np.save(path, factors, allow_pickle=False)
        result["model_sha256"][f"fold {fold}"] = file_digest(path)
    result |= {
        **facts,
        "started": started,
        "finished": now(),
        "starts": sum(r["event"] == "started" for r in ledger()),
    }
    unfinished = args.output / "rows.partial"  # renamed only when it is complete
    unfinished.write_bytes(pickle.dumps(result))
    unfinished.replace(args.output / ROWS)
    record("metrics written", rows_sha256=file_digest(args.output / ROWS))
    report(args.output)


if __name__ == "__main__":
    main()
