"""The final run script on a synthetic world: refusals first, then the frozen verdict.

No MovieLens file is read here and no real user of any cohort is scored.
"""

import hashlib
import json
import re
import subprocess

import numpy as np
import pandas as pd
import pytest

from scripts import final_v4 as final
from scripts.report_v4 import join_folds
from src.candidates_v4 import ImplicitALS
from src.data import ROOT
from src.protocol_v4 import assign_folds, paired_interval
from src.research_protocol import file_digest

CONFIG = json.loads((ROOT / "configs/ml-v4.json").read_text(encoding="utf-8"))
MANIFEST = json.loads((ROOT / "configs/ml-v4-final.json").read_text(encoding="utf-8"))
LOCKED = list(range(9001, 9013))
OTHERS = {"development": [9013, 9014], "development2": [9015, 9016]}
MODEL = MANIFEST["5_final_model"]["name"]


@pytest.fixture(scope="module")
def world():
    rng = np.random.default_rng(3)
    genres = [("Drama",), ("Comedy",), ("Action", "Drama")]
    movies = pd.DataFrame(
        {
            "movie_id": range(1, 41),
            "title": [f"Film number {i} (1990)" for i in range(1, 41)],
            "year": 1990,
            "genres": [genres[i % 3] for i in range(40)],
        }
    )
    rows = []
    for uid in range(9001, 9041):
        for n, mid in enumerate(rng.permutation(np.arange(1, 41))[:26]):
            late = 2 * 86400 if n >= 16 and uid % 2 == 0 else 0
            rows.append((uid, int(mid), int(rng.integers(1, 6)), 1000 + n + late))
    return movies, pd.DataFrame(rows, columns=["user_id", "movie_id", "rating", "timestamp"])


@pytest.fixture
def place(world, tmp_path, monkeypatch):
    """A complete, approved setup for the synthetic world; tests break one part at a time."""
    movies, events = world
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "1")
    monkeypatch.setattr(final, "LEDGER", tmp_path / "attempts.jsonl")
    monkeypatch.setattr(final, "PUBLISHED", tmp_path / "published.json")
    monkeypatch.setattr(final, "MANIFEST", tmp_path / "manifest.json")
    monkeypatch.setattr(final, "git_state", lambda: ("0" * 40, ""))
    monkeypatch.setattr(final, "today", lambda: "2026-01-10")
    signed = tmp_path / "approval.json"  # stands for the file committed in HEAD
    monkeypatch.setattr(
        final, "approval_in_head", lambda: signed.read_bytes() if signed.exists() else None
    )
    monkeypatch.setattr(final, "loaded_project_files", lambda: {"scripts/final_v4.py"})
    monkeypatch.setattr(final, "load_cohorts", lambda *_: (movies, events, OTHERS, LOCKED))
    manifest = json.loads(json.dumps(MANIFEST))
    manifest["written_on"] = "2026-01-03"
    manifest["2_code"]["files_sha256"] = {
        "scripts/final_v4.py": file_digest(ROOT / "scripts/final_v4.py")
    }
    manifest["10_environment"] = final.environment()
    manifest["8_training"]["folds"] = final.fold_facts(events, LOCKED, CONFIG)
    manifest["5_final_model"]["hyperparameters"] |= {"factors": 3, "epochs": 2}

    def write():
        final.MANIFEST.write_text(json.dumps(manifest), encoding="utf-8")
        digest = file_digest(final.MANIFEST)
        approval = {
            "manifest_sha256": digest,
            "approved_by": "repository owner",
            "approved_on": "2026-01-05",
            "decision": final.DECISION,
        }
        signed.write_text(json.dumps(approval), encoding="utf-8")
        return digest

    def start(digest=None, output=tmp_path / "out"):
        arguments = ["--data-dir", str(tmp_path), "--output", str(output)]
        arguments += ["--manifest-sha256", digest] if digest else []
        final.main([*arguments, "--workers", "1"])

    return manifest, write, start, tmp_path


def forbid_loading(monkeypatch):
    def load(*_):
        raise AssertionError("data were loaded before the refusal")

    monkeypatch.setattr(final, "load_cohorts", load)


