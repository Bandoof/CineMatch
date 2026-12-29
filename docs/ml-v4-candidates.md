# Protocol 4: candidate plan and its approval

The repository owner approved this plan on **2026-12-29** with the four changes listed below.
It was run once, on the same day: see [Result](#result). Every run needs a separate permission,
and the final cohort stays locked.

- Criterion: [configs/ml-v4.json](../configs/ml-v4.json), SHA-256
  `41a0ea41c905689bb4aec4da55ba6e0dcac5d99c9dba9b033d6bd9ffa500b571`, not changed.
- Grids and rules: [configs/ml-v4-candidates.json](../configs/ml-v4-candidates.json), SHA-256
  `47dece5e33b6c927ae91b7ef9b11012e40c1033fb84c2cde2d04d6ec35ced4d4`.

Known when the plan was written: the development results of 19 configurations and the 24-hour
analysis on that cohort. The grids come from reasoning, not from measurements of these models.

## Changes required by the owner

1. **Edge of a grid.** If the best configuration of a family lies on the edge of its grid, ONE
   step beyond the edge is allowed: at most 3 extra configurations in total, inside the limit of 40.
2. **Budget.** The same configuration on both cohorts is one configuration.
3. **Stop before the final run.** The final run is prepared only if the point estimates of the
   chosen model on `development2` are above BOTH references (Popularity and the strongest simple
   baseline) for NDCG@10 AND Recall@10. Otherwise the final cohort is not run and the negative
   result is published. A disagreement with the first development cohort is only marked.
4. **AdaptiveCount** is tried with both weight sets.

Added by the owner on the same day, before the first run: the rule for an interrupted run (see
"What counts as a failure") and the order of the steps beyond the edges (EASE, then implicit ALS:
lambda, alpha, factors).

## Budget

| | Configurations |
|---|---:|
| Already used on development | 19 |
| Implicit ALS | 8 |
| EASE | 6 |
| AdaptiveCount | 4 |
| Beyond the edges, at most | 3 |
| **Total, at most** | **40 of 40** |

A configuration is an algorithm with all its hyperparameters. One configuration serves 3, 5
and 10 seeds; nothing is tuned per seed count.

## Models

`r` is a rating from 1 to 5. The catalogue has 3883 films.

### Implicit ALS (Hu, Koren, Volinsky 2008)

- **Signal.** The target is 1 for every film the user rated, whatever the rating, and 0 for
  every other film. A film rated 1 is therefore still a signal of choice, only a weaker one.
- **Confidence.** `1 + alpha * r` for a rated film, 1 for an unrated film.
- **Training.** 15 epochs of alternating exact solutions, users first; L2 penalty `lambda`, equal
  for users and films and not scaled by the number of ratings; no biases; random state 42.
- **New user.** One ridge regression on the fixed film vectors `Y`, with the same confidence and
  the same `lambda`: `x = (Y'CY + lambda*I)^-1 Y'Cp`, scores `Yx`. It covers the whole
  catalogue, so unseen films count as weight 1 and target 0.

| Hyperparameter | Grid | One step beyond |
|---|---|---|
| Factors | 32, 64 | 16 or 128 |
| alpha | 2, 10 | 0.4 or 50 |
| lambda | 10, 100 | 1 or 1000 |

### EASE (Steck 2019)

- **Signal.** A binary matrix `X`: 1 for all rated films, or only for ratings of 4 and more.
- **Normalisation.** None: rows and columns are not centred, scaled or weighted by popularity.
  `P = (X'X + lambda*I)^-1`, `B[i, j] = -P[i, j] / P[j, j]`, and the diagonal of `B` is 0.
- **New user.** The sum of the rows of `B` that belong to the seeds. The size of a rating is not
  used, and the sum is not divided by the number of seeds, which would not change the order. With
  the signal "4 and more" only liked seeds count; if there is none, every seed counts.

| Hyperparameter | Grid | One step beyond |
|---|---|---|
| Signal | rated, liked | – |
| lambda | 100, 300, 1000 | 30 or 3000 |

### AdaptiveCount

The v3 Adaptive formula with the number of ratings `C` instead of community quality:
`w1*(ALS - 1)/4 + w2*(text + 1)/2 + w3*C`. ALS and the text model are the recorded v3 ones. If
the seeds give no text vector (for example, all are rated 3), `C` replaces the text part, as
quality did in v3.

| Hyperparameter | Grid |
|---|---|
| Scale of C | `n / max n`; `ln(1 + n) / ln(1 + max n)` |
| Weights w1/w2/w3 | v3: 0.25/0.25/0.5 for 3 seeds and 0/0/1 for 5 and 10; or 0.25/0.25/0.5 for all |

With the v3 weights this model **is** MostPopular at 5 and 10 seeds and can differ only at 3.

### The same new user with 3, 5 and 10 seeds

The first 10 ratings are the known history. The seeds are its last 3, 5 or 10 ratings, and the
fold-in is solved again for each of the three profiles. A model never sees the other films of the
history: for it they are unrated and may be recommended. The labels are the same for all three.

## Edge of a grid: exact rule

The rule above needs an order, because more than three steps can be due. It is fixed here:

- The best configuration of a family has the highest mean NDCG@10 on `development2`.
- A step replaces one value by the "one step beyond" value of the same end; all other
  hyperparameters stay as in the best configuration. There is one round and no second step.
- EASE goes first, because it has one numeric axis. Implicit ALS takes the remaining places in the
  order lambda, alpha, factors. AdaptiveCount has no numeric axis.
- Every implicit ALS axis has two values, so its best configuration is always on an edge. The
  budget will therefore end at exactly 40, unless every implicit ALS configuration fails.

## Choice

1. The 18 candidates, their steps, Collaborative, Semantic and Adaptive compete on
   `development2`. The highest mean NDCG@10 over 3, 5 and 10 seeds wins. A simple baseline
   cannot be the final model.
2. An exact tie goes to fewer fitted parameters, then to the earlier family (implicit ALS, EASE,
   AdaptiveCount, Collaborative, Semantic, Adaptive), then to the order of the grid.
3. The strongest simple baseline follows the same rule within its pool. The other one of
   MostPopular and GenrePopularFilter is reported too.
4. Everything is also scored on the first development cohort as a check. The 10 reference models
   must repeat their recorded results there, otherwise no report is written.

Fitted parameters are the numbers estimated from training data that are needed to score a new user:

| Model | Formula | Numbers |
|---|---|---:|
| Implicit ALS, 32 / 64 | films × factors | 124 256 / 248 512 |
| AdaptiveCount, Adaptive | ALS + text + one number per film | 380 535 |
| EASE | films × (films − 1) | 15 073 806 |
| Collaborative / Semantic | | 128 140 / 248 512 |

## What counts as a failure

| Level | Failure | Consequence |
|---|---|---|
| Configuration | An error, a non-finite score, or two identical fits that differ | Reported as failed; its budget is spent. A corrected bug with the same hyperparameters is the same configuration, with the reason written down |
| Family | After the edge step its best configuration is not above the strongest simple baseline on both metrics | "Not better than a simple baseline"; no more tuning |
| Stage | Change 3 above | The final cohort is not run; the negative result is published |
| Final run | The approved criterion | "Partial" or "not established", never "success" |

**Interrupted run.** If the process is interrupted (memory, power) before the metrics of a
configuration are written, a restart does not count. If they are written, the configuration counts.
The runner writes the metrics of all configurations at once, in the `--rows` file at the end of
the run.

Two identical fits are compared for implicit ALS and EASE on the first fold of `development2`.
AdaptiveCount only combines models that must repeat their recorded results. Missing memory stops
the run and does not fail a configuration. Intervals on `development2` are optimistic after a
choice among more than 20 models, so they are descriptive.

## The 24-hour analysis

On `development2` both declared variants are reported for every model. It is descriptive and changes
no decision. The run on the first development cohort is already done: [script](../scripts/sensitivity_24h_v4.py),
[result](../reports/ml_v4_dev_24h.json). It was made on 2026-12-29 before any amendment (config
`943d81ed…`) and was not repeated; only the docstring of the script changed since. 1196 of 1198 users
have a positive rating at least 24 hours after their 10th one. Mean over 3, 5 and 10 seeds:

| Model | NDCG@10 | Minus Popularity, 95% | NDCG@10, earlier films hidden | Minus Popularity, 95% |
|---|---|---|---|---|
| MostPopular | 0.1785 | +0.0186 [+0.0087, +0.0293] | 0.3188 | +0.1105 [+0.0984, +0.1230] |
| GenrePopularFilter | 0.1758 | +0.0159 [+0.0063, +0.0264] | 0.3129 | +0.1047 [+0.0927, +0.1172] |
| Adaptive | 0.1602 | +0.0003 [-0.0016, +0.0022] | 0.2098 | +0.0015 [-0.0005, +0.0036] |
| Popularity | 0.1599 | – | 0.2083 | – |
| Collaborative | 0.1449 | -0.0150 [-0.0200, -0.0099] | 0.1853 | -0.0230 [-0.0285, -0.0175] |

For Recall@10 with the usual candidates, the intervals of MostPopular and GenrePopularFilter
against Popularity include zero.

## Time and memory

Measured on 2026-12-29 on a Ryzen 5 5500H, one BLAS thread, three processes at a time, on the
largest `development2` training set (663 790 ratings). Only synthetic profiles with random films
were scored, and no quality metric was printed.

| Model | One fit | Scores and ranking per user, 3 profiles | Peak memory of the process |
|---|---:|---:|---:|
| Implicit ALS, 32 | 15.5 s | 3.9 ms | 203 MB |
| Implicit ALS, 64 | 24.9 s | 2.5 ms | 208 MB |
| Implicit ALS, 128 (edge step) | 61.9 s | 4.0 ms | 216 MB |
| EASE | 7.6 s | 2.6 ms | 654 MB |
| References and AdaptiveCount, 13 models | 23.6 s | 33.4 ms | 284 MB |
| Item-KNN | 0.5 s | 222.7 ms | 238 MB |

Estimate before the run: about 25 minutes and up to 3.5 GB of free memory. The run itself took
1009 seconds, and its processes together used at most 1.9 GB (working set).

## Result

All 40 configurations of the budget are used and none failed. By the rule above the chosen model is
**iALS 32, alpha 0.4, reg 100** and the strongest simple baseline is **GenrePopularWeighted**. The
stop rule was passed. The final cohort was **not scored**: development numbers do not establish an
improvement of CineMatch recommendations.

Secondary metrics: Precision@10, novelty, diversity and catalogue coverage. Only their means are
reported, without intervals, and they never change the verdict.

- All configurations: [report](../reports/ml_v4_candidates.md),
  [JSON](../reports/ml_v4_candidates.json).
- Record of the choice, hashes and intervals: [report](../reports/ml_v4_selection.md),
  [JSON](../reports/ml_v4_selection.json).
- Values fixed for the final run: [configs/ml-v4-final.json](../configs/ml-v4-final.json).

## Reproduce

Needs the owner's permission, local MovieLens 1M files and the frozen content snapshot.

```
OPENBLAS_NUM_THREADS=1 python -m scripts.candidates_v4 --data-dir data/ml-1m --content data/metadata/content.json --rows candidates.pkl
python -m scripts.report_candidates_v4 --rows candidates.pkl
```

`scripts/selection_v4.py` writes the record of the choice from the stored rows of that run. It fits
no model.
