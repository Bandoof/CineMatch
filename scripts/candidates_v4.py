"""Protocol 4 candidates of configs/ml-v4-candidates.json on development2 and development.

There is no option to score the final cohort: its users are only counted, hashed and removed
from every background. Run with OPENBLAS_NUM_THREADS=1 and only with the owner's permission.

python -m scripts.candidates_v4 --data-dir data/ml-1m --content data/metadata/content.json --rows candidates.pkl
"""

import argparse
import copy
import json
import os
import pickle
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from scripts.benchmark_v4 import CONFIG, Bench, check_cohorts, prepare, profiles
from scripts.report_v4 import join_folds, macro
from src.candidates_v4 import (
    EASE,
    ImplicitALS,
    adaptive_count,
    choose,
    count_scale,
    edge_steps,
    fitted_parameters,
    grid,
    late_split,
)
from src.data import ROOT, cohort_digest
from src.item_knn import ItemKNN
from src.protocol_v4 import assign_folds, background_events, pick_seeds, require_digest
from src.semantic import SemanticContent

PLAN = ROOT / "configs/ml-v4-candidates.json"
COHORTS = ("development2", "development")
FITTED = ("iALS", "EASE")  # AdaptiveCount only combines models that the references already fit


def load_cohorts(directory, config):
    """Both development cohorts and the locked final users; every digest is checked."""
    added = config["amendments"][0]["changes"][0]
    longer = copy.deepcopy(config)  # the same rule and hash order, only a longer cut
    longer["cohorts"]["final"]["users"] += added["users"]
    movies, events, development, ordered = prepare(directory, longer)
    size = config["cohorts"]["final"]["users"]
    locked, second = ordered[:size], ordered[size:]
    check_cohorts(config, development, locked)
    if (len(second), cohort_digest(second)) != (added["users"], added["user_ids_sha256"]):
        raise ValueError("The development2 cohort differs from configs/ml-v4.json.")
    return movies, events, {"development2": second, "development": development}, locked


def fold_payload(movies, events, users, locked, config, content, policy, plan, cohort):
    """Everything one fold needs. The 24-hour analysis is declared for development2 only."""
    background = background_events(events, users, locked)
    own = events[events.user_id.isin(users)]
    return movies, background, own, users, config, content, policy, plan, cohort == COHORTS[0]


def build_model(family, values):
    return ImplicitALS(**values) if family == "iALS" else EASE(**values)


def core_scores(bench, content, policy, plan):
    """Reference models and AdaptiveCount: they share the recorded ALS and the text model."""
    model = bench.als()
    document = json.loads(Path(content).read_text(encoding="utf-8"))
    semantic = SemanticContent(bench.movies, document, train_ids=set(bench.background.movie_id))
    quality = (np.clip(bench.popularity.scores, 1, 5) - 1) / 4
    counts = {kind: count_scale(bench.popularity.counts, kind) for kind in ("linear", "log")}

    def score(seeds, uid):
        clipped = np.clip(model.scores(seeds), 1, 5)
        vector = semantic.scores(seeds)
        text = quality if vector is None else (np.clip(vector, -1, 1) + 1) / 2
        own = policy[str(len(seeds))]
        parts = ((clipped - 1) / 4, text, quality)
        scores = {
            **bench.simple(seeds, uid),
            "Collaborative": clipped,
            "Semantic": text,
            "Adaptive": sum(w * part for w, part in zip(own, parts)),
        }
        for name, values in grid(plan, "AdaptiveCount").items():
            weights = own if values["weights"] == "v3" else policy["3"]
            scores[name] = adaptive_count(clipped, vector, counts[values["scale"]], weights)
        return scores

    return score


def score_users(bench, score, own, users, config, late):
    """Protocol 4 rows of every model; with 'late' also both views of the 24-hour future."""
    boundary = config["amendments"][0]["changes"][1]["boundary_seconds"]
    ratings, rows = dict(tuple(own.groupby("user_id"))), {}
    for uid, first, relevant in profiles(own, users, config):
        views = {"tail": (relevant, set(first.movie_id), ())}
        if late:
            positives, before = late_split(ratings[uid], first, boundary)
            if positives:
                views["late"] = (positives, before, ())
                views["late hidden"] = (positives, before, before)
        for count in config["profile"]["seed_counts"]:
            seeds = pick_seeds(first, count, "tail", "")
            for name, values in score(seeds, uid).items():
                if not np.isfinite(values).all():
                    raise ValueError("a score is not finite")
                for setting, view in views.items():
                    row = bench.row(values, seeds, *view)
                    rows.setdefault((setting, count, name), []).append(row)
    return rows