def test_refuses_without_the_manifest_hash_or_the_approval(place, monkeypatch):
    manifest, write, start, folder = place
    digest = write()
    forbid_loading(monkeypatch)
    for arguments, reason in (
        ({}, "--manifest-sha256"),
        ({"digest": "0" * 64}, "is not the SHA-256"),
    ):
        with pytest.raises(SystemExit, match=reason):
            start(**arguments)
    (folder / "approval.json").unlink()
    with pytest.raises(SystemExit, match="ml-v4-final-approval.json is not committed in HEAD"):
        start(digest)
    assert not final.LEDGER.exists() and not (folder / "out").exists()


DATE, PERIOD = "must be an ISO date", "before the manifest or in the future"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"manifest_sha256": "0" * 64}, "does not approve this manifest"),
        ({"decision": "yes"}, "does not approve this manifest"),
        ({"approved_by": "Claude"}, "does not approve this manifest"),
        ({"note": "one more field"}, "exactly four fields"),
        *(({"approved_on": day}, DATE) for day in ("", "20260105", "2026-W02-1", "5.01.2026")),
        *(({"approved_on": day}, DATE) for day in (None, 20260105, "2026-01-05T10:00:00")),
        *(({"approved_on": day}, PERIOD) for day in ("2026-01-02", "2026-01-11")),
    ],
)
def test_refuses_a_wrong_approval(place, monkeypatch, change, reason):
    _, write, start, folder = place
    digest, path = write(), folder / "approval.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **change}), encoding="utf-8")
    forbid_loading(monkeypatch)
    with pytest.raises(SystemExit, match=reason):
        start(digest)


def test_refuses_an_approval_with_missing_or_repeated_fields(place, monkeypatch):
    _, write, start, folder = place
    digest, path = write(), folder / "approval.json"
    good = path.read_text(encoding="utf-8")
    forbid_loading(monkeypatch)
    for text, reason in (
        (good.replace('"approved_by": "repository owner", ', ""), "exactly four fields"),
        ("[1, 2, 3, 4]", "exactly four fields"),
        (good.replace("{", '{"decision": "do not run", '), "not valid JSON"),
        ("approved", "not valid JSON"),
    ):
        assert text != good
        path.write_text(text, encoding="utf-8")
        with pytest.raises(SystemExit, match=reason):
            start(digest)


def test_approval_may_be_of_the_day_of_the_manifest_or_of_today(place):
    _, write, _, folder = place
    digest, path = write(), folder / "approval.json"
    good = json.loads(path.read_text(encoding="utf-8"))
    for day in ("2026-01-03", "2026-01-10"):
        raw = json.dumps({**good, "approved_on": day}).encode()
        assert final.check_approval(raw, digest, "2026-01-03") == day


def test_only_the_approval_committed_in_head_counts(tmp_path, monkeypatch):
    def git(*arguments):
        who = (
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "core.autocrlf=true",
        )
        subprocess.run(["git", *who, *arguments], cwd=tmp_path, capture_output=True, check=True)

    monkeypatch.setattr(final, "ROOT", tmp_path)
    git("init")
    git("commit", "--allow-empty", "-m", "empty")
    path = tmp_path / final.APPROVAL
    path.parent.mkdir()
    path.write_bytes(b"{}\n")
    assert final.approval_in_head() is None  # untracked
    git("add", ".")
    assert final.approval_in_head() is None  # staged only
    git("commit", "-m", "approval")
    path.write_bytes(b"changed later")
    assert final.approval_in_head() == b"{}\n"


@pytest.mark.skipif(not (ROOT / final.APPROVAL).exists(), reason="the owner has not approved")
def test_the_approval_file_of_this_repository_is_valid(monkeypatch):
    monkeypatch.setattr(final, "today", lambda: "9999-12-31")  # CI may be in another time zone
    raw = (ROOT / final.APPROVAL).read_bytes()
    final.check_approval(raw, file_digest(final.MANIFEST), MANIFEST["written_on"])


def test_a_manifest_changed_after_the_approval_is_refused(place, monkeypatch):
    manifest, write, start, _ = place
    digest = write()
    manifest["5_final_model"]["hyperparameters"]["alpha"] = 0.5
    final.MANIFEST.write_text(json.dumps(manifest), encoding="utf-8")
    forbid_loading(monkeypatch)
    for given, reason in (
        (digest, "is not the SHA-256"),
        (file_digest(final.MANIFEST), "does not approve"),
    ):
        with pytest.raises(SystemExit, match=reason):
            start(given)


