#!/usr/bin/env python3
"""What kind of homes each project has (condo apartments, townhouses, semi-detached or detached houses), and where the
communities on builders' sites are.

    python project_types.py         # writes project_types.json (a few minutes at most)

HCRA's list only says "condo", which in Ontario is a form of ownership: many of its projects are townhouses or houses on
a private road. No public list says which, so of() works it out, best evidence first:

  p  new-building permits at the project's address (Toronto, Hamilton, Kitchener and Cambridge)
  n  the project's name ("... Towns", "... Lofts")
  w  the wording of its page on the builder's site
  s  its size: with more than 150 homes and no other sign it's taken for an apartment building. The permits agree
     for 270 of the 273 such projects that have one (December 2026). Smaller ones are too mixed to guess.

Anything else has no known type, and the site says so.

The builders' pages are read for a second reason: HCRA's list has no freehold communities, so their own page is the only
place that says where they are. community_places.py finds the town, and an address or a map pin if there is one.

project_types.json: {"fetched", "permits": {"address|municipality": {type: permits}},
                     "pages": {link: [checked, types, town, "latitude, longitude" or address or ""]}}
Types: a condo apartment, t townhouse, s semi-detached, h detached.

Permits: contains information licensed under the Open Government Licence - Toronto, the Open Government License - City of
Cambridge and the Open Government Licence - The Corporation of the City of Kitchener, and public sector Data made available
under the City of Hamilton's Open Data Licence. (Mississauga's terms include an indemnity and Waterloo's file has no licence,
so neither is used.) Builders' pages: robots.txt is followed, each page is read about once a month, and only this is kept.
Standard library only. Whatever can't be reached keeps its last copy, so a refresh never fails on this.
"""

import concurrent.futures as cf
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import date, timedelta
from html.parser import HTMLParser

import builder_pages as bp
import community_places as cp
import project_places as pp
import toronto_orders as to

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "project_types.json")
TYPES = {"a": "Condo apartment", "t": "Townhouse", "s": "Semi-detached", "h": "Detached"}
BIG = 150                   # more homes than this with no other sign: apartments
CONDO_NAME_UNITS = 40       # outside Toronto, "Condominiums" in the name of a smaller project says little
MAX_AGE = 27                # days between looks at a builder's page
BUDGET = 6 * 60             # seconds for builders' pages; the rest waits for the next run

# City: (table, filter, address fields, type fields)
ARCGIS = {
    "Hamilton": ("https://services.arcgis.com/rYz782eMbySr2srL/arcgis/rest/services/Building_and_Demolition_Permits_2017_to_Present/FeatureServer/6",
                 "WORKCLASS='New Construction'", ("ORIGINALADDRESS1",), ("PERMITCLASS",)),
    "Kitchener": ("https://services1.arcgis.com/qAo1OsXi67t7XgmS/arcgis/rest/services/Building_Permits/FeatureServer/0",
                  "WORK_TYPE IN ('New','New Construction') AND PERMIT_TYPE LIKE '%Residential Building%'", ("FOLDERNAME",), ("SUB_WORK_TYPE",)),
    "Cambridge": ("https://services5.arcgis.com/LTaPSxJTf948f8sm/arcgis/rest/services/Building%20Permits/FeatureServer/0",
                  "WORKDESC IN ('New','New Repeat') AND FOLDERDESC LIKE '%Resid%'", ("HOUSE_NUMBER", "STREET_NAME"), ("FOLDERDESC", "SUBDESC")),
}
TORONTO_FIELDS = ("STREET_NUM", "STREET_NAME", "STREET_TYPE", "STREET_DIRECTION")
# How the cities word it, first match wins. A building of three or more homes counts as apartments.
PERMIT_KINDS = [(None, r"accessory|garage|carport|deck|porch|suite|additional|shed|pool|solar|student|structure permit"),
                ("t", r"town ?ho(?:use|me)|row ?house|stacked"), ("a", r"apartment|mixed use/res|multiple dwelling|multi unit residential|^3\+ unit"),
                ("s", r"semi-?[ -]?detached"), ("h", r"single (?:family|detached)|^(?:sfd|2 unit) - detached")]


