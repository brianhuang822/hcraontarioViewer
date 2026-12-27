#!/usr/bin/env python3
"""Property tax and a few other facts about each town that has projects -> town_facts.json. Everything is joined by the
Standard Geographical Classification code, which all of these sources carry.

- Property tax: the Financial Information Return each municipality files with the province (Open Government Licence -
  Ontario). Rate = residential taxes billed (city, region and school) / assessed value, so it's the real average where a
  town charges different areas different rates. Bill = taxes on all homes, rental buildings included / number of homes.
  The return also names municipal staff; only the numbers in FIR below are read.
- Population estimates, 2021 census income and commuting, crime severity index: Statistics Canada Open Licence.

Towns file through the year, so the latest return of each is used, up to three years back. Assessed values have been frozen
since 2020, which is what makes the change in the rate since then the change in the tax.
"""
import csv
import io
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from statistics import median

import project_places as pp

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = "town_facts.json"
MAX_AGE = 28                # days between reads: returns come in through the year, the rest is yearly
BASE = 2020                 # the last year assessed values changed
UA = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
FIR_URL = "https://efis.fma.csc.gov.on.ca/fir/MultiYearReport/fir_data_{}.zip"
STATCAN = "https://www150.statcan.gc.ca/n1/tbl/csv/{}-eng.zip"
CENSUS = "https://api.statcan.gc.ca/census-recensement/profile/sdmx/rest/data/STC_CP,DF_CSD,1.3/A5..1.229+2611+2615+2616.1"
FIR = {"slc.26A.L0010.C01.03": "tax", "slc.26A.L0010.C01.18": "value", "slc.26A.L9110.C01.03": "all", "slc.02X.L0040.C01.01": "homes"}
KIND = re.compile(r" (?:C|T|Tp|V|M|ST|County)$")

# Villages and former towns, besides those in project_places. That list is also used to spot towns in the text of builders'
# pages, where names like Bath would do harm. Places in two municipalities (project_places.SPLIT) are left out.
ALSO = {"Georgian Bluffs": "kemble", "Russell": "embrun", "North Dumfries": "ayr", "North Grenville": "kemptville", "West Perth": "mitchell", "North Perth": "listowel",
        "Kawartha Lakes": "fenelon falls", "Trent Hills": "warkworth|campbellford", "Markham": "unionville", "Dysart et al": "haliburton", "Lucan Biddulph": "lucan",
        "Saugeen Shores": "southampton", "Georgian Bay": "port severn", "East Zorra-Tavistock": "tavistock|innerkip", "Huron-Kinloss": "ripley", "The Blue Mountains": "clarksburg",
        "Huron East": "seaforth", "The Nation": "limoges", "Lambton Shores": "grand bend", "Norfolk": "waterford", "Toronto": "downsview|don mills|west hill",
        "Haldimand": "hagersville", "Chatham-Kent": "tilbury|chatham", "Cramahe": "colborne", "Minden Hills": "minden", "Belleville": "corbyville|foxboro|cannifton",
        "Mississauga": "streetsville", "South Bruce": "mildmay", "Muskoka Lakes": "port carling|minett", "Ottawa": "goulbourn|navan|cumberland", "Asphodel-Norwood": "norwood",
        "New Tecumseth": "beeton", "Innisfil": "cookstown", "Severn": "coldwater", "South Huron": "exeter", "Tay": "port mcnicoll", "Thames Centre": "north dorchester",
        "Southwold": "talbotville royal", "Loyalist": "bath", "Caledon": "palgrave", "Tecumseh": "st. clair beach", "Brockton": "walkerton", "Middlesex Centre": "arva",
        "Ramara": "brechin", "North Glengarry": "alexandria", "Kingsville": "gosfield south", "Brant": "st. george brant", "Kenora": "keewatin", "Greater Sudbury": "sudbury",
        "Alfred and Plantagenet": "plantagenet", "Amherstburg": "anderdon", "Minto": "harriston", "Brampton": "bramalea", "Oro-Medonte": "oro", "Woolwich": "breslau",
        "Perth East": "millbank", "North Stormont": "crysler", "Bluewater": "zurich", "North Kawartha": "apsley", "Puslinch": "aberfoyle", "Quinte West": "trenton",
        "Strathroy-Caradoc": "strathroy", "Northeastern Manitoulin and The Islands": "little current"}
