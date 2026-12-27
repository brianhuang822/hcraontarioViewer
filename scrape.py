#!/usr/bin/env python3
"""Refresh the local cache of HCRA Ontario Builder Directory (OBD) data.

Polite, bounded and resumable replacement for the old infinite-loop scraper.

    python scrape.py                      # refresh the builder list + priority entities
    python scrape.py --scope all          # every entity older than --max-age-days
    python scrape.py --time-budget 300    # stop cleanly after 300 minutes (CI)
    python scrape.py --dry-run            # show what would be fetched

Each run also refreshes a capped batch of inactive builders (expired, revoked, ...), oldest
first, so their records stay current without one huge run (--inactive-per-run).

Safeguards: a builder list much smaller than the last one is not saved (--allow-shrink to
override), an empty "recent actions" response doesn't wipe the saved one, and an empty
summary for a record that had one counts as a failed fetch, so the old data is kept.

Raw responses are stored as returned by the API (field names and all) in
Builder/<id>.json, Umbrella/<id>.json and PDO/<person id>.json (personal
convictions of a builder's principals, directors and officers);
process_data.py normalises them.
A file is only rewritten when its content changes, so git diffs stay meaningful.
Fetch dates live in fetch_manifest.json so the UI can show how fresh each record is.

Year-by-year homes and claims (yearly.json, compact) are fetched for every builder and group
with homes or claims, then again only when the record's totals no longer match them.
HCRA drops its oldest year each January. yearly.json keeps it, because nothing else has it and the score uses it.
"""

import argparse
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

BASE_URL = "https://obd.hcraontario.ca/api/"
USER_AGENT = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
ROOT = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(ROOT, "fetch_manifest.json")
BUILDERS_LIST = os.path.join(ROOT, "builders.json")
RECENT_ACTIONS = os.path.join(ROOT, "recent_actions.json")
STATUS_HISTORY = os.path.join(ROOT, "status_history.json")
YEARLY = os.path.join(ROOT, "yearly.json")
# Date of the original bulk download; used for cache files that predate the manifest.
LEGACY_FETCH_DATE = "2024-01-28"

# cache key -> API path. Keys match the names used by the original scraper.
BUILDER_ENDPOINTS = {
    "builderSummary": "buildersummary",
    "builderConvictions": "builderConvictions",
    "builderConditions": "builderConditions",
    "builderNOPs": "builderNOPs",
    "builderCondoProjects": "builderCondoProjects",
    "builderInsolvency": "builderInsolvency",
    "builderPDOs": "builderPDOs",
}
UMBRELLA_ENDPOINTS = {
    "umbrellaSummary": "umbrellaSummary",
    "umbrellaMembers": "umbrellamembers",
    "umbrellaCondoProjects": "umbrellacondoprojects",
}
UNLICENSED_ENDPOINTS = {"unlicensedSummary": "unlicensedsummary"}
PERSON_ENDPOINT = "pdoConvictions"
YEARLY_ENDPOINTS = {"Builder": "builderProperties", "Umbrella": "umbrellaproperties"}
# Columns of a yearly.json row (trailing zeros dropped), and how to total them to match a summary.
YEARLY_FIELDS = ("Freehold_Posessions", "Condo_Unit_Posessions", "Chargeable_Conciliation", "#_of_Claims_Minor",
                 "#_of_Claims_Major", "Dollers_paid_in_Claims_Minor", "Dollers_paid_in_Claims_Major")
YEARLY_CHECKS = (("SUMM_TOTAL", (0, 1)), ("SUMM_CC", (2,)), ("SUMM_MINOR", (3,)), ("SUMM_MAJOR", (4,)))
WINDOW_YEARS = 10      # HCRA's figures cover the calendar year of the fetch and the 10 before it
PDO_KEY = "builderPDOs"
# Roles that tie a person to how a builder is run. Sales contacts are excluded.
CONTROL_ROLES = {"Principal", "Director", "Officer"}
# Statuses where we want the builder's people even if it isn't licensed, so links to it can be shown.
PROBLEM_STATUSES = {"Revoked", "Refused", "Suspended", "Cancelled", "NULL/TarionConviction"}

