"""Protocol 4 candidate runner and report on a synthetic world; no MovieLens data is needed."""

import json
import re

import numpy as np
import pandas as pd
import pytest

from scripts import candidates_v4 as runner
from scripts import sensitivity_24h_v4 as recorded
from scripts.report_candidates_v4 import build, markdown
from src.data import ROOT
from src.item_knn import ItemKNN
from src.protocol_v4 import pick_seeds

CONFIG = json.loads((ROOT / "configs/ml-v4.json").read_text(encoding="utf-8"))
PLAN = json.loads((ROOT / "configs/ml-v4-candidates.json").read_text(encoding="utf-8"))
POLICY = json.loads((ROOT / "reports/ml_v3.json").read_text(encoding="utf-8"))["selected_policy"]
SCORED = {"development2": [1001, 1002, 1003, 1004], "development": [1005, 1006, 1007, 1008]}
LOCKED = [1009, 1010]
FAST = {"factors": 4, "alpha": 2, "regularization": 10, "epochs": 2}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    rng = np.random.default_rng(7)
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
    for uid in range(1001, 1061):
        for n, mid in enumerate(rng.permutation(np.arange(1, 41))[:26]):
            # Even users come back two days later, odd users stay in one session.
            late = 2 * 86400 if n >= 16 and uid % 2 == 0 else 0
            rows.append((uid, int(mid), int(rng.integers(1, 6)), 1000 + n + late))
    events = pd.DataFrame(rows, columns=["user_id", "movie_id", "rating", "timestamp"])
    content = tmp_path_factory.mktemp("content") / "content.json"
    content.write_text(json.dumps({"schema_version": 1, "items": {}}), encoding="utf-8")
    return movies, events, content


def payload(world, cohort="development2", users=None):
    movies, events, content = world
    users = users or SCORED[cohort]
    return runner.fold_payload(movies, events, users, LOCKED, CONFIG, content, POLICY, PLAN, cohort)


@pytest.fixture(scope="module")
def core(world):
    return runner.job(("core", None, None), payload(world))["rows"]


def test_locked_final_users_cannot_be_scored(world):
    with pytest.raises(ValueError, match="locked"):
        payload(world, users=[1001, LOCKED[0]])
    assert set(runner.COHORTS) == {"development2", "development"}
    background = payload(world)[1]
    assert not {*LOCKED, *SCORED["development2"]} & set(background.user_id)
    assert set(SCORED["development"]) <= set(background.user_id)


def test_core_scores_every_reference_and_adaptive_count(core):
    names = {name for setting, count, name in core if setting == "tail"}
    simple = set(CONFIG["simple_baselines"]["pool"]) - {"Item-KNN"}
    counted = {
        f"AdaptiveCount {s}, {w}" for s in ("linear", "log") for w in ("v3", "0.25/0.25/0.5")
    }
    assert names == simple | {"Collaborative", "Semantic", "Adaptive"} | counted
    assert all(len(core["tail", n, name]) == 4 for n in (3, 5, 10) for name in names)


def test_adaptive_count_with_v3_weights_is_most_popular_at_5_and_10_seeds(core):
    for scale in ("linear", "log"):
        for count in (5, 10):
            a = core["tail", count, f"AdaptiveCount {scale}, v3"]
            b = core["tail", count, "MostPopular"]
            assert all(np.array_equal(x["top"], y["top"]) for x, y in zip(a, b, strict=True))


def test_adaptive_count_second_weights_apply_to_every_profile_size(world):
    movies, background, *_ = payload(world)
    bench = runner.Bench(movies, background)
    score = runner.core_scores(bench, world[2], POLICY, PLAN)
    counts = bench.popularity.counts
    for size in (3, 5, 10):
        found = score({mid: 5.0 for mid in range(1, size + 1)}, 1)
        parts = ((found["Collaborative"] - 1) / 4, found["Semantic"], counts / counts.max())
        expected = 0.25 * parts[0] + 0.25 * parts[1] + 0.5 * parts[2]
        assert found["AdaptiveCount linear, 0.25/0.25/0.5"] == pytest.approx(expected)


