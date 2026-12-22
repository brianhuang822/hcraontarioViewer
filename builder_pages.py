#!/usr/bin/env python3
"""Find each licensed builder's "communities" or "projects" page, so profiles can link straight to it.

    python builder_pages.py               # sites not checked in 27 days, 700 at most (a few minutes)
    python builder_pages.py --limit 0     # every site that is due

Ontario has no public list of new houses for sale. HCRA lists condo projects only, so for houses the best source is the
builder's own site. This reads the home page HCRA has on file (one page, plus robots.txt, which it follows) and
keeps one link: the page whose name says it lists the builder's homes. Nothing else is stored, and prices and
availability are never copied. Sites that refuse automated visits are left alone.

builder_pages.json: {site: [last checked, link or "", its name on the site, failed checks in a row]}
Standard library only. Problems never fail the weekly refresh.
"""

import argparse
import concurrent.futures as cf
import glob
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "builder_pages.json")
UA = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
MAX_AGE, RETRY_AGE, MAX_FAILS = 27, 6, 3      # days between checks, after a failed one, failures before a link is dropped
NOT_A_BUILDER_SITE = ("facebook.com", "instagram.com", "linkedin.com", "google.com", "kijiji.ca", "realtor.ca", "x.com")

LEAD = r"(?:(?:our|all|the|current|active|new|new home|find|find a|find your|explore|view|view all|browse|discover|see|see all|available|featured|upcoming|residential) )*"
BEST = re.compile(rf"^{LEAD}(?:communit(?:y|ies)|homes? for sale|new homes?|homesites)$|^(?:now selling|coming soon|pre-?construction)\b"
                  r"|\b(?:current|active|new|upcoming) (?:communit(?:y|ies)|projects?|developments?|sites)$", re.I)
GOOD = re.compile(rf"^{LEAD}(?:projects?|developments?|condos|condominiums|quick closings?|quick possessions?|inventory homes?|move-?in ready(?: homes)?)$", re.I)
NOT = re.compile(r"past|complet|sold|previous|former|commercial|rental|for rent|retire|social|responsib|blog|news|career|gallery|portal|login", re.I)


def site_key(url):
    host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def find_page(base, page):
    """(link, its name) for the page that lists a builder's homes, or ("", "")."""
    host, best = site_key(base), None
    for n, (attrs, inner) in enumerate(re.findall(r"<a\b([^>]*)>(.*?)</a>", page, re.S | re.I)):
        href = re.search(r"href\s*=\s*[\"']([^\"'#]+)", attrs, re.I)
        name = re.sub(r"\s+", " ", re.sub(r"[^\w' -]+", " ", html.unescape(re.sub(r"<[^>]+>", " ", inner)))).strip()
        if not href or not 4 < len(name) <= 40 or NOT.search(name):
            continue
        try:
            url = urllib.parse.urljoin(base, html.unescape(href.group(1).strip()))
            parts, there = urllib.parse.urlsplit(url), site_key(url)
        except ValueError:
            continue
        same = there == host or there.endswith("." + host) or host.endswith("." + there)
        if parts.scheme not in ("http", "https") or not same or len(url) > 250 or NOT.search(parts.path) \
                or parts.path.strip("/") == urllib.parse.urlsplit(base).path.strip("/") or re.search(r"\.(pdf|jpe?g|png)$", parts.path, re.I):
            continue
        rank = 2 if BEST.search(name) else 1 if GOOD.search(name) else 0
        if rank and (best is None or (rank, -n) > best[0]):
            best = ((rank, -n), url, name)
    return (best[1], best[2]) if best else ("", "")


def get(url, limit):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=12) as r:
        return r.geturl(), r.read(limit).decode("utf-8", "ignore")


def check(url):
    """(link, name) or None when the site can't be read or asks not to be."""
    at = urllib.parse.urlsplit(url)
    robots = urllib.robotparser.RobotFileParser()
    try:
        robots.parse(get(f"{at.scheme}://{at.netloc}/robots.txt", 100_000)[1].splitlines())
    except Exception:
        robots.parse([])
    try:
        return find_page(*get(url, 1_500_000)) if robots.can_fetch(UA, url) else None
    except Exception:
        return None


def updated(old, found, today):
    """The new row for a site, from its old one and what check() returned."""
    if found is not None:
        return [today, *found, 0]
    _, link, name, fails = old or ["", "", "", 0]
    return [today, *((link, name) if fails + 1 < MAX_FAILS else ("", "")), fails + 1]


def due(sites, saved, today):
    """Sites to check now, longest-waiting first."""
    def ready(k):
        row = saved.get(k)
        return not row or row[0] <= (today - timedelta(days=RETRY_AGE if row[3] else MAX_AGE)).isoformat()
    return sorted((k for k in sites if ready(k)), key=lambda k: (saved.get(k, [""])[0], k))


def builder_sites(root=ROOT):
    """{site: address} of licensed builders, from the last published build."""
    with open(os.path.join(root, "docs", "data", "index.json"), encoding="utf-8") as f:
        licensed = {b["id"] for b in json.load(f)["b"] if b["k"] == "b"}
    out = {}
    for path in sorted(glob.glob(os.path.join(root, "docs", "data", "d", "*.json"))):
        with open(path, encoding="utf-8") as f:
            for eid, d in json.load(f).items():
                key = site_key(d.get("web"))
                if eid in licensed and key and not key.endswith(NOT_A_BUILDER_SITE):
                    out[key] = min(out.get(key, d["web"]), d["web"], key=lambda u: (len(u), u))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--limit", type=int, default=700, help="most sites to check in one run (0 = all that are due)")
    ap.add_argument("--time-budget", type=float, default=12, help="minutes")
    args = ap.parse_args(argv)
    saved = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            saved = json.load(f)
    sites, today, stop = builder_sites(), date.today(), time.monotonic() + args.time_budget * 60
    todo = due(sites, saved, today)
    todo = todo[:args.limit] if args.limit else todo
    done = 0
    with cf.ThreadPoolExecutor(16) as pool:      # different sites, so each one still gets only two requests
        jobs = {k: pool.submit(lambda u: check(u) if time.monotonic() < stop else False, sites[k]) for k in todo}
        for k, job in jobs.items():
            found = job.result()
            if found is not False:
                saved[k], done = updated(saved.get(k), found, today.isoformat()), done + 1
    saved = {k: v for k, v in sorted(saved.items()) if k in sites}
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("{\n" + ",\n".join(f"{json.dumps(k)}:{json.dumps(v, ensure_ascii=False)}" for k, v in saved.items()) + "\n}\n")
    print(f"Checked {done:,} of {len(sites):,} builder sites. {sum(bool(v[1]) for v in saved.values()):,} have a communities or "
          f"projects page, {sum(v[3] > 0 for v in saved.values()):,} couldn't be read last time")
    return 0


if __name__ == "__main__":
    sys.exit(main())
