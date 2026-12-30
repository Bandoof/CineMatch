"""Research page: what the app uses now, then what the recorded studies showed.

Every study number is read from reports/. The fixed sentences describe those recorded
results, and tests/test_research_page.py checks each of them against the intervals.
"""

import json
from datetime import datetime
from pathlib import Path

import streamlit as st

from app.recommender import ALGORITHMS
from src.i18n import model_name

REPORTS = Path(__file__).resolve().parents[1] / "reports"
STRONG = "GenrePopularWeighted"
CONCLUSIONS = {
    "better": ("краще", "better"),
    "worse": ("гірше", "worse"),
    "same": ("однаково", "the same"),
    "unclear": ("не встановлено", "not established"),
}


def conclusion(interval):
    """Read a 95% (or wider) interval of a difference without rounding it first."""
    low, high = interval
    if low == high == 0:
        return "same"
    return "better" if low > 0 else "worse" if high < 0 else "unclear"


def number(value, language, signed=False):
    text = f"{value:+.4f}" if signed else f"{value:.4f}"
    text = text.replace("-", "−")
    return text.replace(".", ",") if language == "uk" else text


def between(interval, language):
    if conclusion(interval) == "same":
        return "0"
    low, high = (number(value, language, signed=True) for value in interval)
    return f"{low} … {high}"


def rated(count, language):
    if language != "uk":
        return f"{count} ratings"
    return f"{count} оцінки" if count < 5 else f"{count} оцінок"


def mode_label(engine, algorithm, language):
    """Name a mode by what it does now: without its model it runs a simpler fallback."""
    uk = language == "uk"
    if algorithm == "Adaptive" and not engine.has_learned_policy:
        now = "зараз: зважена середня оцінка" if uk else "now: weighted average rating"
    elif algorithm == "Semantic" and engine.semantic is None:
        now = "зараз: за жанрами" if uk else "now: by genre"
    else:
        now = model_name(algorithm, language)
    return algorithm if now == algorithm else f"{algorithm} · {now}"


def mode_rows(engine, language):
    """One plain sentence per mode, using the weights of the connected engine."""
    uk = language == "uk"
    weight = engine.popularity_weight
    shares = [
        ("оцінки інших глядачів" if uk else "other viewers' ratings", (1 - weight) * engine.alpha),
        ("жанри" if uk else "genres", (1 - weight) * (1 - engine.alpha)),
        ("зважена середня оцінка" if uk else "weighted average rating", weight),
    ]
    mix = ", ".join(f"{name} {share:.0%}" for name, share in shares if share > 0)
    if engine.has_learned_policy:
        adaptive = (
            "Змішує сигнали з вагами, підібраними в дослідженні v3; ваги залежать від кількості ваших оцінок."
            if uk
            else "Mixes signals with the weights chosen in study v3; they depend on how many ratings you gave."
        )
    else:
        adaptive = (
            "Навчених ваг не підключено, тому фільми зараз добирає так само, як Popularity (якщо оцінено лише серіали — за схожістю з ними)."
            if uk
            else "No learned weights are connected, so it now chooses films the same way as Popularity (by similarity, if only series are rated)."
        )
    if engine.semantic is not None:
        semantic = (
            "Порівнює описи фільмів з описами тих, які ви оцінили (TF-IDF + LSA)."
            if uk
            else "Compares film descriptions with those of the films you rated (TF-IDF + LSA)."
        )
    else:
        semantic = (
            "Текстів описів не завантажено, тому зараз працює так само, як Content-based."
            if uk
            else "No descriptions are loaded, so it now works the same way as Content-based."
        )
    texts = {
        "Adaptive": adaptive,
        "Semantic": semantic,
        "Hybrid": f"Поєднує сигнали: {mix}." if uk else f"Combines signals: {mix}.",
        "Collaborative": (
            "Передбачає вашу оцінку за оцінками інших глядачів MovieLens (матрична факторизація ALS)."
            if uk
            else "Predicts your rating from the ratings of other MovieLens viewers (ALS matrix factorization)."
        ),
        "Item-KNN": (
            "Шукає фільми, які інші глядачі оцінювали схоже на ті, що оцінили ви."
            if uk
            else "Finds films that other viewers rated similarly to the ones you rated."
        ),
        "Content-based": (
            "Порівнює жанри фільмів із жанрами тих, які ви оцінили."
            if uk
            else "Compares film genres with those of the films you rated."
        ),
        "Popularity": (
            "Зважена середня оцінка глядачів, однакова для всіх. Це не кількість переглядів."
            if uk
            else "Weighted average viewer rating, the same for everyone. It is not the number of views."
        ),
    }
    return [(name, texts[name]) for name in ALGORITHMS]


