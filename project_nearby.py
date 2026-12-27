#!/usr/bin/env python3
"""What's near each project on the map: railway tracks, stations open or not yet, and in Toronto other developments.

    python project_nearby.py        # writes project_nearby.json (one request per new place, about 5 for Toronto)

Only for places known exactly: an address, a corner, or a pin on the builder's page. Distances are in a straight line.

- Tracks: Ontario Railway Network, nearest main line, freight yard and other track within 1 km. Asked once a year per place.
  Contains information licensed under the Open Government Licence - Ontario.
- Stations: transit_stations.json, kept by hand (tools/transit_stations.py says how, and names its sources).
- Toronto: the city's development pipeline, housing that isn't built yet, 150 to 500 m away. Anything closer is often the
  project itself or another phase of it. The coordinates come from the city's list of applications. That list also
  names applicants, with phone numbers: those fields are never asked for.
  Contains information licensed under the Open Government Licence - Toronto.

project_nearby.json: {"fetched", "rail": {place: [checked, {"main"|"yard"|"other": [metres, operator]}]},
                      "toronto": {place: [developments, homes, [[address, homes, 1 if approved], ... up to 3]]}}
A place is "latitude, longitude", as in project_places.json. Standard library only. If a source is down its old results are kept.
"""

import concurrent.futures as cf
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta

import project_places as pp
import toronto_orders as to

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "project_nearby.json")
STATIONS = os.path.join(ROOT, "transit_stations.json")
RAIL = "https://ws.lioservices.lrc.gov.on.ca/arcgis2/rest/services/LIO_OPEN_DATA/LIO_Open04/MapServer/18/query"
UA = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
EXACT = ("address", "corner", "pin")
RAIL_REACH = 1000           # metres
RAIL_DAYS = 365
BUDGET = 10 * 60            # seconds per run for the tracks; the rest waits for the next one
OWN_SITE, NEAR_SITE = 150, 500      # metres, for other developments
SAME_SITE = 40              # metres: two applications this close are for one development
WALK, FAR_WALK, REACH = 800, 1000, 5000     # metres to a station: walkable, still named if not open yet, still named if open
COVERED = 25_000            # say that there's no station only where the list of stations reaches


def metres(a, b):
    return 1000 * pp.km(a, b)


