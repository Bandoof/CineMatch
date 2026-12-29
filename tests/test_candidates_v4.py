"""Protocol 4 candidates: the models against slow reference solutions, and the frozen plan."""

import json

import numpy as np
import pandas as pd
import pytest

from src.candidates_v4 import (
    EASE,
    ImplicitALS,
    adaptive_count,
    choose,
    count_scale,
    edge_steps,
    final_may_run,
    fitted_parameters,
    grid,
    late_split,
)
from src.data import ROOT
from src.research_protocol import file_digest

PLAN = json.loads((ROOT / "configs/ml-v4-candidates.json").read_text(encoding="utf-8"))
MOVIES = np.arange(10, 18)  # the last film has no ratings


def ratings(seed=0, users=25):
    rng = np.random.default_rng(seed)
    rows = [
        (uid, int(mid), int(rng.integers(1, 6)))
        for uid in range(users)
        for mid in rng.choice(MOVIES[:-1], size=4, replace=False)
    ]
    return pd.DataFrame(rows, columns=["user_id", "movie_id", "rating"])


def dense(frame):
    matrix = np.zeros((frame.user_id.nunique(), len(MOVIES)))
    matrix[frame.user_id, frame.movie_id - MOVIES[0]] = frame.rating
    return matrix


def weighted_ridge(factors, row, alpha, reg):
    """The definition: target 1 for rated, 0 otherwise, weight 1 + alpha * rating everywhere."""
    weight, target = np.diag(1 + alpha * row), (row > 0).astype(float)
    left = factors.T @ weight @ factors + reg * np.eye(factors.shape[1])
    return np.linalg.solve(left, factors.T @ weight @ target)


def objective(matrix, users, items, alpha, reg):
    error = (matrix > 0) - users @ items.T
    return ((1 + alpha * matrix) * error**2).sum() + reg * ((users**2).sum() + (items**2).sum())


def test_implicit_als_fold_in_solves_the_weighted_ridge_over_the_whole_catalogue():
    model = ImplicitALS(factors=3, alpha=2, regularization=0.5).fit(ratings(), MOVIES)
    for profile in ({10: 5.0, 12: 1.0, 15: 3.0}, {mid: 4.0 for mid in range(10, 15)}):
        row = np.zeros(len(MOVIES))
        for mid, value in profile.items():
            row[mid - MOVIES[0]] = value
        expected = model.item_factors @ weighted_ridge(model.item_factors, row, 2, 0.5)
        assert model.scores(profile) == pytest.approx(expected)


def test_implicit_als_training_alternates_exact_solutions_and_lowers_its_objective():
    frame, losses = ratings(), []
    matrix = dense(frame)
    for epochs in (1, 2, 5, 20):
        model = ImplicitALS(3, 2, 0.5, epochs=epochs).fit(frame, MOVIES)
        users = np.array([weighted_ridge(model.item_factors, row, 2, 0.5) for row in matrix])
        losses.append(objective(matrix, users, model.item_factors, 2, 0.5))
    assert losses == sorted(losses, reverse=True) and losses[0] > losses[-1]
    # At convergence the item step is also a fixed point.
    model = ImplicitALS(3, 2, 0.5, epochs=400).fit(frame, MOVIES)
    users = np.array([weighted_ridge(model.item_factors, row, 2, 0.5) for row in matrix])
    items = np.array([weighted_ridge(users, column, 2, 0.5) for column in matrix.T])
    assert model.item_factors == pytest.approx(items, abs=1e-6)


def test_implicit_als_is_reproducible_and_ignores_row_order():
    frame = ratings()
    first = ImplicitALS(3, 2, 0.5).fit(frame, MOVIES).item_factors
    again = ImplicitALS(3, 2, 0.5).fit(frame, MOVIES).item_factors
    shuffled = ImplicitALS(3, 2, 0.5).fit(frame.sample(frac=1, random_state=1), MOVIES).item_factors
    assert np.array_equal(first, again) and np.array_equal(first, shuffled)
    assert not first[-1].any()  # an unrated film scores exactly 0


def test_ease_equals_a_ridge_regression_of_each_film_on_all_others():
    frame = ratings()
    matrix = (dense(frame) > 0).astype(float)
    model = EASE("rated", regularization=3).fit(frame, MOVIES)
    for j in range(len(MOVIES)):
        others = np.delete(np.arange(len(MOVIES)), j)
        x = matrix[:, others]
        expected = np.linalg.solve(x.T @ x + 3 * np.eye(len(others)), x.T @ matrix[:, j])
        assert model.weights[others, j] == pytest.approx(expected)
        assert model.weights[j, j] == 0


def test_ease_fold_in_sums_the_rows_of_the_seeds_without_the_rating_size():
    model = EASE("rated", regularization=3).fit(ratings(), MOVIES)
    expected = model.weights[0] + model.weights[4]
    assert model.scores({10: 5.0, 14: 1.0}) == pytest.approx(expected)
    assert model.scores({10: 2.0, 14: 3.0}) == pytest.approx(expected)


def test_ease_liked_signal_uses_ratings_of_four_and_more_in_training_and_fold_in():
    frame = ratings()
    model = EASE("liked", regularization=3).fit(frame, MOVIES)
    liked = EASE("rated", regularization=3).fit(frame[frame.rating >= 4], MOVIES)
    assert np.array_equal(model.weights, liked.weights)
    assert model.scores({10: 5.0, 14: 1.0}) == pytest.approx(model.weights[0])
    # Without a liked seed every seed counts, as in GenrePopularFilter.
    assert model.scores({10: 3.0, 14: 1.0}) == pytest.approx(model.weights[0] + model.weights[4])


