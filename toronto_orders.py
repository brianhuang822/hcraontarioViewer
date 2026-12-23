#!/usr/bin/env python3
"""City of Toronto building orders and permits at new buildings, for the site's condo project pages.

    python toronto_orders.py        # writes toronto_orders.json (about 20 requests)

City inspectors write these, so a builder can't settle them away the way it can a warranty dispute. The site shows
them as facts and leaves them out of the score: they cover Toronto only, and an order says nothing about who was at fault.

Two open datasets are joined on the street address: building permits (type "New Building": still open, or closed
since 2017) and building violations. An order counts when it was issued between the permit's issue and its closing.
Orders for one unit, signs, fires and grow operations are left out. Their descriptions sometimes name people, so
only the date, the kind of order and the date it was closed are kept.

It also notes how far each project's address has got at the city: a planning application, then a building permit applied
for, a partial permit (often for digging and foundations), then the building permit. Only addresses of projects on the
site are kept, taken from the last build, so a new project gets this a week later.

Contains information licensed under the Open Government Licence - Toronto (https://open.toronto.ca/open-data-licence/).
Standard library only. If the city's site can't be reached the old file is kept, so a refresh never fails on this.
"""

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "toronto_orders.json")
API = "https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action/"
UA = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
PERMITS = ("building-permits-active-permits", "building-permits-cleared-permits")
PLANNING = "development-applications"
STAGES = ("planning", "applied", "partial", "closed", "issued")      # least to most advanced; an open permit outranks a closed one
APPLICATIONS = {"OZ": "rezoning", "SA": "site plan", "CD": "condominium", "SB": "subdivision"}
DEAD_ENDS = ("Abandoned", "Refus", "Pending Cancellation", "Cancelled", "Inactive")      # the application led nowhere
VIOLATIONS = "building-construction-demolition-violations"
PAGE = 20000
# Order folders that say nothing about how a new building was built.
SKIP_SECTIONS = {"SNP", "SIC", "CSP", "MGO", "FDA"}      # signs, grow operations, fire damage
ONE_UNIT_RE = re.compile(r"\b(suite|unit|apt|apartment)\b[\s.#:-]*\d", re.I)
TORONTO = {"toronto", "etobicoke", "north york", "scarborough", "east york", "york"}
SHORT = {"AVENUE": "AVE", "AV": "AVE", "STREET": "ST", "STR": "ST", "ROAD": "RD", "DRIVE": "DR", "BOULEVARD": "BLVD",
         "CRESCENT": "CRES", "COURT": "CRT", "CT": "CRT", "CIRCLE": "CRCL", "PLACE": "PL", "SQUARE": "SQ",
         "TERRACE": "TER", "PARKWAY": "PKWY", "WEST": "W", "EAST": "E", "NORTH": "N", "SOUTH": "S"}


def address_key(s):
    """'10 Prince Arthur Avenue, Unit 5' -> '10 PRINCE ARTHUR AVE'. "" without a street number."""
    s = (s or "").split(",")[0].upper().replace("'", "").replace("’", "")
    s = re.sub(r"^\s*(\d+)\s*(?:-|&|AND|/)\s*\d+\b", r"\1", s)               # 10-20 Main St: filed under 10
    words = re.sub(r"[^A-Z0-9 ]", " ", s).split()
    return " ".join(SHORT.get(w, w) for w in words) if len(words) > 1 and words[0][0] in "123456789" else ""


def split_address(s):
    """'46 & 54 Touraine; Phase 2' -> ([46, 54], 'Touraine'). A range counts every number on that side of the street."""
    s = re.sub(r"\b(St|Ave|Rd|Blvd|Dr)\.?,?\s*([NSEW])\b\.?", r"\1 \2", s or "", flags=re.I)
    m = re.match(r"\s*((?:\d+[A-Za-z]?\s*(?:,|&|-|–|/|and\b|to\b)\s*)*\d+[A-Za-z]?),?\s+([^,;(]+)", s, re.I)
    if not m:
        return [], ""
    out, last = [], 0
    for sep, n in re.findall(r"(-|–|to|)\s*(\d+)", m[1], re.I):
        n = int(n)
        if sep and 0 < n - last <= 100:
            out += range(last + 1, n) if (n - last) % 2 else range(last + 2, n, 2)
        out.append(n)
        last = n
    return list(dict.fromkeys(out)), re.split(r"\s*(?:&|/|\band\b)\s*", m[2], flags=re.I)[0]


def address_keys(s):
    """Every address a project may be filed under: '212-216 Dundas St.E.' -> 212, 214 and 216 DUNDAS ST E."""
    numbers, street = split_address(s)
    street = address_key("1 " + street)[2:]
    return [f"{n} {street}" for n in numbers] if street else []


def in_toronto(city):
    return (city or "").strip().lower() in TORONTO


def day(v):
    v = str(v or "")[:10]
    return v if re.fullmatch(r"\d{4}-\d\d-\d\d", v) else ""


def order_kind(row):
    kind = (row.get("SUBTYPE") or "").strip() or "Order"
    return kind + " (no permit)" if "No Permit" in (row.get("WORK") or "") else kind


