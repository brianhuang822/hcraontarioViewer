#!/usr/bin/env python3
"""Find each licensed builder's "communities" or "projects" page, and the projects in its menu, to link to.

    python builder_pages.py               # sites not checked in 27 days, 700 at most (a few minutes)
    python builder_pages.py --limit 0     # every site that is due

Ontario has no public list of new houses for sale. HCRA lists condo projects only, so for houses the best source is the
builder's own site. This reads the home page HCRA has on file (one page, plus robots.txt, which it follows) and
keeps links only: the page whose name says it lists the builder's homes, and the communities named in the menu under
that heading. Prices and availability are never copied. Sites that refuse automated visits are left alone.

builder_pages.json: {site: [last checked, link or "", its name on the site, failed checks in a row, [[community, link], ...]]}
Standard library only. Problems never fail the weekly refresh.
"""

import argparse
import concurrent.futures as cf
import glob
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import date, timedelta
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "builder_pages.json")
UA = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
MAX_AGE, RETRY_AGE, MAX_FAILS = 27, 6, 3      # days between checks, after a failed one, failures before a link is dropped
NOT_A_BUILDER_SITE = ("facebook.com", "instagram.com", "linkedin.com", "google.com", "kijiji.ca", "realtor.ca", "x.com")

MAX_COMMUNITIES = 12

LEAD = r"(?:(?:our|all|the|current|active|new|new home|find|find a|find your|explore|view|view all|browse|discover|see|see all|available|featured|upcoming|residential) )*"
# Names of a page that lists homes to buy, then names that may also cover finished work.
BEST = re.compile(rf"^{LEAD}(?:communities|neighbou?rhoods|homes? for sale|new homes|homesites)$|^(?:now selling|coming soon|pre-?construction(?: homes| condos)?)$"
                  r"|^(?:available|quick possession|(?:quick )?move-?in(?: ready)?|inventory) (?:homes?|lots|listings|units)$|^where we build$"
                  r"|\b(?:current|active|new|upcoming) (?:communit(?:y|ies)|projects|developments|sites)$", re.I)
GOOD = re.compile(rf"^{LEAD}(?:projects|developments|condos|condominiums|quick closings?|quick possessions?|move-?in ready)$", re.I)
NOT = re.compile(r"past|complet|sold|previous|former|commerc|commeric|rental|for rent|leasing|retire|social|responsib|blog|news|career|gallery|portal"
                 r"|login|portfolio|involve|giving|charit|medical|service|warranty|contact|about|privacy|register|testimonial|award|financ|broker", re.I)
# Menu entries under "Communities" that aren't a community.
GENERIC = re.compile(r"^(?:see|view|show|learn|read|shop|find|explore|discover) |^(?:custom|modular|model|show|signature|estate|our|your|design) homes?$|\bmove.?in\b|quick (?:closing|possession)"
                     r"|^(?:all|current|present|inventory|home|homes|house|overview|location|lots|map|more|other|faqs?|brochure|bungalows?|detached|semi-?detached|town ?homes?|town ?houses?|condos?|singles)$"
                     r"|floor ?plans?|site ?(?:map|plan)|amenit|feature|finish|design (?:studio|cent)|neighbou?rhood$|lifestyle|vision|builder|team|video|virtual|tour|elevation|incentive|visit|availab", re.I)


def site_key(url):
    host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


class Links(HTMLParser):
    """Every link of a page as [name, address, the menu items it sits in]. Menu headings can be buttons or have no address."""

    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.out, self.menu, self.items, self.open = [], [], 0, None
        try:
            self.feed(page)
            self.close()
        except AssertionError:                  # hopelessly broken markup: keep what was read
            pass

    def handle_starttag(self, tag, attrs):
        if tag in ("ul", "ol"):
            self.menu.append(None)
        elif tag == "li":
            while self.menu and self.menu[-1] is not None:       # an unclosed item before this one
                self.menu.pop()
            self.items += 1
            self.menu.append(self.items)
        elif self.open:                         # words in separate tags
            self.open[0] += " "
        if tag in ("a", "button"):
            self.open = ["", (dict(attrs).get("href") or "").strip(), tuple(i for i in self.menu if i)]
            self.out.append(self.open)

    def handle_endtag(self, tag):
        if tag in ("ul", "ol") and None in self.menu:
            while self.menu.pop() is not None:
                pass
        elif tag == "li" and self.menu and self.menu[-1] is not None:
            self.menu.pop()
        elif tag in ("a", "button"):
            self.open = None

    def handle_data(self, data):
        if self.open:
            self.open[0] += data


def find_pages(base, page):
    """(link, its name, [[community, link], ...]): the page that lists a builder's homes and the communities in its
    menu. "" or an empty list where there's none."""
    host, home = site_key(base), urllib.parse.urlsplit(base).path.strip("/")

    def usable(href):
        if not href or href[0] == "#" or re.search(r"[\s{}<>`$\"]", href):
            return ""
        try:
            url = urllib.parse.urljoin(base, href).split("#")[0]
            parts, there = urllib.parse.urlsplit(url), site_key(url)
        except ValueError:
            return ""
        same = there == host or there.endswith("." + host) or host.endswith("." + there)
        return url if parts.scheme in ("http", "https") and same and len(url) <= 250 and not NOT.search(parts.path) \
            and parts.path.strip("/") != home and not re.search(r"\.(pdf|jpe?g|png|webp)$", parts.path, re.I) else ""

    links = [(re.sub(r"\s+", " ", re.sub(r"[^\w'’&./ –-]+", " ", n)).strip(" .-–"), usable(h), at) for n, h, at in Links(page).out]
    best, named = None, {}
    for n, (name, url, at) in enumerate(links):
        rank = 0 if NOT.search(name) else 2 if BEST.search(name) else 1 if GOOD.search(name) else 0
        if rank and url and (best is None or (rank, -n) > best[0]):
            best = ((rank, -n), url, name)
        if rank == 2 and at:                    # the links inside this menu item
            for child, link, inside in links:
                if link and link != url and len(inside) > len(at) and inside[:len(at)] == at and 2 < len(child) <= 45 \
                        and not any(rx.search(child) for rx in (NOT, BEST, GOOD, GENERIC)):
                    named.setdefault(link, child)
    named = [[name, url] for url, name in named.items()]
    return (*(best[1:] if best else ("", "")), named if len(named) <= MAX_COMMUNITIES else [])


def get(url, limit):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=12) as r:
        return r.geturl(), r.read(limit).decode("utf-8", "ignore")


def check(url):
    """What find_pages() returns, or None when the site can't be read or asks not to be."""
    at = urllib.parse.urlsplit(url)
    robots = urllib.robotparser.RobotFileParser()
    try:
        robots.parse(get(f"{at.scheme}://{at.netloc}/robots.txt", 100_000)[1].splitlines())
    except Exception:
        robots.parse([])
    try:
        return find_pages(*get(url, 1_500_000)) if robots.can_fetch(UA, url) else None
    except Exception:
        return None


def updated(old, found, today):
    """The new row for a site, from its old one and what check() returned."""
    if found is not None:
        return [today, found[0], found[1], 0, found[2]]
    _, link, name, fails, named = old or ["", "", "", 0, []]
    return [today, link, name, fails + 1, named] if fails + 1 < MAX_FAILS else [today, "", "", fails + 1, []]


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
          f"projects page, {sum(bool(v[4]) for v in saved.values()):,} name communities in their menu, {sum(v[3] > 0 for v in saved.values()):,} couldn't be read last time")
    return 0


if __name__ == "__main__":
    sys.exit(main())