def load_study(name):
    """Return a recorded report, or None when the page's sentences would not fit it."""
    try:
        report = json.loads((REPORTS / name).read_text(encoding="utf-8"))
        if name == "ml_v4_final.json":
            fits = report["protocol_version"] == 4 and report["verdict"] == "success"
        else:
            fits = report["protocol_version"] == 3 and report["dataset"] == "MovieLens 1M"
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return report if fits else None


def v3_facts(report):
    ndcg = {(row["seed_ratings"], row["algorithm"]): row["ndcg@10"] for row in report["results"]}
    intervals = report["paired_ndcg_vs_popularity_95"]
    rows = [
        (count, name, ndcg[count, name], ndcg[count, "Popularity"], intervals[str(count)][name])
        for name in ("Adaptive", "Collaborative")
        for count in (3, 5, 10)
    ]
    return report["test_users"], rows


def v3_repeat_facts(report):
    """Adaptive after three ratings in the repeated run, and the day of that run."""
    mixed, popular, interval = v3_facts(report)[1][0][2:]
    recall = report["bootstrap"]["3"]["paired_vs_popularity_95"]["Adaptive"]["recall@10"]
    if conclusion(interval) != "better" or conclusion(recall) != "unclear":
        raise ValueError("The page's sentences about the repeated run would not fit it")
    return datetime.fromisoformat(report["generated_utc"]), mixed, popular, interval


def v4_facts(report):
    def pick(group, reference):
        return group[reference]["ndcg"]["difference"], group[reference]["ndcg"]["interval"]

    seeds, later = report["per_seed_count_98"], report["after_24_hours"]
    return {
        "users": report["users"],
        "later_users": later["late"]["users"],
        "all_popularity": pick(report["primary"], "Popularity"),
        "all_strong": pick(report["primary"], STRONG),
        **{f"seeds_{n}": pick(seeds, f"{n} seeds minus {STRONG}") for n in (3, 5, 10)},
        "later_strong": pick(later["late"]["minus"], STRONG),
        "hidden_strong": pick(later["late hidden"]["minus"], STRONG),
        "hidden_most": pick(later["late hidden"]["minus"], "MostPopular"),
    }


def facts(name, extract):
    report = load_study(name)
    try:
        return None if report is None else extract(report)
    except (KeyError, TypeError, ValueError):
        return None


def render_current(engine, default, language):
    uk = language == "uk"
    st.subheader("Що застосунок використовує зараз" if uk else "What the app uses now")
    if engine is None:
        st.write(
            "ML-модель зараз не підключено. Добірки складаються з двох простих речей: "
            "схожості жанрів із тим, що ви оцінили, та оцінки джерела, якщо вона є. "
            "Режими на кшталт Collaborative з’являються, коли підключено каталог MovieLens."
            if uk
            else "No ML model is connected now. Selections use two simple things: how similar the "
            "genres are to what you rated, and the source rating when there is one. "
            "Modes such as Collaborative appear when a MovieLens catalog is connected."
        )
    else:
        st.write(
            f"У «Для вас» спочатку вибрано **{default}**. Режим можна змінити; ось що кожен робить зараз:"
            if uk
            else f"For You starts with **{default}**. You can change the mode; this is what each one does now:"
        )
        st.markdown(
            "\n".join(f"- **{name}** — {text}" for name, text in mode_rows(engine, language))
        )
        st.caption(
            "Поки ви нічого не оцінили, усі режими показують зважену середню оцінку. "
            "Серіали й нові назви добираються за жанрами або описами та оцінкою джерела, а не за оцінками інших глядачів."
            if uk
            else "Until you rate something, every mode shows the weighted average rating. Series and "
            "new titles are chosen by genre or description and source rating, not by other viewers' ratings."
        )
    st.markdown(
        "Назва **Popularity** тут і в дослідженнях — це зважена середня оцінка, а не кількість переглядів. Якщо фільм оцінило "
        "мало людей, його оцінку наближено до середньої за всіма фільмами."
        if uk
        else "The name **Popularity**, here and in the studies, is a weighted average rating, not the number of views. When few people "
        "rated a film, its rating is pulled towards the average of all films."
    )


