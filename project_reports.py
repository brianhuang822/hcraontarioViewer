#!/usr/bin/env python3
"""Reported trouble at pre-construction projects: cancelled, turned into rentals, insolvent, on hold or late.

    python project_reports.py       # writes project_reports.json (one request)

Source: GTA Pre-Con Watch (https://gtapreconwatch.ca), an independent list that links each status to a court filing,
developer notice or news story. Its data is licensed under CC BY-NC 4.0 (https://creativecommons.org/licenses/by-nc/4.0/):
credit it wherever it's shown, and don't use it commercially. It covers the Greater Toronto Area and a few Hamilton
projects, and it reports what its sources say without checking the events itself.

Standard library only. If the site can't be reached or its file looks wrong, the old copy is kept.
"""

import csv
import io
import json
import os
import re
import sys
import urllib.request
from datetime import date

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "project_reports.json")
SITE = "https://gtapreconwatch.ca/"
URL = SITE + "data/projects.csv"
UA = "Mozilla/5.0 (compatible; builder-directory-refresh/2.0)"
# Status there -> how this site words it, and whether homes are no longer for sale as reported.
STATUSES = {"cancelled": ("Reported cancelled", True), "converted_to_rental": ("Reported turned into rentals", True),
            "receivership": ("Reported in receivership", False), "ccaa": ("Reported in court protection from creditors (CCAA)", False),
            "stalled": ("Reported on hold", False), "delayed_occupancy": ("Reported late", False)}


def web(url):
    url = (url or "").strip()
    return url if re.match(r"https?://[^\s<>\"']+$", url) else ""


def parse(text):
    """The CSV as [{"n", "city", "addr", "by", "st", "d", "u", "url", "src", "srcn"}, ...]. Unknown statuses are skipped."""
    out = []
    for r in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
        g = lambda k: re.sub(r"\s+", " ", (r.get(k) or "")).strip()
        page = web(g("project_url"))
        if g("status") not in STATUSES or not g("name") or not page.startswith(SITE):
            continue
        when = g("status_date")
        out.append({"n": g("name"), "city": g("city"), "addr": g("address"), "by": g("builder"), "st": g("status"),
                    "d": when if re.fullmatch(r"\d{4}(-\d\d){0,2}", when) else "", "u": int(g("units")) if g("units").isdigit() else 0,
                    "url": page, "src": web(g("primary_source_url")), "srcn": g("primary_source_publisher")})
    return sorted(out, key=lambda x: x["url"])


def main():
    old = []
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)["projects"]
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": UA}), timeout=60) as r:
            found = parse(r.read(5_000_000).decode("utf-8"))
        if not found or len(found) < 0.7 * len(old):
            raise ValueError(f"only {len(found)} projects, {len(old)} last time")
    except (OSError, ValueError, csv.Error) as e:       # a problem there must not stop the weekly refresh
        print(f"::warning::Reported project troubles not refreshed, keeping the last copy: {e}")
        return 0
    with open(OUT, "w", encoding="utf-8") as f:
        rows = ",\n".join(json.dumps(x, ensure_ascii=False) for x in found)
        f.write(f'{{"fetched":"{date.today().isoformat()}","projects":[\n{rows}\n]}}\n')
    print(f"{len(found)} projects with reported trouble")
    return 0


if __name__ == "__main__":
    sys.exit(main())