# ---- the project's name ------------------------------------------------------------------------
TOWN = r"town(?:s|es|homes?|houses?|manors?)\b|town (?:homes?|houses?)\b|row ?(?:homes?|houses?)\b"
NAME_T = re.compile(rf"\b(?:{TOWN}|stacked\b)", re.I)
NAME_S = re.compile(r"\bsemis\b|\bsemi[- ]?detached\b", re.I)
NAME_H = re.compile(r"(?<!semi)(?<!semi-)(?<!semi )\bdetached\b|\bsingles\b|\bsingle[- ]family\b", re.I)
NAME_A = re.compile(r"\blofts?\b|\btowers?\b(?! (?:hill|road|rd|line))|\bapartments?\b|\b(?:high|mid)[- ]?rise\b|\bpenthouses?\b", re.I)
NAME_CONDO = re.compile(rf"\bcondo(?:s|miniums?)?\b(?![ -]+(?:{TOWN}|bungalow|homes?\b|corp|plan\b|project))", re.I)
NOT_FLATS = re.compile(r"vacant land|common elements?|bungalow", re.I)      # condos of land or roads


def from_name(name, city, units):
    """The types a project's name states: 'Link Condos + Towns' -> 'at'."""
    flats = NAME_A.search(name) or (NAME_CONDO.search(name) and not NOT_FLATS.search(name) and (to.in_toronto(city) or units > CONDO_NAME_UNITS))
    return "".join(k for k, hit in zip("atsh", (flats, NAME_T.search(name), NAME_S.search(name), NAME_H.search(name))) if hit)


# ---- building permits ---------------------------------------------------------------------------
STREET_KINDS = {to.SHORT.get(w, w) for w in pp.TYPES - pp.WAYS}


def permit_kind(text):
    return next((k for k, rx in PERMIT_KINDS if re.search(rx, text or "", re.I)), None)


def from_permits(found, units):
    """The types that new-building permits at an address show. One permit for a house says little about a larger project:
    it may be a single lot, or the house that stood there before."""
    big = "".join(k for k in "at" if found.get(k))
    return big + "".join(k for k in "sh" if found.get(k, 0) >= 3 or (found.get(k) and not big and found[k] * 5 >= units))


def arcgis(url, where, fields):
    out = []
    while True:
        q = urllib.parse.urlencode({"where": where, "outFields": ",".join(fields), "returnGeometry": "false", "orderByFields": "OBJECTID",
                                    "resultOffset": len(out), "resultRecordCount": 1000, "f": "json"})
        with urllib.request.urlopen(urllib.request.Request(f"{url}/query?{q}", headers={"User-Agent": bp.UA}), timeout=60) as r:
            got = json.load(r)
        if "features" not in got:
            raise ValueError(str(got.get("error"))[:200])
        out += [f["attributes"] for f in got["features"]]
        if len(got["features"]) < 1000 and not got.get("exceededTransferLimit"):
            return out


def bare(key):
    """An address without its kind of street: '53 BLENHEIM RD' -> '53 BLENHEIM'."""
    w = key.split()
    return " ".join(x for i, x in enumerate(w) if i < 2 or x not in STREET_KINDS)


def count_permits(rows, address_fields, type_fields, city, wanted):
    """{"address|city": {type: permits}} for the wanted addresses."""
    out, by_bare = {}, {}
    for k in wanted:
        if k.endswith("|" + city):
            by_bare.setdefault(bare(k.split("|")[0]), []).append(k)
    for r in rows:
        kind = permit_kind(" / ".join(str(r.get(f) or "") for f in type_fields))
        address = re.split(r"\s+-\s+", " ".join(str(r.get(f) or "") for f in address_fields))[0]       # "24 Morrison Rd - Block D"
        full = to.address_key(address)
        keys = {f"{k}|{city}" for k in (full, to.address_key(" ".join(str(r.get(f) or "") for f in address_fields[:2])) if len(address_fields) == 4 else full)}
        if city == "hamilton" and full == bare(full):       # it files "53 Blenheim", without "Rd"
            keys.update(by_bare.get(full, ()))
        for key in keys & wanted if kind and full else ():
            at = out.setdefault(key, {})
            at[kind] = at.get(kind, 0) + 1
    return out