def repeated_v3(advantage, language):
    """Describe the repeated run only when it shows a smaller advantage than the recorded one."""
    uk = language == "uk"
    repeat = facts("ml_v3_repro.json", v3_repeat_facts)
    if repeat is None or repeat[1] - repeat[2] >= advantage:
        return (
            "- Звіт повторного запуску v3 зараз недоступний."
            if uk
            else "- The report of the repeated v3 run is not available now."
        )
    day, mixed, popular, interval = repeat
    mixed, popular = number(mixed, language), number(popular, language)
    if uk:
        date = f"{day:%d.%m}"
        return f"""- **Повторний запуск {date}** показав меншу перевагу: {mixed} проти {popular}, інтервал різниці {between(interval, language)}. Її розмір залежить від знімка вмісту, тобто від версії описів фільмів.
- За іншою мірою, Recall@10, переваги Adaptive **не встановлено** (повторний запуск {date})."""
    date = f"{day.day} {day:%B}"
    return f"""- The **repeated run of {date}** showed a smaller advantage: {mixed} against {popular}, difference interval {between(interval, language)}. Its size depends on the content snapshot, that is, on the version of the film descriptions.
- By another measure, Recall@10, an advantage of Adaptive is **not established** (repeated run of {date})."""


def render_v3(engine, language):
    uk = language == "uk"
    st.markdown(
        "#### v3: чи допомагає змішаний режим Adaptive"
        if uk
        else "#### v3: does the mixed Adaptive mode help"
    )
    study = facts("ml_v3.json", v3_facts)
    if study is None:
        st.info("Звіт v3 зараз недоступний." if uk else "The v3 report is not available now.")
        return
    users, rows = study
    mixed, popular = (number(value, language) for value in rows[0][2:4])
    lowest = number(rows[0][4][0], language, signed=True)
    repeat = repeated_v3(rows[0][2] - rows[0][3], language)
    st.markdown(
        f"""Перевірка на {users} людях; порівняння з Popularity.

- Після **3 оцінок** Adaptive **трохи краща**: {mixed} проти {popular} за NDCG@10. Нижня межа інтервалу різниці ледь вища за нуль: {lowest}.
{repeat}
- Після **5 і 10 оцінок** різниці **немає**: найкращою сумішшю виявилася сама Popularity.
- Окремий режим Collaborative **не має встановленої переваги** над Popularity."""
        if uk
        else f"""Checked on {users} people; compared with Popularity.

- After **3 ratings** Adaptive is **slightly better**: {mixed} against {popular} NDCG@10. The lower end of the difference interval is barely above zero: {lowest}.
{repeat}
- After **5 and 10 ratings** there is **no difference**: the best mix was Popularity itself.
- Collaborative alone has **no established advantage** over Popularity."""
    )
    if engine is not None and engine.has_learned_policy:
        st.caption(
            "Ваги Adaptive з v3 тут підключено, але каталог інший: на ньому якість не вимірювали."
            if uk
            else "The v3 Adaptive weights are connected here, but the catalog differs: quality was not measured on it."
        )
    else:
        st.caption(
            "Навчену політику Adaptive з v3 тут не підключено."
            if uk
            else "The learned v3 Adaptive policy is not connected here."
        )
    with st.expander("Точні числа v3" if uk else "Exact v3 numbers"):
        st.markdown(
            "\n".join(
                f"- **{name}, {rated(count, language)}:** {number(value, language)}, "
                f"{'різниця' if uk else 'difference'} {between(interval, language)} — "
                f"{CONCLUSIONS[conclusion(interval)][not uk]}"
                for count, name, value, _, interval in rows
            )
        )
        st.caption(
            "NDCG@10 режиму та 95% інтервал його різниці з Popularity."
            if uk
            else "NDCG@10 of the mode and the 95% interval of its difference from Popularity."
        )


