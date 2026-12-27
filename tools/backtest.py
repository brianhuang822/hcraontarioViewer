#!/usr/bin/env python3
"""Check the rating on past years: score builders with data up to a cutoff, then see what happened next.

    python tools/backtest.py              # end of 2023 and 2024, each tested on the next 2 years

The model's settings are refitted here on earlier years only, so nothing it is tested on helped to choose them.
Compares rating_model.py with this site's first method (average problem rate, no year, size or group
modelling), shows what the years-in-business points cost or add, how often the likely range holds, and what
happened to builders whose score the site shows in grey because that range is so wide.
Uses the saved yearly.json and docs/data, no network.

Limits: company groups and past claims are as HCRA lists them today, not as they were at each cutoff.
"""

import json
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import process_data as pd  # noqa: E402
import rating_model as rm  # noqa: E402

LAST = 2026
TRAIN, TEST = (2019, 2020, 2021), (2023, 2024)       # outcomes up to 2023, then from 2024 on


def load(root=ROOT):
    yearly = json.load(open(os.path.join(root, "yearly.json"), encoding="utf-8"))
    older = json.load(open(os.path.join(root, "older_years.json"), encoding="utf-8"))
    rows = [b for f in ("index.json", "index-more.json")
            for b in json.load(open(os.path.join(root, "docs", "data", f), encoding="utf-8"))["b"]]

    def by_year(eid):
        out = {}
        for y, v in yearly[eid][1].items():
            v = v + [0] * (7 - len(v))
            out[int(y)] = [v[0] + v[1], v[2], v[3], v[4]]
        return rm.add_older({y: v for y, v in out.items() if y >= 2016}, older.get(eid))
    records = {b["id"]: (b.get("u", ""), by_year(b["id"]), b["st"].startswith("Licensed"))
               for b in rows if b["k"] == "b" and b["id"] in yearly}
    return records, {b["id"]: by_year(b["id"]) for b in rows if b["k"] == "u" and b["id"] in yearly}


def load_since(records, root=ROOT):
    """{builder: first licence year}, or the earliest among its related companies."""
    year = {b["id"]: b["y"] for f in ("index.json", "index-more.json")
            for b in json.load(open(os.path.join(root, "docs", "data", f), encoding="utf-8"))["b"] if b.get("y", 0) >= 1950}
    first = {}
    for i, (g, _, _) in records.items():
        if g and i in year:
            first[g] = min(first.get(g, 9999), year[i])
    both = {i: min(year.get(i, 9999), first.get(g, 9999)) for i, (g, _, _) in records.items()}
    return {i: y for i, y in both.items() if y < 9999}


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


def nb_cdf(k, mu, a):
    """P(count <= k) for a Poisson count whose rate is Gamma with mean mu and shape a."""
    if k < 0:
        return 0.0
    q, p = mu / (a + mu), (a / (a + mu)) ** a
    total = p
    for n in range(1, int(k) + 1):
        p *= q * (a + n - 1) / n
        total += p
    return min(1.0, total)


