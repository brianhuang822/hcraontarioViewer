#!/usr/bin/env python3
"""Work out 2014-2015 homes and problems from the January 2024 copy of HCRA's directory, into older_years.json.

    python tools/recover_older_years.py

HCRA shows the current calendar year and the 10 before it, so its figures now start in 2016. The copy saved in
this repo's git history (16a3f6e) covered 2014 to January 2024. Taking away the years HCRA still lists
(yearly.json, 2016-2023) leaves 2014-2015, plus the first four weeks of 2024, which can't be told apart.

A builder is left out when any of its figures comes out negative: HCRA has changed its record since, so the
difference can't be trusted. So is one first licensed in 2016 or later, which can't have delivered homes before then. Run once; later years are kept by scrape.py as HCRA drops them. Needs full git history.
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import check_signals as cs  # noqa: E402
import process_data as pdm  # noqa: E402

YEARS_LEFT = range(2016, 2024)      # in the copy and still in yearly.json


def remainder(summary, entry):
    """[homes, conciliations, minor, major] in the copy but not in 2016-2023, or None if HCRA's record changed."""
    s = pdm.summary_stats(pdm.norm_keys(summary))
    rows = pdm.yearly_rows(entry) if entry else {}
    seen = [rows.get(y, [0] * 7) for y in YEARS_LEFT]
    left = [s["h"] - sum(v[0] + v[1] for v in seen)] + [s[k] - sum(v[c] for v in seen) for k, c in (("cc", 2), ("mi", 3), ("ma", 4))]
    return left if min(left) >= 0 else None


def main():
    yearly = json.load(open(os.path.join(ROOT, "yearly.json"), encoding="utf-8"))
    out, changed, late = {}, 0, 0
    for path, raw in cs.snapshot_files(cs.SNAPSHOT, "Builder", "Umbrella").items():
        eid = os.path.basename(path)[:-5]
        summary = ((raw or {}).get("builderSummary") or (raw or {}).get("umbrellaSummary") or [None])[0] if isinstance(raw, dict) else None
        if not summary or eid not in yearly:       # no homes since 2016: nothing on the site to add them to
            continue
        first = pdm.iso_date(pdm.norm_keys(summary).get("HCRA_INITIALLICENSEDATE"))
        if first >= "2016":
            late += 1
            continue
        left = remainder(summary, yearly[eid])
        changed += left is None
        if left and any(left):
            out[eid] = [int(v) for v in left]
    pdm.dump_by_line(dict(sorted(out.items())), os.path.join(ROOT, pdm.OLDER))
    print(f"{len(out):,} builders and groups with 2014-2015 figures ({sum(v[0] for v in out.values()):,} homes); "
          f"{changed:,} left out because HCRA has changed their record since, {late:,} because they were licensed later")


if __name__ == "__main__":
    main()
