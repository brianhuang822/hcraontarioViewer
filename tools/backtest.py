#!/usr/bin/env python3
"""Check the score on past years: score builders with data up to a cutoff, then see what happened next.

    python tools/backtest.py              # end of 2023 and 2024, each tested on the next 2 years

The model's settings are refitted here on earlier years only, so nothing it is tested on helped to choose them.
Prints the figures quoted under "How it works": what later happened to builders with each number, how much the
number says compared with the score behind it, with this site's first method and with home counts alone, what one
more problem does to a number, and how often small builders without a number had a problem later.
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
    tied = {}                       # builders with the same score count together, in no order
    for (s, y, e), k in zip(rows, w or [1] * len(rows)):
        t = tied.setdefault(-s, [0.0, 0.0])
        t[0] += y * k
        t[1] += e * k
    ty, te = sum(t[0] for t in tied.values()), sum(t[1] for t in tied.values())
    area = cy = 0.0
    for _, (y, e) in sorted(tied.items()):
        area += (2 * cy + y) * e
        cy += y
    return area / (ty * te) - 1


def lower_was_worse(rows, gap, lo=1.5, hi=3.5):
    """Of pairs of builders from lo to hi and less than gap apart, where one did worse later: how often the lower one."""
    right = total = 0
    for cut in TEST:
        mid = sorted((-r["score"], r["later"] / r["exp"], r["unit"]) for r in rows if r["cut"] == cut and lo <= -r["score"] < hi)
        for i, (s, later, unit) in enumerate(mid):
            for s2, later2, unit2 in mid[i + 1:]:
                if s2 - s >= gap:
                    break
                if s2 > s and later != later2 and unit != unit2:
                    total += 1
                    right += later > later2
    return right / total


def spread(rows, figure, rng, n=200):
    """95% range of figure(rows) when whole company groups (r["unit"]) are drawn again at random."""
    units = {}
    for r in rows:
        units.setdefault(r["unit"], []).append(r)
    units, out = list(units.values()), []
    for _ in range(n):
        out.append(figure([r for _ in units for r in rng.choice(units)]))
    out.sort()
    return out[int(n * 0.025)], out[int(n * 0.975)]


def main():
    import fit_rating as fr
    root = sys.argv[1] if len(sys.argv) > 1 else ROOT
    records, groups = load(root)
    params, _, n = fr.fit(records, groups, TRAIN)
    print(f"Settings refitted on data to the end of {', '.join(map(str, TRAIN))} only ({n:,} builder-cutoffs): {params}")
    rows, small, zero, rng = [], [], (0,) * 4, random.Random(1)
    for cut in (*TRAIN[1:], 2022, *TEST):
        model = rm.Model(records, groups, cut + 1.0, params)
        ahead = [y for y in (cut + 1, cut + 2) if y <= LAST]
        for i, (g, y, licensed) in records.items():      # too few homes for a number, with or without related companies
            if licensed and model.homes[i] > 0 and max(model.old[i], model.old.get(g, 0)) < rm.MIN_HISTORY:
                past, later = (sum(rm.problems(y.get(k, zero)) for k in years) for years in (model.years, ahead))
                small.append({"unit": g or i, "past": past, "again": later > 0})
        if cut not in TEST:
            continue
        old = old_scores(records, groups, model.years)
        rate = {y: rm.trimmed_rate((r[1].get(y, zero)[1], rm.at_risk(r[1], y)) for r in records.values()) for y in ahead}
        for i, (g, y, _) in records.items():
            exp = sum(rm.at_risk(y, k) * rate[k] for k in ahead)
            if not model.enough(i) or exp < 1e-6:
                continue
            seen = sum(y.get(k, zero)[1] for k in ahead)
            rows.append({"unit": g or i, "cut": cut, "later": min(seen, max(10, 5 * exp)), "exp": exp, "homes": -model.old[i], "first": old[i], "score": -model.score(i),
                         "number": -rm.number(model.score(i)), "again": any(rm.problems(y.get(k, zero)) for k in ahead), "clean": model.oe[i][0] == 0})
    print(f"Tested on the two years after {' and '.join(map(str, TEST))}: {len(rows):,} builder-cutoffs with {rm.MIN_HISTORY}+ homes of their own, {len({r['unit'] for r in rows}):,} company groups")
    print("How well each puts later conciliations on the worst-rated (0 = useless, 1 = perfect):")
    gini = lambda key: lambda rs: concentration([(r[key], r["later"], r["exp"]) for r in rs])
    for key, label in (("number", "the number, 1 to 5"), ("score", "the score behind it, with decimals"), ("first", "this site's first method"), ("homes", "home count alone, more homes = better")):
        lo, hi = spread(rows, gini(key), rng, 100)
        a, b = spread(rows, lambda rs: gini(key)(rs) - gini("number")(rs), rng, 100)
        print(f"    {label:38} {gini(key)(rows):.3f} (95% range {lo:.2f} to {hi:.2f}); against the number {gini(key)(rows) - gini('number')(rows):+.3f} ({a:+.3f} to {b:+.3f})")
    print("Two builders between 1.5 and 3.5: the lower one did worse later (of pairs where one did) in "
          + ", ".join(f"{lower_was_worse(rows, gap):.0%} when less than {gap} apart" for gap in (0.25, 0.5, 1, 2)))
    avg = sum(r["later"] for r in rows) / sum(r["exp"] for r in rows)
    times = lambda rs: sum(r["later"] for r in rs) / sum(r["exp"] for r in rs) / avg
    share = lambda rs: sum(r["again"] for r in rs) / len(rs)
    print("What came later, by number (conciliations against the average for these builders, capped at 10 or 5x the expected number each):")
    for k in range(1, 6):
        rs = [r for r in rows if r["number"] == -k]
        print(f"    {k}: {times(rs):.2f}x (95% range {spread(rs, times, rng)[0]:.2f} to {spread(rs, times, rng)[1]:.2f}), {share(rs):.0%} had a new problem ({len(rs):,})")
    print(f"Too few homes for a number, licensed today, {TRAIN[1]} to {TEST[-1]}: had a problem in the next two years")
    for label, rs in (("no problem before", [r for r in small if not r["past"]]), ("one or two", [r for r in small if 0 < r["past"] < pd.project_pages.MANY_PROBLEMS]),
                      ("any", [r for r in small if r["past"]]), (f"{pd.project_pages.MANY_PROBLEMS} or more", [r for r in small if r["past"] >= pd.project_pages.MANY_PROBLEMS])):
        print(f"    {label:18} {share(rs):.1%} (95% range {spread(rs, share, rng)[0]:.1%} to {spread(rs, share, rng)[1]:.1%}) of {len(rs):,}")

    model = rm.Model(records, groups, pd.decimal_year(json.load(open(os.path.join(root, "docs", "data", "asof.json")))["date"]))
    now = {i: rm.number(model.score(i)) for i, r in records.items() if r[2] and model.enough(i)}
    drop = [n - rm.number(model.score(i, 1)) for i, n in now.items() if n > 1]
    print(f"Today: {len(now):,} licensed builders with a number, {len(model.ref):,} independent ones to rank against. One more problem this year takes "
          + ", ".join(f"{sum(d == k for d in drop) / len(drop):.0%} down by {k}" for k in range(4)))
    clean = [i for i in now if model.oe[i][0] == 0]
    print(f"    clean records: {', '.join(f'{sum(now[i] == k for i in clean)} get a {k}' for k in range(1, 6))}; fewest homes with a clean 5: {min(model.homes[i] for i in clean if now[i] == 5):.0f}"
          f"; with up to 50 homes: {', '.join(f'{sum(now[i] == k and model.homes[i] <= 50 for i in clean)} get a {k}' for k in range(1, 6))}")


if __name__ == "__main__":
    main()
