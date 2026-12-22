#!/usr/bin/env python3
"""Check why licence and money warnings sit next to the score instead of in it, and what the award badge is worth.

    python tools/check_signals.py

1. Warnings: takes what HCRA showed in January 2024 (the 16a3f6e snapshot in this repo's git history) and
   asks two things about the licensed builders of that day. Did a warning say more about later warranty
   problems than the score already did? And did it come before a lost licence or an insolvency?
2. Awards: compares builders named in Tarion's Homeowners' Choice Awards (awards.json) with builders of
   similar size and a similar earlier record, over the five years starting with the award year.

Standard library only, no network. Ranges are 95% bootstrap intervals over company groups. Needs full git
history. The counts are small, so read the ranges and not just the figures.
"""

import collections
import json
import os
import random
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import backtest as bt  # noqa: E402
import process_data as pdm  # noqa: E402
import rating_model as rm  # noqa: E402

SNAPSHOT, SNAPSHOT_DATE = "16a3f6e", "2024-01-28"
AHEAD = (2024, 2025, 2026)
AWARD_SPAN = 5
SIGNALS = ("owes Tarion", "owes Tarion $10,000+", "licence conditions", "convicted", "cancelled condo project",
           "shares people with a problem builder")


def snapshot_files(ref, *folders):
    """{path: parsed JSON} for every file under the folders at a commit, read in one git call."""
    ls = subprocess.run(["git", "-C", ROOT, "ls-tree", "-r", ref, *folders], capture_output=True, text=True, check=True).stdout
    items = [(ln.split()[2], ln.split("\t")[1]) for ln in ls.splitlines()]
    raw = subprocess.run(["git", "-C", ROOT, "cat-file", "--batch"], input="".join(i[0] + "\n" for i in items).encode(),
                         capture_output=True, check=True).stdout
    out, pos = {}, 0
    for _, path in items:
        end = raw.index(b"\n", pos)
        size = int(raw[pos:end].split()[2])
        try:
            out[path] = json.loads(raw[end + 1:end + 1 + size])
        except ValueError:
            pass
        pos = end + size + 2
    return out


def interval(rows, stat, seed=1, reps=400):
    """95% bootstrap range of stat(rows, weights), resampling whole company groups (row[0])."""
    rng = random.Random(seed)
    groups = sorted({r[0] for r in rows})
    draws = []
    for _ in range(reps):
        w = collections.Counter(rng.choices(groups, k=len(groups)))
        v = stat(rows, [w[r[0]] for r in rows])
        if v is not None:
            draws.append(v)
    draws.sort()
    return (draws[int(0.025 * len(draws))], draws[int(0.975 * len(draws))]) if draws else (float("nan"),) * 2


def ratio(rows, w, name):
    """(outcome / base) of builders with the signal over the same figure for the others."""
    s = [0.0] * 4
    for r, k in zip(rows, w):
        i = 0 if name in r[3] else 2
        s[i] += r[1] * k
        s[i + 1] += r[2] * k
    return (s[0] / s[1]) / (s[2] / s[3]) if s[1] and s[2] and s[3] else None


def signals_2024(files):
    """{licence id: set of signals} for the builders licensed on the snapshot date."""
    b = {p[8:-5]: v for p, v in files.items() if p.startswith("Builder/") and isinstance(v, dict)}
    summ = {i: pdm.norm_keys((v.get("builderSummary") or [{}])[0]) for i, v in b.items()}
    convicted = {i for i, v in b.items() if any(c["s"] == "convicted" for c in pdm.extract_charges(pdm.norm_list(v.get("builderConvictions"))))}
    problem = {i for i, s in summ.items() if re.search("Revoked|Refused|Suspend", str(s.get("LICENCE_STATUS")))} | convicted
    people, builders_of = {}, collections.defaultdict(set)
    for i, v in b.items():
        people[i] = {str(p.get("TOUNIQUENUMBER")) for p in pdm.norm_list(v.get("builderPDOs"))
                     if re.search("Principal|Director|Officer", str(p.get("RELATIONSHIP_TYPE")))}
        for p in people[i]:
            builders_of[p].add(i)
    out = {}
    for i, s in summ.items():
        if not str(s.get("LICENCE_STATUS")).startswith("Licensed"):
            continue
        owed = max(pdm.num(s.get("TOTAL_OUTSTANDING_AMOUNT")), pdm.num(s.get("TAB")) + pdm.num(s.get("BREACH")))
        condos = pdm.norm_list(b[i].get("builderCondoProjects"))
        out[i] = {name for name, hit in {
            "owes Tarion": owed > 0,
            "owes Tarion $10,000+": owed >= 10000,
            "licence conditions": "ondition" in str(s.get("LICENCE_STATUS")) or bool(b[i].get("builderConditions")),
            "convicted": i in convicted,
            "cancelled condo project": any("cancel" in str(c.get("PROJECT_STATUS")).lower() for c in condos),
            "shares people with a problem builder": any(len(builders_of[p]) < 200 and (builders_of[p] - {i}) & problem for p in people[i]),
        }.items() if hit}
    return out


