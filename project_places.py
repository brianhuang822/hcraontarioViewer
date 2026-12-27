#!/usr/bin/env python3
"""Map locations for condo projects that are pending or in progress, for reported ones (project_reports.py), and for
communities whose page on the builder's site gives an address or a map pin (community_places.py).

    python project_places.py        # adds missing places to project_places.json (one or two requests per new address)

Addresses are looked up in Natural Resources Canada's geolocation service, once each. It guesses when it doesn't know
an address, so a result only counts when its street name matches and it lies near the project's own city. A result
without the house number is kept as "street", which the map shows as approximate. Anything else is left off the map.

A pin has no address to compare, so it only counts near the community's town, and not at an office of its builder.

project_places.json: {"address|city": [checked, latitude, longitude, "address", "street", "corner" or "pin"] or [checked]}
For a pin the key starts with its latitude and longitude. An address in SPLIT also has the municipality it's in at the end.

Contains information licensed under the Open Government Licence - Canada (https://open.canada.ca/en/open-government-licence-canada).
Standard library only. If the service is down the old file is kept, so a refresh never fails on this.
"""

import concurrent.futures as cf
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta

import toronto_orders as to

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "project_places.json")
API = "https://geolocator.api.geo.ca/"
UA = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
WORKERS = 2                 # with more at once the service answers with empty lists
RETRY_DAYS = 180            # an address that wasn't found may be on a new street
NEAR_KM, FAR_KM = 12, 60    # from the centre of the project's city: when the result is filed under another town, and under the same one
BUDGET = 15 * 60            # seconds per run; the rest waits for the next one

LONG = {"ST": "STREET", "STR": "STREET", "AVE": "AVENUE", "AV": "AVENUE", "RD": "ROAD", "DR": "DRIVE", "BLVD": "BOULEVARD", "CRES": "CRESCENT",
        "CR": "CRESCENT", "CRT": "COURT", "CT": "COURT", "PKWY": "PARKWAY", "PL": "PLACE", "SQ": "SQUARE", "TERR": "TERRACE", "TER": "TERRACE",
        "LN": "LANE", "CIR": "CIRCLE", "HWY": "HIGHWAY", "TR": "TRAIL", "GDNS": "GARDENS", "N": "NORTH", "S": "SOUTH", "E": "EAST", "W": "WEST",
        "MT": "MOUNT", "CON": "CONCESSION", "REG": "REGIONAL"}
TYPES = {"STREET", "AVENUE", "ROAD", "DRIVE", "BOULEVARD", "CRESCENT", "COURT", "PARKWAY", "PLACE", "SQUARE", "TERRACE", "LANE", "CIRCLE", "WAY",
         "GATE", "TRAIL", "GARDENS", "HIGHWAY", "LINE", "PATH", "GROVE", "HEIGHTS", "HILL", "NORTH", "SOUTH", "EAST", "WEST", "CONCESSION"}
# The service files streets under the municipality, so look for a village's or suburb's streets there.
INSIDE = {"Toronto": "scarborough|etobicoke|north york|east york|york|weston|willowdale", "Clarington": "bowmanville|courtice|newcastle|newcastle village",
          "Halton Hills": "georgetown|acton", "Hamilton": "stoney creek|ancaster|dundas|waterdown|binbrook|mount hope|carlisle|flamborough|glanbrook",
          "Ottawa": "orleans|gloucester|kanata|stittsville|nepean|manotick|carp|rockcliffe park|barrhaven|vanier|greely", "Vaughan": "woodbridge|maple|concord|kleinburg",
          "Whitchurch-Stouffville": "stouffville", "Whitby": "brooklin", "Caledon": "bolton|caledon east", "New Tecumseth": "alliston|tottenham",
          "Bradford West Gwillimbury": "bradford|west gwillimbury|bondhead", "East Gwillimbury": "holland landing|sharon|mount albert|queensville", "King": "king city|schomberg|nobleton",
          "Georgina": "keswick|sutton|jacksons point", "Pelham": "fonthill", "Lincoln": "beamsville|vineland|jordan station", "West Lincoln": "smithville",
          "Fort Erie": "ridgeway|crystal beach", "Brant": "paris", "Centre Wellington": "fergus|elora|west garafraxa", "Prince Edward": "picton|wellington",
          "The Blue Mountains": "blue mountains|thornbury|craigleith", "Haldimand": "caledonia|dunnville|jarvis|townsend", "Norfolk": "simcoe|port dover|delhi|port rowan",
          "Kawartha Lakes": "lindsay|bobcaygeon|kirkfield", "Middlesex Centre": "komoka|kilworth|kilworth heights|ilderton", "Clarence-Rockland": "rockland|clarence",
          "Scugog": "port perry", "Wilmot": "new hamburg|baden", "Woolwich": "elmira", "Niagara-On-The-Lake": "niagara on the lake|st. davids|virgil",
          "Central Elgin": "port stanley|belmont", "Loyalist": "amherstview|odessa", "Greater Napanee": "napanee", "Selwyn": "lakefield", "Saugeen Shores": "port elgin|saugeen", "Ramara": "longford", "Trent Hills": "hastings",
          "Clearview": "creemore|stayner|nottawa", "Mapleton": "drayton|moorefield", "Springwater": "midhurst|elmvale|minesing", "Perth East": "shakespeare|milverton",
          "North Middlesex": "ailsa craig|parkhill", "West Elgin": "rodney|west lorne", "Greater Sudbury": "hanmer|val caron|chelmsford|azilda", "South-West Oxford": "mount elgin",
          "Zorra": "thamesford|embro", "St. Clair": "corunna|courtright", "Oro-Medonte": "craighurst|horseshoe valley", "Alnwick/Haldimand": "grafton", "Hamilton Township": "baltimore",
          "Plympton-Wyoming": "wyoming|camlachie", "Essa": "angus", "Guelph/Eramosa": "rockwood", "Wellington North": "arthur|mount forest", "Thames Centre": "dorchester"}