def test_late_rows_equal_the_recorded_24_hour_script(world, core):
    movies, background, own, users, config, content, policy, *_ = payload(world)
    expected = recorded.fold_rows(movies, background, own, users, config, content, policy)
    late = [user for user in expected if user["late"]]
    assert len(late) == 2  # the even users
    for view, setting in (("full", "tail"), ("late", "late"), ("late hidden", "late hidden")):
        for name in recorded.MODELS:
            for count in (3, 5, 10):
                rows = [
                    (r["ndcg"], r["recall"], r["known_in_top"]) for r in core[setting, count, name]
                ]
                source = expected if view == "full" else late
                assert rows == [user["rows"][view, count, name] for user in source]


def test_late_analysis_is_limited_to_development2(world, core):
    assert {setting for setting, _, _ in core} == {"tail", "late", "late hidden"}
    knn = runner.job(("Item-KNN", None, None), payload(world, "development"))["rows"]
    assert {setting for setting, _, _ in knn} == {"tail"}


def test_candidate_rows_come_from_the_fitted_model(world):
    movies, background, own, users, config, *_ = payload(world)
    name = "iALS test"
    found = runner.job((name, "iALS", FAST), payload(world), repeat=True)
    model = runner.build_model("iALS", FAST).fit(background, movies.movie_id)
    bench = runner.Bench(movies, background)
    for n, (_, first, relevant) in enumerate(runner.profiles(own, users, config)):
        seeds = pick_seeds(first, 5, "tail", "")
        row = bench.row(model.scores(seeds), seeds, relevant, set(first.movie_id))
        assert np.array_equal(found["rows"]["tail", 5, name][n]["top"], row["top"])
    assert found["fit_seconds"] > 0


def test_failed_configurations_are_recorded_and_references_stop_the_run(world, monkeypatch):
    class Broken:
        def fit(self, *_):
            return self

        def scores(self, _):
            return np.full(40, np.nan)

        def learned(self):
            return np.random.default_rng().random(3)

    monkeypatch.setattr(runner, "build_model", lambda family, values: Broken())
    found = runner.job(("EASE test", "EASE", {}), payload(world))
    assert "rows" not in found and "finite" in found["failed"]
    found = runner.job(("EASE test", "EASE", {}), payload(world), repeat=True)
    assert "two identical fits differ" in found["failed"]
    monkeypatch.setattr(ItemKNN, "scores", lambda *_: np.full(40, np.nan))
    with pytest.raises(ValueError, match="finite"):
        runner.job(("Item-KNN", None, None), payload(world))


def test_missing_memory_stops_the_run_instead_of_failing_a_configuration(world, monkeypatch):
    def build_model(family, values):
        raise MemoryError

    monkeypatch.setattr(runner, "build_model", build_model)
    with pytest.raises(MemoryError):
        runner.job(("EASE test", "EASE", {}), payload(world))


def test_whole_run_on_synthetic_users_adds_edge_steps_and_reaches_the_report(world):
    movies, events, content = world
    plan = json.loads(json.dumps(PLAN))
    plan["families"]["iALS"] = {
        "grid": {"factors": [2, 3], "alpha": [2], "regularization": [10]},
        "beyond": {"factors": [1, 4]},
    }
    data = (movies, events, SCORED, LOCKED)
    result = runner.execute(*data, CONFIG, content, POLICY, plan, workers=2)
    steps = list(result["steps"])
    assert steps[-1] in ("iALS 1, alpha 2, reg 10", "iALS 4, alpha 2, reg 10")
    assert not result["failed"]
    result["seconds"] = 1.0
    document = build(result, CONFIG, plan, recorded_report(result))
    assert document["development2"]["users"] == document["development"]["users"] == 4
    assert document["development2"]["after_24_hours"]["late"]["users"] == 2
    assert set(steps) < set(document["development2"]["macro"])
    assert len(document["development"]["macro"]) == 10 + 2 + 6 + 4 + len(steps)
    assert not re.search(r"(?<![\d.])(100[1-9]|1010)(?!\d)", markdown(document))  # user IDs


def fake_rows(users, values, settings):
    def row(value, user):
        names = ("precision", "recall", "ndcg", "novelty_bits", "diversity", "known_in_top")
        return {
            **dict.fromkeys(names, value + 0.01 * user),
            "at_ceiling": 0.0,
            "top": np.array([user]),
        }

    return {
        (setting, count, name): [row(value, user) for user in range(users)]
        for setting in settings
        for count in (3, 5, 10)
        for name, value in values.items()
    }


