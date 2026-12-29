"""Sensitivity on the DEVELOPMENT cohort: the future starts 24 hours after the 10th rating.

The code that produced reports/ml_v4_dev_24h.json; only this docstring changed since that run.
Fixed before the run:
- "late": positives are ratings >= 4 made at least 24 h after the 10th rating;
  candidates stay as in protocol 4 (catalogue minus the seeds);
- "late hidden": the same, and every film rated before that boundary is hidden for all models;
- "same users, full future": control with the protocol 4 future.
The final cohort is only removed from the background. Prints aggregates, no IDs.
"""

import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from scripts.benchmark_v4 import CONFIG, Bench, check_cohorts, prepare, profiles
from src.data import ROOT
from src.protocol_v4 import (
    assign_folds,
    background_events,
    macro_over_seeds,
    paired_interval,
    pick_seeds,
    require_digest,
)
from src.semantic import SemanticContent

MODELS = ("GenrePopularFilter", "MostPopular", "Adaptive", "Popularity", "Collaborative")
SEEDS = (3, 5, 10)
DAY = 24 * 60 * 60


def fold_rows(movies, background, own, users, config, content, policy):
    bench = Bench(movies, background)
    model = bench.als()
    document = json.loads(Path(content).read_text(encoding="utf-8"))
    semantic = SemanticContent(movies, document, train_ids=set(background.movie_id))
    quality = (np.clip(bench.popularity.scores, 1, 5) - 1) / 4
    groups = dict(tuple(own.groupby("user_id")))
    out = []
    for uid, first, relevant in profiles(own, users, config):
        known = {int(mid) for mid in first.movie_id}
        rest = groups[uid][~groups[uid].movie_id.isin(known)]
        is_late = rest.timestamp >= first.timestamp.max() + DAY
        late = {int(mid) for mid in rest[is_late & (rest.rating >= 4)].movie_id}
        before = known | {int(mid) for mid in rest[~is_late].movie_id}
        assert late <= relevant
        user = {"late": len(late), "all": len(relevant), "gap": len(before) - 10, "rows": {}}
        for count in SEEDS:
            seeds = pick_seeds(first, count, "tail", "")
            clipped = np.clip(model.scores(seeds), 1, 5)
            text = semantic.scores(seeds)
            text = quality if text is None else (np.clip(text, -1, 1) + 1) / 2
            parts = ((clipped - 1) / 4, text, quality)
            scores = {
                **bench.simple(seeds, uid),
                "Collaborative": clipped,
                "Adaptive": sum(w * part for w, part in zip(policy[str(count)], parts)),
            }
            for name in MODELS:
                views = {"full": bench.row(scores[name], seeds, relevant, known)}
                if late:
                    views["late"] = bench.row(scores[name], seeds, late, before)
                    views["late hidden"] = bench.row(scores[name], seeds, late, before, before)
                for view, row in views.items():
                    user["rows"][view, count, name] = (
                        row["ndcg"],
                        row["recall"],
                        row["known_in_top"],
                    )
        out.append(user)
    return out


def table(users, view, config):
    boot = config["bootstrap"]
    result = {}
    for name in MODELS:
        columns = [
            macro_over_seeds({n: [u["rows"][view, n, name][i] for u in users] for n in SEEDS})
            for i in range(3)
        ]
        result[name] = columns
    rows = {}
    for name, (ndcg, recall, known) in result.items():
        rows[name] = {"ndcg@10": float(ndcg.mean()), "recall@10": float(recall.mean())}
        rows[name]["known_in_top"] = float(known.mean())
        for reference in ("Popularity", "GenrePopularFilter"):
            for i, metric in ((0, "ndcg"), (1, "recall")):
                rows[name][f"{metric} minus {reference}"] = paired_interval(
                    result[name][i], result[reference][i], boot["resamples"], boot["seed"]
                )
    return rows


def main():
    if os.environ.get("OPENBLAS_NUM_THREADS") != "1":
        raise SystemExit("Set OPENBLAS_NUM_THREADS=1.")
    started = time.perf_counter()
    directory, content, destination = sys.argv[1:4]
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    require_digest(Path(content), config["content_snapshot"]["sha256"])
    movies, events, development, locked = prepare(directory, config)
    check_cohorts(config, development, locked)
    report = json.loads((ROOT / "reports/ml_v3.json").read_text(encoding="utf-8"))
    folds = assign_folds(
        development, config["cohorts"]["development"]["folds"], config["cohorts"]["fold_salt"]
    )
    with ProcessPoolExecutor(4) as pool:
        jobs = [
            pool.submit(
                fold_rows,
                movies,
                background_events(events, users, locked),
                events[events.user_id.isin(users)],
                users,
                config,
                content,
                report["selected_policy"],
            )
            for users in folds
        ]
        users = [user for job in jobs for user in job.result()]
    kept = [user for user in users if user["late"]]
    quartiles = lambda values: [float(q) for q in np.percentile(values, [25, 50, 75])]  # noqa: E731
    summary = {
        "users": len(users),
        "users_with_late_positives": len(kept),
        "late_positives_quartiles": quartiles([user["late"] for user in kept]),
        "full_positives_quartiles_same_users": quartiles([user["all"] for user in kept]),
        "share_of_positives_that_are_late_all_users": sum(u["late"] for u in users)
        / sum(u["all"] for u in users),
        "ratings_in_first_24h_after_the_10th_quartiles": quartiles([u["gap"] for u in kept]),
        "all users, full future (parity)": table(users, "full", config),
        "same users, full future": table(kept, "full", config),
        "late": table(kept, "late", config),
        "late hidden": table(kept, "late hidden", config),
        "seconds": time.perf_counter() - started,
    }
    Path(destination).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("done", round(summary["seconds"]), "s")


if __name__ == "__main__":
    main()
