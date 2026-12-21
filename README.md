# Ontario Builder Lookup (unofficial)

Live site: **https://brianhuang822.github.io/hcraontarioViewer/** (the path is case-sensitive)

A static, dependency-free site for looking up Ontario new-home builders. It covers licence status,
Tarion warranty record, convictions, HCRA Notices of Proposal, licence conditions, insolvency and
cancelled condo projects, plus a transparent rating calculated from those numbers. It also offers:

- **People links:** builders that share a principal, director or officer (matched on HCRA's own person
  ID) with a builder that was revoked, refused, suspended, convicted or insolvent, and principals,
  directors or officers with personal convictions. Shown as red flags, **not scored**.
- **Licensed after a linked problem** ("phoenix" pattern): builders first licensed *after* a builder
  sharing their people already had a revocation, refusal, suspension, conviction or insolvency on file.
  Only flagged when the data shows the order; also not scored.
- **Who built this condo?:** search all ~7,900 condo projects HCRA lists, by building, street or city.
- **Watchlist:** follow builders on your device and see what changed (status, rating, red flags) since
  your last visit. Stored in `localStorage` only.
- **History:** licence status, rating, warranty figures, red flags and condo-project statuses, kept
  whenever they change and seeded from the January 2024 snapshot in this repo's git history. Profiles
  show a "Record over time" table, the condo search can list projects with no status change in 2+
  years, and Insights lists the biggest rating moves. Plus an
  [Atom feed](https://brianhuang822.github.io/hcraontarioViewer/feed.xml) of HCRA actions and licence changes.
- **Insights:** rating distribution, red flags, and figures by city.
- **Compare** up to 4 builders (shareable link), **CSV export**, typo-tolerant search, and print-friendly profiles.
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
| `scrape.py` | Fetches the builder list and per-builder/group records from the OBD API. Polite (default 5 req/s, retries with backoff, circuit breaker), resumable, time-boxed, and it only rewrites files whose content changed. |
| `Builder/`, `Umbrella/`, `PDO/` | Raw API responses (as returned, field names and all). `Builder/<id>.json` → `builderPDOs` lists a builder's principals/directors/officers. `PDO/<person id>.json` holds that person's personal charges and convictions. |
| `builders.json` | The full directory list (deduplicated). |
| `fetch_manifest.json` | When each record was last fetched (`Builder/<id>`, `Builder/<id>#pdos` for its people list, `PDO/<person id>`); drives refresh scheduling and the "fetched on" dates in the UI. Each record gets a stable refresh age between half and all of `--max-age-days`, so refreshes spread across weekly runs. |
| `status_history.json` | Licence status of every builder each time it changed, as first observed (seeded from the January 2024 snapshot). |
| `rating_history.json` | Per builder: `[date, rating, homes, conciliations, minor, major, owed, flags]`, added when the figures or red flags change or the rating moves by 0.25+. Written by `process_data.py`; the 2024-01-28 rows were rebuilt from the `16a3f6e` snapshot with today's rating method. |
| `condo_history.json` | Per condo project (`name\|address`): `[status, first seen]`, added when the status changes. |
| `tools/seed_history.py` | Rebuilds the January 2024 rows of both history files from the snapshot in git history (one-off; already run). |
| `recent_actions.json` | HCRA's recent regulatory actions feed. |
| `process_data.py` | Normalises the raw data (the API renamed many fields between 2024 and 2026), rates every entity, appends to the history files and writes `docs/data/`. Before writing, it compares the result with the last published build and stops (exit code 2, nothing written) if a key figure fell sharply. |
| `docs/` | The site: `index.html`, `app.js`, `style.css`, `feed.xml`, `data/index.json` (meta + licensed builders and groups, ~0.25 MB gzipped), `data/index-more.json` (everyone else, loaded in the background), `data/d/NN.json` (64 lazily loaded detail shards), `data/p/NN.json` (people shards), `data/recent.json`, `data/projects.json`, `data/insights.json`. |
| `tests/` | `pytest` suite for normalisation, rating rules, scraper planning, and the Python/JS shard-hash match. |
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

## The rating, briefly

Full write-up on the site under "How ratings work".

1. **Warranty record.** Chargeable conciliations, minor claims and major structural claims (×2 weight)
   per home delivered in the current year and the 10 before it (HCRA labels these "under warranty"),
   each compared with the Ontario average across licensed builders. Small
   samples are pulled toward the average (Gamma–Poisson empirical-Bayes prior worth one average event
   per metric). An average record scores 3.5, and each halving or doubling of the issue rate is ±1.5.
   Most builders beat the average rate, so profiles also rank the rating against similar licensed
   builders (same home type and size band, 50+ homes).
2. **Basis.** A company with under 25 delivered homes that belongs to a larger related-company
   group uses the group's record (labelled "group record"). With no warranty data at all it is
   **Not rated**. No more free 5.0s.
3. **Regulatory adjustments.** Convictions, unresolved charges, licence conditions, pending HCRA
   Notices of Proposal, money owed to Tarion and cancelled condo projects subtract points. Active
   insolvency caps the score at 1.5. Revoked, refused or suspended caps it at 1.0.

People links and personal convictions are shown as red flags but never change the score: a shared
director isn't evidence of anything by itself, and HCRA already weighs officers' and directors' past
conduct when it grants a licence (New Home Construction Licensing Act, 2017, s. 38).

Parameters are constants at the top of `process_data.py` and are published in `docs/data/index.json → meta.params`.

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
  average 30%+, the rated share of licensed builders falls 15+ points or below 50%, or the list date
  goes backwards.
- Either one fails the weekly job, so nothing is committed and the site keeps the last good data.
  GitHub notifies whoever last changed the workflow's schedule, if their Actions notifications are on.
  To publish a real change, run the workflow manually with **force** ticked.
- The site shows a notice when HCRA's list is more than 14 days old.

## Deployment

GitHub Pages serves the `docs/` folder of `main`. The weekly workflow only runs on the default
branch. It pushes with the built-in token and then calls the Pages builds API, because pushes made
with `GITHUB_TOKEN` don't trigger a Pages build by themselves.