UMBRELLA = "NULL/UMBRELLA"
TARION_CONVICTION = "NULL/TarionConviction"
INACTIVE_UNCHANGING = {"Expired", "Revoked", "Refused", "Cancelled", "Resigned"}
# The list is refused if it shrinks below these shares of the last saved one.
LIST_MIN_RATIO = 0.9
LICENSED_MIN_RATIO = 0.8
SUMMARY_KEYS = ("builderSummary", "umbrellaSummary")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_licensed(status):
    return bool(status) and status.startswith("Licensed")


def stagger_days(key, max_age_days):
    """Per-entity refresh age between max/2 and max, stable for a key.

    Without this, everything fetched on the same day comes due on the same day,
    so one weekly run would carry the whole refresh. Different ages make the
    load drift apart over successive cycles.
    """
    frac = (zlib.crc32(key.encode("utf-8")) % 1000) / 1000.0
    return max_age_days * (0.5 + 0.5 * frac)


def is_stale(last, key, max_age_days, now=None):
    if not last:
        return True
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=stagger_days(key, max_age_days))).strftime("%Y-%m-%dT%H:%M:%SZ")
    return last < cutoff


class RateLimiter:
    """Global token bucket shared by all worker threads."""

    def __init__(self, rps):
        self.interval = 1.0 / rps
        self.lock = threading.Lock()
        self.next_at = time.monotonic()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next_at)
            self.next_at = at + self.interval
        delay = at - time.monotonic()
        if delay > 0:
            time.sleep(delay)


class CircuitOpen(Exception):
    pass


class Client:
    def __init__(self, rps, retries=4, timeout=60, max_consecutive_failures=25):
        self.limiter = RateLimiter(rps)
        self.retries = retries
        self.timeout = timeout
        self.max_failures = max_consecutive_failures
        self.failures = 0
        self.lock = threading.Lock()
        self.calls = 0

    def get(self, path, params=None):
        if self.failures >= self.max_failures:
            raise CircuitOpen(f"{self.failures} consecutive failures; stopping")
        url = BASE_URL + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        last_err = None
        for attempt in range(self.retries + 1):
            self.limiter.wait()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read()
                data = json.loads(body.decode("utf-8"))
                with self.lock:
                    self.calls += 1
                    self.failures = 0
                return data
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (400, 404):
                    break  # not retryable
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
                last_err = e
            # exponential backoff with jitter: 2, 4, 8, 16 s (+/- 25%)
            time.sleep((2 ** (attempt + 1)) * random.uniform(0.75, 1.25))
        with self.lock:
            self.failures += 1
        raise RuntimeError(f"GET {url} failed: {last_err}")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def write_json_by_line_if_changed(path, data):
    """A dict as JSON with one key per line, so git diffs show which entries changed."""
    text = "{\n" + ",\n".join(json.dumps(k) + ":" + json.dumps(v, separators=(",", ":"), ensure_ascii=False)
                                for k, v in sorted(data.items())) + "\n}\n"
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)
    return True


def list_problems(new_rows, old_rows):
    """Reasons to distrust a freshly fetched builder list, compared with the saved one."""
    if not old_rows:
        return []
    out = []
    if len(new_rows) < len(old_rows) * LIST_MIN_RATIO:
        out.append(f"{len(new_rows)} entities vs {len(old_rows)} last time")
    lic_new = sum(1 for r in new_rows if is_licensed(r.get("LICENSESTATUS") or ""))
    lic_old = sum(1 for r in old_rows if is_licensed(r.get("LICENSESTATUS") or ""))
    if lic_old and lic_new < lic_old * LICENSED_MIN_RATIO:
        out.append(f"{lic_new} licensed vs {lic_old} last time")
    return out


def write_json_if_changed(path, data, indent=4):
    """Atomic write; skip when unchanged. Returns True if the file changed."""
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    if indent is None:
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return True


