#!/usr/bin/env python3
"""Find each licensed builder's "communities" or "projects" page, the projects in its menu, and its active condo projects.

    python builder_pages.py               # sites not checked in 27 days, 700 at most (a few minutes)
    python builder_pages.py --limit 0     # every site that is due

Ontario has no public list of new houses for sale. HCRA lists condo projects only, so for houses the best source is the
builder's own site. This reads the home page HCRA has on file (one page, plus robots.txt, which it follows) and
keeps links only: the page whose name says it lists the builder's homes, and the communities named in the menu under
that heading. For a builder with active condo projects at HCRA it also looks for a link to each one by name, there and on
the page that lists its homes. Prices and availability are never copied. Sites that refuse automated visits are left alone.

builder_pages.json: {site: [last checked, link or "", its name on the site, failed checks in a row, [[community, link], ...],
{condo project: link}]}. The last item is missing where no active project has been looked for.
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
# What some hosts send instead of the page while they check for bots.
WAITING = re.compile(r"^\s*(?:one moment, please|just a moment|attention required|access denied|checking your browser)", re.I)
PHASE = re.compile(r"\b(?:phase|ph)[ -]*(\d+|[ivx]+)[a-z]?\b", re.I)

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
                     r"|^(?:all|current|present|inventory|home|homes|house|overview|location|lots|map|more|other|faqs?|brochure|bungalows?|detached|semi-?detached|town ?homes?|town ?houses?|condos?|singles|now open|areas we serve|community finder)$"
                     r"|^(?:(?:high|mid|low)-?rise|single-?family|detached|semi-?detached|(?:\d|two|one)-?storey|future|custom|affordable)? ?(?:homes?|condos|singles|towns)$|^(?:custom homes|land|(?:building )?lots) for sale$"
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


def page_links(base, page):
    """[(name, address, the menu items it sits in), ...] of a page. The address is "" for one that can't be used."""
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
            and parts.path.strip("/") != home and not re.search(r"\.(pdf|jpe?g|png|webp|svg|gif|ico|mp4|zip|docx?)$", parts.path, re.I) else ""

    return [(re.sub(r"\s+", " ", re.sub(r"[^\w'’&./ –-]+", " ", n)).strip(" .-–"), usable(h), at) for n, h, at in Links(page).out]


def find_pages(base, page):
    """(link, its name, [[community, link], ...]): the page that lists a builder's homes and the communities in its
    menu. "" or an empty list where there's none."""
    links = page_links(base, page)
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


def core_name(name):
    """The part of a project's or link's name that identifies it: 'The Fox Grove Condos (Phase 2)' -> 'fox grove'."""
    s = re.sub(r"['’]", "", re.sub(r"\(.*?\)", " ", (name or "").lower()))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\b(?:phase|ph|block|stage|building|bldg)\b(?: [0-9]+[a-z]?| [ivx]+| [a-z])?\b|\b(?:condos?|condominiums?|residences?|sold out|now selling|coming soon)\b", " ", s)
    return re.sub(r"(?<=[a-z]) (?:\d|i{1,3})$", "", re.sub(r"^the ", "", " ".join(s.split())))


def phases(text):
    """The phase numbers a name or link gives: 'Phase II' -> {2}."""
    roman = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}
    return {int(n) if n.isdigit() else roman.get(n.lower(), 0) for n in PHASE.findall(text or "")}


def find_projects(names, base, page):
    """{project: link} for the projects a page links to by name. A one-word name has to be the start of the link's. Blog
    posts and other phases' pages don't count."""
    links = []
    for name, url, _ in page_links(base, page):
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path).rstrip("/")
        if url and not re.search(r"/20\d\d/\d\d/", path):
            tail = path.rsplit("/", 1)[-1]
            links.append((core_name(name), core_name(tail), url, phases(name) | phases(tail)))
    out, host = {}, re.sub(r"[^a-z0-9]", "", site_key(base).split(".")[0])
    for name in names:
        core = core_name(name)
        if len(core) < 4 or GENERIC.search(core) or BEST.search(core) or GOOD.search(core):
            continue
        ranked, own = [], phases(name)
        for n, (text, tail, url, others) in enumerate(links):
            if own and others and not own & others:
                continue
            if core in (text, tail):
                ranked.append((0, n, url))
            elif any(f" {core} " in f" {t} " and len(t.split()) <= len(core.split()) + 6 if " " in core else t.startswith(core + " ") and len(t.split()) <= 4 for t in (text, tail)):
                ranked.append((1, n, url))
        if ranked:
            out[name] = min(ranked)[2]
        elif len(core) > 7 and host.startswith(core.replace(" ", "")):        # the project has its own site
            out[name] = base
    return out


