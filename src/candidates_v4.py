"""Protocol 4 candidates: implicit ALS, EASE, a count-based Adaptive, and the plan's rules.

Research only: the application does not import this module.
"""

from itertools import product

import numpy as np
from scipy.sparse import csr_matrix

LIKED = 4


def _cells(ratings, movie_ids):
    """Row, column and rating of every observation, sorted so that file order is irrelevant."""
    positions = {int(mid): i for i, mid in enumerate(movie_ids)}
    users, rows = np.unique(ratings.user_id.to_numpy(), return_inverse=True)
    columns = ratings.movie_id.map(positions).to_numpy()
    order = np.lexsort((columns, rows))
    values = ratings.rating.to_numpy(dtype=float)
    return len(users), positions, rows[order], columns[order], values[order]


class ImplicitALS:
    """Hu, Koren, Volinsky (2008): target 1 for a rated film, 0 for every other film.

    Confidence is 1 + alpha * rating for a rated film and 1 for an unrated one. The same L2
    penalty is used for users, films and the fold-in. There are no biases.
    """

    def __init__(self, factors, alpha, regularization, epochs=15, random_state=42):
        if factors < 1 or epochs < 1 or alpha <= 0 or regularization <= 0:
            raise ValueError("Factors, epochs, alpha and regularization must be positive.")
        self.factors, self.epochs, self.random_state = factors, epochs, random_state
        self.alpha, self.regularization = alpha, regularization

    def fit(self, ratings, movie_ids):
        users, self.positions, rows, columns, values = _cells(ratings, movie_ids)
        by_user = self._groups(rows, columns, values, users)
        order = np.lexsort((rows, columns))
        by_item = self._groups(columns[order], rows[order], values[order], len(movie_ids))
        rng = np.random.default_rng(self.random_state)
        self.item_factors = rng.normal(0, 0.1, (len(movie_ids), self.factors))
        for _ in range(self.epochs):
            user_factors = self._half_step(self.item_factors, by_user)
            self.item_factors = self._half_step(user_factors, by_item)
        self.gram = self.item_factors.T @ self.item_factors
        return self

    @staticmethod
    def _groups(keys, others, values, size):
        """Consecutive slices of already sorted keys; a film without ratings gets an empty one."""
        bounds = np.searchsorted(keys, np.arange(size + 1))
        return [(others[a:b], values[a:b]) for a, b in zip(bounds, bounds[1:])]

    def _solve(self, factors, gram, indices, values):
        observed, extra = factors[indices], self.alpha * values
        left = gram + (observed.T * extra) @ observed
        left[np.diag_indices(self.factors)] += self.regularization
        return np.linalg.solve(left, observed.T @ (1 + extra))

    def _half_step(self, factors, groups):
        gram = factors.T @ factors
        return np.array([self._solve(factors, gram, *group) for group in groups])

    def scores(self, profile):
        indices = np.array([self.positions[int(mid)] for mid in profile])
        values = np.array(list(profile.values()), dtype=float)
        return self.item_factors @ self._solve(self.item_factors, self.gram, indices, values)

    def learned(self):
        return self.item_factors


class EASE:
    """Steck (2019): a closed-form linear item model with a zero diagonal.

    The matrix is binary. Rows and columns are not centred, scaled or weighted.
    """

    def __init__(self, signal, regularization):
        if signal not in ("rated", "liked") or regularization <= 0:
            raise ValueError("Unknown signal or regularization that is not positive.")
        self.signal, self.regularization = signal, regularization

    def fit(self, ratings, movie_ids):
        if self.signal == "liked":
            ratings = ratings[ratings.rating >= LIKED]
        users, self.positions, rows, columns, _ = _cells(ratings, movie_ids)
        matrix = csr_matrix((np.ones(len(rows)), (rows, columns)), (users, len(movie_ids)))
        gram = (matrix.T @ matrix).toarray()
        gram[np.diag_indices_from(gram)] += self.regularization
        self.weights = np.linalg.inv(gram)
        self.weights /= -np.diag(self.weights).copy()
        np.fill_diagonal(self.weights, 0)
        return self

    def scores(self, profile):
        chosen = list(profile)
        if self.signal == "liked":
            chosen = [mid for mid, rating in profile.items() if rating >= LIKED] or chosen
        return self.weights[[self.positions[int(mid)] for mid in chosen]].sum(axis=0)

    def learned(self):
        return self.weights


