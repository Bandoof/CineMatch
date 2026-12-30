# ◉ CineMatch

**Stories that stay with you. / Історії, що залишаються з вами.**

A bilingual, local-first movie and series discovery app built with Python and
Streamlit. Explore real metadata, search Ukrainian or English titles, rate
familiar films, compare recommender algorithms and keep a local library.

Двомовний локальний застосунок для відкриття фільмів і серіалів: справжні
метадані, український та англійський пошук, прозорі рекомендації й особиста бібліотека.

**Status / Статус:** latest release
[v1.4.2](https://github.com/Bandoof/CineMatch/releases/tag/v1.4.2); v1.5.0 (an
optional public MovieLens ML pack) is prepared in code but not deployed or released.
**[Live portfolio demo / Живе демо](https://try-cinematch.streamlit.app/)** shows real
metadata and genre heuristics only; the ML pack is not provisioned on the host.
Live checks were done on 2026-10-10 (start, Ukrainian search, recommendations,
reset, independent visitor sessions). The free host sleeps when idle; on 2026-11-13
the first visit needed a wake-up click. Preferences are synthetic and temporary.
Catalog sources: Wikidata (CC0) and TVmaze (CC BY-SA); TMDB is disabled because its
API terms forbid ML/AI applications ([details](docs/catalog-providers.md)).
Tests: 388 passed, 4 skipped (local Windows, Python 3.11, 2026-12-30).

[Quick start / Запуск](#quick-start--швидкий-старт) ·
[Engineering case study / Кейс](docs/portfolio-case-study.md) ·
[Architecture / Архітектура](docs/architecture-v14.md) ·
[QA evidence / Перевірка](docs/qa-v14.md) ·
[Demo script, video not recorded / Сценарій демо, відео не записане](docs/demo-video-v14.md)

### Measured ML results / Виміряні результати ML

Offline experiment on **MovieLens 1M** ([report](reports/ml_v3.md),
[model card](docs/ml-v3-model-card.md)): simulated new users, **600 test users**,
global time split, NDCG@10. Paired 95% bootstrap intervals are differences from
Popularity.

| Ratings given | Popularity | Collaborative (ALS) | Adaptive | Adaptive policy | Adaptive − Popularity | Collaborative − Popularity |
|---:|---:|---:|---:|---|---|---|
| 3 | 0.0657 | 0.0614 | **0.0744** | 50% Popularity · 25% ALS · 25% LSA | **[+0.0031, +0.0144]** | [−0.0095, +0.0008] |
| 5 | 0.0657 | 0.0659 | 0.0657 | 100% Popularity | [0, 0] | [−0.0057, +0.0055] |
| 10 | 0.0663 | 0.0684 | 0.0663 | 100% Popularity | [0, 0] | [−0.0048, +0.0087] |

- After **3 ratings** the mixed Adaptive policy beats Popularity; the interval excludes zero.
- Collaborative alone has a lower raw NDCG than Popularity after 3 ratings
  (0.0614 vs 0.0657), but its interval includes zero, as it does after 5 and 10
  ratings (0.0659 and 0.0684): **no established difference** from Popularity.
- After **5 and 10 ratings** validation selected 100% Popularity, so Adaptive equals Popularity.
- Reproduced on 2026-11-15 with `python -m scripts.reproduce_ml_v3`
  ([report](reports/ml_v3_repro.md)): Popularity and Collaborative match exactly. The
  rebuilt Wikipedia snapshot differs, so after 3 ratings Adaptive gives 0.0736 with
  interval [+0.0019, +0.0140]; it still excludes zero.
- Limits: metadata is retrospective, these numbers are not app or series accuracy,
  and the intervals do not cover shift after deployment. The demo app does not run
  this experiment.

Українською: персоналізація перемагає Popularity (баєсівську середню оцінку, не
кількість переглядів) лише після 3 оцінок (змішана політика Adaptive); окремий ALS
статистично не відрізняється від Popularity.
Відтворення 15.11.2026 однією командою дало ті самі числа для Popularity і ALS;
через новий знімок Вікіпедії Adaptive після 3 оцінок має 0.0736, інтервал
[+0.0019, +0.0140] — нуль, як і раніше, не входить.

#### Protocol v4 / Протокол v4

Separate offline experiment on MovieLens 1M, registered before the run
([report](reports/ml_v4_final.md), [protocol](docs/ml-v4-protocol.md)): **2400 simulated
new users** who had never been scored before, one run on 2026-12-30. The table shows
the iALS model minus each baseline, averaged over 3, 5 and 10 ratings, with paired 95%
bootstrap intervals.

| iALS minus | NDCG@10 | Recall@10 |
|---|---|---|
| Popularity | +0.1403 [+0.1316, +0.1495] | +0.0446 [+0.0414, +0.0477] |
| GenrePopularWeighted | +0.0127 [+0.0055, +0.0198] | +0.0114 [+0.0088, +0.0141] |

- In this pre-registered offline protocol the iALS model **outperformed both baselines** on
  NDCG@10 and Recall@10.
- The advantage over the strong simple baseline, GenrePopularWeighted, is **small** and
  shows with **10 ratings**. With **3 and 5 ratings** it is **not established** on NDCG@10.
- For the future after 24 hours this advantage is **not established**; long-term taste was
  not evaluated.
- **The v4 model is not in the app.**
- Popularity is a weighted average rating, not a view count. GenrePopularWeighted lists
  the most often rated films of similar genres. The v3 and v4 rules differ, so their
  numbers must not be compared.

Українською: у попередньо зареєстрованому офлайн-протоколі модель iALS перевершила обидві
базові лінії (Popularity і GenrePopularWeighted) за NDCG@10 і Recall@10 на 2400 раніше
не оцінених симульованих нових користувачах. Перевага над сильною простою лінією
(GenrePopularWeighted) мала й проявляється з 10 оцінками; з 3 і 5 оцінками за NDCG@10 її не
встановлено; для майбутнього після 24 годин не встановлено; довгостроковий смак не
оцінювався; моделі v4 у застосунку немає. Popularity тут — зважена середня оцінка, а не
кількість переглядів. Числа v3 і v4 не можна порівнювати між собою: правила різні.

Dataset: F. Maxwell Harper and Joseph A. Konstan. 2015. The MovieLens Datasets:
History and Context. *ACM Transactions on Interactive Intelligent Systems (TiiS)*
5, 4, Article 19. <https://doi.org/10.1145/2827872>

![Real running v1.4 discovery interface, synthetic profile](assets/v14/desktop-discover.png)

These are actual application captures using real public metadata and a clearly
synthetic profile. New screenshots disable third-party artwork; neutral branded
fallbacks are implemented UI. [Capture provenance](assets/v14/README.md).

Скріншоти зроблено зі справжнього застосунку. Оцінки прикладу синтетичні;
історію власника не використано. Постери вимкнено для поширюваних матеріалів.

## What you can do / Можливості

- **Discover / Відкривайте:** explained collections with a dated, credential-free
  selection of 22 films and eight series; source links and legitimate Ukrainian labels.
- **Search / Пошук:** indexed matching, Ukrainian/English titles, transliteration,
  release-year disambiguation, media/genre/year/rating filters and useful empty states.
- **For You / Для вас:** explicit selection among seven existing modes for known
  MovieLens films; separate modern metadata heuristics and visible missing-model fallbacks.
- **Details & library / Деталі й бібліотека:** source-attributed information,
  ratings, watched/watchlist/exclusions, Undo, local JSON backup and compatible profiles.
- **Portfolio demo / Деморежим:** reproducible synthetic preferences, independent
  visitor state, reset and refresh, no local profile stores or provider credentials.
- **Research / Дослідження:** methodology, explanations, measured results and
  their limits.

![Original Collaborative mode and real title cards](assets/v14/desktop-ml-cards.png)

## Quick start / Швидкий старт

Use Python **3.11 or 3.12**. No GPU, LLM, API token or account is required.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m streamlit run app/portfolio_app.py --server.address=127.0.0.1
```

Windows PowerShell / Windows:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m streamlit run app/portfolio_app.py --server.address=127.0.0.1
```

Open [localhost:8501](http://127.0.0.1:8501). The shipped 30-title metadata fixture
works without downloads. **Initially this is metadata and genre heuristics.**
For the actual historical ML demonstration, stop the app, explicitly prepare its
separate bounded public development pack, then start the same entry again:

```bash
python -m scripts.prepare_portfolio --directory data/portfolio
```

Existing destinations are refused, not overwritten. Official GroupLens archive
hashes are verified; the pack/model stays outside Git. In **For You**, select
**Collaborative** for matrix factorization. Default Adaptive without a learned
policy uses its original community-quality fallback for films; missing Semantic
text artifacts use the original genre fallback. No new ML quality gain is implied.

Українською: без завантаження працюють метадані й жанрові евристики. Окремий
public pack потрібен для показу справжньої історичної ML-моделі. Оцінки прикладу
можна змінювати; кнопка відновлення й оновлення сторінки повертають початковий стан.

For the ordinary private **local** application / Для звичайного локального режиму:

```bash
python -m streamlit run app/streamlit_app.py --server.address=127.0.0.1
# Optional full historical development catalog and ordinary numerical artifacts:
python -m scripts.download_data
python -m scripts.download_movies
python -m scripts.train
# Explicit optional provider refresh:
python -m scripts.sync_catalog --directory data/discovery --pages 1
```

The local entry preserves SQLite/CAS, schemas 2–6 and JSON import/export.
It is **not** a secure anonymous multiuser service. The portfolio entry
never overwrites its profiles. Metadata remains usable offline; disable posters
for browsing without external image requests. [Demo setup and threat model](docs/portfolio-demo.md).

## Stack and algorithms / Стек та алгоритми

Python · Streamlit · NumPy/Pandas/SciPy · scikit-learn · SQLite · pytest/AppTest ·
Ruff/Mypy/pre-commit · optional Playwright/axe · Docker · GitHub Actions/CodeQL.

| Mode / Режим | Implemented approach / Підхід |
|---|---|
| Collaborative | Biased matrix factorization, ALS-style solves / Матрична факторизація зі зміщеннями |
| Item-KNN | Item-neighbor rating similarity / Схожість оцінених фільмів |
| Content-based | Genre affinity / Жанрова схожість |
| Popularity | Bayesian weighted mean rating, not a view count / Баєсівська середня оцінка, не кількість переглядів |
| Hybrid | Existing collaborative/content combination / Наявне поєднання сигналів |
| Semantic | Optional TF-IDF + LSA artifacts; explicit fallback / Текстові артефакти або позначений резерв |
| Adaptive | Existing optional mixing policy; default quality fallback / Наявна політика або резерв за якістю |

The catalog facade keeps provider namespaces separate and joins only unique
IMDb/type/year matches. Modern discovery is a separately disclosed heuristic;
metadata never creates fabricated training ratings. Optional MiniLM belongs to
an offline research workflow. [Implemented architecture](docs/architecture-v14.md).

## Quality and measured limits / Якість і вимірювання

388 local tests passed and 4 skipped (Windows, Python 3.11, 2026-12-30; three skips
need the real public pack or optional weights, and one check only applied before the
final v4 run). Linux 3.11/3.12 and Windows 3.11, Ruff,
configured Mypy, pre-commit, audits and CodeQL are checked. Real browser coverage
includes desktop/mobile/tablet, Ukrainian search, filters, rating, Undo, two
visitors, reset, refresh and internet-offline metadata. Basic axe checks do not
certify WCAG; an incomplete ARIA item and manual screen-reader/hardware checks remain.
[Full evidence and conditions](reports/engineering_v14.json).

The current same-fixture cold startup changed **393.87 → 410.73 ms**, warm rerun
**14.99 → 20.47 ms** after framework/accessibility work: a small regression,
not an optimization claim. Original recommendation output hash is unchanged.
Five bounded public-pack service sessions peak around 122 MiB; this is not a
concurrent hosted-load guarantee. Historical v1.3 engineering results remain intact.

Українською: тести перевіряють функціональність і відтворюваність, а не доводять
якість ранжування. Ранній експеримент v1.2 не має перевірених фінальних результатів
([звіт про відновлення](reports/ml_v12.md)); його цифри не використовуються.

## Privacy and licensing / Приватність і ліцензії

Code is [MIT](LICENSE). Data, artwork and provider marks have separate terms:
[MovieLens/provider guide](docs/catalog-providers.md),
[Wikidata CC0 / TVmaze CC BY-SA snapshot](assets/demo/LICENSE.md).
The 30-title fixture is dated and deliberately small; all labels are traceable,
not generated translations.
No API keys, private SQLite files or owner history are included.

Local data stays local. Portfolio preferences live in one visitor session; the
app has no shared writable user store or visitor file import. Enabled posters
send browser network information to TVmaze; they can be disabled. Hosting
isolation was verified with two independent browser contexts on the public demo;
this is not a host security certification. Attribution
was reviewed; complete third-party legal compliance is not claimed.

## Engineering principles / Принципи розробки

- **Honest evaluation.** Key ML claims (Adaptive and Collaborative against Popularity
  on MovieLens 1M, NDCG@10) come from a reproducible run with paired bootstrap
  confidence intervals. After 3 ratings the NDCG@10 advantage of Adaptive over
  Popularity is small and depends on the content snapshot; for Recall@10 no advantage
  is established. The v1.2 result that could not be verified is labelled as
  unverified, and negative findings are documented (for example, collaborative
  filtering alone shows no established improvement over Popularity (Bayesian mean
  rating) for simulated new users).
- **Reproducibility.** The main experiment runs from one command and compares against
  recorded results; ALS hyperparameters live in one config file. Wikipedia text is
  rebuilt from live pages, so text-based results can differ slightly.
- **Licence and data hygiene.** Third-party API terms and dataset licences were
  checked; the TMDB integration was removed, no MovieLens data files are committed,
  and MovieLens user ID lists in the current reports were replaced by counts and hashes.
- **Security and dependencies.** Python 3.11+, pinned direct dependencies (certifi has
  only a minimum version), pip-audit and CodeQL in CI; the one unfixed vulnerability
  that pip-audit reports is covered by a temporary exception documented in the
  [CI workflow](.github/workflows/ci.yml).
- **Quality gates.** Changes are made through branches and pull requests with CI checks:
  tests on Linux and Windows, linting, type checks for selected modules, and browser
  tests with automated accessibility checks when the app changes.
- **Privacy.** The public demo does not save visitor profiles: preferences stay in
  temporary session memory and are reset on page refresh.
- **AI assistance.** Built with the help of an AI coding assistant (Claude Code); goals,
  decisions and release choices are mine.

Українською:

- **Чесна оцінка.** Ключові ML-твердження (Adaptive і Collaborative проти Popularity на
  MovieLens 1M, NDCG@10) підтверджені відтворюваним запуском із парними
  бутстреп-інтервалами довіри. Після 3 оцінок перевага Adaptive над Popularity за
  NDCG@10 мала й залежить від знімка вмісту; за Recall@10 перевагу не встановлено.
  Результат v1.2, який не вдалося перевірити, позначено як непідтверджений, негативні
  висновки задокументовано (наприклад, сама колаборативна фільтрація не має доведеної
  переваги над Popularity (баєсівська середня оцінка) для змодельованих нових
  користувачів).
- **Відтворюваність.** Головний експеримент запускається однією командою і порівнюється
  із записаними результатами; гіперпараметри ALS зібрано в одному конфігу. Тексти
  Вікіпедії завантажуються наново, тому результати, що від них залежать, можуть трохи
  відрізнятися.
- **Ліцензії та дані.** Перевірено умови API і ліцензії датасетів; інтеграцію з TMDB
  прибрано, файли даних MovieLens у git не зберігаються, списки ID користувачів
  MovieLens у поточних звітах замінено на кількість і хеші.
- **Безпека й залежності.** Python 3.11+, закріплені прямі залежності (для certifi
  задано лише мінімальну версію), pip-audit і CodeQL у CI; для єдиної невиправленої
  вразливості, яку показує pip-audit, діє тимчасовий виняток, описаний у
  [конфігурації CI](.github/workflows/ci.yml).
- **Контроль якості.** Зміни проходять через гілки й pull request із перевірками CI:
  тести на Linux і Windows, лінтер, перевірка типів для окремих модулів, а при змінах
  застосунку — браузерні тести з автоматичною перевіркою доступності.
- **Приватність.** Публічне демо не зберігає профілі відвідувачів: уподобання живуть у
  тимчасовій пам'яті сесії та скидаються після оновлення сторінки.
- **ШІ-помічник.** Створено за допомогою ШІ-помічника для програмування (Claude Code);
  цілі, рішення й вибір, що публікувати, мої.

## Roadmap and contribution / Розвиток і внесок

PR [#20](https://github.com/Bandoof/CineMatch/pull/20) →
[#21](https://github.com/Bandoof/CineMatch/pull/21) →
[#22](https://github.com/Bandoof/CineMatch/pull/22) → [#23](https://github.com/Bandoof/CineMatch/pull/23)
are merged. The [Streamlit Community Cloud demo](https://try-cinematch.streamlit.app/)
is deployed; [essential live verification](https://github.com/Bandoof/CineMatch/actions/runs/38079237734)
passed on 2026-10-10. Use `app/portfolio_app.py`
with no private files or secrets; visitor preferences are temporary and session-isolated.
The bounded public ML pack is separate from Git and must be provisioned for ML modes;
the current hosted demo explicitly uses metadata/genre heuristics. The live URL and
verification notes are a documentation revision after the immutable v1.4.0 tag;
application code remains unchanged from that release. Manual accessibility
review and narrated recording remain future work. [Hosting comparison](docs/hosting-v14.md).

Future v2.0 research: a newly registered untouched evaluation, carefully sourced
Ukrainian coverage, calibrated explanations and measured hosted resource limits.
Keep the project local-first; no commercial multiuser rewrite is planned.

Questions, bug reports and contributions: [GitHub issues](https://github.com/Bandoof/CineMatch/issues)
and reviewed PRs.

[Українська локальна інструкція](Почати.md) ·
[Historical/classic guide](docs/classic-guide.md) ·
[v1.3 evidence](docs/release-v13.md) · [Recovery state](docs/progress-v14.md)

### Public ML Integration (v1.5.0 preparation)

The optional portfolio pack now uses only pinned MovieLens latest-small with its usage terms. Collaborative is the portfolio ML default; without a valid pack the metadata demo remains available. Preparation, limitations and the separate hosting approval are documented in [Public ML Integration](docs/public-ml-integration.md). This PR does not activate the public deployment.