def join(permits, violations):
    """{address: [permit issued, closed or "", [[order issued, kind, closed or ""], ...]]}, orders oldest first."""
    out = {}
    for p in permits:
        key = address_key(" ".join(str(p.get(k) or "") for k in ("STREET_NUM", "STREET_NAME", "STREET_TYPE", "STREET_DIRECTION")))
        issued, closed = day(p.get("ISSUED_DATE")), day(p.get("COMPLETED_DATE"))
        if not key or not issued:
            continue
        old = out.setdefault(key, [issued, closed, []])      # several permits: from the first issue to the last closing
        old[0] = min(old[0], issued)
        old[1] = max(old[1], closed) if old[1] and closed else ""
    for v in violations:
        site, on = out.get(address_key(f"{v.get('STREETNUM') or ''} {v.get('STREET') or ''}")), day(v.get("INDATE"))
        if not site or not on or on < site[0] or (site[1] and on > site[1]) or v.get("FOLDERSECTION") in SKIP_SECTIONS:
            continue
        if (v.get("UNIT") or "").strip() or ONE_UNIT_RE.search(v.get("DESCRIPTION") or ""):
            continue
        site[2].append([on, order_kind(v), day(v.get("FINALDATE"))])
    for site in out.values():
        site[2].sort()
    return dict(sorted(out.items()))


def stages(permits, plans, wanted, sites=None):
    """{address: [stage, date, status at the city]}: how far each wanted address has got, by its latest file there."""
    out = {}

    def add(row, stage, on, status):
        parts = [str(row.get(k) or "") for k in ("STREET_NUM", "STREET_NAME", "STREET_TYPE", "STREET_DIRECTION")]
        for key in {address_key(" ".join(parts)), address_key(" ".join(parts[:2]))} & wanted:        # "33 Yorkville", without "Ave"
            if on and not status.startswith(DEAD_ENDS):
                new = [stage, on, status]
                out[key] = max(out.get(key, new), new, key=lambda v: (STAGES.index(v[0]), v[1]))
    for key, (_, closed, _) in (sites or {}).items():
        if key in wanted and closed:
            out[key] = ["closed", closed, ""]
    for p in permits:
        issued, status = day(p.get("ISSUED_DATE")), (p.get("STATUS") or "").strip()
        if p.get("PERMIT_TYPE") != "Partial Permit":
            add(p, "issued" if issued else "applied", issued or day(p.get("APPLICATION_DATE")), status)
        elif issued:
            add(p, "partial", issued, status)
    for p in plans:
        kind = APPLICATIONS.get(p.get("APPLICATION_TYPE"))
        if kind:
            add(p, "planning", day(p.get("DATE_SUBMITTED")), f"{kind}, {(p.get('STATUS') or '').strip().lower() or 'no status'}")
    return dict(sorted(out.items()))


def project_addresses():
    """Addresses of the Toronto condo projects in the last build."""
    try:
        with open(os.path.join(ROOT, "docs", "data", "projects.json"), encoding="utf-8") as f:
            return {k for p in json.load(f) if in_toronto(p[2]) for k in address_keys(p[3])}
    except OSError:
        return set()


def call(action, **params):
    url = f"{API}{action}?{urllib.parse.urlencode(params)}"
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=90) as r:
                data = json.load(r)
            if data.get("success"):
                return data["result"]
            raise RuntimeError(f"{action}: the city's API answered without success")
        except (OSError, ValueError, RuntimeError):
            if attempt == 3:
                raise
            time.sleep(3 * 2 ** attempt)


def rows(dataset, fields, **filters):
    found = [r["id"] for r in call("package_show", id=dataset)["resources"] if r.get("datastore_active")]
    if not found:
        raise RuntimeError(f"{dataset}: no searchable table")
    out = []
    while True:
        params = {"resource_id": found[0], "fields": ",".join(fields), "limit": PAGE, "offset": len(out), "sort": "_id"}
        if filters:
            params["filters"] = json.dumps(filters)
        got = call("datastore_search", **params)["records"]
        out += got
        if len(got) < PAGE:
            return out


def main():
    old = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    try:
        permits = [p for d in PERMITS for p in rows(
            d, ("STREET_NUM", "STREET_NAME", "STREET_TYPE", "STREET_DIRECTION", "ISSUED_DATE", "COMPLETED_DATE"),
            PERMIT_TYPE="New Building")]
        violations = rows(VIOLATIONS, ("STREETNUM", "STREET", "UNIT", "INDATE", "FINALDATE", "FOLDERSECTION", "SUBTYPE", "WORK", "DESCRIPTION"))
        sites = join(permits, violations)
        where = ("STREET_NUM", "STREET_NAME", "STREET_TYPE", "STREET_DIRECTION", "STATUS")
        at = stages(rows(PERMITS[0], where + ("PERMIT_TYPE", "APPLICATION_DATE", "ISSUED_DATE"), PERMIT_TYPE=["New Building", "New Houses", "Partial Permit"]),
                    rows(PLANNING, where + ("APPLICATION_TYPE", "DATE_SUBMITTED")), project_addresses(), sites)
        if len(sites) < 0.8 * len(old.get("sites", {})) or not sites:
            raise RuntimeError(f"only {len(sites):,} buildings, {len(old.get('sites', {})):,} last time")
    except Exception as e:      # a problem at the city must not stop the weekly refresh
        print(f"::warning::Toronto building orders not refreshed, keeping the last copy: {e}")
        return 0
    lines = ",\n".join(f"{json.dumps(k)}:{json.dumps(v, separators=(',', ':'))}" for k, v in sites.items())
    at_lines = ",\n".join(f"{json.dumps(k)}:{json.dumps(v)}" for k, v in at.items())
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(f'{{"fetched":"{date.today().isoformat()}","sites":{{\n{lines}\n}},"stages":{{\n{at_lines}\n}}}}\n')
    print(f"{len(sites):,} new buildings, {sum(bool(s[2]) for s in sites.values()):,} with an order while being built "
          f"({sum(len(s[2]) for s in sites.values()):,} orders). {len(at):,} project addresses with a permit or planning file")
    return 0


if __name__ == "__main__":
    sys.exit(main())