def city_of(city):
    return "toronto" if to.in_toronto(city) else pp.town_of(city or "").lower()


def permit_keys(address, city):
    return [f"{k}|{city_of(city)}" for k in to.address_keys(address)]


def project_addresses(root=ROOT):
    try:
        with open(os.path.join(root, "docs", "data", "projects.json"), encoding="utf-8") as f:
            return {k for p in json.load(f) if p[3] for k in permit_keys(p[3], p[2])}
    except OSError:
        return set()


def permits(old, wanted):
    """The permits of every city. A city that can't be read keeps its last copy."""
    def one(city):
        if city == "Toronto":
            rows = [r for d in to.PERMITS for r in to.rows(d, TORONTO_FIELDS + ("STRUCTURE_TYPE",), PERMIT_TYPE=["New Building", "New Houses"])]
            return len(rows), count_permits(rows, TORONTO_FIELDS, ("STRUCTURE_TYPE",), "toronto", wanted)
        url, where, address, kind = ARCGIS[city]
        rows = arcgis(url, where, address + kind)
        return len(rows), count_permits(rows, address, kind, city.lower(), wanted)
    out, cities = {}, ("Toronto", *ARCGIS)
    with cf.ThreadPoolExecutor(len(cities)) as pool:
        for city, job in [(c, pool.submit(one, c)) for c in cities]:
            last = {k: v for k, v in old.items() if k.endswith("|" + city.lower())}
            try:
                n, found = job.result()
                if not n or len(found) < 0.7 * len(last):
                    raise ValueError(f"only {len(found)} projects matched, {len(last)} last time")
            except Exception as e:              # a problem at a city must not stop the weekly refresh
                print(f"::warning::{city} building types not refreshed, keeping the last copy: {e}")
                found = last
            out.update(found)
    return dict(sorted(out.items()))


# ---- the builder's page -------------------------------------------------------------------------
class Text(HTMLParser):
    """The words of a page, one item per block of text, without menus, footers and forms."""
    SKIP = {"script", "style", "noscript", "nav", "header", "footer", "svg", "template", "select", "form", "iframe"}
    INLINE = {"a", "b", "i", "em", "strong", "span", "sup", "sub", "small", "u", "font", "mark"}

    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.skip, self.parts = [], [""]
        try:
            self.feed(page)
            self.close()
        except AssertionError:                  # hopelessly broken markup: keep what was read
            pass
        self.parts = list(dict.fromkeys(p for p in (re.sub(r"\s+", " ", p).strip() for p in self.parts) if p))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("name") or a.get("property") or "").lower() in ("description", "og:description", "og:title"):
            self.parts += [a.get("content") or "", ""]
        if tag in self.SKIP:
            self.skip.append(tag)
        if tag not in self.INLINE:
            self.parts.append("")

    def handle_endtag(self, tag):
        if tag in self.skip:
            while self.skip.pop() != tag:
                pass
        if tag not in self.INLINE:
            self.parts.append("")

    def handle_data(self, data):
        if not self.skip:
            self.parts[-1] += data


PAGE_T = re.compile(r"\btown ?-?(?:homes?|houses?)\b|\brow ?houses?\b|\b(?:freehold|urban|stacked|condo|executive|luxury|modern|lane|street|storey|load|new|boutique|bungalow|bungaloft) towns\b"
                    r"|\btowns (?:and|&|from|for sale|starting)|(?:&|\band|,) towns\b|^towns\b", re.I)
PAGE_S = re.compile(r"\bsemis\b|\bsemi[- ]?detached\b", re.I)
PAGE_H = re.compile(r"(?<!semi)(?<!semi-)(?<!semi )(?<!semi–)\bdetached\b(?! (?:garage|condo|town|accessory))|\bsingles\b|\bsingle[- ]family\b|\bestate homes?\b"
                    r"|\bbungal(?:ow|oft)s?\b(?![- ](?:town|semi|condo|loft town))|\b[3-9]\d ?(?:['’′]|ft\.?|feet|foot|-foot)[- ]*(?:wide )?lots?\b", re.I)