TOWN = {v: k for k, vs in INSIDE.items() for v in vs.split("|")}
# Places that are in two municipalities. The service files each street under its own, which tells where an address is.
SPLIT = {"thornhill": ("Vaughan", "Markham")}
BORDER = {"thornhill": ("YONGE", "Vaughan", "Markham")}     # the street between them: even numbers are in the first, odd ones in the second
BY_HAND = {"10 gatineau drive|thornhill": "Vaughan"}         # on a street the service doesn't know yet
# Places the service knows by another name, or only by their main village.
SEAT = {"brant": "County of Brant", "norfolk": "Norfolk County", "king": "King City", "springwater": "Midhurst", "sudbury": "Greater Sudbury", "st thomas": "St. Thomas",
        "sault ste marie": "Sault Ste. Marie", "west lincoln": "Smithville", "north dumfries": "Ayr", "muskoka lakes": "Port Carling", "georgian bay": "Port Severn"}


WAYS = {"NORTH", "SOUTH", "EAST", "WEST"}


def place_key(addr, city):
    return f"{(addr or '').strip().lower()}|{(city or '').strip().lower()}"


def words(s):
    """'116 Avenue Rd. N.' -> ['116', 'AVENUE', 'ROAD', 'NORTH']: spelled out, but not the St. of 'St. Clair'."""
    w = re.sub(r"[^A-Z0-9 ]", " ", re.sub(r"['’]", "", re.sub(r"\b(ST|RD|AVE|DR|BLVD|CRES)\.?([NSEW])\b", r"\1 \2", (s or "").upper()))).split()
    return [x if i == 0 or (i == 1 and w[0].isdigit() and len(w) > 2 and x in ("ST", "S", "E", "N", "W")) else LONG.get(x, x) for i, x in enumerate(w)]


def queries(addr):
    """What to look up for an address: [(text, house number or "", [the words of each street]), ...], best first."""
    numbers, street = to.split_address(addr)
    if numbers:
        w = words(f"{numbers[0]} {street}")[1:]
        return [(f"{numbers[0]} {' '.join(w)}", str(numbers[0]), [w]), (" ".join(w), "", [w])] if w and name_of(w) else []
    addr = re.sub(r"^\s*(?:0|intersection|corner of|n/?a)\b[\s:]*", "", re.split(r"\s*[;(]", addr or "")[0], flags=re.I)
    parts = [words(x) for x in re.split(r"\s*(?:&|/|\band\b|\bat\b)\s*", addr, flags=re.I)]
    if len(parts) > 1:
        return [(f"{' '.join(parts[0])} & {' '.join(parts[1])}", "", parts[:2])] if parts[0] and parts[1] and not parts[0][0].isdigit() else []
    w = words(addr.split(",")[0])
    return [(" ".join(w), "", [w])] if w and name_of(w) and (len(w) > 1 or w[-1] not in TYPES) else []


def name_of(street):
    """The words that tell streets apart: 'BRIMLEY ROAD SOUTH' -> {'BRIMLEY'}."""
    w = [x for x in street if not re.fullmatch(r"\d+", x)] or street
    return set(w[:-1] if len(w) > 1 and w[-1] in TYPES and not set(w) - TYPES else set(w) - TYPES or w)


def km(a, b):
    x = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371 * math.hypot(x, math.radians(b[0] - a[0]))


