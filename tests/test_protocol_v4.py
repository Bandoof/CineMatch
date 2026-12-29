"""Protocol 4 rules: frozen order, disjoint cohorts, simple baselines and the success rule."""

import hashlib
import json
import re

import numpy as np
import pandas as pd
import pytest

from scripts.report_v4 import build, join_folds, markdown, summarize_rows
from src.data import ROOT
from src.protocol_v4 import (
    assign_folds,
    background_events,
    genre_popularity,
    macro_over_seeds,
    order_events,
    paired_interval,
    pick_seeds,
    require_digest,
    select_final,
    split_history,
    strongest_baseline,
    success_verdict,
)

CONFIG = json.loads((ROOT / "configs/ml-v4.json").read_text(encoding="utf-8"))


def events(user=1, items=range(1, 31), ties=True):
    items = list(items)
    return pd.DataFrame(
        {
            "user_id": user,
            "movie_id": items,
            "rating": [4 if mid % 2 else 2 for mid in items],
            "timestamp": [100 if ties else 100 + n for n in range(len(items))],
        }
    )


def test_tied_timestamps_get_an_order_that_ignores_file_and_movie_id_order():
    frame = events()
    ordered = order_events(frame, "salt")
    shuffled = order_events(frame.sample(frac=1, random_state=3), "salt")
    assert ordered.movie_id.tolist() == shuffled.movie_id.tolist()
    assert ordered.movie_id.tolist() != sorted(frame.movie_id)
    assert order_events(frame, "other").movie_id.tolist() != ordered.movie_id.tolist()


def test_time_always_wins_over_the_tie_break():
    frame = events(ties=False).sample(frac=1, random_state=1)
    for rule in ("sha256", "movie_id", "file"):
        assert order_events(frame, "salt", rule).timestamp.is_monotonic_increasing
    with pytest.raises(ValueError):
        order_events(frame, "salt", "unknown")


def test_future_positives_never_contain_profile_items():
    ordered = events(ties=False)
    first, relevant = split_history(ordered, 10)
    assert first.movie_id.tolist() == list(range(1, 11))
    assert relevant == {mid for mid in range(11, 31) if mid % 2}


def test_seed_modes_take_the_last_first_or_random_part_of_the_profile():
    first, _ = split_history(events(ties=False), 10)
    assert list(pick_seeds(first, 3, "tail", "s")) == [8, 9, 10]
    assert list(pick_seeds(first, 3, "head", "s")) == [1, 2, 3]
    random = pick_seeds(first, 3, "random", "s")
    assert len(random) == 3 and set(random) <= set(range(1, 11))
    assert random == pick_seeds(first, 3, "random", "s")
    with pytest.raises(ValueError):
        pick_seeds(first, 11, "tail", "s")


def test_final_cohort_is_deterministic_and_disjoint_from_used_users():
    chosen = select_final(range(100), used=range(40), size=20, salt="s")
    assert chosen == select_final(reversed(range(100)), used=range(40), size=20, salt="s")
    assert len(set(chosen)) == 20 and not set(chosen) & set(range(40))
    with pytest.raises(ValueError):
        select_final(range(100), used=range(90), size=20, salt="s")


def test_folds_partition_users_evenly():
    folds = assign_folds(range(10), 4, "s")
    assert sorted(uid for fold in folds for uid in fold) == list(range(10))
    assert max(map(len, folds)) - min(map(len, folds)) <= 1


def test_background_excludes_targets_and_every_locked_final_user():
    frame = pd.concat([events(user=uid, items=[1, 2]) for uid in (1, 2, 3)])
    assert set(background_events(frame, targets=[1], locked=[2]).user_id) == {3}
    with pytest.raises(ValueError, match="locked"):
        background_events(frame, targets=[1, 2], locked=[2])


def test_genre_popularity_uses_liked_seeds_and_counts():
    features = np.array([[1.0, 0.0], [1.0, 0.0], [0.0, 1.0], [0.0, 1.0]])
    counts = np.array([5, 3, 100, 1])
    positions = {10: 0, 11: 1, 12: 2, 13: 3}
    filtered = genre_popularity(features, counts, positions, {10: 5, 12: 1}, "filter")
    assert np.argsort(-filtered).tolist() == [0, 1, 2, 3]
    weighted = genre_popularity(features, counts, positions, {10: 5, 12: 1}, "weighted")
    assert weighted.tolist() == [5, 3, 0, 0]
    # Without a liked seed every rated seed defines the genres.
    fallback = genre_popularity(features, counts, positions, {12: 1}, "filter")
    assert np.argsort(-fallback).tolist() == [2, 3, 0, 1]