def first_insolvency(eid):
    d = pdm.load_json(os.path.join(ROOT, "Builder", f"{eid}.json"), {}) or {}
    dates = [x for k, v in d.items() if "nsolv" in k and v for x in re.findall(r"(?:19|20)\d\d-\d\d-\d\d", json.dumps(v))]
    return min(dates) if dates else ""


def ontario_rate(records, year):
    zero = (0,) * 4
    return rm.trimmed_rate((rm.problems(y.get(year, zero)), rm.at_risk(y, year)) for y in records)


def check_warnings(records, groups):
    signals = signals_2024(snapshot_files(SNAPSHOT, "Builder/"))
    level = {y: ontario_rate([r[1] for r in records.values()], y) for y in AHEAD}
    model = rm.Model(records, groups, float(AHEAD[0]))
    later = []      # [group, later problems, what the score predicted, signals, average builder's problems]
    for i, sig in signals.items():
        if i not in records or model.homes[i] <= 0:
            continue
        g, y, _ = records[i]
        exp = sum(rm.at_risk(y, k) * level[k] for k in AHEAD)
        if exp > 1e-6:
            cap = max(10, 5 * exp)
            later.append([g or i, min(sum(rm.problems(y.get(k, (0,) * 4)) for k in AHEAD), cap), min(exp * model.rate(i), cap), sig, exp])
    status = {b["ACCOUNTNUMBER"]: str(b.get("LICENSESTATUS")) for b in map(pdm.norm_keys, pdm.load_json(os.path.join(ROOT, "builders.json"), []))}
    lost = []       # [group, lost the licence or became insolvent, 1, signals]
    for i, sig in signals.items():
        ins = first_insolvency(i)
        if ins and ins <= SNAPSHOT_DATE:
            continue
        bad = bool(ins) or bool(re.search("Revoked|Refused|Suspend", status.get(i, "")))
        lost.append([(records[i][0] if i in records else "") or i, int(bad), 1, sig])
    n_lost = sum(r[1] for r in lost)
    print(f"Licensed builders in January 2024: {len(lost):,}. By now {n_lost} ({n_lost / len(lost):.2%}) lost the licence "
          f"(revoked, refused, suspended) or became insolvent.\n")
    print(f"{'known in January 2024':<38}{'builders':>9}   later warranty problems vs    lost licence or insolvent,\n"
          f"{'':<50}what the score predicted      vs builders without it")
    for name in SIGNALS:
        cells = []
        for rows in (later, lost):
            f = lambda rs, w, name=name: ratio(rs, w, name)
            v = f(rows, [1] * len(rows))
            lo, hi = interval(rows, f)
            cells.append("-" if v is None else f"{v:.2f}x [{lo:.2f}, {hi:.2f}]")
        hit = [r for r in lost if name in r[3]]
        print(f"{name:<38}{len(hit):>9,}   {cells[0]:<30}{cells[1]:<24} {sum(r[1] for r in hit) / len(hit):.1%}")
    base, more = accuracy_with_warnings(later, SIGNALS)
    print(f"\nHow well the score ranked later warranty problems: {base:.3f} alone, {more:.3f} with every signal above added.")