def main():
    import fit_rating as fr
    records, groups = load(sys.argv[1] if len(sys.argv) > 1 else ROOT)
    since = load_since(records, sys.argv[1] if len(sys.argv) > 1 else ROOT)
    params, _, n = fr.fit(records, groups, TRAIN)
    print(f"Settings refitted on data to the end of {', '.join(map(str, TRAIN))} only ({n:,} builder-cutoffs): {params}")
    print(f"Tested on the two years after {' and '.join(map(str, TEST))}")
    results = {"established builders (25+ homes)": [], "all builders": []}
    rng = random.Random(1)
    shown = {}                                       # (score band, grey?): what came later, by the score the site would have shown
    held = {0: [], 2: [], 5: []}                     # at least this many past problems: inside the range?
    for cut in TEST:
        model = rm.Model(records, groups, cut + 1.0, since, params)
        old = old_scores(records, groups, model.years)
        ahead = [y for y in (cut + 1, cut + 2) if y <= LAST]
        rate = {y: rm.trimmed_rate((r[1].get(y, (0,) * 4)[1], rm.at_risk(r[1], y)) for r in records.values()) for y in ahead}
        later = fr.outcomes(records, model, cut)
        for i, (g, y, _) in records.items():
            exp = sum(rm.at_risk(y, k) * rate[k] for k in ahead)
            if model.size(i) <= 0 or exp < 1e-6:
                continue
            seen = sum(y.get(k, (0,) * 4)[1] for k in ahead)
            wr = pd.warranty_result(model, i, "b")
            if isinstance(wr, dict):
                band = "below 2" if round(wr["s"], 1) < 2 else "2 to 3.9" if round(wr["s"], 1) < 4 else "4 and up"
                shown.setdefault((band, pd.unsure([round(wr["lo"], 1), round(wr["hi"], 1)])), []).append((g or i, min(seen, max(10, 5 * exp)), exp))
            k, r = model.posterior(i)
            record = model.record_score(k / r)
            row = (cut, g or i, k / r, old[i], min(seen, max(10, 5 * exp)), exp, -(record + model.age_points(i)))
            results["all builders"].append(row)
            if model.size(i) >= rm.MIN_HISTORY:
                results["established builders (25+ homes)"].append(row)
                if i in later:                       # where the later count falls in the forecast, ties at random
                    kr, mu = k * rm.RANGE_STRENGTH, later[i][1] * k / r
                    lo, hi = nb_cdf(later[i][0] - 1, mu, kr), nb_cdf(later[i][0], mu, kr)
                    u = lo + rng.random() * (hi - lo)
                    for past in held:
                        if model.oe[i][0] >= past:
                            held[past].append(abs(u - 0.5) <= rm.RANGE / 2)
    for name, rows in results.items():
        units = sorted({r[1] for r in rows})
        gini = lambda c, w=None: concentration([(r[c], r[4], r[5]) for r in rows], w)
        boots = []
        for _ in range(100):
            k = {u: 0 for u in units}
            for u in rng.choices(units, k=len(units)):
                k[u] += 1
            w = [k[r[1]] for r in rows]
            a, b, c = gini(2, w), gini(3, w), gini(6, w)
            boots.append((a - b, c - a))
        span = lambda j: "95% range {:+.3f} to {:+.3f}".format(*(sorted(b[j] for b in boots)[q] for q in (2, 97)))
        new, was, aged = gini(2), gini(3), gini(6)
        print(f"\n{name}: {len(rows):,} builder-cutoffs, {len(units):,} company groups")
        print("  how well the rating puts later conciliations on the worst-rated (0 = useless, 1 = perfect):")
        print(f"    warranty record {new:.3f}, first method {was:.3f}, difference {new - was:+.3f} ({span(0)})")
        print(f"    with years in business {aged:.3f}, difference {aged - new:+.3f} ({span(1)})")
        for label, c in (("full score", 6), ("first method", 3)):
            order = sorted(rows, key=lambda r: r[c])
            avg = sum(r[4] for r in rows) / sum(r[5] for r in rows)
            n = len(order)
            fifths = [order[n * q // 5: n * (q + 1) // 5] for q in range(5)]
            print(f"    later conciliations vs average, best-rated fifth to worst, {label}: "
                  + ", ".join(f"{sum(r[4] for r in f) / max(sum(r[5] for r in f), 1e-9) / avg:.2f}x" for f in fifths))
    print(f"\nThe {rm.RANGE:.0%} range held for " + ", ".join(
        f"{sum(v) / len(v):.0%} of {'established builders' if not past else f'those with {past}+ past problems'} ({len(v):,})"
        for past, v in held.items()))

    every = [r for rows in shown.values() for r in rows]
    avg = sum(r[1] for r in every) / sum(r[2] for r in every)
    print("\nLater conciliations by the score shown, against the average:")
    for (band, grey), rows in sorted(shown.items()):
        units = {}
        for u, a, b in rows:
            units.setdefault(u, []).append((a, b))
        units, boots = list(units.values()), []
        for _ in range(200):
            pick = [x for _ in units for x in rng.choice(units)]
            boots.append(sum(a for a, _ in pick) / sum(b for _, b in pick) / avg)
        boots.sort()
        print(f"    {band:8} {'grey' if grey else 'firm'}: {sum(r[1] for r in rows) / sum(r[2] for r in rows) / avg:.2f}x (95% range {boots[5]:.2f} to {boots[194]:.2f}), "
              f"{sum(r[1] == 0 for r in rows) / len(rows):.0%} had none ({len(rows):,})")


if __name__ == "__main__":
    main()