def test_macro_mean_is_taken_per_user_before_resampling():
    rows = {3: [0.0, 0.3], 5: [0.3, 0.3], 10: [0.6, 0.3]}
    assert macro_over_seeds(rows).tolist() == pytest.approx([0.3, 0.3])
    with pytest.raises(ValueError):
        macro_over_seeds({3: [0.0], 5: [0.0, 0.1]})


def test_paired_interval_is_seeded_and_zero_for_equal_models():
    a, b = np.linspace(0, 1, 50), np.linspace(0, 1, 50) - 0.1
    assert paired_interval(a, a, 200, 1)["interval"] == [0.0, 0.0]
    first = paired_interval(a, b, 200, 1)
    assert first == paired_interval(a, b, 200, 1)
    assert first["difference"] == pytest.approx(0.1)
    noisy = np.random.default_rng(0).normal(0, 1, 50)
    wide, narrow = (paired_interval(noisy, a, 500, 1, level)["interval"] for level in (0.99, 0.8))
    assert wide[0] < narrow[0] and wide[1] > narrow[1]


def test_strongest_baseline_uses_only_the_predeclared_pool_and_order():
    scores = {"Popularity": 0.1, "MostPopular": 0.2, "Collaborative": 0.9}
    assert strongest_baseline(scores, ["Popularity", "MostPopular"]) == "MostPopular"
    assert strongest_baseline({"A": 0.1, "B": 0.1}, ["B", "A"]) == "B"
    with pytest.raises(ValueError):
        strongest_baseline({"A": 0.1}, ["A", "B"])


def test_success_needs_both_metrics_against_both_references():
    good = {"interval": [0.001, 0.01]}
    bad = {"interval": [0.0, 0.01]}
    full = {r: {"ndcg": good, "recall": good} for r in ("Popularity", "MostPopular")}
    assert success_verdict(full) == "success"
    full["MostPopular"] = {"ndcg": good, "recall": bad}
    assert success_verdict(full) == "partial"
    assert success_verdict({"Popularity": {"ndcg": bad, "recall": bad}}) == "not_established"


def test_changed_input_file_is_refused(tmp_path):
    path = tmp_path / "content.json"
    path.write_text("{}", encoding="utf-8")
    digest = "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
    assert require_digest(path, digest) == path
    with pytest.raises(ValueError, match="frozen"):
        require_digest(path, "0" * 64)


def test_config_freezes_the_agreed_rules():
    assert CONFIG["content_snapshot"]["sha256"].startswith("0ae0695c")
    assert CONFIG["cohorts"]["development"]["users"] == 1198
    final = CONFIG["cohorts"]["final"]
    assert final["users"] == 2400 and final["locked"] is True
    assert len(final["user_ids_sha256"]) == 64
    assert "Popularity" in CONFIG["simple_baselines"]["pool"]
    assert not {"Collaborative", "Semantic", "Adaptive"} & set(CONFIG["simple_baselines"]["pool"])
    assert CONFIG["success_criterion"]["metrics"] == ["ndcg@10", "recall@10"]


def test_amendments_only_add_text_to_the_frozen_config():
    text = (ROOT / "configs/ml-v4.json").read_bytes().decode("utf-8")
    cuts = [text.index(',\n  "amendments": [\n')]
    cuts += [match.start() for match in re.finditer(r',\n    \{\n      "date"', text)]
    amended = [row["amends_sha256"] for row in CONFIG["amendments"]]
    assert len(cuts) == len(amended)
    for number, (cut, digest) in enumerate(zip(cuts, amended, strict=True)):
        before = text[:cut] + ("\n  ]\n}\n" if number else "\n}\n")
        assert hashlib.sha256(before.encode("utf-8")).hexdigest() == digest


NUMBER = r"\d{1,6}(?:\.0+)?"
RUN = re.compile(rf"""(?<![\w.+-]){NUMBER}(?:[\s,;|"'\[\]()]+{NUMBER}){{4,}}(?!\w|\.\d|%)""")
V4_FILES = (
    "configs/ml-v4.json",
    "reports/ml_v4_dev.json",
    "reports/ml_v4_dev.md",
    "docs/ml-v4-protocol.md",
    "configs/ml-v4-candidates.json",
    "docs/ml-v4-candidates.md",
    "reports/ml_v4_dev_24h.json",
    "reports/ml_v4_candidates.json",
    "reports/ml_v4_candidates.md",
    "reports/ml_v4_selection.json",
    "reports/ml_v4_selection.md",
    "configs/ml-v4-final.json",
)