RECODE = {"14028": "14045"}                 # Trent Hills files under a code that isn't in use
RENAME = {"14019": "Hamilton Township", "51017": "Northeastern Manitoulin and The Islands"}
# Police forces and detachments that cover several towns: by the first two digits of the towns' codes, or by town.
FORCE = {"18": "Durham Region", "19": "York Region", "21": "Peel Region", "24": "Halton Region", "26": "Niagara Region", "30": "Waterloo Region", "23": "Wellington County",
         "34": "Elgin County", "39": "Middlesex County", "01": "Stormont/Dundas/Glengarry", "46": "Haliburton Highlands"}
SHARED = {"43014": "South Simcoe", "43017": "South Simcoe", "43007": "Nottawasaga", "43021": "Nottawasaga", "43003": "Nottawasaga", "38003": "Lambton", "38040": "Lambton",
          "31013": "Perth County", "31030": "Perth County"}
CALLED = {"clarence rockland": "rockland", "goderich": "huron goderich"}        # what the crime table calls a town
BIG = 10000                 # people: towns are compared with those of at least this size


def norm(name):
    return " ".join(re.sub(r"[^a-z]+", " ", re.sub(r"\bsaint\b", "st", (name or "").lower().removeprefix("the "))).split())


def county(name):
    return norm(name).removesuffix(" county")


INSIDE = {norm(v): k for k, vs in ALSO.items() for v in vs.split("|")}


def codes(facts):
    """{name in lower case: code} of the towns in facts. A city goes before a township of the same name."""
    out = {}
    for code, t in sorted(facts.items(), key=lambda kv: -kv[1].get("pop", [0, 0])[1]):
        out.setdefault(county(t["n"]), code)
    return out


def code_of(city, by_name):
    """The code of the town a project's city is, or is part of, or ""."""
    for name in (norm(city), norm(pp.town_of(city)), norm(INSIDE.get(norm(city)))):
        if name in by_name:
            return by_name[name]
    return ""