def accuracy_with_warnings(later, names, folds=5, shrink=5.0, seeds=10):
    """How well builders are ranked by the score alone and with every signal added, judged on company groups
    that weren't used to size the signals (backtest.concentration: 0 = no better than chance, 1 = perfect)."""
    base = bt.concentration([(r[2] / r[4], r[1], r[4]) for r in later])
    groups, with_all = sorted({r[0] for r in later}), []
    for seed in range(seeds):
        rng = random.Random(seed)
        fold = {g: rng.randrange(folds) for g in groups}
        rows = []
        for h in range(folds):
            pred = {id(r): r[2] for r in later if fold[r[0]] != h}
            mult = dict.fromkeys(names, 1.0)
            for _ in range(5):      # each signal's multiplier given the others
                for n in names:
                    hit = [r for r in later if fold[r[0]] != h and n in r[3]]
                    m = (sum(r[1] for r in hit) + shrink) / (sum(pred[id(r)] for r in hit) + shrink)
                    mult[n] *= m
                    for r in hit:
                        pred[id(r)] *= m
            for r in later:
                if fold[r[0]] == h:
                    v = r[2] / r[4]
                    for n in r[3]:
                        v *= mult[n]
                    rows.append((v, r[1], r[4]))
        with_all.append(bt.concentration(rows))
    return base, sum(with_all) / len(with_all)


def check_awards(records, groups, reps=2000):
    units = {g if g in groups else i: groups[g] if g in groups else y for i, (g, y, _) in records.items()}
    unit = lambda i: i if i in units else records[i][0] if i in records and records[i][0] in units else None
    named = {}
    for year, block in json.load(open(os.path.join(ROOT, "awards.json"), encoding="utf-8"))["years"].items():
        for _, _, _, eid in block["rows"]:
            if unit(eid):
                named.setdefault(unit(eid), []).append(int(year))
    level = {y: ontario_rate(units.values(), y) for y in range(2017, bt.LAST + 1)}

    def table(year):    # {unit: (homes before, had a problem before, later problems, expected later)}
        out = {}
        for u, y in units.items():
            homes = sum(r[0] for k, r in y.items() if 2016 <= k < year)
            ahead = [k for k in range(year, year + AWARD_SPAN) if k <= bt.LAST]
            exp = sum(rm.at_risk(y, k) * level[k] for k in ahead)
            if homes >= 5 and exp > 1e-6:
                seen = sum(rm.problems(y.get(k, (0,) * 4)) for k in ahead)
                out[u] = (homes, any(rm.problems(r) for k, r in y.items() if 2016 <= k < year), min(seen, max(10, 5 * exp)), exp)
        return out
    tables = {y: table(y) for y in range(2017, 2021)}
    pairs = []
    for u, years in named.items():
        year = min((y for y in years if y in tables), default=None)
        if year is None or u not in tables[year]:
            continue
        t = tables[year]
        me = t[u]
        pool = [v for k, v in t.items() if k not in named and me[0] / 1.5 <= v[0] <= me[0] * 1.5 and v[1] == me[1]]
        if len(pool) >= 3:
            pairs.append((me, pool))
    rng = random.Random(3)
    rate = lambda rows: sum(r[2] for r in rows) / sum(r[3] for r in rows)
    clean = lambda rows: sum(r[2] == 0 for r in rows) / len(rows)
    mine = [p[0] for p in pairs]
    draws = [[rng.choice(p[1]) for p in pairs] for _ in range(reps)]
    rates, cleans = [rate(d) for d in draws], [clean(d) for d in draws]
    print(f"\nHomeowners' Choice Awards: {len(mine)} builders first named in 2017-2020, over the next {AWARD_SPAN} years, against builders of similar\n"
          f"size with the same clean-or-not record before (chance = how often random similar builders did as well):\n"
          f"  problem rate {rate(mine):.2f}x Ontario's vs {sum(rates) / reps:.2f}x (chance {sum(r <= rate(mine) for r in rates) / reps:.3f})\n"
          f"  no problems at all {clean(mine):.0%} vs {sum(cleans) / reps:.0%} (chance {sum(c >= clean(mine) for c in cleans) / reps:.3f})")


if __name__ == "__main__":
    recs, grps = bt.load(ROOT)
    check_warnings(recs, grps)
    check_awards(recs, grps)
