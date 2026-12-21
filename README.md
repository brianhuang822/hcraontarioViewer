# Ontario Builder Lookup (unofficial)

Live site: **https://brianhuang822.github.io/hcraontarioViewer/** (the path is case-sensitive)

A static, dependency-free site for looking up Ontario new-home builders. It covers licence status,
Tarion warranty record, convictions, HCRA Notices of Proposal, licence conditions, insolvency and
cancelled condo projects, plus a transparent rating calculated from those numbers. You can compare up
to 4 builders side by side (with a shareable link), export any filtered list to CSV, and browse HCRA's
recent regulatory actions.

> Not affiliated with or endorsed by the Home Construction Regulatory Authority (HCRA) or Tarion.
> All data comes from the [HCRA Ontario Builder Directory](https://obd.hcraontario.ca/), whose terms
> allow personal, non-commercial reuse when HCRA is named as the source and the copy is not
> presented as official. Keep it that way: no ads, no paywall, no "HCRA rating" wording.

## How it fits together

| Piece | What it does |
|---|---|
| `scrape.py` | Fetches the builder list and per-builder/group records from the OBD API. Polite (default 5 req/s, retries with backoff, circuit breaker), resumable, time-boxed, and it only rewrites files whose content changed. |
| `Builder/`, `Umbrella/`, `PDO/` | Raw API responses (as returned, field names and all). `PDO/` is the 2024 director/officer cache; the new scraper doesn't add to it. |
| `builders.json` | The full directory list (deduplicated). |
| `fetch_manifest.json` | When each record was last fetched; drives refresh scheduling and the "fetched on" dates in the UI. |
| `recent_actions.json` | HCRA's recent regulatory actions feed. |
| `process_data.py` | Normalises the raw data (the API renamed many fields between 2024 and 2026), rates every entity and writes `docs/data/`. |
| `docs/` | The site: `index.html`, `app.js`, `style.css`, `data/index.json` (all rows, ~1.2 MB gzipped), `data/d/NN.json` (64 lazily loaded detail shards), `data/recent.json`. |
| `tests/` | `pytest` suite for normalisation, rating rules, scraper planning, and the Python/JS shard-hash match. |
| `.github/workflows/refresh-data.yml` | Weekly scheduled refresh → rebuild → test → commit → request a Pages build. |

## Running it locally

```bash
python scrape.py                 # builder list + licensed/new/changed builders + groups (~2 h for a full pass)
python scrape.py --dry-run       # show what would be fetched
python scrape.py --scope all     # also refresh long-inactive builders (much longer)
python process_data.py           # rebuild docs/data
python -m pytest -q tests
cd docs && python -m http.server 8000   # open http://localhost:8000
```

No third-party packages are needed except `pytest` for the tests.

## The rating, briefly

Full write-up on the site under "How ratings work".

1. **Warranty record.** Chargeable conciliations, minor claims and major structural claims (×2 weight)
   per home under warranty, each compared with the Ontario average across licensed builders. Small
   samples are pulled toward the average (Gamma–Poisson empirical-Bayes prior worth one average event
   per metric). An average record scores 3.5, and each halving or doubling of the issue rate is ±1.5.
2. **Basis.** A company with under 25 homes under warranty that belongs to a larger related-company
   group uses the group's record (labelled "group record"). With no warranty data at all it is
   **Not rated**. No more free 5.0s.
3. **Regulatory adjustments.** Convictions, unresolved charges, licence conditions, pending HCRA
   Notices of Proposal, money owed to Tarion and cancelled condo projects subtract points. Active
   insolvency caps the score at 1.5. Revoked, refused or suspended caps it at 1.0.

Parameters are constants at the top of `process_data.py` and are published in `docs/data/index.json → meta.params`.

## Deployment

GitHub Pages serves the `docs/` folder of `main`. The weekly workflow only runs on the default
branch. It pushes with the built-in token and then calls the Pages builds API, because pushes made
with `GITHUB_TOKEN` don't trigger a Pages build by themselves.