def test_wrong_hyperparameters_are_refused():
    for build in (
        lambda: ImplicitALS(0, 2, 1),
        lambda: ImplicitALS(2, 0, 1),
        lambda: ImplicitALS(2, 2, 0),
        lambda: EASE("watched", 1),
        lambda: EASE("rated", 0),
        lambda: count_scale(np.array([1, 2]), "square"),
    ):
        with pytest.raises(ValueError):
            build()


def test_count_scale_keeps_the_most_popular_order_and_ties():
    counts = np.array([0, 7, 3, 3, 100])
    for kind in ("linear", "log"):
        scaled = count_scale(counts, kind)
        assert scaled[0] == 0 and scaled[4] == 1 and scaled[2] == scaled[3]
        assert (
            np.argsort(scaled, kind="stable").tolist() == np.argsort(counts, kind="stable").tolist()
        )
    assert count_scale(counts, "linear")[1] == pytest.approx(0.07)
    assert count_scale(counts, "log")[1] == pytest.approx(np.log(8) / np.log(101))


def test_adaptive_count_blends_like_v3_with_the_count_instead_of_quality():
    clipped, text, count = np.array([1.0, 5.0]), np.array([-1.0, 1.0]), np.array([1.0, 0.5])
    assert adaptive_count(clipped, text, count, [0.25, 0.25, 0.5]).tolist() == [0.5, 0.75]
    # v3 weights of 5 and 10 seeds are 0/0/1: exactly the count.
    assert adaptive_count(clipped, text, count, [0, 0, 1]).tolist() == count.tolist()
    # A profile without a text vector uses the count, as v3 used quality.
    assert adaptive_count(clipped, None, count, [0.25, 0.25, 0.5]).tolist() == [0.75, 0.625]


def test_plan_is_tied_to_the_approved_protocol_and_fits_the_budget():
    assert file_digest(ROOT / "configs/ml-v4.json") == PLAN["protocol_config_sha256"]
    names = [name for family in PLAN["families"] for name in grid(PLAN, family)]
    sizes = [len(grid(PLAN, family)) for family in ("iALS", "EASE", "AdaptiveCount")]
    assert sizes == [8, 6, 4] and len(set(names)) == 18
    budget = PLAN["budget"]
    assert budget["already_used"] + 18 + budget["edge_steps_at_most"] == budget["maximum"] == 40
    recorded = json.loads((ROOT / "reports/ml_v4_dev.json").read_text(encoding="utf-8"))
    assert recorded["configurations_tried"] == budget["already_used"]
    text = (ROOT / "docs/ml-v4-candidates.md").read_text(encoding="utf-8")
    assert file_digest(ROOT / "configs/ml-v4-candidates.json") in text


def test_edge_steps_take_ease_first_and_never_exceed_three():
    def names(ials, ease):
        best = {"iALS": ials, "EASE": ease, "AdaptiveCount": "AdaptiveCount linear, v3"}
        return list(edge_steps(PLAN, best))

    assert names("iALS 32, alpha 10, reg 100", "EASE rated, reg 1000") == [
        "EASE rated, reg 3000",
        "iALS 32, alpha 10, reg 1000",
        "iALS 32, alpha 50, reg 100",
    ]
    assert names("iALS 64, alpha 2, reg 10", "EASE liked, reg 300") == [
        "iALS 64, alpha 2, reg 1",
        "iALS 64, alpha 0.4, reg 10",
        "iALS 128, alpha 2, reg 10",
    ]
    assert names("iALS 64, alpha 2, reg 10", "EASE liked, reg 100")[0] == "EASE liked, reg 30"
    # A family whose every configuration failed takes no step.
    assert list(edge_steps(PLAN, {"EASE": "EASE rated, reg 100"})) == ["EASE rated, reg 30"]


def test_choice_uses_ndcg_then_fewer_parameters_then_the_order():
    ndcg = {"A": 0.2, "B": 0.3, "C": 0.3, "D": 0.3}
    assert choose(ndcg, {"A": 1, "B": 9, "C": 5, "D": 5}) == "C"
    assert choose({"A": 0.4, "B": 0.3}, {"A": 9, "B": 1}) == "A"


def test_fitted_parameters_of_the_plan():
    def count(family, **values):
        return fitted_parameters(family, values, films=3883)

    assert count("iALS", factors=32) == 124_256
    assert count("iALS", factors=64) == 248_512
    assert count("EASE") == 15_073_806
    assert count("AdaptiveCount") == count("Adaptive") == 380_535
    assert count("Collaborative") == 128_140
    assert count("Semantic") == 248_512


def test_final_needs_both_metrics_above_both_references():
    macro = {
        "chosen": {"ndcg": 0.5, "recall": 0.05},
        "Popularity": {"ndcg": 0.4, "recall": 0.03},
        "MostPopular": {"ndcg": 0.45, "recall": 0.04},
    }
    assert final_may_run(macro, "chosen", ["Popularity", "MostPopular"])
    for reference in ("Popularity", "MostPopular"):
        for metric in ("ndcg", "recall"):
            changed = {**macro, reference: {**macro[reference], metric: macro["chosen"][metric]}}
            assert not final_may_run(changed, "chosen", ["Popularity", "MostPopular"])


def test_late_split_starts_exactly_24_hours_after_the_tenth_rating():
    day = 86400
    first = pd.DataFrame({"movie_id": [1, 2], "rating": [5, 5], "timestamp": [0, 100]})
    rest = pd.DataFrame(
        {
            "movie_id": [3, 4, 5, 6],
            "rating": [5, 5, 3, 4],
            "timestamp": [100 + day - 1, 100 + day, 100 + day, 100 + 2 * day],
        }
    )
    late, before = late_split(pd.concat([rest, first]), first, day)
    assert late == {4, 6} and before == {1, 2, 3}
