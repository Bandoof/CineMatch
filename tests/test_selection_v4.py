"""The record of the choice is recomputed from stored rows; every value here is invented."""

import json

import numpy as np
import pytest

from scripts import selection_v4
from scripts.selection_v4 import build, markdown
from src.data import ROOT
from src.protocol_v4 import paired_interval

CONFIG = json.loads((ROOT / "configs/ml-v4.json").read_text(encoding="utf-8"))
MODEL, BASE = "iALS 32, alpha 0.4, reg 100", "GenrePopularWeighted"
CHOICE = {
    "final_model": MODEL,
    "strongest_simple_baseline": BASE,
    "second_simple_baseline": ["MostPopular", "GenrePopularFilter"],
    "final_run_may_be_prepared": True,
    "development_picks_another": ["final model"],
    "development_choice": {"final model": "Other", "strongest simple baseline": BASE},
}
RUN = {
    "commit": "41cff0b",
    "started": "2026-12-29T22:31:20+02:00",
    "finished": "2026-12-29T22:48:25+02:00",
    "seconds": 1008.9,
    "python": "3.11.9",
    "workers": 3,
}


def result(users=40):
    rng = np.random.default_rng(1)
    shift = {MODEL: 0.3, BASE: 0.2, "Popularity": 0.1}
    rows = {
        ("tail", count, name): [
            {"ndcg": value + noise, "recall": (value + noise) / 5}
            for noise in rng.random(users) * count / 50
        ]
        for count in (3, 5, 10)
        for name, value in shift.items()
    }
    return {"rows": {c: {("x", 0): rows} for c in ("development2", "development")}, "failed": {}}


def test_intervals_are_the_frozen_paired_bootstrap_at_the_agreed_levels():
    stored = result()
    document = build(stored, CONFIG, CHOICE, RUN, {})
    rows, boot = stored["rows"]["development"]["x", 0], CONFIG["bootstrap"]

    def values(name, count, metric):
        return np.array([row[metric] for row in rows["tail", count, name]])

    for reference in ("Popularity", BASE):
        found = document["intervals"]["development"][reference]
        assert list(found) == ["mean of 3, 5 and 10 seeds", "3 seeds", "5 seeds", "10 seeds"]
        for metric in ("ndcg", "recall"):
            each = [(values(MODEL, n, metric), values(reference, n, metric)) for n in (3, 5, 10)]
            expected = paired_interval(
                np.mean([a for a, _ in each], axis=0),
                np.mean([b for _, b in each], axis=0),
                boot["resamples"],
                boot["seed"],
            )
            cell = found["mean of 3, 5 and 10 seeds"][metric]
            assert cell["interval"] == pytest.approx(expected["interval"])
            assert cell["level"] == 0.95
            narrow = paired_interval(*each[2], boot["resamples"], boot["seed"], 0.95)["interval"]
            wide = found["10 seeds"][metric]
            assert wide["interval"][0] < narrow[0] and wide["interval"][1] > narrow[1]
            assert wide["level"] == pytest.approx(0.98333, abs=1e-4)


def test_record_names_the_run_the_hashes_and_the_rule():
    hashes = {"rows.candidates.pkl": "a" * 64, "configs/ml-v4.json": "b" * 64}
    text = markdown(build(result(), CONFIG, CHOICE, RUN, hashes))
    for part in ("41cff0b", RUN["started"], RUN["finished"], *hashes.values(), MODEL, BASE):
        assert part in text
    assert "Stop rule: **passed**" in text and "not scored" in text
    refused = {**CHOICE, "final_run_may_be_prepared": False}
    assert "Stop rule: **not passed**" in markdown(build(result(), CONFIG, refused, RUN, hashes))


def test_module_cannot_fit_a_model():
    source = (ROOT / "scripts/selection_v4.py").read_text(encoding="utf-8")
    assert ".fit(" not in source and "benchmark_v4" not in source
    assert not hasattr(selection_v4, "execute")