def render_v4(language):
    uk = language == "uk"
    st.markdown("#### v4: нова модель iALS" if uk else "#### v4: a new iALS model")
    st.warning(
        "Моделі v4 у застосунку немає. Це результат окремого дослідження, а не ваших добірок."
        if uk
        else "The v4 model is not in the app. This is the result of a separate study, not of your selections."
    )
    study = facts("ml_v4_final.json", v4_facts)
    if study is None:
        st.info("Звіт v4 зараз недоступний." if uk else "The v4 report is not available now.")
        return

    def gap(key):
        return number(study[key][0], language, signed=True)

    users, later = study["users"], study["later_users"]
    st.markdown(
        f"""Один запуск на {users} людях, яких раніше не використовували для перевірки. Умову успіху, записану до запуску, **виконано**, але перевага над сильною простою добіркою **мала**.

- Проти Popularity модель **краща**: {gap("all_popularity")} за NDCG@10.
- Проти простої добірки «фільми схожих жанрів, які оцінювали найчастіше» — **краща, але ненабагато**: {gap("all_strong")}.
- Після **3 і 5 оцінок** перевагу над цією добіркою за NDCG@10 **не встановлено**; вона помітна після **10 оцінок**: {gap("seeds_10")}.
- Для фільмів, які люди оцінили **більш ніж через добу** після десятої оцінки ({later} людина), переваги над нею **не встановлено**. Якщо ще й прибрати фільми, оцінені до того, модель **гірша** навіть за список найчастіше оцінюваних: {gap("hidden_most")}.
- У {users - later} із {users} людей усі наступні вподобані фільми оцінено за ту саму добу, тож результат переважно про один сеанс, а не про сталий смак."""
        if uk
        else f"""One run on {users} people never used for testing before. The success rule written before the run **was met**, but the advantage over a strong simple list is **small**.

- Against Popularity the model is **better**: {gap("all_popularity")} NDCG@10.
- Against a simple list, "most often rated films of similar genres", it is **better, but only slightly**: {gap("all_strong")}.
- After **3 and 5 ratings** an NDCG@10 advantage over that list is **not established**; it shows after **10 ratings**: {gap("seeds_10")}.
- For films rated **more than a day after** the tenth rating ({later} people) an advantage over it is **not established**. With the films rated before that also removed, the model is **worse** even than the list of most often rated films: {gap("hidden_most")}.
- For {users - later} of {users} people every film they liked later was rated within the same day, so the result is mostly about one session, not lasting taste."""
    )
    names = (
        {
            "all_popularity": ("Усі разом", "Popularity"),
            "all_strong": ("Усі разом", STRONG),
            "seeds_3": (rated(3, language), STRONG),
            "seeds_5": (rated(5, language), STRONG),
            "seeds_10": (rated(10, language), STRONG),
            "later_strong": ("Через добу", STRONG),
            "hidden_strong": ("Через добу, без уже оцінених", STRONG),
            "hidden_most": ("Через добу, без уже оцінених", "MostPopular"),
        }
        if uk
        else {
            "all_popularity": ("Everyone", "Popularity"),
            "all_strong": ("Everyone", STRONG),
            "seeds_3": (rated(3, language), STRONG),
            "seeds_5": (rated(5, language), STRONG),
            "seeds_10": (rated(10, language), STRONG),
            "later_strong": ("A day later", STRONG),
            "hidden_strong": ("A day later, rated films removed", STRONG),
            "hidden_most": ("A day later, rated films removed", "MostPopular"),
        }
    )
    with st.expander("Точні числа v4" if uk else "Exact v4 numbers"):
        st.markdown(
            "\n".join(
                f"- **{case}, {'проти' if uk else 'against'} {reference}:** {gap(key)} "
                f"({between(study[key][1], language)}) — "
                f"{CONCLUSIONS[conclusion(study[key][1])][not uk]}"
                for key, (case, reference) in names.items()
            )
        )
        st.caption(
            "Різниця NDCG@10 та її інтервал. "
            f"{STRONG} — фільми схожих жанрів, які оцінювали найчастіше; MostPopular — просто "
            "найчастіше оцінювані. Інтервали 95%, для рядків із 3, 5 і 10 оцінками — 98,33%."
            if uk
            else "NDCG@10 difference and its interval. "
            f"{STRONG}: the most often rated films of similar genres; MostPopular: simply the most "
            "often rated. Intervals are 95%, and 98.33% for the rows with 3, 5 and 10 ratings."
        )


def render(engine, default, language):
    uk = language == "uk"
    st.title("Лабораторія рекомендацій" if uk else "Recommendation lab")
    render_current(engine, default, language)
    st.divider()
    st.subheader("Що показали дослідження" if uk else "What the studies showed")
    st.write(
        "Обидва дослідження перевіряли алгоритми на старих оцінках MovieLens 1M. Живих користувачів "
        "у них не було, тому це не оцінка якості цього застосунку."
        if uk
        else "Both studies tested algorithms on old MovieLens 1M ratings. No live users took part, so "
        "this does not measure the quality of this app."
    )
    st.caption(
        "NDCG@10 показує, наскільки високо в десятці стоять фільми, які людині потім сподобалися: "
        "від 0 до 1, більше — краще. «Не встановлено» означає, що за цими даними не можна сказати, "
        "що краще. Числа v3 і v4 між собою не порівнюйте: правила перевірки різні."
        if uk
        else "NDCG@10 shows how high in the top ten the films stand that the person later liked: from 0 "
        "to 1, higher is better. “Not established” means these data cannot tell which is better. Do "
        "not compare v3 and v4 numbers with each other: the test rules differ."
    )
    render_v3(engine, language)
    render_v4(language)
