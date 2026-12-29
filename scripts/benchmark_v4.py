"""Protocol 4 on the DEVELOPMENT cohort: simple baselines (3b) and diagnostics (3a).

There is no option to score the final cohort: its users are only counted, hashed
and removed from every background. Run with OPENBLAS_NUM_THREADS=1.

python -m scripts.benchmark_v4 --data-dir data/ml-1m --content data/metadata/content.json --rows rows.pkl
"""

import argparse
import json
import os
import pickle
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.benchmark_v3 import targets as v3_targets
from scripts.download_benchmark import load
from scripts.prepare_research import derive_cohorts
from src.catalog import canonical_catalog
from src.collaborative import BiasedMF
from src.content_based import ContentBased
from src.data import ROOT, cohort_digest, temporal_split
from src.evaluation import novelty_bits, ranking_metrics
from src.item_knn import ItemKNN
from src.ml_config import model_parameters
from src.popularity import Popularity
from src.protocol_v4 import (
    assign_folds,
    background_events,
    genre_popularity,
    order_events,
    pick_seeds,
    require_digest,
    select_final,
    split_history,
)
from src.research_models import fold_in_scores
from src.semantic import SemanticContent

CONFIG = ROOT / "configs/ml-v4.json"
ALS = model_parameters("benchmark_1m")
# One change at a time around the recorded model: a sensitivity check, not a search.
ALS_CHANGES = {
    "ALS factors 16": {"factors": 16},
    "ALS factors 64": {"factors": 64},
    "ALS reg 3": {"regularization": 3},
    "ALS reg 30": {"regularization": 30},
}
FOLD_IN = {"ALS fold-in 1": 1, "ALS fold-in 3": 3, "ALS fold-in 30": 30, "ALS fold-in 100": 100}


def prepare(directory, config):
    """Load the pinned archive files and derive both cohorts; IDs stay in memory."""
    for name, digest in config["input_sha256"].items():
        require_digest(Path(directory) / name, digest)
    movies, events, _ = canonical_catalog(*load(Path(directory)))
    if events.duplicated(["user_id", "movie_id"]).any():
        raise ValueError("Protocol 4 expects one rating per user and film.")
    parts = temporal_split(events)
    historical = json.loads((ROOT / "reports/ml_v3.json").read_text(encoding="utf-8"))
    v12 = json.loads((ROOT / "configs/ml-v12-2026-10-09.json").read_text(encoding="utf-8"))
    old, val, test = derive_cohorts(*parts, v12, historical)
    used = {*old["validation"], *old["test"], *(u.user_id for u in val), *(u.user_id for u in test)}
    ordered = order_events(events, config["event_order"]["salt"])
    rules, history = config["eligibility"], config["profile"]["history_ratings"]
    sizes = events.user_id.value_counts()
    future = ordered[ordered.groupby("user_id").cumcount() >= history]
    positives = future[future.rating >= rules["positive_rating"]].user_id.value_counts()
    eligible = {
        int(uid)
        for uid, size in sizes.items()
        if size >= rules["minimum_ratings"]
        and positives.get(uid, 0) >= rules["minimum_future_positives"]
    }
    if not used <= eligible:
        raise ValueError("A development user does not meet the eligibility rules.")
    final = config["cohorts"]["final"]
    locked = select_final(eligible, used, final["users"], final["salt"])
    return movies, events, sorted(used), locked


def check_cohorts(config, development, locked):
    for name, ids in (("development", development), ("final", locked)):
        expected = config["cohorts"][name]
        if (len(ids), cohort_digest(ids)) != (expected["users"], expected["user_ids_sha256"]):
            raise ValueError(f"The {name} cohort differs from configs/ml-v4.json.")


class Bench:
    """Background statistics of one fold plus per-user scoring of any score vector."""

    def __init__(self, movies, background):
        self.movies, self.background = movies, background
        self.ids = movies.movie_id.to_numpy(dtype=int)
        self.positions = {int(mid): i for i, mid in enumerate(self.ids)}
        self.popularity = Popularity().fit(self.ids, background)
        self.content = ContentBased(movies)
        counts = self.popularity.counts
        self.probabilities = (counts + 1) / (counts.sum() + len(counts))

    def als(self, **changes):
        return BiasedMF(**{**ALS, **changes}).fit(self.background, self.ids)

    def row(self, score, seeds, relevant, known, excluded=()):
        hidden = [self.positions[int(mid)] for mid in {*seeds, *excluded}]
        pool = np.delete(np.arange(len(self.ids)), hidden)
        order = pool[np.lexsort((self.ids[pool], -score[pool]))[:10]]
        top = self.ids[order]
        return {
            **ranking_metrics(top, relevant),
            "novelty_bits": novelty_bits(self.probabilities[order]),
            "diversity": self.content.diversity(order),
            "known_in_top": float(np.mean([int(mid) in known for mid in top])),
            "at_ceiling": float(np.mean(score[order] >= 5)),
            "top": order.astype(np.int16),
        }

    def simple(self, seeds, uid):
        counts, features = self.popularity.counts, self.content.features
        genres = self.content.scores(seeds)
        noise = np.random.default_rng([uid, len(seeds)]).random(len(self.ids))
        return {
            "Popularity": self.popularity.scores,
            "MostPopular": counts.astype(float),
            "GenrePopularFilter": genre_popularity(
                features, counts, self.positions, seeds, "filter"
            ),
            "GenrePopularWeighted": genre_popularity(
                features, counts, self.positions, seeds, "weighted"
            ),
            "Genres": self.popularity.scores if genres is None else genres,
            "Random": noise,
        }


