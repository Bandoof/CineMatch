"""Optional real browser QA of the isolated portfolio entry point. Never owner profiles."""

import argparse
import base64
import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse


def verify(
    url,
    output,
    axe_script=None,
    expect_pack_error=False,
    no_artwork=False,
    metadata_only=False,
    baseline_url=None,
):
    from playwright.sync_api import expect, sync_playwright

    output.mkdir(parents=True, exist_ok=True)
    errors, failures, audit, timings = [], [], [], {}
    layouts = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(
            viewport={"width": 1440, "height": 1000},
            record_video_dir=str(output / "video"),
            record_video_size={"width": 1280, "height": 720},
        )
        page = context.new_page()

        def geometry(page, label):
            cards = page.locator('[class*="st-key-card_discover_"]')
            boxes = [cards.nth(i).bounding_box() for i in range(cards.count())]
            boxes = [box for box in boxes if box]
            assert boxes, "Discovery cards did not render"
            top = min(box["y"] for box in boxes)
            result = {
                "label": label,
                "viewport": page.viewport_size,
                "first_card_y": round(top),
                "first_row_cards": sum(abs(box["y"] - top) < 5 for box in boxes),
                "card_width": round(boxes[0]["width"]),
                "overflow": page.evaluate("document.documentElement.scrollWidth > innerWidth+1"),
            }
            layouts.append(result)
            (output / "layout-results.json").write_text(
                json.dumps(layouts, indent=2), encoding="utf-8"
            )
            return result

        if baseline_url:
            for width, height, label in [
                (1920, 1080, "wide"),
                (1366, 768, "laptop"),
                (390, 844, "mobile"),
            ]:
                before = browser.new_context(viewport={"width": width, "height": height})
                baseline = before.new_page()
                baseline.goto(baseline_url)
                baseline.get_by_role("button", name="Знайти свою історію", exact=True).wait_for(
                    timeout=60000
                )
                label_widget = baseline.get_by_text("Ваша демосесія", exact=True)
                label_widget.click()
                baseline.get_by_text("Показувати постери", exact=True).click()
                baseline.get_by_text("Ваша демосесія", exact=True).click()
                baseline.locator('[data-testid="stStatusWidget"]').wait_for(state="hidden")
                baseline.mouse.wheel(0, -10000)
                baseline.wait_for_timeout(500)
                geometry(baseline, f"before-{label}")
                baseline.screenshot(
                    path=str(output / f"before-{label}-discover.png"), full_page=True
                )
                before.close()

        def observe(page):
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("requestfailed", lambda r: failures.append({"url": r.url, "error": r.failure}))

        def settled(page):
            """Wait until Streamlit has been connected and idle for 500 ms without a break.

            The status widget is no proof of idleness: it appears only 500 ms into a rerun.
            """
            page.evaluate("() => { window.qaIdleSince = null; }")
            page.wait_for_function(
                """() => {
                    const app = document.querySelector('[data-testid="stApp"]');
                    const idle = app?.getAttribute('data-test-script-state') === 'notRunning'
                        && app.getAttribute('data-test-connection-state') === 'CONNECTED';
                    if (!idle) { window.qaIdleSince = null; return false; }
                    window.qaIdleSince ??= performance.now();
                    return performance.now() - window.qaIdleSince >= 500;
                }""",
                timeout=60000,
            )

        def open_choice(widget):
            settled(page)
            widget.locator("xpath=ancestor::*[.//button[@aria-label='Open']][1]").get_by_role(
                "button", name="Open", exact=True
            ).click()

        def expand(page, title):
            settled(page)
            label = page.get_by_text(title, exact=True)
            details = label.locator("xpath=ancestor::details[1]")
            if details.get_attribute("open") is None:
                label.click()
                # The panel slides open: a click on moving content can miss its target.
                details.evaluate(
                    """async (panel) => {
                        let height = -1, since = performance.now();
                        while (performance.now() - since < 300) {
                            const now = panel.getBoundingClientRect().height;
                            if (now !== height) { height = now; since = performance.now(); }
                            await new Promise(requestAnimationFrame);
                        }
                    }"""
                )

        observe(page)

        def ready(page):
            page.get_by_role("button", name="Знайти свою історію", exact=True).wait_for(
                timeout=60000
            )
            settled(page)
            expect(page.get_by_text("Демо-режим · Деталі", exact=True)).to_be_visible()
            if (
                no_artwork
                and page.get_by_role(
                    "checkbox", name="Показувати постери", exact=True, include_hidden=True
                ).is_checked()
            ):
                expand(page, "Демо-режим · Деталі")
                page.get_by_text("Показувати постери", exact=True).click()
                expect(
                    page.get_by_role(
                        "checkbox", name="Показувати постери", exact=True, include_hidden=True
                    )
                ).not_to_be_checked()
                page.get_by_text("Демо-режим · Деталі", exact=True).click()
            settled(page)

        def screenshot(page, name):
            print(f"Capturing {name}", flush=True)
            page.mouse.wheel(0, -10000)
            page.wait_for_timeout(300)
            page.wait_for_function(
                "() => [...document.images].every(i => i.complete && i.naturalWidth > 0)",
                timeout=30000,
            )
            page.screenshot(path=str(output / name), full_page=True)
            if name in ("wide-discover.png", "laptop-discover.png", "mobile-discover.png"):
                label = name.split("-")[0]
                layout = geometry(page, f"after-{label}")
                assert not layout["overflow"], f"{label} overflow"
                assert layout["first_row_cards"] == (2 if label == "mobile" else 4), layout
                selector = ".cinema-poster-fallback" if no_artwork else ".cinema-original-art"
                portraits(page.locator(selector))
                if baseline_url and label != "mobile":
                    before = next(item for item in layouts if item["label"] == f"before-{label}")
                    assert layout["first_card_y"] < before["first_card_y"] - 150, (before, layout)

        def portraits(elements):
            """Check actual laid-out artwork, not the ratio declared in its CSS."""
            expect(elements.first).to_be_visible()
            assert elements.count() > 0
            boxes = []
            for element in elements.all():
                box = element.bounding_box()
                assert box and box["width"] > 0 and box["height"] > 0
                assert abs(box["width"] / box["height"] - 2 / 3) < 0.02, box
                boxes.append({key: round(box[key], 2) for key in ("width", "height")})
            return boxes

        def artwork_coverage():
            """Exercise every bundled identity in an independent, unmodified session."""
            from src.portfolio import sample_catalog

            root = Path(__file__).resolve().parents[1]
            catalog = sample_catalog(root)
            films = [t for t in catalog.titles.values() if t.media_type == "Movie"]
            series = [t for t in catalog.titles.values() if t.media_type == "Series"]
            assert len(films) == 22 and len(series) == 8
            checked = {"films": [], "series": []}
            visitor = browser.new_context(viewport={"width": 1440, "height": 1000})
            coverage = visitor.new_page()
            observe(coverage)
            try:
                coverage.goto(url)
                ready(coverage)
                coverage.get_by_role("radio", name="Пошук", exact=True).click()
                query = coverage.get_by_role(
                    "textbox", name="Назва, рік або частина назви", exact=True
                )
                for title in [*films, *series]:
                    query.fill(title.title("uk"))
                    query.press("Enter")
                    card = coverage.locator('[class*="st-key-card_search_"]').filter(
                        has=coverage.get_by_role("heading", name=title.title("uk"), exact=True)
                    )
                    expect(card).to_have_count(1)
                    settled(coverage)
                    if title.media_type == "Movie":
                        from app.cinematic_artwork import ARTWORK, ARTWORK_DIR

                        assert not title.poster_url
                        art = card.locator(".cinema-original-art")
                        expect(art).to_have_count(1)
                        expect(
                            art.get_by_text("Оригінальна ілюстрація", exact=True)
                        ).to_be_visible()
                        image = art.locator("img")
                        encoded = base64.b64encode(
                            (ARTWORK_DIR / f"{ARTWORK[title.provider_id]}.svg").read_bytes()
                        ).decode("ascii")
                        expect(image).to_have_attribute(
                            "src", f"data:image/svg+xml;base64,{encoded}"
                        )
                        expect(image).to_have_js_property("complete", True)
                        expect(image).to_have_js_property("naturalWidth", 400)
                        expect(image).to_have_js_property("naturalHeight", 600)
                        expect(card.locator(".cinema-poster-fallback")).to_have_count(0)
                        checked["films"].append(
                            {"provider_id": title.provider_id, **portraits(art)[0]}
                        )
                    else:
                        assert title.provider == "TVmaze" and title.poster_url
                        expect(card.locator(".cinema-original-art")).to_have_count(0)
                        expect(card.locator("img")).to_have_attribute("src", title.poster_url)
                        checked["series"].append(
                            {"provider_id": title.provider_id, "poster_url": title.poster_url}
                        )
            finally:
                visitor.close()
            (output / "artwork-results.json").write_text(
                json.dumps(checked, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return checked

        def research(page, label):
            """The app's current behaviour comes first, then the studies and their limits."""
            now = page.get_by_role("heading", name="Що застосунок використовує зараз", exact=True)
            studies = page.get_by_role("heading", name="Що показали дослідження", exact=True)
            now.wait_for()
            studies.wait_for()
            settled(page)
            assert now.bounding_box()["y"] < studies.bounding_box()["y"]
            expect(page.get_by_text("Моделі v4 у застосунку немає.", exact=False)).to_be_visible()
            expect(page.get_by_text("17,8", exact=False)).to_have_count(0)
            expand(page, "Точні числа v3")
            expand(page, "Точні числа v4")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"), (
                f"{label} research overflow"
            )
            screenshot(page, f"{label}-research.png")
            accessibility(page, f"{label} research")

        def accessibility(page, name):
            if axe_script:
                page.keyboard.press("Escape")
                page.get_by_role("heading", name="◉ CineMatch", exact=True).click()
                page.wait_for_timeout(400)
                page.add_script_tag(path=str(axe_script))
                result = page.evaluate(
                    "async () => {const r=await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa']}});return {violations:r.violations.map(v=>({id:v.id,impact:v.impact,description:v.description,nodes:v.nodes.map(n=>({target:n.target,summary:n.failureSummary}))})),passes:r.passes.length,incomplete:r.incomplete.map(v=>({id:v.id,nodes:v.nodes.length}))};}"
                )
                audit.append({"page": name, **result})
                if result["violations"]:
                    print(
                        json.dumps(result["violations"], ensure_ascii=False, indent=2), flush=True
                    )
                    (output / "accessibility-failure.json").write_text(
                        json.dumps(audit, indent=2), encoding="utf-8"
                    )
                    raise AssertionError(f"Accessibility violations on {name}")

        start = time.perf_counter()
        page.goto(url)
        ready(page)
        timings["home_ready_ms"] = (time.perf_counter() - start) * 1000
        if expect_pack_error:
            expect(
                page.get_by_text("Підготовлений ML-набір не пройшов перевірку.", exact=False)
            ).to_be_visible()
            screenshot(page, "pack-error.png")
            context.close()
            browser.close()
            return {
                "flows": ["invalid pack visible fallback"],
                "page_errors": errors,
                "request_failures": failures,
            }
        screenshot(page, "desktop-discover.png")
        artwork = artwork_coverage() if not no_artwork else {"skipped": "--no-artwork"}
        page.mouse.wheel(0, 760)
        page.wait_for_timeout(400)
        page.screenshot(path=str(output / "desktop-collections.png"), full_page=True)
        accessibility(page, "desktop discovery")
        page.get_by_text("Пошук", exact=True).first.click()
        query = page.get_by_role("textbox", name="Назва, рік або частина назви", exact=True)
        query.fill("Інтерстеллар 2014")
        start = time.perf_counter()
        query.press("Enter")
        page.get_by_role("heading", name="Інтерстеллар", exact=True).wait_for()
        timings["uk_search_ready_ms"] = (time.perf_counter() - start) * 1000
        expand(page, "Фільтри та порядок")
        media = page.get_by_role("combobox", name=re.compile(r"Тип$"))
        open_choice(media)
        page.get_by_role("option", name="Серіали", exact=True).click()
        page.get_by_text("Збігів немає.", exact=False).wait_for()
        open_choice(media)
        page.get_by_role("option", name="Фільми", exact=True).click()
        page.get_by_role("heading", name="Інтерстеллар", exact=True).wait_for()
        screenshot(page, "desktop-search.png")
        accessibility(page, "filtered Ukrainian search")
        settled(page)
        page.get_by_role("button", name="Детальніше", exact=True).first.click()
        page.get_by_role("button", name="← Повернутися", exact=True).wait_for()
        expect(
            page.get_by_role("link", name="Джерело української назви ↗", exact=True)
        ).to_be_visible()
        screenshot(page, "desktop-movie-details.png")
        accessibility(page, "movie details")
        page.get_by_role("button", name="← Повернутися", exact=True).click()
        query = page.get_by_role("textbox", name="Назва, рік або частина назви", exact=True)
        query.fill("Пуститися берега")
        query.press("Enter")
        expand(page, "Фільтри та порядок")
        media = page.get_by_role("combobox", name=re.compile(r"Тип$"))
        open_choice(media)
        page.get_by_role("option", name="Серіали", exact=True).click()
        card = page.locator(".st-key-card_search_-169")
        settled(page)
        card.get_by_role("button", name="Детальніше", exact=True).click()
        page.get_by_role("button", name="← Повернутися", exact=True).wait_for()
        screenshot(page, "desktop-series-details.png")
        page.get_by_role("button", name="Дивитися пізніше", exact=True).first.click()
        page.get_by_role("button", name="Прибрати зі списку", exact=True).first.wait_for()
        expand(page, "Демо-режим · Деталі")
        page.get_by_role("button", name="Скасувати останню дію", exact=True).click()
        expect(
            page.get_by_role("button", name="Дивитися пізніше", exact=True).first
        ).to_be_enabled()
        stars = page.get_by_role("slider").first
        stars.focus()
        stars.press("ArrowRight")
        page.get_by_role("button", name="Зберегти оцінку", exact=True).click()
        expect(page.get_by_text("Ваша оцінка · ★ 4.5/5", exact=True)).to_be_visible()
        page.get_by_text("Для вас", exact=True).first.click()
        if not metadata_only:
            page.get_by_role(
                "heading", name="Знайомий каталог · Collaborative", exact=True
            ).wait_for()
        page.get_by_role("heading", name="Нові можливості", exact=True).wait_for()
        if not metadata_only:
            open_choice(page.get_by_role("combobox", name=re.compile(r"Алгоритм рекомендацій$")))
            page.get_by_role("option", name=re.compile(r"^Adaptive ·")).click()
            page.get_by_role("heading", name="Знайомий каталог · Adaptive", exact=True).wait_for()
            open_choice(page.get_by_role("combobox", name=re.compile(r"Алгоритм рекомендацій$")))
            page.get_by_role("option", name=re.compile(r"^Collaborative ·")).click()
            page.get_by_role(
                "heading", name="Знайомий каталог · Collaborative", exact=True
            ).wait_for()
        screenshot(page, "desktop-for-you.png")
        page.mouse.wheel(0, 600)
        page.wait_for_timeout(400)
        page.screenshot(path=str(output / "desktop-ml-cards.png"), full_page=True)
        accessibility(page, "For You")
        page.get_by_text("Моя бібліотека", exact=True).first.click()
        page.get_by_role("heading", name="Ваша кінополиця", exact=True).wait_for()
        open_choice(page.get_by_role("combobox").first)
        page.get_by_role("option", name="English", exact=True).click()
        page.get_by_role("heading", name="Your cinema shelf", exact=True).wait_for()
        expect(page.get_by_role("radio", name="My Library", exact=True)).to_be_checked()
        screenshot(page, "desktop-library.png")
        accessibility(page, "English library")
        open_choice(page.get_by_role("combobox").first)
        page.get_by_role("option", name="Українська", exact=True).click()
        expect(page.get_by_role("radio", name="Моя бібліотека", exact=True)).to_be_checked()
        # Independent visitor: mutation/rating in A must not appear in B.
        other = browser.new_context(viewport={"width": 1440, "height": 1000})
        second = other.new_page()
        observe(second)
        second.goto(url)
        ready(second)
        second.get_by_text("Пошук", exact=True).first.click()
        second_query = second.get_by_role(
            "textbox", name="Назва, рік або частина назви", exact=True
        )
        second_query.fill("Breaking Bad")
        second_query.press("Enter")
        second.locator(".st-key-card_search_-169").wait_for()
        settled(second)
        second.locator(".st-key-card_search_-169").get_by_role(
            "button", name="Детальніше", exact=True
        ).click()
        second.get_by_role("button", name="← Повернутися", exact=True).wait_for()
        expect(second.get_by_text("Ваша оцінка · ★ 4.5/5", exact=True)).to_have_count(0)
        expect(
            second.get_by_role("button", name="Дивитися пізніше", exact=True).first
        ).to_be_enabled()
        expand(page, "Демо-режим · Деталі")
        page.get_by_role("button", name="Відновити приклад", exact=True).click()
        ready(page)
        expand(page, "Демо-режим · Деталі")
        page.get_by_role("button", name="Почати з чистого профілю", exact=True).click()
        ready(page)
        expand(page, "Демо-режим · Деталі")
        expect(page.get_by_text("0 у списку · 0 оцінок", exact=True)).to_be_visible()
        page.get_by_text("Для вас", exact=True).first.click()
        page.get_by_text("Оцініть кілька знайомих історій", exact=False).wait_for()
        page.reload()
        ready(page)
        expect(page.get_by_text("0 у списку · 0 оцінок", exact=True)).to_have_count(0)
        # Offline internet scenario: posters disabled and external HTTPS blocked;
        # the local Streamlit websocket remains available.
        expand(page, "Демо-режим · Деталі")
        if page.get_by_role(
            "checkbox", name="Показувати постери", exact=True, include_hidden=True
        ).is_checked():
            page.get_by_text("Показувати постери", exact=True).click()
        expect(
            page.get_by_role("checkbox", name="Показувати постери", exact=True, include_hidden=True)
        ).not_to_be_checked()
        settled(page)
        # Neutral fallback is a separate regression, never a substitute for original art.
        expect(page.locator(".cinema-original-art")).to_have_count(0)
        expect(page.locator(".cinema-poster-notice").first).to_have_text("Постери вимкнено")
        neutral_fallback = portraits(page.locator(".cinema-poster-fallback"))
        blocked = []

        def block_remote(route):
            blocked.append(route.request.url)
            route.abort()

        context.route("https://**/*", block_remote)
        page.get_by_text("Пошук", exact=True).first.click()
        query = page.get_by_role("textbox", name="Назва, рік або частина назви", exact=True)
        query.fill("Останні з нас")
        query.press("Enter")
        settled(page)
        page.locator(".st-key-card_search_-46562").get_by_role(
            "button", name="Детальніше", exact=True
        ).click()
        page.get_by_role("button", name="← Повернутися", exact=True).wait_for()
        assert not blocked, "Offline browsing attempted a remote request"
        expand(page, "Демо-режим · Деталі")
        button = page.get_by_role("button", name="Відновити приклад", exact=True)
        button.focus()
        button.press("Tab")
        focus = page.evaluate(
            "() => {const e=document.activeElement,s=getComputedStyle(e);return {tag:e.tagName,label:e.innerText||e.getAttribute('aria-label'),outline:s.outlineStyle,width:s.outlineWidth,shadow:s.boxShadow};}"
        )
        assert focus["tag"] in ("BUTTON", "INPUT", "A") and (
            focus["outline"] != "none" or focus["shadow"] != "none"
        )
        page.get_by_text("Дослідження", exact=True).first.click()
        research(page, "desktop")
        context.close()
        other.close()
        viewports = []
        for width, height, label in [
            (1920, 1080, "wide"),
            (1366, 768, "laptop"),
            (390, 844, "mobile"),
        ]:
            responsive = browser.new_context(viewport={"width": width, "height": height})
            small = responsive.new_page()
            observe(small)
            small.goto(url)
            ready(small)
            assert small.evaluate("document.documentElement.scrollWidth <= innerWidth+1"), (
                f"{label} overflow"
            )
            screenshot(small, f"{label}-discover.png")
            small.get_by_text("Пошук", exact=True).first.click()
            q = small.get_by_role("textbox", name="Назва, рік або частина назви", exact=True)
            q.fill("Останні з нас")
            q.press("Enter")
            small.locator(".st-key-card_search_-46562").wait_for()
            settled(small)
            small.locator(".st-key-card_search_-46562").get_by_role(
                "button", name="Детальніше", exact=True
            ).click()
            small.get_by_role("button", name="← Повернутися", exact=True).wait_for()
            screenshot(small, f"{label}-details.png")
            accessibility(small, f"{label} details")
            assert small.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
            small.get_by_role("button", name="← Повернутися", exact=True).click()
            settled(small)
            small.get_by_text("Дослідження", exact=True).first.click()
            research(small, label)
            viewports.append([width, height])
            responsive.close()
        version = browser.version
        browser.close()
    if errors or failures:
        raise RuntimeError(json.dumps({"page_errors": errors, "request_failures": failures}))
    return {
        "browser": "Chromium",
        "version": version,
        "viewports": [[1440, 1000], *viewports],
        "flows": [
            "first launch",
            "discovery",
            "Ukrainian/year search",
            "media filters/no results",
            "movie/series details",
            "watchlist",
            "Undo",
            "rating",
            "metadata heuristics" if metadata_only else "original ML + heuristic sections",
            "library",
            "UK/EN/UK language",
            "independent visitors",
            "reset",
            "empty profile",
            "refresh reset",
            "offline metadata",
            "keyboard focus",
            "research limitations",
            "wide/laptop/mobile navigation",
        ],
        "timings": timings,
        "layouts": layouts,
        "artwork": artwork,
        "neutral_fallback": neutral_fallback,
        "page_errors": errors,
        "request_failures": failures,
        "accessibility": audit,
        "keyboard_focus": focus,
        "metadata_only": metadata_only,
        "scope": "Actual local session-isolated demo; metadata-only mode does not train or provision an ML pack. Internet-offline means disabled artwork plus blocked external HTTPS with working localhost. Automated checks are not WCAG certification. Videos are unedited silent QA capture, not a narrated finished presentation.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8514")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--axe-script", type=Path)
    parser.add_argument("--isolated-demo", action="store_true")
    parser.add_argument("--expect-pack-error", action="store_true")
    parser.add_argument(
        "--no-artwork", action="store_true", help="Capture without third-party artwork"
    )
    parser.add_argument("--metadata-only", action="store_true")
    parser.add_argument("--baseline-url")
    args = parser.parse_args()
    parsed = urlparse(args.url)
    if (
        not args.isolated_demo
        or parsed.hostname not in ("127.0.0.1", "localhost")
        or parsed.scheme != "http"
    ):
        parser.error("Use only a local dedicated portfolio server and --isolated-demo")
    if args.baseline_url and urlparse(args.baseline_url).hostname not in ("127.0.0.1", "localhost"):
        parser.error("The baseline must also be a local dedicated portfolio server")
    result = verify(
        args.url,
        args.output,
        args.axe_script,
        args.expect_pack_error,
        args.no_artwork,
        args.metadata_only,
        args.baseline_url,
    )
    (args.output / "browser-results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
