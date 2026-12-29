"""Aggregate candidate rows into reports/ml_v4_candidates.json and .md (no user IDs)."""

import argparse
import json
import pickle
from pathlib import Path

from scripts.candidates_v4 import COHORTS, PLAN, usable
from scripts.report_v4 import METRICS, SEEDS, column, interval, macro, summarize_rows, table
from src.candidates_v4 import choose, final_may_run, fitted_parameters, grid
from src.data import ROOT
from src.protocol_v4 import paired_interval, strongest_baseline
from src.research_protocol import file_digest

RECORDED = ROOT / "reports/ml_v4_dev.json"


def build(result, config, plan, recorded):
    boot, pool = config["bootstrap"], config["simple_baselines"]["pool"]
    joined = {cohort: usable(result, cohort) for cohort in COHORTS}
    members = {}  # family -> its grid, then its edge steps: the order that breaks exact ties
    for family in plan["families"]:
        members[family] = grid(plan, family) | {
            name: values for name, (owner, values) in result["steps"].items() if owner == family
        }
    sizes = {
        name: fitted_parameters(family, values, result["films"])
        for family, rows in members.items()
        for name, values in rows.items()
    }
    sizes |= {name: fitted_parameters(name, {}, result["films"]) for name in plan["references"]}

    def paired(a, b, level=0.95):
        return paired_interval(a, b, boot["resamples"], boot["seed"], level)

    def means(cohort, setting="tail"):
        return {
            name: {m: float(macro(joined[cohort], setting, name, m).mean()) for m in METRICS}
            for name in [*sizes, *pool]
            if (setting, 3, name) in joined[cohort]
        }

    def against(cohort, references, setting="tail"):
        rows = joined[cohort]
        return {
            reference: {
                name: {
                    m: paired(macro(rows, setting, name, m), macro(rows, setting, reference, m))
                    for m in METRICS
                }
                for name in means(cohort, setting)
                if name != reference
            }
            for reference in references
        }

    def picks(values):
        ndcg = {name: row["ndcg"] for name, row in values.items()}
        return {
            "final model": choose({name: ndcg[name] for name in sizes if name in ndcg}, sizes),
            "strongest simple baseline": strongest_baseline(ndcg, pool),
        }

    macros = {cohort: means(cohort) for cohort in COHORTS}
    for name in [*plan["references"], *pool]:
        for m in METRICS:
            if abs(macros["development"][name][m] - recorded["macro"][name][m]) > 1e-9:
                raise ValueError(f"{name} does not repeat the recorded development run.")
    chosen = {cohort: picks(values) for cohort, values in macros.items()}
    model, strongest = chosen["development2"].values()
    references = list(dict.fromkeys(["Popularity", strongest]))
    second = [n for n in ("MostPopular", "GenrePopularFilter") if n != strongest]
    families = {}
    for family, rows in members.items():
        ndcg = {n: macros["development2"][n]["ndcg"] for n in rows if n in macros["development2"]}
        best = choose(ndcg, sizes) if ndcg else None
        above = best is not None and final_may_run(macros["development2"], best, [strongest])
        families[family] = {"best": best, "above_strongest_simple_baseline": above}
    cohorts = {
        cohort: {
            "users": len(joined[cohort]["tail", 3, strongest]),
            "macro": macros[cohort],
            "vs": against(cohort, references),
            "results": [
                {"seeds": n, "algorithm": name} | summarize_rows(rows, result["films"], name)
                for (setting, n, name), rows in joined[cohort].items()
                if setting == "tail"
            ],
        }
        for cohort in COHORTS
    }
    rows = joined["development2"]
    cohorts["development2"]["chosen_per_seed_count_98"] = {
        f"{n} seeds minus {reference}": {
            m: paired(
                column(rows, "tail", n, model, m),
                column(rows, "tail", n, reference, m),
                1 - 0.05 / 3,
            )
            for m in METRICS
        }
        for n in SEEDS
        for reference in references
    }
    cohorts["development2"]["after_24_hours"] = {
        setting: {
            "users": len(rows[setting, 3, strongest]),
            "macro": means("development2", setting),
            "vs": against("development2", references, setting),
        }
        for setting in ("late", "late hidden")
    }
    seconds = result.get("seconds_per_job", {})
    return {
        "protocol_version": 4,
        "status": "Development only. The final cohort was not scored.",
        "config_sha256": file_digest(ROOT / "configs/ml-v4.json"),
        "plan_sha256": file_digest(PLAN),
        "seconds": round(result["seconds"], 1),
        "configurations": {
            "used": plan["budget"]["already_used"]
            + sum(len(grid(plan, family)) for family in plan["families"])
            + len(result["steps"]),
            "maximum": plan["budget"]["maximum"],
            "edge_steps": len(result["steps"]),
        },
        "choice": {
            "final_model": model,
            "strongest_simple_baseline": strongest,
            "second_simple_baseline": second,
            "final_run_may_be_prepared": final_may_run(macros["development2"], model, references),
            "development_picks_another": [
                role
                for role, name in chosen["development2"].items()
                if chosen["development"][role] != name
            ],
            "development_choice": chosen["development"],
        },
        "families": families,
        "failed": result["failed"],
        "edge_steps": list(result["steps"]),
        "fitted_parameters": sizes,
        "longest_fit_seconds": {
            name: round(max(v[0] for k, v in seconds.items() if k[0] == name), 1)
            for name in {key[0]: None for key in seconds}
        },
        **cohorts,
    }