def test_refuses_changed_code_environment_or_repository(place, monkeypatch):
    manifest, write, start, _ = place
    forbid_loading(monkeypatch)
    manifest["2_code"]["files_sha256"]["scripts/final_v4.py"] = "0" * 64
    with pytest.raises(SystemExit, match="scripts/final_v4.py differs"):
        start(write())
    manifest["2_code"]["files_sha256"]["scripts/final_v4.py"] = file_digest(
        ROOT / "scripts/final_v4.py"
    )
    monkeypatch.setattr(final, "loaded_project_files", lambda: {"src/other.py"})
    with pytest.raises(SystemExit, match="src/other.py is not listed"):
        start(write())
    monkeypatch.setattr(final, "loaded_project_files", lambda: set())
    monkeypatch.setattr(final, "git_state", lambda: ("0" * 40, " M src/data.py"))
    with pytest.raises(SystemExit, match="uncommitted"):
        start(write())
    monkeypatch.setattr(final, "git_state", lambda: ("0" * 40, ""))
    manifest["10_environment"]["numpy"] = "0.0"
    with pytest.raises(SystemExit, match="numpy"):
        start(write())
    manifest["10_environment"] = final.environment()
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "4")
    with pytest.raises(SystemExit, match="OPENBLAS_NUM_THREADS"):
        start(write())


def test_refuses_an_output_folder_inside_the_repository(place, monkeypatch):
    _, write, start, _ = place
    forbid_loading(monkeypatch)
    with pytest.raises(SystemExit, match="outside the repository"):
        start(write(), output=ROOT / "final-output")
    assert not final.LEDGER.exists()


def test_two_different_fits_stop_the_run(place, world, monkeypatch):
    manifest, (movies, events) = place[0], world
    users, background = next(final.fold_backgrounds(events, LOCKED, CONFIG))
    own, seeds = events[events.user_id.isin(users)], iter((1, 2))

    def unstable(**values):
        return ImplicitALS(**{**values, "random_state": next(seeds)})

    monkeypatch.setattr(final, "ImplicitALS", unstable)
    with pytest.raises(ValueError, match="identical fits differ"):
        final.score_fold(movies, background, own, users, CONFIG, manifest)


def test_refuses_other_training_data(place):
    manifest, write, start, folder = place
    manifest["8_training"]["folds"][2]["training_sha256"] = "0" * 64
    with pytest.raises(SystemExit, match="fold 2"):
        start(write())
    assert not final.LEDGER.exists() and not (folder / "out" / "rows.final.pkl").exists()


def test_final_training_data_lose_only_the_scored_fold(world):
    _, events = world
    folds = assign_folds(LOCKED, 4, CONFIG["cohorts"]["fold_salt"])
    seen = []
    for users, background in final.fold_backgrounds(events, LOCKED, CONFIG):
        seen += users
        assert set(background.user_id) == set(events.user_id) - set(users)
        assert set(LOCKED) - set(users) <= set(background.user_id)
    assert sorted(seen) == LOCKED and len(folds) == 4
    facts = final.fold_facts(events, LOCKED, CONFIG)
    assert facts == final.fold_facts(events.sample(frac=1, random_state=1), LOCKED, CONFIG)
    changed = events.assign(rating=6 - events.rating)
    assert facts != final.fold_facts(changed, LOCKED, CONFIG)