def dedupe_builder_list(rows):
    """The API returns a few IDs twice (alternate names). Keep one row per (kind, id)."""
    def rank(r):
        st = r.get("LICENSESTATUS") or ""
        return 0 if is_licensed(st) else 1 if st not in (TARION_CONVICTION, "") else 2

    out, by_key = [], {}
    for r in rows:
        key = r.get("ACCOUNTNUMBER")
        if not key:
            continue
        if key not in by_key:
            by_key[key] = r
            out.append(r)
            continue
        kept = by_key[key]
        names = set(kept.get("AKA") or [])
        if r.get("NAME") and r["NAME"] != kept.get("NAME"):
            names.add(r["NAME"])
        if rank(r) < rank(kept):
            r = dict(r)
            names.discard(r.get("NAME"))
            if kept.get("NAME"):
                names.add(kept["NAME"])
            out[out.index(kept)] = r
            by_key[key] = r
            kept = r
        if names:
            kept["AKA"] = sorted(names)
    return out


def update_status_history(history, rows, seen_on):
    """Append licence-status changes to history: {id: [[status, first seen], ...]}.

    Dates are when this project first saw the status in HCRA's list, not when HCRA
    changed it; the previous entry's date bounds when the change happened.
    Returns the number of entities whose status changed.
    """
    changed = 0
    for r in rows:
        bid = r.get("ACCOUNTNUMBER")
        status = r.get("LICENSESTATUS") or ""
        if not bid or not status:
            continue
        hist = history.setdefault(bid, [])
        if not hist:
            hist.append([status, seen_on])
        elif hist[-1][0] != status:
            hist.append([status, seen_on])
            changed += 1
    return changed


def cached_info(entity_path):
    """(cached licence status, set of endpoint keys that held data, set of keys present, shown_for()) for a cache file."""
    data = read_json(entity_path, {}) or {}
    if not isinstance(data, dict):
        return None, set(), set(), 0
    summ = data.get("builderSummary") or []
    status = summ[0].get("LICENCE_STATUS") if summ and isinstance(summ[0], dict) else None
    return status, {k for k, v in data.items() if v}, set(data), shown_for(data)


def shown_for(data):
    """How much a cached record matters to buyers: 2 if it has a condo project that isn't finished, 1 if it has homes, claims or
    projects, 0 if there's nothing to show."""
    def rows(key):
        return [{k.replace(" ", "_").upper(): v for k, v in r.items()} for r in data.get(key) or [] if isinstance(r, dict)]
    projects = rows("builderCondoProjects")
    if any(str(p.get("PROJECT_STATUS") or "").startswith(("Pending", "In Progress")) for p in projects):
        return 2
    return int(bool(projects) or any(to_number(s.get(k)) for s in rows("builderSummary")[:1] for k in ("SUMM_TOTAL", "SUMM_CC", "SUMM_MINOR", "SUMM_MAJOR")))


