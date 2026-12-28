#!/usr/bin/env python3
"""The statistical part of the rating: how a builder's warranty record compares with other builders'.

A Gamma-Poisson (empirical Bayes) model, standard library only. The result is a whole number from 1 to 5:

1. Problems. Chargeable conciliations and minor claims count 1, major structural claims 2. A conciliation and a
   claim in the same year count once, because they are usually the same problem (see problems()).
2. Fair comparison. Problems surface a year or two after a home is delivered, so each year's problems are
   compared with the homes "at risk" that year (LAG) at that year's Ontario rate. The builders with the worst
   rates holding TRIM of the homes are left out of that rate, so one collapse can't shift everybody.
3. Recent years count more: weight halves every HALF_LIFE years.
4. A short record is pulled toward Ontario's average rate, a long one hardly at all. Builders change, so each
   further home says a little less (PARAMS["fade"]).
5. Whose record. A company is rated on its own homes and nobody else's, from MIN_HISTORY homes delivered before
   this year. A group of related companies is rated on all of theirs. Below that there is no number.
6. The number. The estimated rate is ranked among independent builders: licensed companies with enough history,
   where a group of related companies counts once (otherwise a group with 40 companies fills 40 places). The best
   eighth or so get 5 and the worst eighth 1, a quarter each 2, 3 and 4 (CUTS on a scale from 1 to 5).

What the number leaves out, on purpose:
  - decimals. Between 1.5 and 3.5, the lower of two scores less than a quarter point apart belonged to the builder
    that did worse later only half of the time.
  - related companies' records, which gave new shell companies a score for homes they never built. Leaving them out
    costs no clear accuracy for companies with a record of their own.
  - company size. Smaller builders do have more recorded problems per home on average, but part of that gap is how
    problems get recorded (a conciliation doesn't count once the owner turns down a reasonable settlement, which
    takes money and staff to offer), and a clean small builder shouldn't be marked down for others'.
  - years in business, which said nothing about later warranty problems. The site shows them as a fact and uses
    them to order builders with the same number.

PARAMS were chosen for how well they predict the next two years, not for how well they describe the past
(tools/fit_rating.py; rerun it about once a year and copy the result here).

Why these choices (tools/backtest.py re-runs the checks on past years):
  - what shrinking by size does, and the case for it: George, Rockova, Rosenbaum, Satopaa & Silber, "Mortality rate
    estimation and standardization for public reporting: Medicare's Hospital Compare", JASA 2017 (arXiv:1510.00842)
  - Gamma-Poisson models for rates: Christiansen & Morris, "Hierarchical Poisson regression modeling", JASA 1997
  - exact ranks say more than the data does: Marshall & Spiegelhalter, "Reliability of league tables of in vitro
    fertilisation clinics", BMJ 1998
  - older claims predict less, and a past record that counts less and less for builders that change over time:
    Pinquet, Guillen & Bolance, "Allowance for the age of claims in bonus-malus systems", ASTIN Bulletin 31(2), 2001
"""

import bisect
import math

FIRST_YEAR = 2014                          # HCRA shows 11 calendar years; earlier ones are this site's saved copies
OLDER_YEARS = (2014, 2015)                 # known only as one total (older_years.json)
LAG = (0.05, 0.32, 0.46, 0.13, 0.04)       # share of a home's problems surfacing 0, 1, 2, 3, 4 years after delivery
MAJOR_WEIGHT = 2                           # a major structural claim counts as this many problems
HALF_LIFE = 3.0
TRIM = 0.01
MIN_HISTORY = 25                           # homes delivered before this year that it takes to get a number
CUTS = (1.5, 2.5, 3.5, 4.5)                # where the 1-to-5 scale is cut into five numbers
HOLD = 0.1                                 # a number only changes once the score is this far past the cut
# Fitted 2026-12-28 on data to the end of 2019 ... 2024, each against the next two years.
PARAMS = {"a": 0.169,                      # how much Ontario's average counts, in expected problems
          "fade": 0.9245,                  # expected problems at which a record counts for half of its face value
          "spread": 0.3669,                # how unevenly later problems fall (only used while fitting)
          "usual": 5.8516}                 # an average builder of any size, Ontario = 1 (only used while fitting)



# ---- numerics ---------------------------------------------------------------------------------
def nelder_mead(f, x0, step=0.5, tol=1e-4, maxiter=600):
    """Minimise f from x0 (derivative-free simplex search)."""
    n = len(x0)
    pts = [list(x0)] + [[x + (step if i == j else 0) for j, x in enumerate(x0)] for i in range(n)]
    sim = sorted(((f(p), p) for p in pts), key=lambda t: t[0])
    for _ in range(maxiter):
        if sim[-1][0] - sim[0][0] < tol and max(abs(a - b) for a, b in zip(sim[-1][1], sim[0][1])) < 1e-3:
            break
        cen = [sum(p[1][j] for p in sim[:-1]) / n for j in range(n)]
        move = lambda t: [c + t * (c - w) for c, w in zip(cen, sim[-1][1])]
        xr = move(1.0)
        fr = f(xr)
        if fr < sim[0][0]:
            xe = move(2.0)
            fe = f(xe)
            sim[-1] = (fe, xe) if fe < fr else (fr, xr)
        elif fr < sim[-2][0]:
            sim[-1] = (fr, xr)
        else:
            xc = move(0.5 if fr < sim[-1][0] else -0.5)
            fc = f(xc)
            if fc < min(fr, sim[-1][0]):
                sim[-1] = (fc, xc)
            else:
                best = sim[0][1]
                sim = [sim[0]] + [(f(q), q) for q in ([b + 0.5 * (x - b) for b, x in zip(best, p[1])] for p in sim[1:])]
        sim.sort(key=lambda t: t[0])
    return sim[0][1]


