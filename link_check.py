#!/usr/bin/env python3
"""Open every link the site shows, about once a month, and note the ones that don't work -> link_check.json

    python link_check.py                  # links that are due (12 minutes at most)
    python link_check.py --failing        # look again at the ones that failed, whatever their age

HCRA keeps the website a builder gave when it was licensed, and never checks it. Many are gone, for sale, or taken over by
gambling sites. process_data.py leaves out the links that don't work: see mend() there. A link counts as down after it failed
on two runs. It's tried again every week, and once a month after five failed runs. A home page is also tried with and without
"www" and with http, and the address that works is kept. A site that refuses robots, in robots.txt or with an error, is taken
to work.

link_check.json: {link: [last checked, "", "down" or "sold", failed checks in a row, address that works instead or ""]}
Standard library only. Problems never fail the weekly refresh; broken links in the site's own text are printed as warnings.
"""
import argparse
import collections
import concurrent.futures as cf
import glob
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import zlib
from datetime import date, timedelta

import process_data as pd

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = "link_check.json"
UA = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
MIN_AGE, SPREAD, RETRY = 20, 14, 6      # days between checks: 20 to 33, or 6 after a failed one
FAILS = 2                               # failed runs before a link is down
GIVE_UP = 5                             # failed runs before it's only tried as often as the others
REFUSES = {401, 402, 403, 405, 406, 407, 409, 412, 415, 418, 429, 451, 999}
SELLERS = ("hugedomains.com", "atom.com", "dan.com", "sedo.com", "afternic.com", "expireddomains.com", "spaceship.com", "buydomains.com", "domainmarket.com")
SOLD = re.compile(r"\b(?:slots?\d*|slotgacor|gacor|togel|toto\d*|judi|casinos?|kasino|jackpot|escorts?|viagra)\b|\b\w+\.(?:com|ca|net|org)(?: is)? for sale\b|\bparked domain\b|\bdomain (?:is |name is )?(?:for sale|expired)\b", re.I)
EMPTY = re.compile(r"account suspended|^welcome to nginx|default (?:web ?)?page$|^index of /|^(?:404|page not found|site not found)\b|page cannot be displayed\. please contact your service provider", re.I)


def fetch(url, limit=60_000):
    at = urllib.parse.urlsplit(url)
    url = urllib.parse.urlunsplit((at.scheme, at.netloc, urllib.parse.quote(at.path, safe="/%:@!$&'()*+,;=~-._"), urllib.parse.quote(at.query, safe="=&%:@!$'()*+,;/?~-._"), ""))
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"}), timeout=12) as r:
        return r.geturl(), r.read(limit).decode("utf-8", "replace")


def site(url):
    return ".".join((urllib.parse.urlsplit(url).hostname or "").lower().split(".")[-2:])


def judge(url, final, page):
    """"open", "sold" or "down" for a page that came back."""
    title = re.search(r"<title[^>]*>([^<]*)", page, re.I)
    title = title[1].strip() if title else ""
    text = " ".join(re.sub(r"(?s)<(script|style).*?</\1>|<[^>]+>", " ", page).split())
    if site(final) in SELLERS or SOLD.search(title) or len(page) < 2500 and re.search(r"[\"'/]lander\b", page):
        return "sold"
    blank = not title and not text and not re.search(r"<(?:script|i?frame|img|svg|object)|http-equiv=.?refresh", page, re.I)
    if EMPTY.search(title or text[:200]) or blank or re.search(r"/cgi-sys/(?:suspended|default(?:web)?)page", final + page[:2500]):
        return "down"
    inner = lambda u: urllib.parse.urlsplit(u).path.strip("/")
    return "down" if inner(url) and not inner(final) and not urllib.parse.urlsplit(final).fragment and site(url) == site(final) else "open"        # the page is gone


def visit(url):
    try:
        return judge(url, *fetch(url))
    except urllib.error.HTTPError as e:
        return "sold" if site(e.geturl() or "") in SELLERS else "open" if e.code in REFUSES else "down"
    except urllib.error.URLError as e:          # browsers find a missing link in the chain of certificates themselves
        return "open" if isinstance(e.reason, ssl.SSLError) and "local issuer" in str(e.reason) else "down"
    except Exception:
        return "down"


def variants(url):
    """The address, then for a home page the same with and without www, and with http."""
    at = urllib.parse.urlsplit(url)
    if at.path.strip("/") or at.query:
        return [url]
    bare = at.netloc.lower().removeprefix("www.")
    hosts = [at.netloc, bare if at.netloc.lower() != bare else "www." + bare]
    return list(dict.fromkeys([url] + [f"{s}://{h}{at.path}" for s in ("https", "http") for h in hosts]))