def plan_entities(builders, manifest, scope, max_age_days, now=None, inactive_max_age_days=None, inactive_cap=0):
    """Return a list of (priority, kind, id, folder, endpoints, stamp_keys) to fetch.

    stamp_keys are the manifest keys to set to the fetch time once the job succeeds:
    "<Folder>/<id>" for the record itself and "<Folder>/<id>#pdos" for its people list,
    which is tracked separately so people can be refreshed without refetching everything.

    With scope "priority", inactive builders already cached (priority 4) are refreshed once
    older than inactive_max_age_days, at most inactive_cap per run: those with something to show
    first, then the oldest. One with an unfinished condo project is refreshed as often as a licensed one.
    """
    jobs, backlog = [], []
    for b in builders:
        bid = b["ACCOUNTNUMBER"]
        status = b.get("LICENSESTATUS") or ""
        if status == UMBRELLA:
            kind, folder = "umbrella", "Umbrella"
        else:
            kind, folder = "builder", "Builder"
        path = os.path.join(ROOT, folder, f"{bid}.json")
        key = f"{folder}/{bid}"
        exists = os.path.exists(path)
        last = manifest.get(key) or (LEGACY_FETCH_DATE if exists else None)

        changed, had_data, present, shown = False, set(), set(), 0
        if kind == "builder" and exists:
            prev, had_data, present, shown = cached_info(path)
            changed = prev is not None and prev != status and status != TARION_CONVICTION
        inactive = (kind == "builder" and exists and not changed and not is_licensed(status)
                    and status != TARION_CONVICTION and shown < 2)
        age = inactive_max_age_days if (inactive and scope == "priority" and inactive_max_age_days) else max_age_days
        main_due = changed or is_stale(last, key, age, now)

        # People (principals, directors, officers): wanted for licensed builders, so their
        # links can be checked, and for builders with a serious record, so links *to* them
        # can be found. Inactive builders keep what was cached.
        pdo_key = key + "#pdos"
        pdo_last = manifest.get(pdo_key) or (LEGACY_FETCH_DATE if PDO_KEY in present else None)
        wants_pdos = kind == "builder" and (is_licensed(status) or status in PROBLEM_STATUSES or changed
                                             or not exists)
        pdo_due = wants_pdos and (
            pdo_last is None or changed or (is_licensed(status) and is_stale(pdo_last, pdo_key, max_age_days, now)))

        if not main_due and not pdo_due:
            continue

        if kind == "umbrella":
            prio = 1
            endpoints = list(UMBRELLA_ENDPOINTS)
        elif status == TARION_CONVICTION:
            prio = 3
            endpoints = list(UNLICENSED_ENDPOINTS)
        elif is_licensed(status):
            prio = 0
            endpoints = ["builderSummary", "builderConvictions", "builderNOPs", "builderCondoProjects"]
            if "Condition" in status or "NOP" in status:
                endpoints.append("builderConditions")
        else:
            prio = 2 if (last is None or changed or shown == 2) else 4
            endpoints = ["builderSummary", "builderConvictions", "builderNOPs"]
        if kind == "builder":
            # Re-check anything that previously held data so stale records don't linger.
            for k in ("builderConditions", "builderConvictions", "builderCondoProjects", "builderInsolvency"):
                if k in had_data and k not in endpoints:
                    endpoints.append(k)
            if b.get("INSOLVENCY_INDICATOR") == "true" and "builderInsolvency" not in endpoints:
                endpoints.append("builderInsolvency")

        stamps = []
        if main_due:
            stamps.append(key)
        else:
            endpoints, prio = [], min(prio, 2)   # people-only refresh of an otherwise fresh record
        if pdo_due:
            endpoints.append(PDO_KEY)
            stamps.append(pdo_key)

        job = (prio, kind, bid, folder, endpoints, stamps)
        if scope == "priority" and prio == 4 and not pdo_due:
            # Unchanged, inactive, already cached: lower value for buyers, so a few per run.
            backlog.append((not shown, last or "", job))
            continue
        jobs.append(job)
    backlog.sort(key=lambda x: (x[0], x[1], x[2][2]))
    jobs += [job for *_, job in backlog[:max(0, inactive_cap)]]
    jobs.sort(key=lambda j: (j[0], j[2]))
    return jobs


def plan_people(builders, manifest, max_age_days, now=None):
    """Person IDs whose personal-conviction record should be (re)fetched.

    Covers the principals, directors and officers of licensed builders: a conviction
    against one of them is a red flag for the builder a buyer is looking at.
    """
    wanted = set()
    for b in builders:
        if not is_licensed(b.get("LICENSESTATUS") or ""):
            continue
        data = read_json(os.path.join(ROOT, "Builder", f"{b['ACCOUNTNUMBER']}.json"), {}) or {}
        for p in (data.get(PDO_KEY) or []) if isinstance(data, dict) else []:
            role = p.get("Relationship_Type") or p.get("Relationship Type")
            pid = str(p.get("TOUNIQUENUMBER") or "").strip()
            if pid.isdigit() and role in CONTROL_ROLES:
                wanted.add(pid)
    due = []
    for pid in sorted(wanted):
        key = f"PDO/{pid}"
        last = manifest.get(key) or (LEGACY_FETCH_DATE if os.path.exists(os.path.join(ROOT, "PDO", f"{pid}.json")) else None)
        if is_stale(last, key, max_age_days, now):
            due.append(pid)
    return due