PAGE_A = re.compile(r"(?<!basement )(?<!accessory )(?<!legal )\bapartments\b(?! for rent)|\bapartment (?:buildings?|homes|residences?|living)\b|\bpenthouses?\b|\b(?:mid|high)[- ]rise\b(?! communit)|\bcondo(?:minium)? (?:suites?|units?|towers?|buildings?|residences?|apartments?)\b"
                    r"|\b(?:[4-9]|[1-9]\d)[- ]stor(?:ey|eys|y|ies)\b(?! (?:commercial|office|hotel|parking))", re.I)
PAGE_CONDO = re.compile(rf"\bcondo(?:s|miniums?)\b(?![ -]+(?:{TOWN}|bungal|fees?|corp))", re.I)
FLATS = re.compile(r"(?<!primary )(?<!master )(?<!principal )(?<!law )(?<!ensuite )(?<!owner’s )(?<!owner's )(?<!private )\bsuites\b|(?<!design )(?<!decor )(?<!décor )\bstudios?\b(?! (?:tour|visit))|\blobby\b|\bconcierge\b|\belevators?\b|\b(?:one|1)[- ]bed", re.I)
# A paragraph about a company and its other work, not this community.
COMPANY = re.compile(r"\b(?:past|previous|other) projects\b|\b(?:the|our) firm\b|\breputation for\b|\bsales team\b|\bmarketing complete\b", re.I)


def from_page(parts):
    """The types a community's page names."""
    parts = [p for p in parts if not COMPANY.search(p)]
    text = "\n".join(parts)
    flats = PAGE_A.search(text) or (PAGE_CONDO.search(text) and FLATS.search(text))
    hits = (flats, any(PAGE_T.search(p) for p in parts), PAGE_S.search(text), PAGE_H.search(text))
    return "".join(k for k, hit in zip("atsh", hits) if hit)


def read_site(links, stop, names, towns):
    """{link: [types, town, spot], or None if it couldn't be read} for the pages of one site there was time for. Text on
    most of its pages is the site's own, not the community's, so it's left out. names: {link: community}. towns: a pattern
    from community_places, which also says what a spot is."""
    at, robots, pages, out = urllib.parse.urlsplit(links[0]), urllib.robotparser.RobotFileParser(), {}, {}
    try:
        robots.parse(bp.get(f"{at.scheme}://{at.netloc}/robots.txt", 100_000)[1].splitlines())
    except Exception:
        robots.parse([])
    for link in links:
        if time.monotonic() > stop:
            break
        out[link] = None
        if not robots.can_fetch(bp.UA, link):
            continue
        page, parts = "", []
        for wait in (3, 0):
            try:
                page = bp.get(link, 3_000_000)[1]
                parts = Text(page).parts
                break
            except (urllib.error.HTTPError, bp.Blocked):      # an answer, just not the page
                break
            except Exception:
                time.sleep(wait)
        if parts and not any(bp.WAITING.search(p) for p in parts[:3]):
            pages[link] = page, parts
        time.sleep(0.5)
    seen, spots = {}, {}
    for page, parts in pages.values():
        for p in parts:
            seen[p] = seen.get(p, 0) + 1
        for spot in cp.pins(page) | set(cp.addresses(towns, parts)):
            spots[spot] = spots.get(spot, 0) + 1
    common = {p for p, n in seen.items() if len(pages) > 1 and n >= max(2, 0.6 * len(pages))}
    shared = {spot for spot, n in spots.items() if n > 1}           # a sales office, or a map of all communities
    for link, (page, parts) in pages.items():
        title = re.search(r"<title[^>]*>([^<]*)", page, re.I)
        where = cp.place(towns, names.get(link, ""), link, html.unescape(title[1]) if title else "", page, parts, common, shared)
        out[link] = [from_page([p for p in parts if p not in common]), *(where or ("", ""))]
    return out