def in_town(result, town):
    return result.get("name", "").partition(", ")[2].lower().split(",")[0].endswith(town.lower())


def pick(results, number, streets, centre, town=""):
    """[latitude, longitude, kind] of the first result that really is this address, or None. town: the project's municipality."""
    for r in results:
        at = (r.get("lat"), r.get("lng"))
        street, _, filed = r.get("name", "").partition(", ")
        filed = filed.lower().split(",")[0]
        if r.get("category") not in ("Street", "Intersection") or None in at \
                or km(at, centre) > (FAR_KM if town and filed.endswith(town.lower()) else NEAR_KM):
            continue
        got = set(words(street.replace("&", " ")))
        if not all(name_of(s) <= got for s in streets):
            continue
        kinds, kind_words = [set(s) & TYPES - WAYS - name_of(s) for s in streets], got & TYPES - WAYS
        if kind_words and any(k and not k & kind_words for k in kinds):
            continue                                    # Neighbourhood Circle isn't Neighbourhood Lane
        ways = {d for s in streets for d in s} & WAYS
        if got & WAYS and ways and not ways & got:
            continue                                    # the other end of the street
        kind = "corner" if len(streets) > 1 else "address" if number and number in got else "street"
        if len(streets) > 1 and r["category"] != "Intersection":
            continue
        if town and kind == "street" and not in_town(r, town) and got != set(streets[0]):
            continue                                    # Waterdown Road in the next town isn't North Waterdown Road
        return [round(at[0], 5), round(at[1], 5), kind]
    return None


def town_of(city):
    return TOWN.get(city.strip().lower(), city.strip())