def fetch_person(client, pid):
    data = client.get(PERSON_ENDPOINT, {"id": pid})
    if not isinstance(data, list):
        raise RuntimeError(f"{PERSON_ENDPOINT} {pid}: unexpected {type(data).__name__}")
    return write_json_if_changed(os.path.join(ROOT, "PDO", f"{pid}.json"), data)


def fetch_entity(client, kind, bid, folder, endpoints):
    path = os.path.join(ROOT, folder, f"{bid}.json")
    existing = read_json(path, {}) or {}
    if not isinstance(existing, dict):
        existing = {}
    result = dict(existing)
    for key in endpoints:
        api = {**BUILDER_ENDPOINTS, **UMBRELLA_ENDPOINTS, **UNLICENSED_ENDPOINTS}[key]
        data = client.get(api, {"id": bid})
        if key in SUMMARY_KEYS and not data and existing.get(key):
            # A record doesn't lose its summary; treat it as a glitch and keep what we had.
            raise RuntimeError(f"{api} {bid}: empty summary where one was cached")
        result[key] = data
    changed = write_json_if_changed(path, result)
    return changed


def to_number(v):
    try:
        return float(str(v if v is not None else 0).replace(",", "") or 0)
    except ValueError:
        return 0.0


def compact_yearly(rows):
    """{"2019": [freehold, condo, conciliations, minor, major, minor $, major $]} from a yearly response.

    HCRA sometimes splits a year over several rows; they are added up. Year 9999 is its total row."""
    out = {}
    for r in rows:
        y = str(r.get("FOR_CALENDAR_YEAR") or "")
        if not y.isdigit() or y == "9999":
            continue
        vals = [to_number(r.get(k)) for k in YEARLY_FIELDS]
        out[y] = [a + b for a, b in zip(out.get(y, [0.0] * len(vals)), vals)]
    for y in list(out):
        vals = [int(v) if v == int(v) else round(v, 2) for v in out[y]]
        while vals and not vals[-1]:
            vals.pop()
        if vals:
            out[y] = vals
        else:
            del out[y]
    return dict(sorted(out.items()))


def yearly_matches(entry, summary, fetched):
    """Does a yearly.json entry add up to a summary fetched on this date?"""
    first = int(fetched[:4]) - WINDOW_YEARS
    rows = [v + [0] * (len(YEARLY_FIELDS) - len(v)) for y, v in entry[1].items() if first <= int(y) <= int(fetched[:4])]
    return all(abs(sum(r[c] for r in rows for c in cols) - to_number(summary.get(k))) < 0.5 for k, cols in YEARLY_CHECKS)


def plan_yearly(builders, manifest, yearly, max_age_days, now=None):
    """[(folder, id)] whose year-by-year figures are missing or no longer match the record's totals.

    max_age_days is a slow safety net for corrections that move a claim between years."""
    due = []
    for b in builders:
        status = b.get("LICENSESTATUS") or ""
        if status == TARION_CONVICTION:
            continue
        folder, key = ("Umbrella", "umbrellaSummary") if status == UMBRELLA else ("Builder", "builderSummary")
        bid = b["ACCOUNTNUMBER"]
        data = read_json(os.path.join(ROOT, folder, f"{bid}.json"), {}) or {}
        summary = (data.get(key) or [None])[0] if isinstance(data, dict) else None
        if not isinstance(summary, dict):
            continue
        entry = yearly.get(bid)
        homes = to_number(summary.get("SUMM_TOTAL"))
        if not entry:
            if any(to_number(summary.get(k)) for k, _ in YEARLY_CHECKS):
                due.append((-homes, folder, bid))
            continue
        fetched = (manifest.get(f"{folder}/{bid}") or LEGACY_FETCH_DATE)[:10]
        if (fetched > entry[0] and not yearly_matches(entry, summary, fetched)) or is_stale(entry[0], bid, max_age_days, now):
            due.append((-homes, folder, bid))
    return [(folder, bid) for _, folder, bid in sorted(due)]


