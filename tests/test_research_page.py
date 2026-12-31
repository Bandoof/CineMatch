"""The Research page: what the app uses now, then what the studies showed."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

from app import research_page
from app.recommender import ALGORITHMS, Recommender
from src.i18n import model_name

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"


@pytest.fixture
def open_page(tmp_path, monkeypatch):
    """Open Research in the demo without an ML pack, as the public demo runs."""
    monkeypatch.setenv("CINEMATCH_PORTFOLIO_DATA_DIR", str(tmp_path / "no-public-pack"))
    monkeypatch.setenv("CINEMATCH_PROFILE_DB", str(tmp_path / "must-not-be-created.sqlite3"))

    def start(language):
        monkeypatch.setenv("CINEMATCH_DEFAULT_LANGUAGE", language)
        app = AppTest.from_file(str(ROOT / "app/portfolio_app.py"), default_timeout=30).run()
        app.button_group(key=f"navigation_{language}").set_value("research").run()
        assert not app.exception
        assert not any(button.key == "service_retry" for button in app.button)
        return app

    return start


def words(app):
    kinds = ("title", "subheader", "markdown", "caption", "info", "warning")
    return "\n".join(str(element.value) for kind in kinds for element in getattr(app, kind))


def in_page_order(block):
    for child in block.children.values():
        if hasattr(child, "children"):
            yield from in_page_order(child)
        elif child.type in ("title", "subheader", "markdown", "caption", "warning"):
            yield str(child.value)


def study(name):
    return json.loads((REPORTS / name).read_text(encoding="utf-8"))


def test_interval_decides_the_conclusion():
    assert research_page.conclusion([0.001, 0.02]) == "better"
    assert research_page.conclusion([-0.02, -0.001]) == "worse"
    assert research_page.conclusion([-0.01, 0.01]) == "unclear"
    assert research_page.conclusion([0, 0.01]) == "unclear"
    assert research_page.conclusion([0, 0]) == "same"
    assert research_page.between([0.0, 0.0], "uk") == "0"
    assert research_page.between([-0.0138, 0.0099], "uk") == "−0,0138 … +0,0099"
    assert research_page.between([-0.0138, 0.0099], "en") == "−0.0138 … +0.0099"


def test_fixed_sentences_agree_with_the_recorded_reports():
    conclusion = research_page.conclusion
    v3 = study("ml_v3.json")["paired_ndcg_vs_popularity_95"]
    assert [conclusion(v3[n]["Adaptive"]) for n in ("3", "5", "10")] == ["better", "same", "same"]
    assert {conclusion(v3[n]["Collaborative"]) for n in v3} == {"unclear"}
    repeated = study("ml_v3_repro.json")["bootstrap"]["3"]["paired_vs_popularity_95"]
    assert conclusion(repeated["Adaptive"]["recall@10"]) == "unclear"
    # "Slightly better, the interval starts barely above zero", and less so in the repeated run.
    assert 0 < repeated["Adaptive"]["ndcg@10"][0] < v3["3"]["Adaptive"][0] < 0.005

    v4 = study("ml_v4_final.json")
    strong = "GenrePopularWeighted"
    assert v4["verdict"] == "success" and v4["starts"] == 1
    for reference in ("Popularity", strong):
        for metric in ("ndcg", "recall"):
            assert conclusion(v4["primary"][reference][metric]["interval"]) == "better"
    counts = [v4["per_seed_count_98"][f"{n} seeds minus {strong}"]["ndcg"] for n in (3, 5, 10)]
    assert [conclusion(row["interval"]) for row in counts] == ["unclear", "unclear", "better"]
    later = v4["after_24_hours"]
    for part in ("late", "late hidden"):
        assert conclusion(later[part]["minus"][strong]["ndcg"]["interval"]) == "unclear"
    assert conclusion(later["late hidden"]["minus"]["MostPopular"]["ndcg"]["interval"]) == "worse"


@pytest.mark.parametrize(
    "language, now, studies, absent, mean",
    ids=["uk", "en"],
    argvalues=[
        (
            "uk",
            "Що застосунок використовує зараз",
            "Що показали дослідження",
            "Моделі v4 у застосунку немає",
            "зважена середня оцінка",
        ),
        (
            "en",
            "What the app uses now",
            "What the studies showed",
            "The v4 model is not in the app",
            "weighted average rating",
        ),
    ],
)
def test_page_starts_with_the_app_and_then_the_studies(
    open_page, language, now, studies, absent, mean
):
    app = open_page(language)
    page = "\n".join(in_page_order(app.main))
    assert page.index(now) < page.index(mean) < page.index(studies) < page.index(absent)
    text = words(app)
    assert "17,8" not in text and "17.8" not in text and "v1.2" not in text


def test_unverified_number_is_not_in_the_app_code():
    for path in (ROOT / "app").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "17,8" not in text and "17.8" not in text, path.name


def test_numbers_come_from_the_report_files(open_page, tmp_path, monkeypatch):
    changed = tmp_path / "reports"
    changed.mkdir()
    v3, v4 = study("ml_v3.json"), study("ml_v4_final.json")
    for row in v3["results"]:
        if row["seed_ratings"] == 3 and row["algorithm"] == "Adaptive":
            row["ndcg@10"] = 0.4321
    v4["primary"]["GenrePopularWeighted"]["ndcg"]["difference"] = 0.0765
    repeated = study("ml_v3_repro.json")
    repeated["generated_utc"] = "2026-11-07T10:00:00+00:00"
    repeated["paired_ndcg_vs_popularity_95"]["3"]["Adaptive"] = [0.0012, 0.0345]
    (changed / "ml_v3.json").write_text(json.dumps(v3), encoding="utf-8")
    (changed / "ml_v3_repro.json").write_text(json.dumps(repeated), encoding="utf-8")
    (changed / "ml_v4_final.json").write_text(json.dumps(v4), encoding="utf-8")
    monkeypatch.setattr(research_page, "REPORTS", changed)
    text = words(open_page("uk"))
    assert "0,4321" in text and "+0,0765" in text
    assert "Повторний запуск 07.11" in text and "+0,0012 … +0,0345" in text


@pytest.mark.parametrize(
    "language, expected",
    ids=["uk", "en"],
    argvalues=[
        (
            "uk",
            [
                "Adaptive **трохи краща**: 0,0744 проти 0,0657",
                "Нижня межа інтервалу різниці ледь вища за нуль: +0,0031",
                "**Повторний запуск 15.11** показав меншу перевагу: 0,0736 проти 0,0657",
                "+0,0019 … +0,0140",
                "залежить від знімка вмісту",
                "**не встановлено** (повторний запуск 15.11)",
            ],
        ),
        (
            "en",
            [
                "Adaptive is **slightly better**: 0.0744 against 0.0657",
                "The lower end of the difference interval is barely above zero: +0.0031",
                "The **repeated run of 15 November** showed a smaller advantage: 0.0736 against 0.0657",
                "+0.0019 … +0.0140",
                "depends on the content snapshot",
                "**not established** (repeated run of 15 November)",
            ],
        ),
    ],
)
def test_v3_advantage_is_described_as_small(open_page, language, expected):
    text = words(open_page(language))
    for sentence in expected:
        assert sentence in text
    assert "Adaptive **краща**" not in text and "Adaptive is **better**" not in text
    assert "29.12" not in text and "December" not in text


@pytest.mark.parametrize("damage", ["missing", "broken", "larger advantage", "no advantage"])
def test_repeated_v3_run_is_not_described_when_it_does_not_fit(
    open_page, tmp_path, monkeypatch, damage
):
    changed = tmp_path / "reports"
    changed.mkdir()
    for name in ("ml_v3.json", "ml_v4_final.json"):
        shutil.copy(REPORTS / name, changed)
    repeated = study("ml_v3_repro.json")
    if damage == "broken":
        del repeated["bootstrap"]
    elif damage == "larger advantage":
        for row in repeated["results"]:
            if row["seed_ratings"] == 3 and row["algorithm"] == "Adaptive":
                row["ndcg@10"] = 0.09
    elif damage == "no advantage":
        repeated["paired_ndcg_vs_popularity_95"]["3"]["Adaptive"] = [-0.001, 0.01]
    if damage != "missing":
        (changed / "ml_v3_repro.json").write_text(json.dumps(repeated), encoding="utf-8")
    monkeypatch.setattr(research_page, "REPORTS", changed)
    text = words(open_page("uk"))
    assert "Звіт повторного запуску v3 зараз недоступний" in text
    assert "меншу перевагу" not in text and "Recall@10" not in text
    assert "0,0744 проти 0,0657" in text


@pytest.mark.parametrize("damage", ["missing", "broken", "other verdict"])
def test_unreadable_study_is_disclosed_without_numbers(open_page, tmp_path, monkeypatch, damage):
    changed = tmp_path / "reports"
    changed.mkdir()
    shutil.copy(REPORTS / "ml_v3.json", changed)
    if damage == "broken":
        (changed / "ml_v4_final.json").write_text('{"verdict": "success"}', encoding="utf-8")
    elif damage == "other verdict":
        v4 = study("ml_v4_final.json") | {"verdict": "partial"}
        (changed / "ml_v4_final.json").write_text(json.dumps(v4), encoding="utf-8")
    monkeypatch.setattr(research_page, "REPORTS", changed)
    text = words(open_page("uk"))
    assert "Звіт v4 зараз недоступний" in text
    assert "Моделі v4 у застосунку немає" in text
    assert "0,0744" in text and "+0,0127" not in text


def engine(policy=False, text=False, alpha=0.75, weight=0.0):
    return SimpleNamespace(
        has_learned_policy=policy,
        semantic=object() if text else None,
        alpha=alpha,
        popularity_weight=weight,
    )


def test_labels_name_the_fallback_that_really_runs():
    label = research_page.mode_label
    assert label(engine(), "Adaptive", "uk") == "Adaptive · зараз: зважена середня оцінка"
    assert label(engine(), "Semantic", "uk") == "Semantic · зараз: за жанрами"
    assert label(engine(), "Adaptive", "en") == "Adaptive · now: weighted average rating"
    assert label(engine(policy=True), "Adaptive", "uk") == "Adaptive · Адаптивна"
    assert label(engine(text=True), "Semantic", "uk") == "Semantic · За змістом (TF-IDF + LSA)"
    assert label(engine(), "Popularity", "uk") == "Popularity · Зважена середня оцінка"
    assert label(engine(), "Popularity", "en") == "Popularity · Weighted average rating"
    assert label(engine(), "Collaborative", "en") == "Collaborative"
    assert model_name("Popularity", "uk") == "Зважена середня оцінка"


def test_fallback_labels_match_the_scores(sample):
    # The labels claim an identical order, so check it on the real engine.
    real = Recommender(*sample)
    profile = {1: 5.0, 7: 2.0}
    scores = real.score_components(profile)
    films = ~real.is_series

    def order(name):
        return [r.movie_id for r in real.recommend(profile, name, min_ratings=0)]

    assert order("Adaptive") == order("Popularity")
    assert order("Semantic") == order("Content-based")
    assert (scores["Adaptive"][films] == (scores["Popularity"][films] - 1) / 4).all()


def test_every_mode_is_described_with_the_real_hybrid_shares():
    rows = dict(research_page.mode_rows(engine(alpha=0.5, weight=0.2), "uk"))
    assert set(rows) == set(ALGORITHMS)
    assert "40%" in rows["Hybrid"] and "20%" in rows["Hybrid"]
    assert "зважена середня оцінка" in rows["Popularity"].casefold()
    assert "не кількість переглядів" in rows["Popularity"]
    assert "Навчених ваг не підключено" in rows["Adaptive"] and "описів" in rows["Semantic"]


@pytest.fixture
def local_app(dataset_dir, tmp_path, monkeypatch):
    monkeypatch.delenv("CINEMATCH_UI", raising=False)
    for key, value in {
        "CINEMATCH_DATA_DIR": dataset_dir,
        "CINEMATCH_DISCOVERY_DIR": tmp_path / "discovery",
        "CINEMATCH_ARTIFACT_ROOT": tmp_path,
        "CINEMATCH_SERIES_FILE": tmp_path / "none-series",
        "CINEMATCH_METADATA_FILE": tmp_path / "none-metadata",
        "CINEMATCH_CONTENT_FILE": tmp_path / "none-content",
        "CINEMATCH_PROFILE_DB": tmp_path / "profiles.sqlite3",
        "CINEMATCH_DEFAULT_LANGUAGE": "uk",
    }.items():
        monkeypatch.setenv(key, str(value))
    return AppTest.from_file(str(ROOT / "app/streamlit_app.py"), default_timeout=30).run()


def test_connected_catalog_lists_modes_and_keeps_the_lab(local_app):
    local_app.button_group(key="navigation_uk").set_value("research").run()
    assert not local_app.exception
    text = words(local_app)
    for name in ALGORITHMS:
        assert f"**{name}**" in text
    assert "політику Adaptive з v3 тут не підключено" in text
    # The lab must not contradict the studies shown above it.
    assert "ще не сформовано" not in text and "TF-IDF + латентний" not in text
    assert local_app.select_slider(key="minimum") is not None


def test_for_you_options_show_the_fallback(local_app):
    local_app.button_group(key="navigation_uk").set_value("for_you").run()
    options = local_app.selectbox(key="for_you_algorithm").options
    assert "Adaptive · зараз: зважена середня оцінка" in options
    assert "Semantic · зараз: за жанрами" in options
    assert "Popularity · Зважена середня оцінка" in options
    text = words(local_app)
    assert "якістю спільноти" not in text and "зважену середню оцінку" in text