def job(source, payload, repeat=False):
    """Fit and score one source on one fold. A failed candidate is a result, not a crash."""
    name, family, values = source
    movies, background, own, users, config, content, policy, plan, late = payload
    bench, started = Bench(movies, background), time.perf_counter()
    try:
        if name == "core":
            score = core_scores(bench, content, policy, plan)
        elif name == "Item-KNN":
            knn = ItemKNN().fit(background, bench.ids)

            def score(seeds, uid):
                return {name: knn.scores(seeds, bench.popularity.scores)}
        else:
            model = build_model(family, values).fit(background, bench.ids)
            if repeat:
                again = build_model(family, values).fit(background, bench.ids)
                if not np.array_equal(model.learned(), again.learned()):
                    raise ValueError("two identical fits differ")

            def score(seeds, uid):
                return {name: model.scores(seeds)}

        fitted = time.perf_counter() - started
        rows = score_users(bench, score, own, users, config, late)
    except MemoryError:
        raise  # a property of this computer, not of the configuration
    except Exception as error:
        if family not in FITTED:
            raise
        return {"failed": f"{type(error).__name__}: {error}"}
    return {"rows": rows, "fit_seconds": fitted, "seconds": time.perf_counter() - started}


def usable(result, cohort):
    """Joined folds without configurations that failed anywhere."""
    joined = join_folds(result["rows"][cohort])
    return {key: rows for key, rows in joined.items() if key[2] not in result["failed"]}


def best_of_families(result, plan):
    """The best grid configuration of each family on development2, by the approved rule."""
    joined, best = usable(result, COHORTS[0]), {}
    for family in plan["families"]:
        names = {n: v for n, v in grid(plan, family).items() if ("tail", 3, n) in joined}
        if names:
            ndcg = {n: float(macro(joined, "tail", n, "ndcg").mean()) for n in names}
            sizes = {n: fitted_parameters(family, v, result["films"]) for n, v in names.items()}
            best[family] = choose(ndcg, sizes)
    return best


def execute(movies, events, cohorts, locked, config, content, policy, plan, workers):
    """The whole grid on both cohorts, then the one allowed round beyond its edges."""
    payloads = {
        (cohort, fold): fold_payload(
            movies, events, users, locked, config, content, policy, plan, cohort
        )
        for cohort in COHORTS
        for fold, users in enumerate(
            assign_folds(cohorts[cohort], 4, config["cohorts"]["fold_salt"])
        )
    }
    first = next(iter(payloads))  # here every candidate is fitted twice and compared
    result = {"rows": {cohort: {} for cohort in COHORTS}, "failed": {}, "seconds_per_job": {}}
    result["films"] = len(movies)

    def collect(sources):
        jobs = {
            (source[0], cohort, fold): pool.submit(job, source, payload, (cohort, fold) == first)
            for (cohort, fold), payload in payloads.items()
            for source in sources
        }
        for (name, cohort, fold), waiting in jobs.items():
            value = waiting.result()
            print("done:", name, cohort, fold, flush=True)
            if "failed" in value:
                result["failed"].setdefault(name, value["failed"])
                continue
            result["rows"][cohort][name, fold] = value["rows"]
            result["seconds_per_job"][name, cohort, fold] = value["fit_seconds"], value["seconds"]

    fitted = [(name, f, v) for f in FITTED for name, v in grid(plan, f).items()]
    with ProcessPoolExecutor(workers) as pool:
        collect([("core", None, None), ("Item-KNN", None, None), *fitted])
        result["steps"] = edge_steps(plan, best_of_families(result, plan))
        collect([(name, *step) for name, step in result["steps"].items()])
    return result


def run(directory, content, workers):
    if os.environ.get("OPENBLAS_NUM_THREADS") != "1":
        raise SystemExit("Set OPENBLAS_NUM_THREADS=1 before starting.")
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    config = json.loads(require_digest(CONFIG, plan["protocol_config_sha256"]).read_bytes())
    require_digest(Path(content), config["content_snapshot"]["sha256"])
    data = load_cohorts(directory, config)
    report = json.loads((ROOT / "reports/ml_v3.json").read_text(encoding="utf-8"))
    return execute(*data, config, content, report["selected_policy"], plan, workers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--content", type=Path, required=True)
    parser.add_argument("--rows", type=Path, required=True, help="Rows without IDs; not for git.")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    started = time.perf_counter()
    result = run(args.data_dir, args.content, args.workers)
    result["seconds"] = time.perf_counter() - started
    args.rows.write_bytes(pickle.dumps(result))
    print(f"Saved per-user rows in {result['seconds']:.0f} s", flush=True)


if __name__ == "__main__":
    main()
