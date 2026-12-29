# Ontario Builder Lookup (unofficial)

Live site: **https://brianhuang822.github.io/hcraontarioViewer/** (the path is case-sensitive)

A static, dependency-free site for looking up Ontario new-home builders. It covers licence status,
Tarion warranty record, convictions, HCRA Notices of Proposal, licence conditions, insolvency and
cancelled condo projects, plus a transparent 1 to 5 score worked out from the warranty record. It also offers:

- **One search** for builders and projects. Builders that aren't licensed now are listed too, below the licensed ones.
- **A verdict first:** each profile opens with what to do (stop, check, or no warning found), and the details stay folded.
- **A score that doesn't claim too much:** a whole number from 1 to 5 from the builder's own homes, only with enough of them, next to
  a plain count for builders about that size. `tools/backtest.py` shows what each number meant in past years.
- **Licence and money warnings:** a separate level (none, warning, serious) next to the score, never in it.
- **Freehold/condo filter**, a badge for Tarion's **Homeowners' Choice Awards**, and **Check reviews** links
  that open a search on Google Maps, HomeStars and BBB (nothing is fetched or stored: their terms don't allow it).
- **Deposit protection:** a calculator and guide to how much of a new-home deposit Tarion or the Condominium
  Act protects, with sign-up and claim deadlines. Nothing typed into it leaves the browser.
- **People links:** builders that share a principal, director or officer (matched on HCRA's own person
  ID) with a builder that was revoked, refused, suspended, convicted or insolvent, and principals,
  directors or officers with personal convictions.
- **Licensed after a linked problem** ("phoenix" pattern): builders first licensed *after* a builder
  sharing their people already had a revocation, refusal, suspension, conviction or insolvency on file.
  Only shown when the data shows the order.
- **Who built this condo?:** search all ~7,900 condo projects HCRA lists, by building, street or city.
- **Watchlist:** follow builders on your device and see what changed (status, score, warnings) since
  your last visit. Stored in `localStorage` only.
- **History:** licence status, score, warranty figures, warnings and condo-project statuses, kept
  whenever they change and seeded from the January 2024 snapshot in this repo's git history. Profiles
  show a "Record over time" table, the condo search can list projects with no status change in 2+
  years, and Insights lists the biggest changes over two years. Plus an
  [Atom feed](https://brianhuang822.github.io/hcraontarioViewer/feed.xml) of HCRA actions and licence changes.
- **Year by year:** homes delivered and problems per calendar year on each profile.
- **Insights:** score distribution, warnings, and figures by city.
- **Compare** up to 4 builders (shareable link), **CSV export**, typo-tolerant search, and print-friendly profiles.
- **Report a mistake:** every builder and project page links to a [public form](.github/ISSUE_TEMPLATE/mistake.yml) on GitHub with the page filled in.
- **Fast first load:** licensed builders and groups (~0.25 MB gzipped) load first and the other ~38,600
  entries follow in the background.
- **Safeguards:** a refresh whose numbers drop sharply isn't published, and the site says how old its
  data is if the weekly refresh stops.

> Not affiliated with or endorsed by the Home Construction Regulatory Authority (HCRA) or Tarion.
> All data comes from the [HCRA Ontario Builder Directory](https://obd.hcraontario.ca/), whose terms
> allow personal, non-commercial reuse when HCRA is named as the source and the copy is not
> presented as official. Keep it that way: no ads, no paywall, no "HCRA rating" wording.

## How it fits together

| Piece | What it does |
|---|---|
| `scrape.py` | Fetches the builder list and per-builder/group records from the OBD API. Polite (default 5 req/s, retries with backoff, circuit breaker), resumable, time-boxed, and it only rewrites files whose content changed. An unlicensed builder with an unfinished condo project is refreshed as often as a licensed one. Of the others, those with homes, claims or projects come first. |
| `Builder/`, `Umbrella/`, `PDO/` | Raw API responses (as returned, field names and all). `Builder/<id>.json` → `builderPDOs` lists a builder's principals/directors/officers. `PDO/<person id>.json` holds that person's personal charges and convictions. |
| `builders.json` | The full directory list (deduplicated). |
| `fetch_manifest.json` | When each record was last fetched (`Builder/<id>`, `Builder/<id>#pdos` for its people list, `PDO/<person id>`); drives refresh scheduling and the "fetched on" dates in the UI. Each record gets a stable refresh age between half and all of `--max-age-days`, so refreshes spread across weekly runs. |
| `status_history.json` | Licence status of every builder each time it changed, as first observed (seeded from the January 2024 snapshot). |
| `rating_history.json` | Per builder: `[date, score, homes, conciliations, minor, major, owed, flags]`, added when the figures, the warnings or the score change. Written by `process_data.py`; the 2024-01-28 rows were rebuilt from the `16a3f6e` snapshot. Rows before `RATING_METHOD_SINCE` used earlier scoring methods. |
| `condo_history.json` | Per condo project (`name\|address`): `[status, first seen]`, added when the status changes. |
| `tools/seed_history.py` | Rebuilds the January 2024 rows of both history files from the snapshot in git history (one-off; already run). |
| `yearly.json` | Homes and claims by calendar year for every builder and group with a record: `[fetched, {year: [freehold, condo, conciliations, minor, major, minor $, major $]}]`. Refetched only when a record's totals stop matching it. **HCRA drops its oldest year each January; this file keeps it**, so don't rebuild it from scratch. |
| `older_years.json` | `{id: [homes, conciliations, minor, major]}` for 2014–2015 together, which HCRA no longer shows. Made once by `tools/recover_older_years.py`: totals in the January 2024 snapshot minus the years in `yearly.json`. Used in the score. |
| `builder_pages.py` → `builder_pages.json` | The "Communities" or "Projects" page on each licensed builder's own site, the communities in its menu, and the page of each active HCRA condo project it names: `{site: [checked, link, its name there, failures in a row, [[community, link], ...], {project: link}]}`. Reads `robots.txt` and one or two pages per site, about once a month. A site that sends a bot check instead of its page keeps its last links. |
| `toronto_orders.py` → `toronto_orders.json` | City of Toronto building orders at new buildings, from the city's open data (Open Government Licence – Toronto), refreshed weekly. Shown on condo projects, not in the score. It also holds how far each Toronto project's address has got at the city: planning file, permit applied for, partial permit, permit issued. |
| `project_reports.py` → `project_reports.json` | Projects reported cancelled, turned into rentals, insolvent, on hold or late, from [GTA Pre-Con Watch](https://gtapreconwatch.ca/data) (CC BY-NC 4.0: credit it, no commercial use), refreshed weekly. |
| `project_places.py` → `project_places.json` | Where active and reported projects are, for the map, and communities whose page gives an address or a pin. Each address is looked up once in Natural Resources Canada's geolocation service (Open Government Licence – Canada). A result only counts if its street matches, kind of street included, and it lies in the project's municipality, or next to it if the street isn't found there. Thornhill is in two cities, so each address there is looked up in both (`SPLIT`, `BORDER`, `BY_HAND`). A pin only counts near the community's town and away from its builder's registered office. |
| `project_nearby.py` → `project_nearby.json` | What's near each project whose place is known exactly: the nearest railway tracks within 1 km (Ontario Railway Network, Open Government Licence – Ontario, asked once a year per place) and, in Toronto, housing developments 150–500 m away that aren't built (Open Government Licence – Toronto, weekly). The city's list also names applicants and their phone numbers; those fields are never requested. |
| `tools/transit_stations.py` → `transit_stations.json` | GO, UP Express, subway and light rail stations: open, being built or tested, planned, or on hold. **Edit the statuses in the tool and rerun it by hand when a station opens or a project changes** (then update `CHECKED`); nothing refreshes it. Next to watch: Ottawa's Line 1 east extension, Grimsby GO, Hazel McCallion Line. Sources: Metrolinx's Future Transit Network and City of Ottawa open data. |
| `town_facts.py` → `town_facts.json` | Property tax rate, average bill and yearly rise, population, household income, long commutes and crime index of 413 towns, about once a month. Tax comes from the returns towns file with the province (Financial Information Return, Open Government Licence – Ontario): residential taxes ÷ assessed value, and taxes on all homes ÷ homes. Each town's latest return counts, up to three years back, and it's compared with towns of 10,000 people or more **in the same year**. The rest is from Statistics Canada. The 2026 census replaces the income figures in July 2027 and the commuting ones in December 2027: update `CENSUS`, its codes, and the wording in `project_pages.py`. |
| `link_check.py` → `link_check.json` | Links that don't work: builders' websites, their pages and projects, news about projects, and the site's own text. Each is opened about once a month, one that failed weekly for the first month: `{link: [checked, "", "down" or "sold", failures in a row, address that works instead]}`. A link is down after two failed runs, and sold as soon as its address is for sale or shows gambling. `mend()` in `process_data.py` leaves those out. Reads `robots.txt`; a site that refuses robots is taken to work. |
| `project_types.py` → `project_types.json` | What each project's homes are: apartments, townhouses, semis or detached. HCRA only says "condo", so this uses new-home permits (Toronto, Hamilton, Kitchener, Cambridge; each city's open data licence asks for or allows a credit, given on the site), the project's name, the wording of its page on the builder's site, and size: over 150 homes counts as "probably apartments". Projects with none of these show no type. Each run prints how many it could tell. The same read of a community's page finds its town and, where given, its address or map pin (`community_places.py` has the rules). |
| `project_pages.py` → `docs/project/`, `docs/builder/`, `docs/towns/`, `docs/sitemap.xml` | Plain HTML pages that search engines can read: about 3,400 projects, 4,500 builders and one that compares towns. `process_data.py` calls it. Only pages whose facts changed are rewritten. |
| `recent_actions.json` | HCRA's recent regulatory actions feed. |
| `process_data.py` | Normalises the raw data (the API renamed many fields between 2024 and 2026), rates every entity, appends to the history files and writes `docs/data/`. Before writing, it compares the result with the last published build and stops (exit code 2, nothing written) if a key figure fell sharply. A project HCRA lists as pending or in progress whose builder's licence ended over 10 years ago is shown as an old record, not as active (`never_closed()` in `project_pages.py`). |
| `rating_model.py` | The statistical part of the score (standard library only). |
| `awards.json` | Tarion Homeowners' Choice Award winners and finalists, matched to HCRA ids by hand. **Edit it yourself when Tarion announces new ones** (each spring); nothing refreshes it. |
| `tools/check_signals.py` | Tests the warnings and the award badge against what happened next, using the January 2024 snapshot in git history. |
| `tools/fit_rating.py` | Works out the model's settings (`PARAMS`) from what happened after past years. Rerun about once a year. |
| `tools/backtest.py` | Scores builders on data up to past years and checks what happened next. Prints the figures quoted on the site. |
| `docs/deposit.js` | The deposit protection rules (limits, dates, sign-up deadline). **Recheck by hand when Regulation 892 or the Condominium Act changes**, along with the wording in the `view-deposits` section of `index.html`, then update `checked`. Next known date: January 1, 2028 (freehold cooling-off right). |
| `docs/` | The site: `index.html`, `app.js`, `style.css`, `page.js` (adds the data's date to the plain pages), `vendor/` (Leaflet 1.9.4 for the map, BSD-2-Clause), `feed.xml`, `data/index.json` (meta + licensed builders and groups, ~0.25 MB gzipped), `data/index-more.json` (everyone else, loaded in the background), `data/d/NN.json` (64 lazily loaded detail shards), `data/p/NN.json` (people shards), `data/recent.json`, `data/projects.json`, `data/insights.json`. |
| `tests/` | `pytest` suite for normalisation, scoring rules, scraper planning, and the Python/JS shard-hash match. |
| `.github/workflows/refresh-data.yml` | Weekly scheduled refresh → rebuild → test → commit → request a Pages build. |

## Running it locally

```bash
python scrape.py                 # builder list + licensed/new/changed builders + groups + licensed builders' people
python scrape.py --no-people     # skip the personal-conviction pass
python scrape.py --dry-run       # show what would be fetched
python scrape.py --scope all     # refresh every stale record now, inactive ones included (much longer)
python scrape.py --inactive-per-run 0   # skip the weekly batch of inactive builders
python process_data.py           # rebuild docs/data (and append to the history files)
python process_data.py --force   # publish even if the data checks fail (only if the drop is real)
python -m pytest -q tests
cd docs && python -m http.server 8000   # open http://localhost:8000
```

No third-party packages are needed except `pytest` for the tests.

## The score, briefly

Full write-up on the site under "How it works".

1. **The score** (`rating_model.py`) is a whole number from 1 to 5: a builder's rank among ~1,200 independent licensed
   builders, where a group of related companies counts once. The best eighth get 5, the worst eighth 1, a quarter each
   2, 3 and 4. What gets ranked is an estimated rate of problems per home: chargeable conciliations, minor claims and
   major structural claims (×2). A conciliation and a claim in the same year count once, because Tarion often pays a claim
   for what a conciliation found.
   - Each year's problems are compared with the homes likely to show problems that year (they surface
     1–2 years after delivery) at that year's Ontario rate. The worst 1% is left out of that rate, so one
     collapse doesn't lift everyone else.
   - A year's weight halves every 3 years.
   - Short records are pulled toward Ontario's average (Gamma–Poisson empirical Bayes). Long records count less and less
     per home, because builders change. The settings are the ones that best predicted the next two years
     (`tools/fit_rating.py`).
   - Homes and problems from 2014 on count, including years HCRA has dropped (`yearly.json`, `older_years.json`).
     The counts shown on profiles stay HCRA's own 11 years.
   - A number only changes once the score is 0.1 past the cut, so builders at the edge don't flip each week. The last number
     comes from the published `docs/data`, so a rebuild on the same files gives the same result.
   - **Not in the score, on purpose:** decimals (less than a quarter point between two middling builders was a coin flip), company
     size, years in business (no link with later warranty problems; shown as a fact, and used to order builders with the same
     score), related companies' records, home type.
   - `tools/backtest.py` prints the figures quoted on the site: what later happened to builders with each number, and what the
     whole numbers cost in accuracy (0.61 against 0.64 with decimals).
   - Based on [George et al. on Medicare's Hospital Compare](https://arxiv.org/abs/1510.00842),
     Christiansen & Morris (1997), [Marshall & Spiegelhalter (1998)](https://pmc.ncbi.nlm.nih.gov/articles/PMC28567/) and
     [Pinquet et al. (2001)](https://ideas.repec.org/a/cup/astinb/v31y2001i02p337-348_00.html).
2. **Whose homes.** Only its own, and at least 25 from before this year. A company with fewer has no score: its group's is shown
   next to it, labelled as the group's. With too few homes in the whole group there is only the count. Next to every score is a plain
   comparison (`same_size`): the problems of the middle independent builder with half to double the homes and the same home type.
3. **Warnings are separate.** Barred status, HCRA Notices of Proposal, insolvency, recent convictions and large
   debts to Tarion are *serious*. Smaller debts, older convictions, open charges, licence conditions, cancelled
   condo projects and people links are a *warning*. None of them changes the score. As a set they didn't make its
   forecast of warranty problems more accurate, but some come before a lost licence or insolvency
   (`tools/check_signals.py`, `warnings_for` in `process_data.py`).

A shared director isn't evidence of anything by itself, and HCRA already weighs officers' and directors'
past conduct when it grants a licence (New Home Construction Licensing Act, 2017, s. 38).

Parameters are constants at the top of `rating_model.py` and `process_data.py` and are published in `docs/data/index.json → meta.params`.

## Privacy

People data is limited to what HCRA publishes on builder profiles (name, role) and HCRA's personal
conviction records. Contact details (`PDO_CONTACT_INFO`) and sales contacts are dropped, and the site has
no search by person name. A person appears only in the context of a builder's profile.

## Safeguards

- `scrape.py` won't save a builder list with 10% fewer entries or 20% fewer licensed builders than the
  saved one (`--allow-shrink` overrides). An empty "recent actions" response doesn't wipe the saved
  list, and an empty summary for a record that had one is treated as a failed fetch.
- `process_data.py` refuses to publish if, compared with the live `docs/data/index.json`, the
  entity count falls 10%+, licensed builders, condo projects or people 20%+, homes in the Ontario
  count 30%+, the share of licensed builders with a warranty record falls 15+ points or below 50%, or the list date
  goes backwards.
- Either one fails the weekly job, so nothing is committed and the site keeps the last good data.
  GitHub notifies whoever last changed the workflow's schedule, if their Actions notifications are on.
  To publish a real change, run the workflow manually with **force** ticked.
- The site shows a notice when HCRA's list is more than 14 days old.

## Deployment

GitHub Pages serves the `docs/` folder of `main`. The weekly workflow only runs on the default
branch. It pushes with the built-in token and then calls the Pages builds API, because pushes made
with `GITHUB_TOKEN` don't trigger a Pages build by themselves.
