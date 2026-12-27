#!/usr/bin/env python3
"""Make transit_stations.json: GO, UP Express, subway and light rail stations, open or not, for "What's nearby".

    pip install pyshp pyproj
    python tools/transit_stations.py RTP_POINTS.shp

Run by hand when a station opens or a project changes; the weekly job only reads the result. Sources:
- Metrolinx, "Future Transit Network" (May 2023), https://www.metrolinx.com/en/about-us/open-data
  Contains information licensed under the Open Government Licence - Ontario - Metrolinx.
- City of Ottawa, O-Train stations of stages 1 and 2, https://open.ottawa.ca
  Contains information licensed under the Open Government Licence - City of Ottawa.
Both are older than some openings, so STATE and FIX below correct them. Check those lists before each run.
"""

import json
import os
import sys
import urllib.request

import pyproj
import shapefile

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "transit_stations.json")
CHECKED = "2026-12-27"
OTTAWA = "https://maps.ottawa.ca/arcgis/rest/services/Rail_Implementation_Office/MapServer/{}/query?where=1%3D1&outFields=*&outSR=4326&f=json"
# o: open. c: being built or tested. p: planned, main construction not started. h: planned but on hold.
# Status in 2026: Metrolinx's 2026-27 business plan (section 7), Metrolinx and City of Toronto project pages.
LINES = {       # name in the data: (name here, state, or None to use the data's)
    "Eglinton Crosstown LRT": ("Line 5 Eglinton", "o"),                 # opened February 8, 2026
    "Finch West LRT": ("Line 6 Finch West", "o"),                       # opened December 7, 2025
    "Line 1: Yonge-University Subway": ("Line 1 subway", "o"), "Line 2: Bloor-Danforth Subway": ("Line 2 subway", "o"),
    "Line 4: Sheppard Subway": ("Line 4 subway", "o"), "ION LRT": ("ION light rail", "o"), "UP Express": ("UP Express", "o"),
    "Hazel McCallion Line": ("Hazel McCallion Line light rail", "c"), "Ontario Line": ("Ontario Line subway", "c"),
    "Scarborough Subway Extension": ("Line 2 subway extension", "c"), "Yonge North Subway Extension": ("Line 1 subway extension", "c"),
    "Eglinton Crosstown West Extension": ("Line 5 extension", "c"), "Hamilton B-Line LRT": ("Hamilton light rail", "p"),
    "Eglinton East LRT": ("Eglinton East light rail", "p"), "ION LRT (Stage 2)": ("ION light rail to Cambridge", "p")}
GO = {"Stratford": "o", "Caledonia": "c", "Mount Dennis": "o", "Confederation": "o", "Grimsby": "c", "Bloor-Lansdowne": "c", "St. Clair-Old Weston": "c", "East Harbour": "c",
      "Highway 27 / Woodbine": "c", "Ritson Road": "c", "Thornton’s Corners East": "c", "Courtice": "c", "Bowmanville": "c",
      "Finch-Kennedy": "h", "King-Liberty": "h", "Park Lawn": "h",      # deferred by Toronto council in 2024; paused with its development
      "Innisfil": "p", "Mulock": "p", "Kirby": "p", "Breslau": "p", "Beamsville": "p", "Milton-Trafalgar": "p"}
SKIP = {("Kitchener", "St. Marys"), ("Kitchener", "London"),       # GO trains stopped in 2023; Stratford's came back July 6, 2026
        ("Barrie", "Spadina-Front"), ("Yonge North Subway Extension", "Cummer/Drewry"),       # no longer in the plans
        ("Scarborough Subway Extension", "Kennedy"), ("Eglinton Crosstown West Extension", "Mount Dennis"), ("Eglinton East LRT", "Kennedy")}     # open: where the extension starts
FIX = {"Highway 27 / Woodbine": "Woodbine", "Eglinton West": "Cedarvale", "Science Centre": "Don Valley", "Thornton’s Corners East": "Thornton’s Corners",
       "Pearson": "Pearson Airport", "Terminal 1": "Pearson Airport", "Bellamy/Eglinton GO": "Bellamy", "Celeste/ Guildwood GO": "Celeste", "Eglinton/ Kingston": "Kingston"}
NOT_BUILDING = {("Eglinton Crosstown West Extension", s) for s in ("Convair", "Silver Dart", "Pearson")}
EAST = {"TRIM", "CONVENT GLEN", "MONTRÉAL", "JEANNE D'ARC", "PLACE D'ORLÉANS"}


def metrolinx(path):
    to_deg = pyproj.Transformer.from_crs(2952, 4326, always_xy=True)
    for s in shapefile.Reader(path).shapeRecords():
        d = s.record.as_dict()
        name, line, kind = d["LOCATION_N"], d["NAME"], d["TECHNOLOGY"]
        if (line, name) in SKIP or kind == "BRT" or "Removed" in kind:
            continue
        lon, lat = to_deg.transform(*s.shape.points[0])
        if kind == "GO Rail":
            shown, state = "GO train", GO[name] if d["STATUS"] != "Existing" else "o"
        else:
            shown, state = LINES[line]
        if (line, name) in NOT_BUILDING:
            state = "p"
        name = "TMU (Dundas)" if (line, name) == ("Line 1: Yonge-University Subway", "Dundas") else FIX.get(name, name)
        yield [name, shown, state, round(lat, 5), round(lon, 5)]


def ottawa():
    seen = set()
    for layer in (11, 32):
        with urllib.request.urlopen(OTTAWA.format(layer), timeout=60) as r:
            for f in json.load(r)["features"]:
                a, g = f["attributes"], f["geometry"]
                name = (a.get("REFNAME") or a.get("STATIONNAME") or a.get("NAME") or a.get("STATION") or "").strip()
                pts = g["rings"][0] if "rings" in g else [[g["x"], g["y"]]]
                if not name or name.upper() in seen:
                    continue
                seen.add(name.upper())
                south = a.get("LAYER", "").startswith("T-DRF")            # lines 2 and 4 opened in January 2025
                yield [name.title().replace("'S", "'s").replace("D'", "d'").replace("Uottawa", "uOttawa"), "O-Train", "o" if layer == 11 or south else "c",
                       round(sum(p[1] for p in pts) / len(pts), 5), round(sum(p[0] for p in pts) / len(pts), 5)]


if __name__ == "__main__":
    rows = sorted([*metrolinx(sys.argv[1]), *ottawa()], key=lambda r: (r[1], r[0]))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(f'{{"checked":"{CHECKED}","stations":[\n' + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]}\n")
    print(len(rows), "stations:", {s: sum(r[2] == s for r in rows) for s in "ocph"})