def pages(old, links, today, towns=None):
    """({link: [checked, types, town, spot]}, sites read). links: {link: community, or "" for a listed project}. A site is read
    again when one of its pages is new or was last read a month ago. A page that can't be read, which happens to about one in
    twenty, keeps what it had and is tried again next time."""
    sites, limit = {}, (today - timedelta(days=MAX_AGE)).isoformat()
    for link in sorted(links):
        sites.setdefault(bp.site_key(link), []).append(link)
    todo = [ls for ls in sites.values() if any(old.get(link, [""])[0] <= limit or len(old[link]) < 4 for link in ls)]
    out, stop = {k: v for k, v in old.items() if k in links}, time.monotonic() + BUDGET
    with cf.ThreadPoolExecutor(16) as pool:     # different sites, so each one still gets a page at a time
        for ls, found in zip(todo, pool.map(lambda ls: read_site(ls, stop, links, towns), todo)):
            for link, got in found.items():
                if got is not None:
                    out[link] = [today.isoformat(), *got]
                else:
                    out[link] = (out.get(link, []) + ["", "", "", ""][len(out.get(link, [])):])
    return dict(sorted(out.items())), len(todo)


def towns():
    """Towns with at least two projects in HCRA's list, from the last build. One could be a typing mistake."""
    count = {}
    try:
        with open(os.path.join(ROOT, "docs", "data", "projects.json"), encoding="utf-8") as f:
            for p in json.load(f):
                if p[1] and p[2]:
                    count[p[2].strip().lower()] = count.get(p[2].strip().lower(), 0) + 1
    except OSError:
        pass
    return [c for c, n in count.items() if n > 1]


# ---- all together -------------------------------------------------------------------------------
def of(name, city, address, units, link, data):
    """[types, how it's known] of a project, or None. link: its page on the builder's site."""
    found = {}
    for key in permit_keys(address, city) if address else ():
        for k, n in data.get("permits", {}).get(key, {}).items():
            found[k] = found.get(k, 0) + n
    named, built = from_name(name, city, units), from_permits(found, units)
    if "t" in named and "a" not in named:       # cities file stacked townhouses as apartment buildings
        built = built.replace("a", "")
    if built:
        return ["".join(k for k in TYPES if k in built + ("t" if "t" in named else "")), "p"]
    if named:
        return [named, "n"]
    read = data.get("pages", {}).get(link, ["", ""])[1] if link else ""
    if read:
        return [read, "w"]
    return ["a", "s"] if units > BIG else None


def label(found):
    """['th', 'n'] -> 'Townhouse, detached'; from its size alone: 'Probably condo apartment'. typeLabel() in app.js must agree."""
    if not found:
        return ""
    text = ", ".join(TYPES[k] for k in found[0]).capitalize()
    return f"Probably {text.lower()}" if found[1] == "s" else text


def main():
    old = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    with open(bp.OUT, encoding="utf-8") as f:
        rows = json.load(f).values()
    links = {link: "" for row in rows if len(row) > 5 for link in row[5].values()} | {link: name for row in rows for name, link in row[4]}
    today, wanted = date.today(), project_addresses()
    with cf.ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(permits, old.get("permits", {}), wanted), pool.submit(pages, old.get("pages", {}), links, today, cp.city_words(towns()))
        at, (read, sites) = a.result(), b.result()
    line = lambda d: ",\n".join(f"{json.dumps(k, ensure_ascii=False)}:{json.dumps(v)}" for k, v in d.items())
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(f'{{"fetched":"{today.isoformat()}","permits":{{\n{line(at)}\n}},"pages":{{\n{line(read)}\n}}}}\n')
    print(f"{len(at):,} project addresses with new-home permits. {sum(bool(v[1]) for v in read.values()):,} of {len(read):,} community pages "
          f"name a type of home, {sum(bool(v[2]) for v in read.values()):,} a town and {sum(bool(v[3]) for v in read.values()):,} an exact place ({sites:,} sites read)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