def allowed(url):
    at, robots = urllib.parse.urlsplit(url), urllib.robotparser.RobotFileParser()
    try:
        robots.parse(fetch(f"{at.scheme}://{at.netloc}/robots.txt", 100_000)[1].splitlines())
    except Exception:
        return True
    return robots.can_fetch(UA, url)


def check(url):
    """("", "down" or "sold", the address that works if it's another one)."""
    if not allowed(url):
        return "", ""
    for i, v in enumerate(variants(url)):
        found = visit(v)
        if found == "open":
            return "", v if i else ""
        if found == "sold":
            return "sold", ""
    return "down", ""


def links(root=ROOT):
    """{link: where it's from}: builders' websites, their pages and projects, news about projects, and the site's own text."""
    out = {}

    def add(url, where):
        if url and url.startswith("http") and "{" not in url and "$" not in url:
            out.setdefault(url, where)
    for name in ["process_data.py", "project_pages.py", "docs/index.html", "docs/app.js", "docs/deposit.js"]:
        with open(os.path.join(root, name), encoding="utf-8") as f:
            for m in re.finditer(r"href=\\?[\"'](https?://[^\"'\\]+)", f.read()):
                add(m[1].replace("&amp;", "&"), "text")
    with open(os.path.join(root, "awards.json"), encoding="utf-8") as f:
        for year in json.load(f)["years"].values():
            for u in year["sources"]:
                add(u, "text")
    with open(os.path.join(root, "project_reports.json"), encoding="utf-8") as f:
        for r in json.load(f)["projects"]:
            add(r["url"], "news")
    with open(os.path.join(root, "builder_pages.json"), encoding="utf-8") as f:
        for row in json.load(f).values():
            for u in [row[1], *(u for _, u in row[4]), *(row[5].values() if len(row) > 5 else ())]:
                add(u, "page")
    for path in glob.glob(os.path.join(root, "Builder", "*.json")) + glob.glob(os.path.join(root, "Umbrella", "*.json")):
        with open(path, encoding="utf-8") as f:
            raw = f.read()
        if "WEBSITEURL" in raw.upper():
            data = json.loads(raw)
            for rows in data.values() if isinstance(data, dict) else ():
                for r in pd.norm_list(rows)[:1]:
                    add(pd.clean_url(r.get("WEBSITEURL")), "site")
    return out


def due(url, row, today, failing=False):
    if not row or (failing and row[2]):
        return True
    return not failing and row[0] <= (today - timedelta(days=RETRY if 0 < row[2] < GIVE_UP else MIN_AGE + zlib.crc32(url.encode()) % SPREAD)).isoformat()


def updated(old, found, today):
    state, better = found
    fails = (old[2] if old else 0) + 1 if state == "down" else 0
    return [today, (old[1] if old else "") if state == "down" and fails < FAILS else state, fails, better]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--time-budget", type=float, default=12, help="minutes")
    ap.add_argument("--failing", action="store_true", help="only look again at links that failed")
    args = ap.parse_args(argv)
    path, saved = os.path.join(ROOT, OUT), {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    want, today, stop = links(), date.today(), time.monotonic() + args.time_budget * 60
    by_site = collections.defaultdict(list)
    for u in sorted((u for u in want if due(u, saved.get(u), today, args.failing)), key=lambda u: saved.get(u, [""])[0]):
        by_site[urllib.parse.urlsplit(u).netloc.lower().removeprefix("www.")].append(u)

    def one(urls):                              # one link of a site at a time
        done = {}
        for u in urls:
            if time.monotonic() > stop:
                break
            done[u] = check(u)
            time.sleep(0.3)
        return done
    checked, worked, broke = 0, 0, 0            # worked: at the last check
    with cf.ThreadPoolExecutor(40) as pool:
        for done in pool.map(one, by_site.values()):
            for u, found in done.items():
                if u in saved and not saved[u][1] and not saved[u][2]:
                    worked, broke = worked + 1, broke + (found[0] == "down")
                saved[u], checked = updated(saved.get(u), found, today.isoformat()), checked + 1
    if worked > 20 and broke > worked / 2:
        print("::warning::Most links that worked before failed, so the connection may be at fault. Keeping the last results.")
        return 0
    saved = {u: r for u, r in sorted(saved.items()) if u in want}
    with open(path, "w", encoding="utf-8") as f:
        f.write("{\n" + ",\n".join(f"{json.dumps(u, ensure_ascii=False)}:{json.dumps(r)}" for u, r in saved.items()) + "\n}\n")
    for u, r in saved.items():
        if want[u] == "text" and r[1]:
            print(f"::warning::A link in the site's own text doesn't work: {u}")
    n = collections.Counter(r[1] or ("failed once" if r[2] else "moved" if r[3] else "fine") for r in saved.values())
    print(f"Checked {checked:,} of {len(want):,} links. {dict(n.most_common())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