def fetch_yearly(client, folder, bid, yearly):
    rows = client.get(YEARLY_ENDPOINTS[folder], {"id": bid})
    first = str(datetime.now(timezone.utc).year - WINDOW_YEARS)
    expected = any(y >= first for y in (yearly.get(bid) or ["", {}])[1])
    if not isinstance(rows, list) or (not rows and expected):
        raise RuntimeError(f"{YEARLY_ENDPOINTS[folder]} {bid}: nothing returned")
    new = compact_yearly(rows)     # may be empty: every home was delivered before the window
    # HCRA drops its oldest year each January. Keep our copy: the score still uses it.
    kept = {y: v for y, v in (yearly.get(bid) or ["", {}])[1].items() if y < first and y not in new}
    new = dict(sorted({**kept, **new}.items()))
    changed = not yearly.get(bid) or yearly[bid][1] != new
    yearly[bid] = [now_iso()[:10], new]
    return changed


def run_pool(items, work, label, stamp_keys, manifest, args, client, deadline):
    """Run work(item) over items with a thread pool; stamp manifest keys on success.

    Returns (done, changed, failed, stopped)."""
    done = changed = failed = 0
    stop = threading.Event()
    lock = threading.Lock()
    started = time.monotonic()
    calls_before = client.calls

    def run(item):
        if stop.is_set() or (deadline and time.monotonic() > deadline):
            stop.set()
            return item, None, "skipped"
        try:
            return item, work(item), None
        except CircuitOpen as e:
            stop.set()
            return item, None, str(e)
        except RuntimeError as e:
            return item, None, str(e)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(run, it) for it in items]
        try:
            for fut in as_completed(futures):
                item, was_changed, err = fut.result()
                with lock:
                    if err == "skipped":
                        continue
                    if err:
                        failed += 1
                        print(f"  ! {label} {stamp_keys(item)[0] if stamp_keys(item) else item}: {err}", flush=True)
                        continue
                    done += 1
                    changed += bool(was_changed)
                    stamp = now_iso()
                    for k in stamp_keys(item):
                        manifest[k] = stamp
                    if done % 250 == 0:
                        write_json_if_changed(MANIFEST, manifest, indent=None)
                        rate = (client.calls - calls_before) / max(1, time.monotonic() - started)
                        print(f"  {done}/{len(items)} {label}, {changed} changed, {failed} failed, "
                              f"{rate:.1f} req/s", flush=True)
        except KeyboardInterrupt:
            stop.set()
            print("Interrupted; saving progress...", flush=True)
            for f in futures:
                f.cancel()
    write_json_if_changed(MANIFEST, manifest, indent=None)
    print(f"Done ({label}): {done} refreshed ({changed} changed), {failed} failed, "
          f"{len(items) - done - failed} not attempted", flush=True)
    return done, changed, failed, stop.is_set()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scope", choices=["priority", "all"], default="priority",
                    help="priority: licensed, new, changed, umbrellas, Tarion convictions; all: everything stale")
    ap.add_argument("--max-age-days", type=float, default=20,
                    help="refresh records older than this; each record gets a stable age between half and all "
                         "of it so refreshes spread across runs (default 20)")
    ap.add_argument("--person-max-age-days", type=float, default=90,
                    help="refresh personal-conviction records of licensed builders' people older than this (default 90)")
    ap.add_argument("--yearly-max-age-days", type=float, default=365,
                    help="recheck year-by-year figures older than this even if the totals still match (default 365)")
    ap.add_argument("--no-people", action="store_true", help="skip the personal-conviction pass")
    ap.add_argument("--inactive-per-run", type=int, default=2500,
                    help="with --scope priority, refresh at most this many inactive builders per run, those with something to show first, then the oldest (default 2500)")
    ap.add_argument("--inactive-max-age-days", type=float, default=180,
                    help="inactive builders are due once older than this (staggered like --max-age-days; default 180)")
    ap.add_argument("--allow-shrink", action="store_true",
                    help="save the builder list even if it is much smaller than the last one")
    ap.add_argument("--rps", type=float, default=5, help="max requests per second (default 5)")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0, help="max entities (and max people) this run (0 = no limit)")
    ap.add_argument("--time-budget", type=float, default=0, help="stop after N minutes (0 = no limit)")
    ap.add_argument("--skip-list", action="store_true", help="don't refresh builders.json")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    client = Client(args.rps)
    manifest = read_json(MANIFEST, {}) or {}
    deadline = time.monotonic() + args.time_budget * 60 if args.time_budget else None

    if not args.skip_list and not args.dry_run:
        print("Fetching builder list...", flush=True)
        rows = client.get("builders", {"page": 1})
        if not isinstance(rows, list) or len(rows) < 1000:
            sys.exit(f"Builder list looks wrong ({type(rows).__name__}, {len(rows) if hasattr(rows, '__len__') else '?'} rows); aborting")
        rows = dedupe_builder_list(rows)
        problems = list_problems(rows, read_json(BUILDERS_LIST, []) or [])
        if problems and not args.allow_shrink:
            sys.exit("Builder list looks wrong (" + "; ".join(problems) + "); not saved. "
                     "If HCRA really removed them, rerun with --allow-shrink.")
        write_json_if_changed(BUILDERS_LIST, rows)
        history = read_json(STATUS_HISTORY, {}) or {}
        n = update_status_history(history, rows, now_iso()[:10])
        write_json_by_line_if_changed(STATUS_HISTORY, history)
        print(f"  {n} licence-status changes since the last list", flush=True)
        manifest["_list"] = now_iso()
        print(f"  {len(rows)} entities", flush=True)
        try:
            recent = client.get("builderRecentCharges")
            if isinstance(recent, list) and not recent and read_json(RECENT_ACTIONS, []):
                print("  recent actions came back empty; keeping the saved list", flush=True)
            elif isinstance(recent, list):
                write_json_if_changed(RECENT_ACTIONS, recent)
                manifest["_recent"] = now_iso()
        except RuntimeError as e:
            print(f"  recent actions failed: {e}", flush=True)
        write_json_if_changed(MANIFEST, manifest, indent=None)

    builders = read_json(BUILDERS_LIST, [])
    jobs = plan_entities(builders, manifest, args.scope, args.max_age_days,
                         inactive_max_age_days=args.inactive_max_age_days, inactive_cap=args.inactive_per_run)
    if args.limit:
        jobs = jobs[: args.limit]
    calls = sum(len(j[4]) for j in jobs)
    by_prio = {}
    for j in jobs:
        by_prio[j[0]] = by_prio.get(j[0], 0) + 1
    print(f"Planned {len(jobs)} entities / {calls} API calls by priority {dict(sorted(by_prio.items()))}; "
          f"~{calls / args.rps / 60:.0f} min at {args.rps} rps", flush=True)

    failed_total = done_total = 0
    stopped = False
    if jobs and not args.dry_run:
        d, _, f, stopped = run_pool(
            jobs, lambda j: fetch_entity(client, j[1], j[2], j[3], j[4]), "entities",
            lambda j: j[5], manifest, args, client, deadline)
        done_total += d
        failed_total += f

    if not stopped:
        yearly = read_json(YEARLY, {}) or {}
        due = plan_yearly(builders, manifest, yearly, args.yearly_max_age_days)
        if args.limit:
            due = due[: args.limit]
        print(f"Planned {len(due)} year-by-year records; ~{len(due) / args.rps / 60:.0f} min", flush=True)
        if due and not args.dry_run:
            d, _, f, stopped = run_pool(
                due, lambda j: fetch_yearly(client, *j, yearly), "yearly",
                lambda j: [], manifest, args, client, deadline)
            write_json_by_line_if_changed(YEARLY, yearly)
            done_total += d
            failed_total += f

    if not args.no_people and not stopped:
        people = plan_people(builders, manifest, args.person_max_age_days)
        if args.limit:
            people = people[: args.limit]
        print(f"Planned {len(people)} people (personal convictions); ~{len(people) / args.rps / 60:.0f} min", flush=True)
        if people and not args.dry_run:
            d, _, f, stopped = run_pool(
                people, lambda pid: fetch_person(client, pid), "people",
                lambda pid: [f"PDO/{pid}"], manifest, args, client, deadline)
            done_total += d
            failed_total += f

    print(f"Total: {client.calls} API calls", flush=True)
    return 1 if failed_total and not done_total else 0


if __name__ == "__main__":
    sys.exit(main())
