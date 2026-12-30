# Protocol 4: simple baselines and diagnostics

Status, 2026-12-30: the numbers below are **development only**. The final cohort was scored once,
on 2026-12-30: see the [final report](../reports/ml_v4_final.md). Nothing here
establishes an improvement of CineMatch recommendations.

Rules and hashes: [configs/ml-v4.json](../configs/ml-v4.json). All numbers:
[report](../reports/ml_v4_dev.md), [JSON](../reports/ml_v4_dev.json).

## Why a new protocol

The v3 windows have no independent users left: 3 unused eligible users in the validation
window and 19 in the test window (count of 2026-12-29). The 600 v3 test users were
looked at several times, and their intervals are too wide for small gains in Recall@10.

## Rules

- **Users.** Development: the 1198 v3 and v1.2 target users, already consumed. Final: 2400
  of the never used eligible users, chosen by a salted hash; `development2`: the next 800 in
  the same order. Only counts and SHA-256 digests are stored. Final users are removed from
  every development background.
- **Order.** Timestamp, then SHA-256 of salt, user and film. File order and movie_id order
  are sensitivity checks.
- **Profile.** The first 10 ratings are the known history. Seeds are its **last** 3, 5 or 10
  ratings (`tail`). Everything later is the future; positives are future ratings of 4 or more.
- **Training.** Four folds. The scored fold is removed from its background completely.
- **Candidates.** The whole catalogue minus the seeds, without sampled negatives.
- **Content.** One frozen local snapshot, checked by SHA-256. The texts are not in git.
- **Success (final cohort, once).** The lower 95% paired bootstrap bound is above zero for
  NDCG@10 **and** Recall@10, against Popularity **and** the strongest simple baseline.
- **Selection.** The final model and the strongest simple baseline have the highest NDCG@10 on
  `development2`, averaged over 3, 5 and 10 seeds. The first development cohort is a check:
  a disagreement is reported and excludes nothing.

The config was written before the first run (SHA-256 `943d81ed…`). Amendments a–d of
2026-12-29 were added after the development run and before any model scored `development2` or
the final cohort (SHA-256 `41a0ea41…`).

## Protocol 3 and protocol 4 cannot be compared by numbers

| | v3 | v4 |
|---|---|---|
| Seeds | Last 3/5/10 ratings before a global time boundary | Last 3/5/10 of a user's first 10 ratings |
| History | At least 10 ratings, often hundreds | Exactly 10 ratings |
| Future | One global time window | All later ratings of the user |
| Time boundary | Global | Per user: background users may have rated later |
| Users | 300 validation and 600 test, **199 in both** | 1198 development and 2400 final, disjoint |

The v4 future is longer, so NDCG@10 near 0.5 does not mean better recommendations than
0.07 in v3. As a check, the v4 code also ran the v3 validation window: Popularity and
Collaborative match the recorded v3 validation numbers exactly.

## What "Popularity" means

`src/popularity.py` ranks by the **Bayesian weighted mean rating** (prior of 20 ratings). It is
community quality, not the number of views or ratings. The [README](../README.md),
[methodology](methodology.md), [classic guide](classic-guide.md) and
[v3 model card](ml-v3-model-card.md) describe it this way. v4 calls the count-based
baseline `MostPopular`.

## Results on the development cohort

Mean over 3, 5 and 10 seeds, difference from Popularity with a 95% interval. The intervals
are descriptive, because these users are already consumed.

| Model | NDCG@10 | Minus Popularity | Recall@10 | Minus Popularity |
|---|---|---|---|---|
| GenrePopularFilter | 0.5166 | +0.1190 [+0.1075, +0.1305] | 0.0399 | +0.0117 [+0.0101, +0.0132] |
| MostPopular | 0.5078 | +0.1102 [+0.0976, +0.1225] | 0.0385 | +0.0103 [+0.0086, +0.0119] |
| Adaptive (v3 weights) | 0.3981 | +0.0005 [-0.0022, +0.0031] | 0.0284 | +0.0001 [-0.0002, +0.0005] |
| Popularity | 0.3976 | – | 0.0282 | – |
| Collaborative (ALS) | 0.3631 | -0.0346 [-0.0417, -0.0273] | 0.0266 | -0.0017 [-0.0025, -0.0009] |
| Item-KNN | 0.0613 | -0.3364 [-0.3494, -0.3232] | 0.0034 | -0.0248 [-0.0263, -0.0235] |

The strongest simple baseline is **GenrePopularFilter**: the most rated films that share a
genre with a liked seed.

## Diagnostics: why ALS does not beat Popularity