# ---- railway tracks -----------------------------------------------------------------------------
def to_line(at, path):
    """Metres from a point to a line. path: [[longitude, latitude], ...]."""
    k, best = math.cos(math.radians(at[0])), math.inf
    pts = [((x - at[1]) * k * 111195, (y - at[0]) * 111195) for x, y in path]
    for (ax, ay), (bx, by) in zip(pts, pts[1:] or pts):
        dx, dy = bx - ax, by - ay
        along = max(0, min(1, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0
        best = min(best, math.hypot(ax + along * dx, ay + along * dy))
    return best


def tracks(at, features):
    """{"main", "yard" or "other": [metres, operator]}: the nearest track of each kind that's in use."""
    out = {}
    for f in features:
        a = f["attributes"]
        if a.get("STATUS") != "Operational":
            continue
        kind = "main" if a["TRACKCLASS"] == "Main" and a["USETYPE"] != "Tourist" else "yard" if a["TRACKCLASS"] == "Yard" else "other"
        d = round(min((to_line(at, p) for p in f["geometry"]["paths"]), default=math.inf), -1)
        if d <= RAIL_REACH and (kind not in out or d < out[kind][0]):
            out[kind] = [int(d), a.get("OPERATOENA") or ""]
    return dict(sorted(out.items()))


def ask_rail(at):
    q = {"geometry": f"{at[1]},{at[0]}", "geometryType": "esriGeometryPoint", "inSR": 4326, "outSR": 4326, "distance": RAIL_REACH, "units": "esriSRUnit_Meter",
         "spatialRel": "esriSpatialRelIntersects", "outFields": "TRACKCLASS,USETYPE,STATUS,OPERATOENA", "f": "json"}
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(RAIL + "?" + urllib.parse.urlencode(q), headers={"User-Agent": UA}), timeout=40) as r:
                got = json.load(r)
            if "features" not in got or got.get("exceededTransferLimit"):
                raise ValueError(str(got.get("error") or "too many tracks"))
            return tracks(at, got["features"])
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(3 * 2 ** attempt)


def rail(places, old, today):
    """({place: [checked, tracks]}, places not asked). A place that couldn't be asked keeps what it had."""
    limit, stop = (today - timedelta(days=RAIL_DAYS)).isoformat(), time.monotonic() + BUDGET
    out, failed = {k: v for k, v in old.items() if k in places}, []

    def one(key):
        if time.monotonic() > stop or len(failed) > 20:         # the service is down: don't keep asking
            return key, None
        try:
            return key, [today.isoformat(), ask_rail(places[key])]
        except (OSError, ValueError) as e:
            failed.append(str(e))
            return key, None
    todo, left = [k for k in places if k not in old or old[k][0] < limit], 0
    with cf.ThreadPoolExecutor(4) as pool:
        for key, found in pool.map(one, todo):
            if found:
                out[key] = found
            else:
                left += 1
    return dict(sorted(out.items())), left


# ---- other developments in Toronto --------------------------------------------------------------
def degrees(x, y):
    """Toronto's grid (MTM zone 10, NAD27) in latitude and longitude: Snyder's inverse transverse Mercator, then the shift
    to today's datum, measured on 346 addresses that are in both the city's list and project_places.json."""
    a, b, k, lon0, east = 6378206.4, 6356583.8, 0.9999, -79.5, 304800.0
    e2 = 1 - (b / a) ** 2
    ep, e1 = e2 / (1 - e2), (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    mu = y / k / (a * (1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256))
    p = mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu) + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * math.sin(4 * mu) + 151 * e1 ** 3 / 96 * math.sin(6 * mu)
    s, c, t = math.sin(p), math.cos(p), math.tan(p) ** 2
    cc, n, r = ep * c * c, a / math.sqrt(1 - e2 * s * s), a * (1 - e2) / (1 - e2 * s * s) ** 1.5
    d = (x - east) / (n * k)
    lat = p - n * math.tan(p) / r * (d ** 2 / 2 - (5 + 3 * t + 10 * cc - 4 * cc ** 2 - 9 * ep) * d ** 4 / 24)
    lon = (d - (1 + 2 * t + cc) * d ** 3 / 6) / c
    return math.degrees(lat) - 2.9 / 111195, lon0 + math.degrees(lon) + 11.2 / 80300


def street(s):
    """'3270 X MARKHAM RD' -> '3270 Markham Rd'."""
    words = [w for w in (s or "").split(",")[0].split() if w != "X"]
    return " ".join(w if w[0].isdigit() or w in ("N", "S", "E", "W") else w.capitalize() for w in words)


def developments(pipeline, spots):
    """[(latitude, longitude, address, homes, 1 if approved)] of housing that isn't built, one per site, largest first.
    pipeline: rows of the city's list. spots: {application number: (x, y)}."""
    out = []
    for r in sorted(pipeline, key=lambda r: -int(r["Proposed Residential Units"] or 0)):
        at, homes = spots.get(" ".join((r["Application Number"] or "").split())), int(r["Proposed Residential Units"] or 0)
        if homes > 0 and at and r["Pipeline Status"] in ("Active", "Under Review"):
            lat, lon = degrees(*at)
            if not any(metres((lat, lon), o) < SAME_SITE for o in out):     # a rezoning and a site plan for one building
                out.append((lat, lon, street(r["Address"]), homes, int(r["Pipeline Status"] == "Active")))
    return out


def around(at, sites):
    near = [s for s in sites if OWN_SITE < metres(at, s) <= NEAR_SITE]
    return [len(near), sum(s[3] for s in near), [list(s[2:]) for s in near[:3]]]


def spot(at):
    return f"{at[0]}, {at[1]}"


def toronto(places):
    """places: {place: point}, only those in the city."""
    pipeline = to.rows("development-pipeline", ["Pipeline Status", "Application Number", "Address", "Proposed Residential Units"])
    spots = {}
    for r in to.rows(to.PLANNING, ["APPLICATION#", "X", "Y"]):
        try:
            x, y = float(r["X"]), float(r["Y"])
        except (TypeError, ValueError):
            continue
        if x > 0 and y > 0:
            spots[" ".join((r["APPLICATION#"] or "").split())] = (x, y)
    sites = developments(pipeline, spots)
    if len(sites) < 300:
        raise RuntimeError(f"only {len(sites)} developments in the city's list")
    return {k: around(at, sites) for k, at in sorted(places.items())}


# ---- what a page says ---------------------------------------------------------------------------
def far(m):
    """560 -> 'about 550 m', 1840 -> 'about 1.8 km'."""
    return f"about {max(10, int(round(m, -1) if m < 100 else 50 * round(m / 50)))} m" if m < 975 else f"about {m / 1000:.1f} km"


def stations(at, listed):
    """(nearest open one or None, the ones not open yet within FAR_WALK, True if the list covers this area).
    Each station is (metres, name, line, state), nearest first, and only the nearest of each line and state."""
    found = sorted((metres(at, s[3:5]), *s[:3]) for s in listed)
    later = {}
    for s in found:
        if s[3] != "o" and s[0] <= FAR_WALK:
            later.setdefault(s[2:], s)
    return next((s for s in found if s[3] == "o" and s[0] <= REACH), None), list(later.values()), bool(found) and found[0][0] <= COVERED


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def main():
    today, old = date.today(), load(OUT, {})
    exact = {k: tuple(v[1:3]) for k, v in load(pp.OUT, {}).items() if len(v) > 3 and v[3] in EXACT}
    places = {spot(at): at for at in exact.values()}
    in_city = {spot(at): at for k, at in exact.items() if to.in_toronto(k.rpartition("|")[2])}
    tracks_of, left = rail(places, old.get("rail", {}), today)
    if left:
        print(f"::warning::Railway tracks not checked for {left:,} places; they're tried again next time")
    try:
        other = toronto(in_city)
    except Exception as e:                      # a problem there must not stop the weekly refresh
        print(f"::warning::Toronto developments not updated, keeping the last copy: {e}")
        other = {k: v for k, v in old.get("toronto", {}).items() if k in in_city}
    line = lambda d: ",\n".join(f"{json.dumps(k, ensure_ascii=False)}:{json.dumps(v, ensure_ascii=False)}" for k, v in d.items())
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(f'{{"fetched":"{today.isoformat()}","rail":{{\n{line(tracks_of)}\n}},"toronto":{{\n{line(other)}\n}}}}\n')
    close = sum(1 for _, t in tracks_of.values() if t.get("main", [9999])[0] <= 300)
    print(f"{len(places):,} exact places: {close:,} within 300 m of a main railway line. {sum(1 for v in other.values() if v[0]):,} of {len(other):,} in Toronto "
          f"have other housing developments within {NEAR_SITE} m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