# ---- the sources -------------------------------------------------------------------------------
def fetch(url, to=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/csv, */*"})
    with urllib.request.urlopen(req, timeout=60) as r:
        if to is None:
            return r.read()
        while chunk := r.read(1 << 20):
            to.write(chunk)


def table(url):
    """The rows of the first data file in a zip."""
    f = tempfile.TemporaryFile()
    fetch(url, f)
    z = zipfile.ZipFile(f)
    name = next(n for n in z.namelist() if n.endswith(".csv") and "MetaData" not in n)
    return csv.DictReader(io.TextIOWrapper(z.open(name), encoding="utf-8-sig", errors="replace"))


def returns(rows):
    """{code: {"n": name, "tax", "value", "all", "homes"}} of the towns in one year's returns. Counties and regions are left out: their
    tax is in each town's own return."""
    out = {}
    for r in rows:
        k = FIR.get(r["SLC"])
        if k and r["TIER_CODE"] != "UT":
            code = r["SGC_CODE"].zfill(5)
            code = RECODE.get(code, code)
            name = re.sub(r"^St\.? ", "St. ", KIND.sub("", r["MUNICIPALITY_DESC"].strip())).replace(" - ", "-")
            t = out.setdefault(code, {"n": RENAME.get(code, name)})
            t[k] = float(r["AMOUNT"] or 0)
    return out


def rate(t):
    """Tax as a % of assessed value, or None if the return doesn't add up."""
    r = 100 * t.get("tax", 0) / t["value"] if t.get("value") else 0
    return round(r, 4) if 0.2 < r < 5 else None


def taxes(by_year):
    """{code: {"n", "tax": [year, rate, average bill or 0], "was": the rate in BASE}}. by_year: {year: returns()}."""
    out = {}
    for year in sorted((y for y in by_year if y != BASE), reverse=True):
        for code, t in by_year[year].items():
            if code not in out and rate(t):
                bill = t.get("all", 0) / t["homes"] if t.get("homes") else 0
                out[code] = {"n": t["n"], "tax": [year, rate(t), round(bill) if 800 < bill < 15000 else 0]}
    for code, t in by_year.get(BASE, {}).items():
        if code in out and rate(t):
            out[code]["was"] = rate(t)
    return out


def population(rows):
    """{code: [year, people, people five years before]} and Ontario's under "35"."""
    seen = {}
    for r in rows:
        m = re.fullmatch(r"2021A0005(35\d{5})|2021A0002(35)", r["DGUID"])
        if m and r["VALUE"]:
            seen.setdefault(m[1][2:] if m[1] else "35", {})[int(r["REF_DATE"][:4])] = int(float(r["VALUE"]))
    return {code: [max(y), y[max(y)], y.get(max(y) - 5, 0)] for code, y in seen.items()}


def census(text):
    """{code: [median household income in 2020, % of commuters who take 45 minutes or more]}, 0 where not published."""
    seen = {}
    for r in csv.DictReader(io.StringIO(text)):
        m = re.fullmatch(r"2021A0005(35\d{5})", r["REF_AREA"])
        if m and r["OBS_VALUE"]:
            seen.setdefault(m[1][2:], {})[r["CHARACTERISTIC"]] = float(r["OBS_VALUE"])
    return {code: [round(v.get("229", 0)), round(100 * (v.get("2615", 0) + v.get("2616", 0)) / v["2611"]) if v.get("2611", 0) >= 500 else 0] for code, v in seen.items()}


def crime(rows):
    """(year, {town: index}, {force or town: index}, Ontario's). "Peterborough County (Selwyn), Ontario, ..." is the town of Selwyn,
    "Peel Region (Mississauga/Brampton), ..." goes under Peel Region, and "Perth, ..." isn't "Lanark County (Perth), ..."."""
    seen = {}
    for r in rows:
        if r["Statistics"] == "Crime severity index" and r["VALUE"]:
            seen.setdefault(int(r["REF_DATE"][:4]), {})[r["GEO"]] = round(float(r["VALUE"]))
    year = max(seen)
    towns, forces, ontario = {}, {}, 0
    for geo, v in seen[year].items():
        name = re.sub(r"\s*\[\d+\]$", "", geo)
        if name == "Ontario":
            ontario = v
            continue
        m = re.fullmatch(r"(.+?)(?: \((.+)\))?, Ontario(?:, .*)?", name)
        if not m:
            continue
        if m[2]:
            town = county(re.sub(r"^(?:Municipality|Town|Township) of | Township$", "", m[2]))
            towns.setdefault("hamilton township" if m[1] == "Northumberland" and town == "hamilton" else town, v)
        if not m[2] and "rural" not in name or m[1] in FORCE.values() or m[1] in SHARED.values() and ("/" in m[2] or m[1] == "South Simcoe"):
            forces.setdefault(county(m[1]), v)
    return year, towns, forces, ontario


def add_crime(facts, year, towns, forces):
    """Give each town its police force's index, and the force's name when it covers more than the town."""
    for code, t in facts.items():
        name, force = CALLED.get(county(t["n"]), county(t["n"])), SHARED.get(code) or FORCE.get(code[:2], "")
        own = towns.get(name) if code not in SHARED else None
        if own is None and (not force or code[:2] in FORCE and code not in SHARED):
            own = forces.get(name)                      # Guelph has its own, unlike the rest of Wellington County
        if own is not None:
            if t.get("pop", [0, 0])[1] >= 5000:         # Statistics Canada says to be careful below that
                t["crime"] = [year, own, ""]
        elif county(force) in forces:
            t["crime"] = [year, forces[county(force)], force]


def yearly(year, now, was):
    """How much a rate has gone up a year since BASE, in %."""
    return round(100 * ((now / was) ** (1 / (year - BASE)) - 1), 1)


def compare(facts, by_year, people):
    """Add to each town's "tax" the % of larger towns with a lower rate and with a lower bill, in the same year's returns.
    Returns what's in the middle of the larger towns: {"tax": {year: [rate, bill, yearly rise in the rate]}, "home": [income, commute]}."""
    middle = {}
    for year in {t["tax"][0] for t in facts.values()}:
        others = {code: t["tax"] for code, t in taxes({year: by_year[year]}).items() if people.get(code, [0, 0])[1] >= BIG}
        rates, bills = [t[1] for t in others.values()], [t[2] for t in others.values() if t[2]]
        was = [yearly(year, t[1], facts[code]["was"]) for code, t in others.items() if "was" in facts[code]]
        middle[str(year)] = [round(median(rates), 4), round(median(bills)), round(median(was), 1)]
        for t in facts.values():
            if t["tax"][0] == year:
                t["tax"] += [round(100 * sum(r < t["tax"][1] for r in rates) / len(rates)), round(100 * sum(b < t["tax"][2] for b in bills) / len(bills)) if t["tax"][2] else 0]
    homes = [t["home"] for t in facts.values() if "home" in t and t.get("pop", [0, 0])[1] >= BIG]
    return {"tax": middle, "home": [round(median(h[k] for h in homes if h[k])) for k in (0, 1)], "of": sum(t.get("pop", [0, 0])[1] >= BIG for t in facts.values())}


# ---- all together ------------------------------------------------------------------------------
def gather(today, base):
    """Everything anew. base: {code: rate in BASE} if it's known already. Raises if a source is down."""
    years = [y for y in range(today.year, today.year - 5, -1)] + ([] if base else [BASE])

    def one(year):
        try:
            return year, returns(table(FIR_URL.format(year)))
        except urllib.error.HTTPError as e:
            if e.code == 404:                           # this year's returns aren't in yet
                return year, {}
            raise
    with ThreadPoolExecutor(3) as pool:
        people, homes, index = pool.submit(lambda: population(table(STATCAN.format(17100155)))), pool.submit(lambda: census(fetch(CENSUS).decode())), pool.submit(lambda: crime(table(STATCAN.format(35100188))))
        by_year = dict(pool.map(one, years))
        people, homes, (year, towns, forces, ontario) = people.result(), homes.result(), index.result()
    newest = max(y for y, r in by_year.items() if r)
    facts = taxes({y: r for y, r in by_year.items() if y == BASE or y >= newest - 3})
    for code, t in facts.items():
        if code in base:
            t["was"] = base[code]
        if code in people:
            t["pop"] = people[code]
        if any(homes.get(code, ())):
            t["home"] = homes[code]
    add_crime(facts, year, towns, forces)
    return facts, {"pop": people.get("35", []), "crime": [year, ontario]}, compare(facts, by_year, people)


def main():
    path, today = os.path.join(ROOT, OUT), date.today()
    try:
        with open(path, encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    if old.get("checked") and (today - date.fromisoformat(old["checked"])).days < MAX_AGE and "--now" not in sys.argv:
        print(f"Town facts were read on {old['checked']}: nothing to do")
        return
    try:
        facts, ontario, middle = gather(today, {k: t["was"] for k, t in old.get("towns", {}).items() if "was" in t})
        if len(facts) < 0.9 * len(old.get("towns", {})) or len(facts) < 300:
            raise ValueError(f"only {len(facts)} towns")
    except Exception as e:
        if not old:
            raise
        print(f"WARNING: town facts couldn't be read ({type(e).__name__}: {e}). Keeping those of {old['checked']}")
        return
    with open(path, "w", encoding="utf-8") as f:
        head = json.dumps({"checked": today.isoformat(), "ontario": ontario, "middle": middle}, ensure_ascii=False)[:-1]
        f.write(head + ',"towns":{\n' + ",\n".join(f"{json.dumps(k)}:{json.dumps(t, ensure_ascii=False)}" for k, t in sorted(facts.items())) + "\n}}\n")
    newest = max(t["tax"][0] for t in facts.values())
    print(f"Town facts: {len(facts)} towns, {sum(t['tax'][0] == newest for t in facts.values())} with {newest} taxes, {sum('crime' in t for t in facts.values())} with a crime index")


if __name__ == "__main__":
    main()