| Hypothesis | Verdict on development data | Evidence |
|---|---|---|
| Too few seeds | Supported | ALS minus Popularity, NDCG@10: -0.0645, -0.0540, -0.0413, -0.0084 for 1, 3, 5, 10 seeds |
| ALS predicts a rating, not a choice | Partly supported | MostPopular beats both. Future positives sit at the 86th percentile by count and the 75th by mean rating. An implicit model was not tested |
| Clipping to 5 creates ties | Rejected | At most 1.3% of the recorded ALS top 10 reaches 5; removing the clip changes NDCG@10 by 0.0003 or less |
| Films the user already rated take the slots | Not the cause at 3 and 5 seeds; possible at 10 | v3 window: 33.0% of the ALS top 10 with 3 seeds, 35.6% for Popularity. Hiding them moves ALS minus Popularity, NDCG@10, from -0.0096 to -0.0143 (3 seeds), -0.0092 to -0.0136 (5) and -0.0055 to -0.0007 (10). With 10 seeds Recall@10 is then higher by +0.0165 [+0.0026, +0.0329]; one of many development comparisons, not a confirmed gain |
| Regularisation | Partly supported | Weaker fold-in (1 or 3 instead of 10) helps. Averaged over seeds the difference from Popularity is not established; with 10 seeds fold-in 3 gives +0.0383 (98.33% interval [+0.0228, +0.0531]). 16 or 64 factors change little; reg 30 is worse |
| Choice of seeds | Rejected | First, last and random 3 seeds give the same model order; so do both other tie-break rules |
| Only some groups lose | Mostly rejected | ALS trails MostPopular in every activity and genre group and in both halves. Against Popularity the gap grows with activity; the least active users and Action fans have no consistent sign |

The fold-in and ALS rows are a one-change-at-a-time sensitivity check. No setting was
selected, and none comes close to GenrePopularFilter.

## Did the picture change compared with v3?

- **Unchanged:** ALS alone does not beat Popularity.
- **New:** Popularity is not the strongest simple baseline in v4. The v3 advantage of
  Adaptive was measured against a mean-rating baseline only.
- **Also in the v3 validation window (300 users):** MostPopular minus Popularity has intervals
  that include zero with the v3 candidate rule. About 59% of its top 10 are films the user already
  rated. When these are hidden it leads by +0.0428 [+0.0241, +0.0627] NDCG@10; for Recall@10 the interval includes zero.
- **Not measured:** MostPopular against Adaptive on the 600 v3 test users.

## Limits

- Development users are unusually active: a median of 235 ratings, 96 for the whole dataset.
  Differences and interval widths may not transfer to the final cohort.
- The median time between the first and tenth rating is 4.9 minutes. The "future" is often the
  same sign-up session, and the films MovieLens displayed there are unknown. This may favour
  count-based baselines, so the result does not show that such a list is better for a visitor.
- For 1939 of the 2400 final users every future positive falls less than 24 hours after the
  10th rating. The final result will therefore concern the same session, not long-term taste.
  The secondary 24-hour analysis covers only 461 final and 131 `development2` users and is
  descriptive.
- There is no global time boundary: background ratings may be later than a user's profile.
- Some development users chose the Adaptive weights in v3.
- Item-KNN scores below Random with 10 seeds. Its top 10 is full of rarely rated films with a
  predicted rating of 5; the model has no minimum support. It was not changed.
- Secondary metrics: Precision@10, novelty, diversity and catalogue coverage. Only their means are
  reported, without intervals, and they never change the verdict.
- Offline ranking is not user satisfaction.
- The v1.2 "+17.8%" claim remains unverified.

## Reproduce

Needs local MovieLens 1M files and the frozen content snapshot.

```
OPENBLAS_NUM_THREADS=1 python -m scripts.benchmark_v4 --data-dir data/ml-1m --content data/metadata/content.json --rows rows.pkl
python -m scripts.report_v4 --rows rows.pkl
```

About 5.5 minutes with 6 processes on a Ryzen 5 5500H. `rows.pkl` has per-user rows without
IDs; keep it out of git. These two scripts have no option to score the final cohort.

## The final run

**Approved and made once, on 2026-12-30:** [report](../reports/ml_v4_final.md),
[JSON](../reports/ml_v4_final.json). `scripts/final_v4.py` is the only code that can score the final
cohort, once. Its 12 points are fixed in [configs/ml-v4-final.json](../configs/ml-v4-final.json).
The script refuses to start without the SHA-256 of that file and
`docs/ml-v4-final-approval.json`, committed in HEAD, that names the same hash. It also refuses if
the code, packages, repository, data or training sets differ from the manifest, or if a final result
exists. The result is published whatever the verdict.

The session writes the approval file on the written command of the owner. The evidence is its commit
in a separate small pull request and the merge of that pull request by the owner. The script cannot
check who wrote or merged it: these are safeguards against mistakes, not protection from someone who
edits the script.
