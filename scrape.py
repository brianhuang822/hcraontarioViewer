#!/usr/bin/env python3
"""Refresh the local cache of HCRA Ontario Builder Directory (OBD) data.

Polite, bounded and resumable replacement for the old infinite-loop scraper.

    python scrape.py                      # refresh the builder list + priority entities
    python scrape.py --scope all          # every entity older than --max-age-days
    python scrape.py --time-budget 300    # stop cleanly after 300 minutes (CI)
    python scrape.py --dry-run            # show what would be fetched

Raw responses are stored as returned by the API (field names and all) in
Builder/<id>.json, Umbrella/<id>.json; process_data.py normalises them.
A file is only rewritten when its content changes, so git diffs stay meaningful.
Fetch dates live in fetch_manifest.json so the UI can show how fresh each record is.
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
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

BASE_URL = "https://obd.hcraontario.ca/api/"
USER_AGENT = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
ROOT = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(ROOT, "fetch_manifest.json")
BUILDERS_LIST = os.path.join(ROOT, "builders.json")
RECENT_ACTIONS = os.path.join(ROOT, "recent_actions.json")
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

UMBRELLA = "NULL/UMBRELLA"
TARION_CONVICTION = "NULL/TarionConviction"
INACTIVE_UNCHANGING = {"Expired", "Revoked", "Refused", "Cancelled", "Resigned"}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_licensed(status):
    return bool(status) and status.startswith("Licensed")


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


def cached_info(entity_path):
    """(cached licence status, set of endpoint keys that held data) for a cache file."""
    data = read_json(entity_path, {}) or {}
    if not isinstance(data, dict):
        return None, set()
    summ = data.get("builderSummary") or []
    status = summ[0].get("LICENCE_STATUS") if summ and isinstance(summ[0], dict) else None
    return status, {k for k, v in data.items() if v}


def plan_entities(builders, manifest, scope, max_age_days):
    """Return a list of (priority, kind, id, endpoints) to fetch."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).strftime("%Y-%m-%d")
    jobs = []
    for b in builders:
        bid = b["ACCOUNTNUMBER"]
        status = b.get("LICENSESTATUS") or ""
        if status == UMBRELLA:
            kind, folder = "umbrella", "Umbrella"
        else:
            kind, folder = "builder", "Builder"
        path = os.path.join(ROOT, folder, f"{bid}.json")
        key = f"{folder}/{bid}"
        last = manifest.get(key) or (LEGACY_FETCH_DATE if os.path.exists(path) else None)

        changed, had_data = False, set()
        if kind == "builder" and last is not None:
            prev, had_data = cached_info(path)
            changed = prev is not None and prev != status and status != TARION_CONVICTION
        fresh = last is not None and last[:10] >= cutoff
        if fresh and not changed:
            continue  # a licence-status change is always re-fetched, however recent the cache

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
            prio = 2 if (last is None or changed) else 4
            endpoints = ["builderSummary", "builderConvictions", "builderNOPs"]
        if kind == "builder":
            # Re-check anything that previously held data so stale records don't linger.
            for key in ("builderConditions", "builderConvictions", "builderCondoProjects", "builderInsolvency"):
                if key in had_data and key not in endpoints:
                    endpoints.append(key)
            if b.get("INSOLVENCY_INDICATOR") == "true" and "builderInsolvency" not in endpoints:
                endpoints.append("builderInsolvency")

        if scope == "priority" and prio == 4:
            # Unchanged, inactive, already cached: low value for buyers. Use --scope all.
            continue
        jobs.append((prio, kind, bid, folder, endpoints))
    jobs.sort(key=lambda j: (j[0], j[2]))
    return jobs


def fetch_entity(client, kind, bid, folder, endpoints):
    path = os.path.join(ROOT, folder, f"{bid}.json")
    existing = read_json(path, {}) or {}
    if not isinstance(existing, dict):
        existing = {}
    result = dict(existing)
    for key in endpoints:
        api = {**BUILDER_ENDPOINTS, **UMBRELLA_ENDPOINTS, **UNLICENSED_ENDPOINTS}[key]
        result[key] = client.get(api, {"id": bid})
    changed = write_json_if_changed(path, result)
    return changed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scope", choices=["priority", "all"], default="priority",
                    help="priority: licensed, new, changed, umbrellas, Tarion convictions; all: everything stale")
    ap.add_argument("--max-age-days", type=float, default=20,
                    help="skip entities fetched more recently than this (default 20)")
    ap.add_argument("--rps", type=float, default=5, help="max requests per second (default 5)")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0, help="max entities this run (0 = no limit)")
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
        write_json_if_changed(BUILDERS_LIST, rows)
        manifest["_list"] = now_iso()
        print(f"  {len(rows)} entities", flush=True)
        try:
            recent = client.get("builderRecentCharges")
            if isinstance(recent, list):
                write_json_if_changed(RECENT_ACTIONS, recent)
                manifest["_recent"] = now_iso()
        except RuntimeError as e:
            print(f"  recent actions failed: {e}", flush=True)
        write_json_if_changed(MANIFEST, manifest, indent=None)

    builders = read_json(BUILDERS_LIST, [])
    jobs = plan_entities(builders, manifest, args.scope, args.max_age_days)
    if args.limit:
        jobs = jobs[: args.limit]
    calls = sum(len(j[4]) for j in jobs)
    by_prio = {}
    for j in jobs:
        by_prio[j[0]] = by_prio.get(j[0], 0) + 1
    print(f"Planned {len(jobs)} entities / {calls} API calls by priority {dict(sorted(by_prio.items()))}; "
          f"~{calls / args.rps / 60:.0f} min at {args.rps} rps", flush=True)
    if args.dry_run or not jobs:
        return 0

    done = changed = failed = 0
    stop = threading.Event()
    lock = threading.Lock()
    started = time.monotonic()

    def run(job):
        if stop.is_set() or (deadline and time.monotonic() > deadline):
            stop.set()
            return job, None, "skipped"
        _, kind, bid, folder, endpoints = job
        try:
            return job, fetch_entity(client, kind, bid, folder, endpoints), None
        except CircuitOpen as e:
            stop.set()
            return job, None, str(e)
        except RuntimeError as e:
            return job, None, str(e)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(run, j) for j in jobs]
        try:
            for fut in as_completed(futures):
                job, was_changed, err = fut.result()
                key = f"{job[3]}/{job[2]}"
                with lock:
                    if err == "skipped":
                        continue
                    if err:
                        failed += 1
                        print(f"  ! {key}: {err}", flush=True)
                        continue
                    done += 1
                    changed += bool(was_changed)
                    manifest[key] = now_iso()
                    if done % 250 == 0:
                        write_json_if_changed(MANIFEST, manifest, indent=None)
                        rate = client.calls / max(1, time.monotonic() - started)
                        print(f"  {done}/{len(jobs)} entities, {changed} changed, {failed} failed, "
                              f"{rate:.1f} req/s", flush=True)
        except KeyboardInterrupt:
            stop.set()
            print("Interrupted; saving progress...", flush=True)
            for f in futures:
                f.cancel()

    write_json_if_changed(MANIFEST, manifest, indent=None)
    print(f"Done: {done} refreshed ({changed} changed), {failed} failed, "
          f"{len(jobs) - done - failed} not attempted, {client.calls} API calls", flush=True)
    return 1 if failed and not done else 0


if __name__ == "__main__":
    sys.exit(main())