def id_lists(text):
    """Five or more whole numbers in a row, in any format, or data keyed by user."""
    found = [match.group()[:40] for match in RUN.finditer(text)]
    first_cells = re.findall(r"^\|\s*(\d+)\s*\|", text, re.MULTILINE)
    if len(set(first_cells)) >= 5:
        found.append("table column")

    def walk(value):
        if isinstance(value, dict):
            if sum(str(key).isdigit() for key in value) >= 5:
                found.append("numeric keys")
            for key, item in value.items():
                if re.search(r"user_?ids?$", key, re.IGNORECASE):
                    found.append(key)
                walk(item)
        elif isinstance(value, list):
            rows = [row for row in value if isinstance(row, list) and row]
            if len({row[0] for row in rows if type(row[0]) is int}) >= 5:
                found.append("rows of pairs")
            for item in value:
                walk(item)

    try:
        walk(json.loads(text))
    except ValueError:
        pass  # Markdown
    return found


def test_id_guard_catches_every_format():
    ids = list(range(101, 106))
    for leak in (
        ids,
        [str(i) for i in ids],
        [float(i) for i in ids],
        [None, *ids],
        ", ".join(map(str, ids)),
        {str(i): 0.1 for i in ids},
        [[i, 0.1] for i in ids],
        [{"user_id": i, "ndcg": 0.1} for i in ids],
    ):
        assert id_lists(json.dumps({"x": leak})), leak
        assert id_lists(json.dumps({"x": leak}, indent=2)), leak
    assert id_lists("Users: 101, 102, 103, 104, 105.")
    assert id_lists("\n".join(f"| {i} | 0.2 |" for i in ids))
    assert not id_lists(json.dumps({"seeds": [1, 3, 5, 10], "interval": [0.1, 0.2]}))


def test_v4_files_hold_no_user_id_lists():
    for path in V4_FILES:
        assert not id_lists((ROOT / path).read_text(encoding="utf-8")), path


def metric_row(value, top):
    names = ("precision", "recall", "ndcg", "novelty_bits", "diversity", "known_in_top")
    return {**dict.fromkeys(names, value), "at_ceiling": 0.0, "top": np.array(top)}


def test_report_joins_folds_in_order_and_unites_coverage():
    rows = {
        ("core", 0): {("tail", 3, "A"): [metric_row(0.2, [0, 1])]},
        ("core", 1): {("tail", 3, "A"): [metric_row(0.4, [1, 2])]},
    }
    joined = join_folds(rows)
    assert [row["ndcg"] for row in joined[("tail", 3, "A")]] == [0.2, 0.4]
    summary = summarize_rows(joined[("tail", 3, "A")], catalog=6)
    assert summary["ndcg@10"] == pytest.approx(0.3)
    assert summary["coverage"] == pytest.approx(0.5)


def test_report_records_the_original_and_the_amended_config_hash():
    names = [*CONFIG["simple_baselines"]["pool"], "Collaborative", "ALS unclipped"]
    rows = {
        (setting, count, name): [metric_row(0.1 * user, [user]) for user in range(6)]
        for setting in ("tail", "v3 tail")
        for count in (3, 5, 10)
        for name in names
    }
    numbers = ("positives", "profile_minutes", "ceiling", "count_percentile", "mean_percentile")
    facts = [{**dict.fromkeys(numbers, 0.5), "ratings": n, "genre": "Drama"} for n in (1, 2, 3)]
    result = {
        "rows": {("core", 0): rows},
        "facts": {0: facts, 2: facts},
        "users_per_fold": [3, 0, 3, 0],
        "background": {0: 1, 2: 1},
        "catalog": 6,
        "seconds": 1.0,
    }
    document = build(result, CONFIG)
    current = hashlib.sha256((ROOT / "configs/ml-v4.json").read_bytes()).hexdigest()
    assert document["config_sha256"] == CONFIG["amendments"][0]["amends_sha256"]
    assert document["config_sha256"].startswith("943d81ed")
    assert document["config_amended_sha256"] == current != document["config_sha256"]
    text = markdown(document)
    assert document["config_sha256"] in text and current in text


def test_v3_window_rows_never_mix_with_protocol_4_rows():
    rows = {("v3", 0): {("v3 tail", 3, "A"): [metric_row(0.1, [0])]}}
    assert list(join_folds(rows)) == [("v3 tail", 3, "A")]


def test_report_tables_keep_their_columns():
    text = (ROOT / "reports/ml_v4_dev.md").read_text(encoding="utf-8").splitlines()
    header = None
    for line in text:
        if not line.startswith("|"):
            header = None
            continue
        header = header or line.count("|")
        assert line.count("|") == header, line


def test_rating_ceiling_is_reported_only_for_predicted_ratings():
    rows = [metric_row(0.2, [0, 1])]
    assert summarize_rows(rows, 6, "Collaborative")["at_ceiling"] == 0.0
    assert summarize_rows(rows, 6, "MostPopular")["at_ceiling"] is None