def count_scale(counts, kind):
    """Number of ratings mapped to 0-1; both scales keep the order of MostPopular."""
    if kind == "linear":
        return counts / counts.max()
    if kind == "log":
        return np.log1p(counts) / np.log1p(counts.max())
    raise ValueError("Unknown count scale.")


def adaptive_count(clipped, text, count, weights):
    """The v3 Adaptive formula with the scaled count in place of community quality."""
    text = count if text is None else (np.clip(text, -1, 1) + 1) / 2
    return weights[0] * (clipped - 1) / 4 + weights[1] * text + weights[2] * count


def configuration_name(family, values):
    if family == "iALS":
        return "iALS {factors}, alpha {alpha}, reg {regularization}".format(**values)
    if family == "EASE":
        return "EASE {signal}, reg {regularization}".format(**values)
    return f"AdaptiveCount {values['scale']}, {values['weights']}"


def grid(plan, family):
    """Every planned configuration of a family by name, in the order of the config file."""
    axes = plan["families"][family]["grid"]
    rows = [dict(zip(axes, values)) for values in product(*axes.values())]
    return {configuration_name(family, values): values for values in rows}


def edge_steps(plan, best):
    """One round beyond the grid for families whose best configuration lies on an end.

    best: family -> name of its best grid configuration on development2.
    Returns name -> (family, hyperparameters), at most 'edge_steps_at_most' of them.
    """
    steps = {}
    for family in plan["edge_rule"]["priority"]:
        if family not in best:
            continue
        rules, values = plan["families"][family], grid(plan, family)[best[family]]
        for axis, (below, above) in rules["beyond"].items():
            ends = {rules["grid"][axis][0]: below, rules["grid"][axis][-1]: above}
            if values[axis] in ends:
                changed = {**values, axis: ends[values[axis]]}
                steps[configuration_name(family, changed)] = (family, changed)
    return dict(list(steps.items())[: plan["budget"]["edge_steps_at_most"]])


def fitted_parameters(family, values, films):
    """Numbers estimated from training data that are needed to score a new user."""
    if family == "iALS":
        return films * values["factors"]
    if family == "EASE":
        return films * (films - 1)
    # The recorded ALS (32 factors, film biases, mean) and the text model (64 dimensions).
    ratings_als, text = films * (32 + 1) + 1, films * 64
    blend = ratings_als + text + films
    return {
        "Collaborative": ratings_als,
        "Semantic": text,
        "Adaptive": blend,
        "AdaptiveCount": blend,
    }[family]


def choose(ndcg, parameters):
    """Highest NDCG@10; an exact tie goes to fewer parameters, then to the earlier name."""
    order = list(ndcg)
    return min(order, key=lambda name: (-ndcg[name], parameters[name], order.index(name)))


def final_may_run(macro, chosen, references):
    """Point estimates above every reference for both metrics; an equal value is not above."""
    return all(
        macro[chosen][metric] > macro[reference][metric]
        for reference in references
        for metric in ("ndcg", "recall")
    )


def late_split(ratings, first, boundary):
    """Positives made at least 'boundary' seconds after the profile, and all earlier films."""
    late = ratings.timestamp >= first.timestamp.max() + boundary
    positives = {int(mid) for mid in ratings[late & (ratings.rating >= LIKED)].movie_id}
    return positives, {int(mid) for mid in ratings[~late].movie_id}