def test_one_synthetic_run_publishes_a_report_and_cannot_be_repeated(place):
    manifest, write, start, folder = place
    digest = write()
    start(digest)
    out = folder / "out"
    document = json.loads((out / "ml_v4_final.json").read_text(encoding="utf-8"))
    text = (out / "ml_v4_final.md").read_text(encoding="utf-8")
    assert document["users"] == 12 and document["manifest_sha256"] == digest
    names = {MODEL, "Popularity", "GenrePopularWeighted", "MostPopular", "GenrePopularFilter"}
    assert set(document["macro"]) == names
    assert document["verdict"] in ("success", "partial", "not_established")
    assert MANIFEST["12_run_rules"]["wording"][document["verdict"]] in text
    approval = hashlib.sha256((folder / "approval.json").read_bytes()).hexdigest()
    facts = {"approved_on": "2026-01-05", "approval_sha256": approval, "commit": "0" * 40}
    assert {name: document[name] for name in facts} == facts and document["starts"] == 1
    for row in (
        "| Approved on | 2026-01-05 |",
        f"| SHA-256 of the approval file | {approval} |",
        f"| Commit of the run | {'0' * 40} |",
        "| Number of starts | 1 |",
    ):
        assert row in text
    assert document["after_24_hours"]["late"]["users"] == 6
    models = sorted(out.glob("model-fold-*.npy"))
    assert [file_digest(p) for p in models] == list(document["model_sha256"].values())
    assert not re.search(r"(?<![\d.])90[0-4]\d(?!\d)", text + json.dumps(document["primary"]))
    header = None
    for line in text.splitlines():
        header = (header or line.count("|")) if line.startswith("|") else None
        assert header is None or line.count("|") == header, line
    entries = [json.loads(line) for line in final.LEDGER.read_text().splitlines()]
    assert [entry["event"] for entry in entries] == ["started", "metrics written"]
    with pytest.raises(SystemExit, match="already"):
        start(digest)
    # A report can be rebuilt from the stored rows; nothing is scored again.
    (out / "ml_v4_final.json").unlink()
    final.main(["--report-from", str(out)])
    with pytest.raises(SystemExit, match="another manifest"):
        final.MANIFEST.write_text(json.dumps({**manifest, "title": "x"}), encoding="utf-8")
        final.main(["--report-from", str(out)])
    assert json.loads((out / "ml_v4_final.json").read_text(encoding="utf-8")) == document


def test_an_interrupted_start_may_be_repeated_and_stays_in_the_ledger(place, monkeypatch):
    _, write, start, folder = place
    digest, execute = write(), final.execute

    def interrupted(*_):
        raise MemoryError

    monkeypatch.setattr(final, "execute", interrupted)
    with pytest.raises(MemoryError):
        start(digest)
    monkeypatch.setattr(final, "execute", execute)
    start(digest)
    events = [json.loads(line)["event"] for line in final.LEDGER.read_text().splitlines()]
    assert events == ["started", "started", "metrics written"]
    document = json.loads((folder / "out/ml_v4_final.json").read_text(encoding="utf-8"))
    assert document["starts"] == 2


def test_a_crash_after_the_rows_file_blocks_a_second_scoring(place, monkeypatch):
    """The rows exist, the ledger does not say so yet, and the next start names another folder."""
    _, write, start, folder = place
    digest, record = write(), final.record

    def crash(event, **facts):
        if event == "metrics written":
            raise KeyboardInterrupt
        record(event, **facts)

    monkeypatch.setattr(final, "record", crash)
    with pytest.raises(KeyboardInterrupt):
        start(digest)
    assert (folder / "out" / final.ROWS).exists()
    forbid_loading(monkeypatch)
    with pytest.raises(SystemExit, match="already"):
        start(digest, output=folder / "another")
    final.main(["--report-from", str(folder / "out")])  # the finished scoring is not lost


def test_a_published_result_blocks_another_run(place, monkeypatch):
    _, write, start, _ = place
    digest = write()
    final.PUBLISHED.write_text("{}", encoding="utf-8")
    forbid_loading(monkeypatch)
    with pytest.raises(SystemExit, match="already"):
        start(digest)


def fake_rows(values, users=30):
    noise = np.random.default_rng(5).normal(0, 0.01, (len(values), users))
    names = ("precision", "novelty_bits", "diversity", "known_in_top", "at_ceiling")
    return {
        (setting, count, name): [
            {**dict.fromkeys(names, 0.1), "ndcg": n + e, "recall": r + e, "top": np.array([1])}
            for e in noise[i]
        ]
        for setting in ("tail", "late", "late hidden")
        for count in (3, 5, 10)
        for i, (name, (n, r)) in enumerate(values.items())
    }