# ---- data ---------------------------------------------------------------------------------------
def trimmed_rate(pairs, share=TRIM):
    """Pooled events per unit of exposure, leaving out the worst rates that hold `share` of the exposure
    (whoever straddles that line counts in proportion)."""
    rows = sorted((ev / ex, ex, ev) for ev, ex in pairs if ex > 1e-9)
    left = limit = sum(r[1] for r in rows) * (1 - share)
    if not limit:
        return 0.0
    ev = 0.0
    for rate, x, _ in rows:
        ev += rate * min(x, left)
        left -= x
        if left <= 0:
            break
    return ev / limit


def problems(row):
    """Weighted problems in a [homes, conciliations, minor, major] row for one year. When a builder leaves what a
    conciliation found unrepaired, Tarion can pay the owner, and the same problem then shows up as a claim too. So a
    conciliation and a claim in the same year count once: about 78% of claims have one that year."""
    claims = row[2] + row[3]
    return max(row[1], claims) + (MAJOR_WEIGHT - 1) * row[3]


def at_risk(years, y):
    """Homes whose problems would be expected to surface in year y."""
    return sum(w * years[y - k][0] for k, w in enumerate(LAG) if y - k in years)


def add_older(years, total):
    """years plus the 2014-2015 total, half in each. total: [homes, conciliations, minor, major] or None."""
    return {**{y: [v / len(OLDER_YEARS) for v in total] for y in OLDER_YEARS}, **years} if total and any(total) else years


def rank(ref, v):
    """Share of the sorted list below v; ties count half. 0.5 for an empty list."""
    if not ref:
        return 0.5
    tie = 1e-9 * max(abs(v), 1e-9)
    return (bisect.bisect_left(ref, v - tie) + bisect.bisect_right(ref, v + tie)) / 2 / len(ref)


def window(now):
    last = math.ceil(now) - 1 if now > int(now) else int(now) - 1
    return range(FIRST_YEAR, last + 1)


def number(score, last=None):
    """The whole number, 1 to 5, for a score. last is the number it had: it stays until the score is HOLD past the
    cut, so a builder at the edge doesn't flip back and forth because others' records changed."""
    n = 1 + sum(score >= c for c in CUTS)
    if last in (n - 1, n + 1) and abs(score - CUTS[min(last, n) - 1]) < HOLD:
        return last
    return n


class Model:
    """The model as of `now`; ask it for scores.

    records: {builder id: (group id or "", {year: [homes, conciliations, minor, major]}, licensed?)}
    groups:  {group id: {year: [...]}} as HCRA counts them. Members' own rows can't simply be added up:
             companies that enrol the same homes together each list all of them.
    now:     the date as a decimal year; only years up to it are used (2024.0 = data to the end of 2023)
    """

    def __init__(self, records, groups, now, params=None):
        self.params = params or PARAMS
        self.years = list(window(now))
        self.records, self.now = records, now
        groups = dict(groups)
        members = {}
        for i, (g, y, _) in records.items():
            if g and g not in groups:
                members.setdefault(g, []).append(y)
        for g, rows in members.items():       # no group record from HCRA: add up its members
            total = groups[g] = {}
            for y in rows:
                for yr, r in y.items():
                    total[yr] = [a + b for a, b in zip(total.get(yr, [0] * 4), r)]
        self.year_rate = {y: max(trimmed_rate((problems(r[1].get(y, (0,) * 4)), at_risk(r[1], y))
                                              for r in records.values()), 1e-6) for y in self.years}
        self.weight = {y: 0.5 ** (max(0.0, now - (y + 1)) / HALF_LIFE) for y in self.years}
        # By builder or group id: homes, homes delivered before this year (this year's are too new to show problems),
        # and (problems, problems expected at Ontario's rate), both weighted toward recent years.
        self.homes, self.old, self.oe = {}, {}, {}
        for i, y in [*groups.items(), *((i, r[1]) for i, r in records.items())]:
            rows = {k: r for k, r in y.items() if k in self.weight}
            self.homes[i] = sum(r[0] for r in rows.values())
            self.old[i] = sum(r[0] for k, r in rows.items() if k < self.years[-1])
            self.oe[i] = (sum(self.weight[k] * problems(r) for k, r in rows.items()),
                          sum(self.weight[k] * at_risk(y, k) * self.year_rate[k] for k in self.years))
        # Every independent builder with enough history, once: the group if there is one, else the company.
        self.independent = {}
        for i, (g, _, licensed) in records.items():
            if licensed and self.homes[i] > 0:
                unit = g if self.enough(g) else i
                if self.enough(unit):
                    self.independent[unit] = self.rate(unit)
        self.ref = sorted(self.independent.values())

    def rate(self, i, more=0):
        """Estimated problem rate of a builder or group, Ontario = 1. more: further problems this year."""
        o, e = self.oe[i]
        a, d = self.params["a"], 1 / (1 + e / self.params["fade"])
        return (a + d * (o + more)) / (a + d * e)

    def score(self, i, more=0):
        """1 (worst) to 5 (best) by rank among independent builders, before it's cut into a whole number."""
        return 1 + 4 * (1 - rank(self.ref, self.rate(i, more)))

    def enough(self, i):
        """Whether it has the history it takes for a number."""
        return self.old.get(i, 0) >= MIN_HISTORY
