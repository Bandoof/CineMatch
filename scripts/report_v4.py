"""Aggregate protocol 4 development rows into reports/ml_v4_dev.json and .md (no user IDs)."""

import argparse
import json
import pickle
from pathlib import Path

import numpy as np

from src.data import ROOT
from src.protocol_v4 import macro_over_seeds, paired_interval, strongest_baseline
from src.research_protocol import file_digest

METRICS = ("ndcg", "recall")
SEEDS = (3, 5, 10)


def join_folds(rows):
    """Fold order is fixed, so every model keeps the same user order."""
    joined = {}
    for source, fold in sorted(rows):
        for key, values in rows[(source, fold)].items():
            joined.setdefault(key, []).extend(values)
    return joined


def summarize_rows(rows, catalog, name=""):
    def mean(metric):
        return float(np.mean([row[metric] for row in rows]))

    predicts_ratings = name in ("Popularity", "Collaborative", "Item-KNN") or name[:4] == "ALS "

    return {
        **{f"{metric}@10": mean(metric) for metric in ("ndcg", "recall", "precision")},
        "coverage": len({int(i) for row in rows for i in row["top"]}) / catalog,
        "novelty_bits": mean("novelty_bits"),
        "diversity": mean("diversity"),
        "known_in_top": mean("known_in_top"),
        "at_ceiling": mean("at_ceiling") if predicts_ratings else None,
    }


def column(joined, setting, count, name, metric):
    return np.array([row[metric] for row in joined[(setting, count, name)]])


def macro(joined, setting, name, metric):
    return macro_over_seeds({n: column(joined, setting, n, name, metric) for n in SEEDS})