def profiles(events, users, config, rule="sha256"):
    history = config["profile"]["history_ratings"]
    chosen = order_events(events[events.user_id.isin(users)], config["event_order"]["salt"], rule)
    groups = dict(tuple(chosen.groupby("user_id")))
    return [(uid, *split_history(groups[uid], history)) for uid in users]


def core(bench, events, users, config, content, policy):
    """Everything that shares the recorded ALS fit of this fold."""
    model = bench.als()
    document = json.loads(Path(content).read_text(encoding="utf-8"))
    semantic = SemanticContent(bench.movies, document, train_ids=set(bench.background.movie_id))
    quality = (np.clip(bench.popularity.scores, 1, 5) - 1) / 4
    out = {}

    def add(key, *args, **kwargs):
        out.setdefault(key, []).append(bench.row(*args, **kwargs))

    for uid, first, relevant in profiles(events, users, config):
        known = set(first.movie_id)
        for count in (1, 3, 5, 10):
            seeds = pick_seeds(first, count, "tail", "")
            raw = model.scores(seeds)
            clipped = np.clip(raw, 1, 5)
            text = semantic.scores(seeds)
            text = quality if text is None else (np.clip(text, -1, 1) + 1) / 2
            scores = {**bench.simple(seeds, uid), "Collaborative": clipped, "Semantic": text}
            if count >= 3:
                weights = policy[str(count)]
                parts = ((clipped - 1) / 4, text, quality)
                scores["Adaptive"] = sum(w * part for w, part in zip(weights, parts))
                scores["ALS unclipped"] = raw
                for name, strength in FOLD_IN.items():
                    scores[name] = np.clip(fold_in_scores(model, seeds, strength), 1, 5)
            for name, score in scores.items():
                add(("tail", count, name), score, seeds, relevant, known)
                if count in (3, 5) and name in ("Popularity", "MostPopular", "Collaborative"):
                    add(("hide known", count, name), score, seeds, relevant, known, known)
        for mode in ("head", "random"):
            seeds = pick_seeds(first, 3, mode, config["event_order"]["salt"])
            scores = {
                **bench.simple(seeds, uid),
                "Collaborative": np.clip(model.scores(seeds), 1, 5),
            }
            for name, score in scores.items():
                add((mode, 3, name), score, seeds, relevant, known)
    for rule in config["event_order"]["sensitivity_checks"]:
        for uid, first, relevant in profiles(events, users, config, rule):
            for count in config["profile"]["seed_counts"]:
                seeds = pick_seeds(first, count, "tail", "")
                scores = {
                    **bench.simple(seeds, uid),
                    "Collaborative": np.clip(model.scores(seeds), 1, 5),
                }
                for name, score in scores.items():
                    add((f"order {rule}", count, name), score, seeds, relevant, set(first.movie_id))
    return out


def other_models(bench, events, users, config, names):
    """Item-KNN or refitted ALS variants; independent of the recorded fit."""
    models = {
        name: ItemKNN().fit(bench.background, bench.ids)
        if name == "Item-KNN"
        else bench.als(**ALS_CHANGES[name])
        for name in names
    }
    out = {}
    for _, first, relevant in profiles(events, users, config):
        for count in config["profile"]["seed_counts"]:
            seeds = pick_seeds(first, count, "tail", "")
            for name, model in models.items():
                score = (
                    model.scores(seeds, bench.popularity.scores)
                    if name == "Item-KNN"
                    else np.clip(model.scores(seeds), 1, 5)
                )
                row = bench.row(score, seeds, relevant, set(first.movie_id))
                out.setdefault(("tail", count, name), []).append(row)
    return out