def fake_result(**changes):
    """Every value is invented; 'development' repeats the recorded reference means."""
    simple = {name: 0.1 for name in CONFIG["simple_baselines"]["pool"]} | {"MostPopular": 0.3}
    sources = [name for family in PLAN["families"] for name in runner.grid(PLAN, family)]
    values = simple | dict.fromkeys(PLAN["references"], 0.2) | dict.fromkeys(sources, 0.25)
    values |= {"EASE liked, reg 300": 0.5, "iALS 32, alpha 2, reg 10": 0.4} | changes
    failed = {"iALS 64, alpha 10, reg 100": "ValueError: a score is not finite"}
    steps = {"iALS 32, alpha 2, reg 1": ("iALS", {"factors": 32, "alpha": 2, "regularization": 1})}
    values["iALS 32, alpha 2, reg 1"] = 0.41
    return {
        "rows": {
            "development2": {("x", 0): fake_rows(4, values, ("tail", "late", "late hidden"))},
            "development": {("x", 0): fake_rows(4, values, ("tail",))},
        },
        "failed": failed,
        "steps": steps,
        "films": 40,
        "seconds": 1.0,
    }


def recorded_report(result):
    """The same means that a report of the earlier development run would hold."""
    rows = runner.usable(result, "development")
    return {
        "macro": {
            name: {m: float(runner.macro(rows, "tail", name, m).mean()) for m in ("ndcg", "recall")}
            for _, _, name in rows
        }
    }


def test_best_of_family_skips_failed_configurations():
    result = fake_result(**{"iALS 64, alpha 10, reg 100": 0.9})
    assert runner.best_of_families(result, PLAN) == {
        "iALS": "iALS 32, alpha 2, reg 10",
        "EASE": "EASE liked, reg 300",
        "AdaptiveCount": "AdaptiveCount linear, v3",
    }


def test_report_applies_the_approved_choice_and_the_stop_rule():
    result = fake_result()
    document = build(result, CONFIG, PLAN, recorded_report(result))
    choice = document["choice"]
    assert choice["final_model"] == "EASE liked, reg 300"
    assert choice["strongest_simple_baseline"] == "MostPopular"
    assert choice["second_simple_baseline"] == ["GenrePopularFilter"]
    assert choice["final_run_may_be_prepared"] is True
    assert choice["development_picks_another"] == []
    assert document["configurations"] == {"used": 38, "maximum": 40, "edge_steps": 1}
    assert document["families"]["iALS"]["best"] == "iALS 32, alpha 2, reg 1"
    assert document["families"]["AdaptiveCount"]["above_strongest_simple_baseline"] is False
    assert list(document["failed"]) == ["iALS 64, alpha 10, reg 100"]
    assert "iALS 64, alpha 10, reg 100" not in document["development2"]["macro"]
    late = document["development2"]["after_24_hours"]["late hidden"]
    assert late["users"] == 4 and "interval" in late["vs"]["Popularity"]["Collaborative"]["ndcg"]


def test_report_states_a_negative_result_and_marks_a_disagreement():
    result = fake_result(MostPopular=0.6)
    other = fake_rows(4, {"MostPopular": 0.1, "Popularity": 0.7}, ("tail",))
    result["rows"]["development"]["x", 0] |= other
    document = build(result, CONFIG, PLAN, recorded_report(result))
    assert document["choice"]["final_run_may_be_prepared"] is False
    assert document["choice"]["development_picks_another"] == ["strongest simple baseline"]
    text = markdown(document)
    assert "The final cohort is not run" in text and "disagree" in text


def test_report_refuses_references_that_do_not_repeat_the_recorded_run():
    result = fake_result()
    before = recorded_report(result)
    before["macro"]["Adaptive"]["ndcg"] += 0.001
    with pytest.raises(ValueError, match="recorded"):
        build(result, CONFIG, PLAN, before)


def test_markdown_tables_keep_their_columns_and_list_every_configuration():
    result = fake_result()
    document = build(result, CONFIG, PLAN, recorded_report(result))
    text, header = markdown(document), None
    for line in text.splitlines():
        header = (header or line.count("|")) if line.startswith("|") else None
        assert header is None or line.count("|") == header, line
    names = [name for family in PLAN["families"] for name in runner.grid(PLAN, family)]
    assert all(re.search(re.escape(name) + r" \|", text) for name in [*names, *result["steps"]])
    assert json.loads(json.dumps(document, allow_nan=False)) == document