def build(result, config):
    joined, boot = join_folds(result["rows"]), config["bootstrap"]

    def paired(a, b, level=0.95):
        return paired_interval(a, b, boot["resamples"], boot["seed"], level)

    summaries = [
        {"setting": s, "seeds": n, "algorithm": name, "users": len(rows)}
        | summarize_rows(rows, result["catalog"], name)
        for (s, n, name), rows in joined.items()
    ]
    names = [name for s, n, name in joined if s == "tail" and n == 3]
    macros = {
        name: {m: float(macro(joined, "tail", name, m).mean()) for m in METRICS} for name in names
    }
    pool = config["simple_baselines"]["pool"]
    strongest = strongest_baseline({name: row["ndcg"] for name, row in macros.items()}, pool)

    def against(reference, setting="tail"):
        present = [name for s, n, name in joined if s == setting and n == 3 and name != reference]
        return {
            name: {
                m: paired(macro(joined, setting, name, m), macro(joined, setting, reference, m))
                for m in METRICS
            }
            for name in present
            if all((setting, n, name) in joined for n in SEEDS)
        }

    def by_seed(setting, reference, level, chosen=None):
        return {
            f"{n}, {name}": {
                m: paired(
                    column(joined, setting, n, name, m),
                    column(joined, setting, n, reference, m),
                    level,
                )
                for m in METRICS
            }
            for s, n, name in joined
            if s == setting and name != reference and (chosen is None or name in chosen)
        }

    facts = [row for fold in sorted(result["facts"]) for row in result["facts"][fold]]
    halves = np.concatenate(
        [np.full(size, fold // 2) for fold, size in enumerate(result["users_per_fold"])]
    )
    ratings = np.array([row["ratings"] for row in facts])
    low, high = np.quantile(ratings, [1 / 3, 2 / 3])
    groups = {
        "activity: low": ratings <= low,
        "activity: middle": (ratings > low) & (ratings <= high),
        "activity: high": ratings > high,
    }
    genres = np.array([row["genre"] for row in facts])
    values, counts = np.unique(genres, return_counts=True)
    for value in values[counts >= 100]:
        groups[f"genre: {value}"] = genres == value
    groups["genre: other"] = np.isin(genres, values[counts < 100])
    breakdown = {}
    for reference in ("Popularity", "MostPopular"):
        a, b = (macro(joined, "tail", name, "ndcg") for name in ("Collaborative", reference))
        breakdown[f"Collaborative - {reference}"] = {
            label: {
                "users": int(mask.sum()),
                **paired(a[mask], b[mask]),
                "halves": [float((a - b)[mask & (halves == half)].mean()) for half in (0, 1)],
            }
            for label, mask in groups.items()
        }

    def quantiles(name):
        return [float(v) for v in np.quantile([row[name] for row in facts], [0.25, 0.5, 0.75])]

    main = ["Popularity", "MostPopular", "Collaborative"]
    hidden = {
        f"{setting}, {n}, {name}": {
            m: paired(column(joined, setting, n, name, m), column(joined, base, n, name, m))
            for m in METRICS
        }
        for setting, base in (("hide known", "tail"), ("v3 hide known", "v3 tail"))
        for n in SEEDS
        for name in main
        if (setting, n, name) in joined
    }
    return {
        "protocol_version": 4,
        "cohort": "development (1198 consumed users). The final cohort was not scored.",
        # The rules before any amendment, then the file as it is now.
        "config_sha256": config["amendments"][0]["amends_sha256"],
        "config_amended_sha256": file_digest(ROOT / "configs/ml-v4.json"),
        "input_sha256": config["input_sha256"],
        "content_sha256": config["content_snapshot"]["sha256"],
        "cohorts": {
            name: {k: config["cohorts"][name][k] for k in ("users", "user_ids_sha256")}
            for name in ("development", "final")
        },
        "threads": 1,
        "seconds": round(result["seconds"], 1),
        "background_events_per_fold": [result["background"][f] for f in sorted(result["facts"])],
        "strongest_simple_baseline": strongest,
        "configurations_tried": len(names),
        "macro": macros,
        "macro_vs_Popularity_95": against("Popularity"),
        "macro_vs_strongest_95": against(strongest),
        "seed_vs_Popularity_98": by_seed("tail", "Popularity", 1 - 0.05 / 3),
        "seed_vs_strongest_98": by_seed("tail", strongest, 1 - 0.05 / 3),
        "seed_choice_vs_Popularity_95": {
            mode: by_seed(mode, "Popularity", 0.95) for mode in ("head", "random")
        },
        "order_vs_Popularity_95": {
            rule: against("Popularity", f"order {rule}") for rule in ("movie_id", "file")
        },
        "clipping_95": {
            f"{setting}, {n}": {
                m: paired(
                    column(joined, setting, n, "ALS unclipped", m),
                    column(joined, setting, n, "Collaborative", m),
                )
                for m in METRICS
            }
            for setting in ("tail", "v3 tail")
            for n in SEEDS
        },
        "hiding_known_films_95": hidden,
        "v3_validation_window_vs_Popularity_95": {
            mode: by_seed(mode, "Popularity", 0.95)
            for mode in ("v3 tail", "v3 head", "v3 random", "v3 hide known")
        },
        "breakdown_macro_ndcg_95": breakdown,
        "cohort_facts": {
            "quartiles_ratings": quantiles("ratings"),
            "quartiles_positives": quantiles("positives"),
            "quartiles_profile_minutes": quantiles("profile_minutes"),
            "mean_recall_ceiling": float(np.mean([row["ceiling"] for row in facts])),
            "future_positive_percentile_by_count": float(
                np.mean([row["count_percentile"] for row in facts])
            ),
            "future_positive_percentile_by_bayesian_mean": float(
                np.mean([row["mean_percentile"] for row in facts])
            ),
        },
        "results": summaries,
    }


def interval(row):
    low, high = row["interval"]
    return f"{row['difference']:+.4f} [{low:+.4f}, {high:+.4f}]"


def table(head, rows):
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return lines + ["| " + " | ".join(map(str, row)) + " |" for row in rows] + [""]


def pairs(rows):
    return [(key, interval(row["ndcg"]), interval(row["recall"])) for key, row in rows.items()]


def markdown(doc):
    strongest = doc["strongest_simple_baseline"]
    order = sorted(doc["macro"], key=lambda name: -doc["macro"][name]["ndcg"])
    head = ["Model", "NDCG@10", "Recall@10"]
    seed_head = ["Seeds, model", "NDCG@10", "Recall@10"]
    out = [
        "# Protocol 4: development report",
        "",
        "Generated by `scripts/report_v4.py`. Interpretation: [docs/ml-v4-protocol.md](../docs/ml-v4-protocol.md).",
        "",
        f"**Development cohort only: {doc['cohorts']['development']['users']} already consumed users.** "
        f"The final cohort of {doc['cohorts']['final']['users']} users was counted and hashed, never scored. "
        "Intervals here are descriptive and confirm nothing. Do not compare these numbers with v3.",
        "",
        f"Strongest simple baseline by the frozen rule: **{strongest}**. "
        f"Configurations tried: {doc['configurations_tried']}, all listed.",
        "",
        f"Config SHA-256: original `{doc['config_sha256']}`, "
        f"with amendments `{doc['config_amended_sha256']}`.",
        "",
        "## Mean over 3, 5 and 10 seeds",
        "",
    ]
    out += table(
        [*head, f"NDCG minus {strongest}, 95%", f"Recall minus {strongest}, 95%"],
        [
            (
                name,
                f"{doc['macro'][name]['ndcg']:.4f}",
                f"{doc['macro'][name]['recall']:.4f}",
                *(
                    interval(doc["macro_vs_strongest_95"][name][m]) if name != strongest else "–"
                    for m in METRICS
                ),
            )
            for name in order
        ],
    )
    out += ["## Mean over seeds minus Popularity, 95%", ""]
    out += table(head, pairs(doc["macro_vs_Popularity_95"]))
    settings = {}
    for row in doc["results"]:
        settings.setdefault(row["setting"], []).append(row)
    out += [
        "## Every measured setting",
        "",
        "Coverage has no interval: it is a union over users.",
        "",
    ]
    for setting, rows in settings.items():
        out += [f"### {setting}", ""]
        out += table(
            [
                "Seeds",
                "Model",
                "NDCG@10",
                "Recall@10",
                "Precision@10",
                "Coverage",
                "Novelty",
                "Diversity",
                "Known films in top 10",
                "Scores at 5",
            ],
            [
                (
                    r["seeds"],
                    r["algorithm"],
                    f"{r['ndcg@10']:.4f}",
                    f"{r['recall@10']:.4f}",
                    f"{r['precision@10']:.4f}",
                    f"{r['coverage']:.4f}",
                    f"{r['novelty_bits']:.2f}",
                    f"{r['diversity']:.3f}",
                    f"{r['known_in_top']:.1%}",
                    "–" if r["at_ceiling"] is None else f"{r['at_ceiling']:.1%}",
                )
                for r in sorted(rows, key=lambda r: (r["seeds"], -r["ndcg@10"]))
            ],
        )
    out += ["## Per seed count minus Popularity, 98.33%", ""]
    out += table(seed_head, pairs(doc["seed_vs_Popularity_98"]))
    out += [f"## Per seed count minus {strongest}, 98.33%", ""]
    out += table(seed_head, pairs(doc["seed_vs_strongest_98"]))
    out += ["## Diagnostics", "", "### Unclipped minus clipped ALS scores, 95%", ""]
    out += table(seed_head, pairs(doc["clipping_95"]))
    out += ["### Hiding known films minus the usual candidates, 95%", ""]
    out += table(seed_head, pairs(doc["hiding_known_films_95"]))
    for title, rows in (
        *(
            (f"Seeds: {k}, minus Popularity, 95%", v)
            for k, v in doc["seed_choice_vs_Popularity_95"].items()
        ),
        *(
            (f"Tie break: {k}, mean over seeds minus Popularity, 95%", v)
            for k, v in doc["order_vs_Popularity_95"].items()
        ),
        *(
            (f"v3 validation window, {k}, minus Popularity, 95%", v)
            for k, v in doc["v3_validation_window_vs_Popularity_95"].items()
        ),
    ):
        out += [f"### {title}", ""] + table(seed_head, pairs(rows))
    for title, rows in doc["breakdown_macro_ndcg_95"].items():
        out += [f"### Groups: {title}, NDCG@10", ""]
        out += table(
            ["Group", "Users", "Difference, 95%", "Half A", "Half B"],
            [
                (k, r["users"], interval(r), *(f"{h:+.4f}" for h in r["halves"]))
                for k, r in rows.items()
            ],
        )
    out += ["### Cohort facts", ""]
    out += table(["Fact", "Value"], doc["cohort_facts"].items())
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "reports")
    args = parser.parse_args()
    # The rows file is this project's own local output, never a download.
    result = pickle.loads(args.rows.read_bytes())
    config = json.loads((ROOT / "configs/ml-v4.json").read_text(encoding="utf-8"))
    document = build(result, config)
    text = json.dumps(document, indent=2, allow_nan=False) + "\n"
    (args.output / "ml_v4_dev.json").write_text(text, encoding="utf-8", newline="\n")
    (args.output / "ml_v4_dev.md").write_text(markdown(document), encoding="utf-8", newline="\n")
    print("Strongest simple baseline:", document["strongest_simple_baseline"])


if __name__ == "__main__":
    main()