def comparison(values, cells, sizes, failed=()):
    """One table: means and paired differences, the best NDCG@10 first."""
    references = list(cells)
    head = ["Model", "Fitted parameters", "NDCG@10", "Recall@10"]
    head += [f"{m} minus {r}, 95%" for r in references for m in ("NDCG", "Recall")]
    lines = []
    for name in sorted(values, key=lambda name: -values[name]["ndcg"]):
        size = f"{sizes[name]:,}".replace(",", " ") if name in sizes else "–"
        row = [name, size, *(f"{values[name][m]:.4f}" for m in METRICS)]
        for reference in references:
            pair = cells[reference].get(name)
            row += [interval(pair[m]) if pair else "–" for m in METRICS]
        lines.append(row)
    lines += [[name, *["failed"] * (len(head) - 1)] for name in failed]
    return table(head, lines)


def markdown(doc):
    choice, sizes = doc["choice"], doc["fitted_parameters"]
    used, second = doc["configurations"], ", ".join(choice["second_simple_baseline"])
    out = [
        "# Protocol 4: candidates on development data",
        "",
        "Generated by `scripts/report_candidates_v4.py`. Plan: "
        "[docs/ml-v4-candidates.md](../docs/ml-v4-candidates.md).",
        "",
        "**The final cohort was not scored.** The model was chosen on these users, so its "
        "intervals are optimistic and confirm nothing.",
        "",
        f"- Chosen model: **{choice['final_model']}**.",
        f"- Strongest simple baseline: **{choice['strongest_simple_baseline']}**; "
        f"also reported: {second}.",
        "- Above Popularity and the strongest simple baseline on both metrics: "
        + (
            "yes. The final run may be prepared after a separate approval."
            if choice["final_run_may_be_prepared"]
            else "**no. The final cohort is not run**; this negative result is the outcome."
        ),
        "- The first development cohort "
        + (
            f"disagrees on: {', '.join(choice['development_picks_another'])} "
            f"({', '.join(choice['development_choice'].values())}). This excludes nothing."
            if choice["development_picks_another"]
            else "picks the same model and the same baseline."
        ),
        f"- Configurations: {used['used']} of {used['maximum']}, "
        f"{used['edge_steps']} of them beyond the edge of a grid.",
        "",
        f"SHA-256: protocol `{doc['config_sha256']}`, plan `{doc['plan_sha256']}`.",
        "",
        "## Families",
        "",
    ]
    out += table(
        ["Family", "Best on development2", "Above the strongest simple baseline on both metrics"],
        [
            (family, row["best"], "yes" if row["above_strongest_simple_baseline"] else "no")
            for family, row in doc["families"].items()
        ],
    )
    for cohort in COHORTS:
        part = doc[cohort]
        out += [f"## {cohort}: {part['users']} users, mean over 3, 5 and 10 seeds", ""]
        out += comparison(part["macro"], part["vs"], sizes, doc["failed"])
    if doc["failed"]:
        out += ["Failed configurations:", ""]
        out += table(["Configuration", "Reason"], doc["failed"].items())
    out += ["## development2: the chosen model per seed count, 98.33%", ""]
    out += table(
        ["Comparison", "NDCG@10", "Recall@10"],
        [
            (key, interval(row["ndcg"]), interval(row["recall"]))
            for key, row in doc["development2"]["chosen_per_seed_count_98"].items()
        ],
    )
    out += [
        "## development2: the future after 24 hours",
        "",
        "Descriptive. It changes neither the choice nor the verdict.",
        "",
    ]
    titles = {"late": "Usual candidates", "late hidden": "Films rated before the boundary hidden"}
    for setting, title in titles.items():
        part = doc["development2"]["after_24_hours"][setting]
        out += [f"### {title}: {part['users']} users", ""]
        out += comparison(part["macro"], part["vs"], sizes)
    for cohort in COHORTS:
        out += [f"## {cohort}: every seed count", ""]
        head = ["Seeds", "Model", "NDCG@10", "Recall@10", "Precision@10"]
        out += table(
            [*head, "Coverage", "Novelty", "Diversity"],
            [
                (
                    row["seeds"],
                    row["algorithm"],
                    *(
                        f"{row[m]:.4f}"
                        for m in ("ndcg@10", "recall@10", "precision@10", "coverage")
                    ),
                    f"{row['novelty_bits']:.2f}",
                    f"{row['diversity']:.3f}",
                )
                for row in sorted(doc[cohort]["results"], key=lambda r: (r["seeds"], -r["ndcg@10"]))
            ],
        )
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "reports")
    args = parser.parse_args()
    # The rows file is this project's own local output, never a download.
    result = pickle.loads(args.rows.read_bytes())
    config, plan, recorded = (
        json.loads(path.read_text(encoding="utf-8"))
        for path in (ROOT / "configs/ml-v4.json", PLAN, RECORDED)
    )
    document = build(result, config, plan, recorded)
    text = json.dumps(document, indent=2, allow_nan=False) + "\n"
    for name, content in (("json", text), ("md", markdown(document))):
        path = args.output / f"ml_v4_candidates.{name}"
        path.write_text(content, encoding="utf-8", newline="\n")
    print("Saved the candidate report.")


if __name__ == "__main__":
    main()
