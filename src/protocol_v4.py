"""Protocol 4 rules: event order, disjoint cohorts, simple baselines, success verdict.

Pure functions only. Nothing here loads data, fits a model or prints user IDs.
"""

import hashlib

import numpy as np

from src.research_protocol import file_digest


def _hash(*parts):
    return hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()


def require_digest(path, expected):
    if file_digest(path) != expected:
        raise ValueError(f"{path.name} is not the frozen file of protocol 4.")
    return path


def order_events(events, salt, rule="sha256"):
    """Time first. Equal timestamps are common in MovieLens and need a fixed rule."""
    if rule == "file":
        return events.sort_values(["user_id", "timestamp"], kind="stable")
    if rule == "movie_id":
        return events.sort_values(["user_id", "timestamp", "movie_id"], kind="stable")
    if rule != "sha256":
        raise ValueError("Unknown tie-break rule.")
    keys = [_hash(salt, uid, mid) for uid, mid in zip(events.user_id, events.movie_id)]
    ordered = events.assign(_key=keys).sort_values(["user_id", "timestamp", "_key"], kind="stable")
    return ordered.drop(columns="_key")


def split_history(ordered, history):
    """Known profile and future positives of one user; the two never share a film."""
    first, future = ordered.iloc[:history], ordered.iloc[history:]
    liked = {int(mid) for mid in future.loc[future.rating >= 4, "movie_id"]}
    return first, liked - set(first.movie_id)


def pick_seeds(first, count, mode, salt):
    if not 1 <= count <= len(first):
        raise ValueError("The profile has fewer ratings than requested.")
    if mode == "tail":
        rows = first.tail(count)
    elif mode == "head":
        rows = first.head(count)
    elif mode == "random":
        keys = [_hash(salt, uid, mid) for uid, mid in zip(first.user_id, first.movie_id)]
        rows = first.iloc[np.sort(np.argsort(keys)[:count])]
    else:
        raise ValueError("Unknown seed mode.")
    return {int(mid): float(rating) for mid, rating in zip(rows.movie_id, rows.rating)}


def _hash_order(ids, salt):
    return sorted({int(uid) for uid in ids}, key=lambda uid: _hash(salt, uid))


def select_final(eligible, used, size, salt):
    chosen = _hash_order(set(map(int, eligible)) - set(map(int, used)), salt)[:size]
    if len(chosen) != size:
        raise ValueError("Not enough unused eligible users.")
    return chosen


def assign_folds(ids, count, salt):
    ordered = _hash_order(ids, salt)
    return [ordered[i::count] for i in range(count)]


def background_events(events, targets, locked):
    """Training events without the scored users and without every locked final user."""
    targets, locked = set(targets), set(locked)
    if targets & locked:
        raise ValueError("Users of the locked final cohort cannot be scored.")
    return events[~events.user_id.isin(targets | locked)]


def genre_popularity(features, counts, positions, seeds, mode):
    liked = [mid for mid, rating in seeds.items() if rating >= 4] or list(seeds)
    affinity = features @ features[[positions[mid] for mid in liked]].mean(axis=0)
    norms = np.linalg.norm(features[[positions[mid] for mid in liked]].mean(axis=0))
    if mode == "weighted":
        return counts * (affinity / norms if norms > 0 else affinity)
    if mode == "filter":
        return counts + (affinity > 0) * (counts.max() + 1)
    raise ValueError("Unknown genre popularity mode.")


def macro_over_seeds(rows):
    """Per-user mean over the seed counts, so the user stays the resampling unit."""
    if len({len(values) for values in rows.values()}) != 1:
        raise ValueError("Every seed count needs the same ordered users.")
    return np.mean([np.asarray(values, dtype=float) for values in rows.values()], axis=0)


def paired_interval(values, reference, resamples, seed, level=0.95):
    difference = np.asarray(values, dtype=float) - np.asarray(reference, dtype=float)
    draws = np.random.default_rng(seed).integers(
        0, len(difference), (resamples, len(difference)), dtype=np.int32
    )
    tail = (1 - level) / 2
    low, high = np.quantile(difference[draws].mean(axis=1), [tail, 1 - tail])
    return {"difference": float(difference.mean()), "interval": [float(low), float(high)]}


def strongest_baseline(scores, pool):
    if set(pool) - set(scores):
        raise ValueError("Every baseline of the pool must be measured.")
    return max(pool, key=lambda name: scores[name])  # max keeps the first of equal names


def success_verdict(comparisons):
    """Lower bounds above zero for every metric against every reference."""
    passed = [
        row["interval"][0] > 0 for metrics in comparisons.values() for row in metrics.values()
    ]
    if not passed:
        raise ValueError("No comparison was given.")
    return "success" if all(passed) else "partial" if any(passed) else "not_established"