class Blocked(Exception):
    """The site is up, but its host sent a bot check instead of the page."""


def get(url, limit):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=12) as r:
        final, page = r.geturl(), r.read(limit).decode("utf-8", "ignore")
    title = re.search(r"<title[^>]*>([^<]*)", page, re.I)
    if title and WAITING.search(title[1]):
        raise Blocked(url)
    return final, page


def check(url, projects=(), known=None):
    """What find_pages() returns and {project: link}; "blocked" when the site only sends a bot check; or None when it can't
    be read or asks not to be. known: the project links found last time, kept if the page that lists homes can't be read."""
    at = urllib.parse.urlsplit(url)
    robots = urllib.robotparser.RobotFileParser()
    try:
        robots.parse(get(f"{at.scheme}://{at.netloc}/robots.txt", 100_000)[1].splitlines())
    except Exception:
        robots.parse([])
    try:
        if not robots.can_fetch(UA, url):
            return None
        home = get(url, 1_500_000)
        found = find_pages(*home)
    except Blocked:
        return "blocked"
    except Exception:
        return None
    links = find_projects(projects, *home)
    if len(links) < len(projects) and found[0] and robots.can_fetch(UA, found[0]):
        try:
            links = {**find_projects(projects, *get(found[0], 1_500_000)), **links}
        except Exception:
            links = {**{p: u for p, u in (known or {}).items() if p in projects}, **links}
    return (*found, links)


def updated(old, found, today):
    """The new row for a site, from its old one and what check() returned. A bot check never drops a link: the site is up."""
    if found not in (None, "blocked"):
        return [today, *found[:2], 0, *found[2:]]
    _, link, name, fails, *rest = old or ["", "", "", 0, []]
    if found:
        fails = min(fails, MAX_FAILS - 2)
    return [today, link, name, fails + 1, *rest] if fails + 1 < MAX_FAILS else [today, "", "", fails + 1, [], {}][:4 + len(rest)]


def due(sites, saved, today, projects=()):
    """Sites to check now, longest-waiting first. projects: the sites whose projects should be looked for."""
    def ready(k):
        row = saved.get(k)
        return not row or (k in projects and len(row) < 6 and not row[3]) or row[0] <= (today - timedelta(days=RETRY_AGE if row[3] else MAX_AGE)).isoformat()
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


def site_projects(root=ROOT):
    """{site: names of the active condo projects of its builders}, from the last published build."""
    web, out = {}, {}
    for path in sorted(glob.glob(os.path.join(root, "docs", "data", "d", "*.json"))):
        with open(path, encoding="utf-8") as f:
            web.update((eid, site_key(d.get("web") or d.get("gw"))) for eid, d in json.load(f).items() if d.get("web") or d.get("gw"))
    with open(os.path.join(root, "docs", "data", "projects.json"), encoding="utf-8") as f:
        for p in json.load(f):
            if p[1].startswith(("Pending", "In Progress")) and p[0] != "*" and p[5] in web:
                out.setdefault(web[p[5]], set()).add(p[0])
    return {k: sorted(v) for k, v in out.items()}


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
    names = site_projects()
    todo = due(sites, saved, today, names)
    todo = todo[:args.limit] if args.limit else todo
    done = 0
    with cf.ThreadPoolExecutor(16) as pool:      # different sites, so each one still gets only two or three requests
        jobs = {k: pool.submit(lambda u, ps, row: check(u, ps, (row or [])[5:] and row[5]) if time.monotonic() < stop else False,
                                sites[k], names.get(k, ()), saved.get(k)) for k in todo}
        for k, job in jobs.items():
            found = job.result()
            if found is not False:
                saved[k], done = updated(saved.get(k), found, today.isoformat()), done + 1
    saved = {k: v for k, v in sorted(saved.items()) if k in sites}
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("{\n" + ",\n".join(f"{json.dumps(k)}:{json.dumps(v, ensure_ascii=False)}" for k, v in saved.items()) + "\n}\n")
    print(f"Checked {done:,} of {len(sites):,} builder sites. {sum(bool(v[1]) for v in saved.values()):,} have a communities or "
          f"projects page, {sum(bool(v[4]) for v in saved.values()):,} name communities in their menu, "
          f"{sum(len(v[5]) for v in saved.values() if len(v) > 5):,} active projects have a link, {sum(v[3] > 0 for v in saved.values()):,} couldn't be read last time")
    return 0


if __name__ == "__main__":
    sys.exit(main())