def describe(bench, events, users, config):
    """Cohort facts that explain the scores; no model is involved."""
    counts, means = bench.popularity.counts, bench.popularity.scores
    share = [
        np.argsort(np.argsort(values, kind="stable"), kind="stable") / (len(values) - 1)
        for values in (counts, means)
    ]
    rows = []
    for uid, first, relevant in profiles(events, users, config):
        index = [bench.positions[mid] for mid in relevant]
        liked = first[first.rating >= 4].movie_id
        genres = bench.movies.genres.iloc[[bench.positions[int(mid)] for mid in liked]]
        names = pd.Series([genre for values in genres for genre in values], dtype=object)
        top = names.value_counts()
        times = first.timestamp
        rows.append(
            {
                "ratings": int((events.user_id == uid).sum()),
                "positives": len(relevant),
                "ceiling": min(10, len(relevant)) / len(relevant),
                "count_percentile": float(share[0][index].mean()),
                "mean_percentile": float(share[1][index].mean()),
                "genre": min(top[top == top.max()].index) if len(top) else "none liked",
                "profile_minutes": float(times.max() - times.min()) / 60,
            }
        )
    return rows


def v3_window(movies, train, validation):
    """The v3 VALIDATION users in the original v3 split. The v3 test users are not scored."""
    users = v3_targets(train, validation, 300)
    bench = Bench(movies, train[~train.user_id.isin([uid for uid, _, _ in users])])
    model, out = bench.als(), {}
    for uid, history, relevant in users:
        known = set(history.movie_id)
        for mode, count in (("tail", 3), ("tail", 5), ("tail", 10), ("head", 3), ("random", 3)):
            seeds = pick_seeds(history, count, mode, "CineMatch-v4-order")
            raw = model.scores(seeds)
            scores = {
                **bench.simple(seeds, uid),
                "Collaborative": np.clip(raw, 1, 5),
                "ALS unclipped": raw,
            }
            for name, score in scores.items():
                row = bench.row(score, seeds, relevant, known)
                out.setdefault((f"v3 {mode}", count, name), []).append(row)
                if mode == "tail" and name in ("Popularity", "MostPopular", "Collaborative"):
                    row = bench.row(score, seeds, relevant, known, known)
                    out.setdefault(("v3 hide known", count, name), []).append(row)
    return out


def task(kind, fold, payload):
    if kind == "v3":
        return kind, fold, v3_window(*payload)
    movies, background, events, users, config, content, policy = payload
    bench = Bench(movies, background)
    if kind == "core":
        facts = describe(bench, events, users, config)
        rows = core(bench, events, users, config, content, policy)
        return kind, fold, {"facts": facts, "rows": rows, "background": len(background)}
    return kind, fold, other_models(bench, events, users, config, kind.split("|"))


def run(directory, content, workers):
    if os.environ.get("OPENBLAS_NUM_THREADS") != "1":
        raise SystemExit("Set OPENBLAS_NUM_THREADS=1 before starting.")
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    require_digest(Path(content), config["content_snapshot"]["sha256"])
    movies, events, development, locked = prepare(directory, config)
    check_cohorts(config, development, locked)
    policy = json.loads((ROOT / "reports/ml_v3.json").read_text(encoding="utf-8"))[
        "selected_policy"
    ]
    dev = config["cohorts"]["development"]
    folds = assign_folds(development, dev["folds"], config["cohorts"]["fold_salt"])
    kinds = ["Item-KNN", "ALS factors 64", "ALS factors 16|ALS reg 3|ALS reg 30", "core"]
    result = {"rows": {}, "facts": {}, "background": {}, "timing": {}}
    with ProcessPoolExecutor(workers) as pool:
        jobs = []
        for kind in kinds:
            for fold, users in enumerate(folds):
                background = background_events(events, users, locked)
                own = events[events.user_id.isin(users)]
                payload = (movies, background, own, users, config, content, policy)
                jobs.append(pool.submit(task, kind, fold, payload))
        train, validation, _ = temporal_split(events)
        jobs.append(pool.submit(task, "v3", 0, (movies, train, validation)))
        for job in jobs:
            kind, fold, value = job.result()
            print("done:", kind, fold, flush=True)
            if kind == "core":
                result["facts"][fold], result["background"][fold] = (
                    value["facts"],
                    value["background"],
                )
                value = value["rows"]
            result["rows"][(kind, fold)] = value
    result["users_per_fold"] = [len(users) for users in folds]
    result["catalog"] = len(movies)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--content", type=Path)
    parser.add_argument("--rows", type=Path, help="Per-user rows without IDs; keep outside git.")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--cohorts-only", action="store_true", help="Print counts and digests.")
    args = parser.parse_args()
    started = time.perf_counter()
    if args.cohorts_only:
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        _, _, development, locked = prepare(args.data_dir, config)
        for name, ids in (("development", development), ("final", locked)):
            print(name, len(ids), cohort_digest(ids))
        return
    result = run(args.data_dir, args.content, args.workers)
    result["seconds"] = time.perf_counter() - started
    args.rows.write_bytes(pickle.dumps(result))
    print(f"Saved per-user rows in {result['seconds']:.0f} s", flush=True)


if __name__ == "__main__":
    main()
