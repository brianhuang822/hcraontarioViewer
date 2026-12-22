#!/usr/bin/env python3
"""Check the rating on past years: score builders with data up to a cutoff, then see what happened next.

    python tools/backtest.py              # end of 2021, 2022, 2023 and 2024, each tested on the next 2 years

Compares rating_model.py with the method this site used before it (average problem rate, no year, size or
group modelling) and with no rating at all. Uses the saved yearly.json and docs/data, no network.

Limits: company groups and past claims are as HCRA lists them today, not as they were at each cutoff.
"""

import json
import math
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import rating_model as rm  # noqa: E402

LAST = 2026


def load(root=ROOT):
    yearly = json.load(open(os.path.join(root, "yearly.json"), encoding="utf-8"))
    rows = [b for f in ("index.json", "index-more.json")
            for b in json.load(open(os.path.join(root, "docs", "data", f), encoding="utf-8"))["b"]]

    def by_year(eid):
        out = {}
        for y, v in yearly[eid][1].items():
            v = v + [0] * (7 - len(v))
            out[int(y)] = [v[0] + v[1], v[2], v[3], v[4]]
        return out
    records = {b["id"]: (b.get("u", ""), by_year(b["id"]), b["st"].startswith("Licensed"))
               for b in rows if b["k"] == "b" and b["id"] in yearly}
    return records, {b["id"]: by_year(b["id"]) for b in rows if b["k"] == "u" and b["id"] in yearly}


def old_scores(records, groups, years):
    """The previous method: one-event prior on each rate, own record from 25 homes, else the group's."""
    total = lambda y: [sum(y[k][c] for k in years if k in y) for c in range(4)]
    own = {i: total(r[1]) for i, r in records.items()}
    grp = {g: total(y) for g, y in groups.items()}
    homes = sum(t[0] for t in own.values())
    avg = [max(sum(t[c] for t in own.values()) / homes, 1e-6) for c in (1, 2, 3)]
    out = {}
    for i, (g, _, _) in records.items():
        t = own[i]
        if t[0] < 25 and g in grp and grp[g][0] > t[0]:
            t = grp[g]
        out[i] = sum(w * (t[c + 1] + 1) / (t[0] + 1 / p) / p for c, (w, p) in enumerate(zip((1, 1, 2), avg)))
    return out


def concentration(rows, w=None):
    """Gini index of later problems over exposure, worst-rated first: 0 = rating says nothing, 1 = perfect."""
    rows = sorted(((-s, y * k, e * k) for (s, y, e), k in zip(rows, w or [1] * len(rows))), key=lambda r: r[0])
    ty, te = sum(r[1] for r in rows), sum(r[2] for r in rows)
    area = cy = 0.0
    for _, y, e in rows:
        area += (2 * cy + y) * e
        cy += y
    return area / (ty * te) - 1


def main():
    records, groups = load(sys.argv[1] if len(sys.argv) > 1 else ROOT)
    results = {"established builders (25+ homes)": [], "all builders": []}
    inside = [0, 0]
    for cut in range(LAST - 5, LAST - 1):            # data to the end of this year
        model = rm.Model(records, groups, cut + 1.0)
        old = old_scores(records, groups, model.years)
        ahead = [y for y in (cut + 1, cut + 2) if y <= LAST]
        rate = {y: rm.trimmed_rate((r[1].get(y, (0,) * 4)[1], rm.at_risk(r[1], y)) for r in records.values()) for y in ahead}
        for i, (g, y, _) in records.items():
            exp = sum(rm.at_risk(y, k) * rate[k] for k in ahead)
            if model.homes[i] <= 0 or exp < 1e-6:
                continue
            seen = sum(y.get(k, (0,) * 4)[1] for k in ahead)
            row = (cut, g or i, model.rate(i), old[i], min(seen, max(10, 5 * exp)), exp)
            results["all builders"].append(row)
            if model.size(i) >= rm.MIN_HISTORY:
                results["established builders (25+ homes)"].append(row)
    rng = random.Random(1)
    for name, rows in results.items():
        units = sorted({r[1] for r in rows})
        boots = []
        for _ in range(100):
            k = {u: 0 for u in units}
            for u in rng.choices(units, k=len(units)):
                k[u] += 1
            w = [k[r[1]] for r in rows]
            boots.append(concentration([(r[2], r[4], r[5]) for r in rows], w) - concentration([(r[3], r[4], r[5]) for r in rows], w))
        boots.sort()
        new, was = (concentration([(r[c], r[4], r[5]) for r in rows]) for c in (2, 3))
        print(f"\n{name}: {len(rows):,} builder-cutoffs, {len(units):,} company groups")
        print(f"  how well the rating puts later conciliations on the worst-rated (0 = useless, 1 = perfect):")
        print(f"    this method {new:.3f}, previous {was:.3f}, difference {new - was:+.3f} "
              f"(95% range {boots[2]:+.3f} to {boots[97]:+.3f})")
        for label, c in (("this method", 2), ("previous", 3)):
            order = sorted(rows, key=lambda r: r[c])
            avg = sum(r[4] for r in rows) / sum(r[5] for r in rows)
            n = len(order)
            fifths = [order[n * q // 5: n * (q + 1) // 5] for q in range(5)]
            print(f"    later conciliations vs average, best-rated fifth to worst, {label}: "
                  + ", ".join(f"{sum(r[4] for r in f) / max(sum(r[5] for r in f), 1e-9) / avg:.2f}x" for f in fifths))


if __name__ == "__main__":
    main()