@pytest.mark.parametrize(
    ("model", "verdict"),
    [((0.5, 0.5), "success"), ((0.5, 0.1), "partial"), ((0.05, 0.05), "not_established")],
)
def test_verdict_needs_all_four_lower_bounds(model, verdict):
    values = {"Popularity": (0.2, 0.2), "GenrePopularWeighted": (0.3, 0.3)}
    values |= {"MostPopular": (0.9, 0.9), "GenrePopularFilter": (0.1, 0.1), MODEL: model}
    result = {"rows": {("final", 0): fake_rows(values)}, "films": 40, "model_sha256": {}}
    document = final.build(result, CONFIG, MANIFEST)
    # MostPopular is far ahead here and must not change the verdict: it is only reported.
    assert document["verdict"] == verdict
    assert list(document["primary"]) == ["Popularity", "GenrePopularWeighted"]
    assert list(document["reported_only"]) == ["MostPopular", "GenrePopularFilter"]
    a, b = (join_folds(result["rows"])["tail", 5, name] for name in (MODEL, "Popularity"))
    a, b = (np.array([row["ndcg"] for row in rows]) for rows in (a, b))
    boot = CONFIG["bootstrap"]
    expected = paired_interval(a, b, boot["resamples"], boot["seed"], 1 - 0.05 / 3)["interval"]
    found = document["per_seed_count_98"]["5 seeds minus Popularity"]["ndcg"]["interval"]
    assert found == pytest.approx(expected)
    text = final.markdown(document, MANIFEST)
    assert MANIFEST["11_statistics"]["secondary_metrics"] in text
    others = {"success", "partial", "not_established"} - {verdict}
    assert MANIFEST["12_run_rules"]["wording"][verdict] in text
    assert not any(MANIFEST["12_run_rules"]["wording"][other] in text for other in others)


def test_manifest_has_twelve_points_and_matches_the_approved_choice():
    points = [key for key in MANIFEST if re.match(r"\d+_", key)]
    assert [int(key.split("_")[0]) for key in points] == list(range(1, 13))
    choice = json.loads((ROOT / "reports/ml_v4_candidates.json").read_text(encoding="utf-8"))
    choice = choice["choice"]
    model = MANIFEST["5_final_model"]
    assert choice["final_model"] == model["name"] == "iALS 32, alpha 0.4, reg 100"
    assert choice["final_run_may_be_prepared"] is True
    expected = {"factors": 32, "alpha": 0.4, "regularization": 100, "epochs": 15}
    assert model["hyperparameters"] == {**expected, "random_state": 42}
    compared = MANIFEST["7_comparison"]
    assert compared["references"] == ["Popularity", choice["strongest_simple_baseline"]]
    assert compared["reported_only"] == choice["second_simple_baseline"]
    statistics = MANIFEST["11_statistics"]["bootstrap"]
    assert {key: CONFIG["bootstrap"][key] for key in statistics} == statistics
    for name in ("development", "final"):
        for key in ("users", "user_ids_sha256"):
            assert MANIFEST["4_cohorts"][name][key] == CONFIG["cohorts"][name][key]
    assert sum(fold["users"] for fold in MANIFEST["8_training"]["folds"]) == 2400


def test_manifest_describes_the_approval_that_the_script_checks():
    rules = MANIFEST["12_run_rules"]
    approval = rules["approval"]
    assert approval["file"] == final.APPROVAL
    good = json.dumps({**approval["fields"], "manifest_sha256": "a", "approved_on": "2026-12-31"})
    assert set(approval["fields"]) == set(json.loads(good))
    period = {"written_on": "2026-12-30"}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(final, "today", lambda: "2026-12-31")
        assert final.check_approval(good.encode(), "a", **period) == "2026-12-31"
    assert "written command of the owner" in approval["written_by"]
    assert "separate permission" in rules["after_the_run"] and "no merge" in rules["after_the_run"]
    assert "does not depend on the verdict" in rules["publication"]


def test_secondary_metrics_are_described_in_the_same_words():
    metrics, sentence = CONFIG["metrics"], MANIFEST["11_statistics"]["secondary_metrics"]
    assert metrics["secondary"] == ["precision@10", "novelty_bits", "diversity"]
    assert metrics["without_interval"] == ["coverage"]
    for name in ("Precision@10", "novelty", "diversity", "coverage", "never change the verdict"):
        assert name in sentence
    for path in ("docs/ml-v4-candidates.md", "docs/ml-v4-protocol.md"):
        assert sentence in " ".join((ROOT / path).read_text(encoding="utf-8").split()), path


@pytest.mark.skipif(final.PUBLISHED.exists(), reason="after the final run it is history")
def test_every_hash_of_the_manifest_matches_the_repository():
    """A change of this code needs a new manifest, and a new manifest needs a new approval."""
    files = MANIFEST["2_code"]["files_sha256"] | MANIFEST["1_protocol"]["files_sha256"]
    files |= MANIFEST["6_why_this_model"]["files_sha256"]
    for name, digest in files.items():
        assert file_digest(ROOT / name) == digest, name