def ask(q):
    url = API + "?" + urllib.parse.urlencode({"q": q, "lang": "en", "keys": "locate,geonames"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
                found = json.load(r)
            if found and isinstance(found, list):
                return found
            time.sleep(1 + attempt)                     # it answers [] when it's busy too, so ask again before believing it
        except (OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(2 * 2 ** attempt)
    return []


def centre_of(city):
    """[(latitude, longitude), ...] of the places in Ontario with this name, or of its municipality."""
    for name in dict.fromkeys([city.strip(), town_of(city), SEAT.get(town_of(city).lower(), city.strip())]):
        found = [(r["lat"], r["lng"]) for r in ask(f"{name}, Ontario")
                 if r.get("province") == "Ontario" and r.get("lat") is not None and re.split(r"[,(]", r.get("name", ""))[0].strip().lower() == name.lower()
                 and r.get("category") not in ("Street", "Intersection", "Lake", "River", "Creek", "Bay", "Island")]
        if found:
            return found[:3]
    return []


def split(addr, city, centres):
    """locate() for a city in SPLIT, with the municipality at the end: the one that knows the address best. None if neither does, or both equally."""
    found = []
    for town in SPLIT[city.strip().lower()]:
        others = {t.lower() for t in SPLIT[city.strip().lower()]} - {town.lower()}
        for text, number, streets in queries(addr):
            filed = [r for r in ask(f"{text}, {town}, Ontario") if town.lower() in r.get("name", "").lower().partition(", ")[2]
                     and not any(t in r["name"].lower().partition(", ")[2] for t in others)         # a corner on the border is in both
                     and {d for s in streets for d in s} & WAYS <= set(words(r["name"].partition(", ")[0]))]       # Clark Avenue West is in one, Clark Avenue in the other
            hit = next((h for h in (pick(filed, number, streets, c) for c in centres) if h), None)
            if hit:
                found.append([*hit, town])
                break
    exact = [f for f in found if f[2] != "street"] or found
    border, even, odd = BORDER.get(city.strip().lower(), ("", "", ""))
    numbers = [int(n) for _, n, streets in queries(addr) if n and border in streets[0]]
    if exact and numbers and border:            # the service has the middle of the road, so it can't tell the sides apart
        return [*exact[0][:3], odd if numbers[0] % 2 else even]
    return exact[0] if len(exact) == 1 else None


def locate(addr, city, centres):
    if city.strip().lower() in SPLIT:
        return split(addr, city, centres)
    town, asked = town_of(city), []
    for text, number, streets in queries(addr):         # first in the municipality itself: 1274 Bleams Road exists in two
        asked.append((ask(f"{text}, {town}, Ontario"), number, streets))
        for centre in centres:
            found = pick([r for r in asked[-1][0] if in_town(r, town)], number, streets, centre, town)
            if found:
                return found
    return next((found for results, number, streets in asked for centre in centres if (found := pick(results, number, streets, centre, town))), None)


PIN = re.compile(r"(\d\d\.\d+), (-\d\d\.\d+)")
PIN_KM = 15                 # some municipalities are large, and a pin has no street name to get wrong
AT_OFFICE_KM = 0.4


def offices(bid, root=ROOT):
    """Addresses of a builder, or of a group, in HCRA's record."""
    for folder, table, city in (("Builder", "builderSummary", "CITY"), ("Umbrella", "umbrellaSummary", "City")):
        try:
            with open(os.path.join(root, folder, f"{bid}.json"), encoding="utf-8") as f:
                rows = json.load(f).get(table) or []
            return {(r["ADDRESS"], r.get(city) or "") for r in rows if r.get("ADDRESS")}
        except (OSError, ValueError):
            pass
    return set()


def locate_pin(spot, town, centres, near_offices):
    """The pin as [latitude, longitude, "pin"], or None if it's far from the community's town or at its builder's office."""
    at = tuple(float(v) for v in PIN.fullmatch(spot).groups())
    if not any(km(at, c) <= PIN_KM for c in centres):
        return None
    for addr, city in near_offices:
        found = locate(addr, city or town, [at])
        if found and found[2] == "address" and km(at, found) < AT_OFFICE_KM:
            return None
    return [*at, "pin"]


def wanted(root=ROOT):
    """{key: (address, city)} of every project the map can show, from the last build and the latest reports, and of finished ones with
    a page in a city in SPLIT.
    For a pin there's a third item, the builder's offices."""
    out, builder = {}, {}
    try:
        with open(os.path.join(root, "docs", "data", "projects.json"), encoding="utf-8") as f:
            for p in json.load(f):
                if p[9].get("u"):
                    builder[p[9]["u"]] = p[5]
                if (p[1].startswith(("Pending", "In Progress")) or "h" in p[9] and p[2].strip().lower() in SPLIT) and p[2] and p[3] not in ("", "*"):
                    out[place_key(p[3], p[2])] = (p[3], p[2])
        with open(os.path.join(root, "project_reports.json"), encoding="utf-8") as f:
            for r in json.load(f)["projects"]:
                if r["addr"] and r["city"]:
                    out[place_key(r["addr"], r["city"])] = (r["addr"], r["city"])
        with open(os.path.join(root, "builder_pages.json"), encoding="utf-8") as f:
            communities = {link for row in json.load(f).values() for _, link in row[4]}
        with open(os.path.join(root, "project_types.json"), encoding="utf-8") as f:
            for link, page in json.load(f)["pages"].items():
                if link in communities and len(page) > 3 and page[3]:
                    pin = PIN.fullmatch(page[3])
                    out[place_key(page[3], page[2])] = (page[3], page[2], *((offices(builder.get(link, ""), root),) if pin else ()))
    except OSError:
        pass
    return out


def main():
    start, today = time.monotonic(), date.today()
    saved = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            saved = json.load(f)
    old = (today - timedelta(days=RETRY_DAYS)).isoformat()
    want = wanted()
    # Not found, or only the street: ask again after a while, because the service sometimes gives a poorer answer than it can.
    todo = [k for k in sorted(want) if k not in saved or (saved[k][0] < old and saved[k][3:4] in ([], ["street"]))]
    failed = 0
    with cf.ThreadPoolExecutor(WORKERS) as pool:
        cities = sorted({want[k][1] for k in todo})
        try:
            centres = dict(zip(cities, pool.map(centre_of, cities)))
        except (OSError, ValueError) as e:              # a problem there must not stop the weekly refresh
            print(f"::warning::Map locations not updated, keeping the last copy: {e}")
            return 0

        def one(key):
            if time.monotonic() - start > BUDGET:
                return key, "later"
            addr, city, *builders = want[key]
            try:
                return key, "failed" if not centres[city] else locate_pin(addr, city, centres[city], *builders) if builders else locate(addr, city, centres[city])
            except (OSError, ValueError):
                return key, "failed"
        for key, found in pool.map(one, todo):
            if found in ("later", "failed"):
                failed += 1
            else:
                saved[key] = [today.isoformat()] + (found or saved.get(key, [])[1:])
    saved = {k: v for k, v in sorted(saved.items()) if k in want}
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("{\n" + ",\n".join(f"{json.dumps(k, ensure_ascii=False)}:{json.dumps(v)}" for k, v in saved.items()) + "\n}\n")
    kinds = [v[3] for v in saved.values() if len(v) > 1]
    print(f"{len(want):,} addresses: {len(kinds):,} on the map ({kinds.count('address'):,} exact, {kinds.count('street'):,} street only, "
          f"{kinds.count('corner'):,} corners, {kinds.count('pin'):,} pins), {len(saved) - len(kinds):,} not found, {failed:,} left for the next run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
