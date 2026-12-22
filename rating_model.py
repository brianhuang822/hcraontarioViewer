#!/usr/bin/env python3
"""The statistical part of the rating: how a builder's warranty record compares with other builders'.

A three-level Gamma-Poisson (empirical Bayes) model, standard library only:

    Ontario  ->  the rest of the builder's related companies  ->  the builder

1. Problems. Chargeable conciliations and minor claims count 1, major structural claims 2. A conciliation and a
   claim in the same year count once, because they are usually the same problem (see problems()).
2. Fair comparison. Problems surface a year or two after a home is delivered, so each year's problems are
   compared with the homes "at risk" that year (LAG) at that year's Ontario rate. The builders with the worst
   rates holding TRIM of the homes are left out of that rate, so one collapse can't shift everybody.
3. Recent years count more: weight halves every HALF_LIFE years.
4. Borrowing strength. A short record is pulled toward its related companies' record, and that toward Ontario's
   average rate. A company with no homes of its own gets its related companies' result. Company size plays no
   part: smaller builders do have more recorded problems per home on average, but part of that gap is how
   problems get recorded (a conciliation doesn't count once the owner turns down a reasonable settlement, which
   takes money and staff to offer), and a small builder with a clean record shouldn't be marked down for others'.
   Leaving size out costs some accuracy (tools/backtest.py shows how much).
5. The past only says so much. Builders change, so each further home says a little less (PARAMS["fade"]). Without
   this the gaps between builders come out too large and the ranges too narrow.
6. Years in business. The record is ranked among established licensed builders (1 to 5), then AGE_POINTS are added
   for every 10 years since the first licence, AGE_MAX at most, and the totals are ranked again. So 3 stays the
   middle builder. This is a judgement call and not a finding: years in business didn't help to predict warranty
   problems. The bonus is small enough that it made no clear difference to the forecasts either.
7. The likely range runs the 80% interval of the builder's rate through the same scale.

PARAMS were chosen for how well they predict the next two years, not for how well they describe the past
(tools/fit_rating.py; rerun it about once a year and copy the result here).

Why these choices (tools/backtest.py re-runs the checks on past years):
  - whether to shrink toward providers of similar volume, and what it costs not to: George, Rockova, Rosenbaum,
    Satopaa & Silber, "Mortality rate estimation and standardization for public reporting: Medicare's Hospital
    Compare", JASA 2017 (arXiv:1510.00842)
  - Gamma-Poisson hierarchy for rates: Christiansen & Morris, "Hierarchical Poisson regression modeling", JASA 1997
  - older claims predict less: Pinquet, Guillen & Bolance, "Allowance for the age of claims in bonus-malus
    systems", ASTIN Bulletin 31(2), 2001
  - the usual allowance for builders that change over time: a past record that counts less and less, same source
  - judging forecasts of counts: Czado, Gneiting & Held, "Predictive model assessment for count data", Biometrics 2009
"""

import bisect
import math

FIRST_YEAR = 2014                          # HCRA shows 11 calendar years; earlier ones are this site's saved copies
OLDER_YEARS = (2014, 2015)                 # known only as one total (older_years.json)
LAG = (0.05, 0.32, 0.46, 0.13, 0.04)       # share of a home's problems surfacing 0, 1, 2, 3, 4 years after delivery
MAJOR_WEIGHT = 2                           # a major structural claim counts as this many problems
HALF_LIFE = 3.0
TRIM = 0.01
MIN_HISTORY = 25                           # homes (with related companies) for an "established" builder
RANGE = 0.8                                # coverage of the likely range
# Fitted 2026-12-22 on data to the end of 2019 ... 2024, each against the next two years.
PARAMS = {"a": 0.2167,                     # how much the prior (Ontario's average, related companies) counts
          "fade": 0.7679,                  # expected problems at which a record counts for half of its face value
          "spread": 0.2884,                # how unevenly later problems fall (only used while fitting)
          "usual": 19.2}                   # a builder without a record, Ontario = 1 (only used while fitting)
RANGE_STRENGTH = 0.35                      # share of the evidence used for the range; checked in tools/backtest.py
AGE_POINTS, AGE_MAX = 0.1, 0.5             # score points per 10 years in business, and the most they can add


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


def nb_loglik(y, mu, a):
    """log P(y) for a Poisson count whose rate is Gamma with mean mu and shape a (constant in y dropped)."""
    if y <= 0:
        return -a * math.log1p(mu / a)
    return math.lgamma(y + a) - math.lgamma(a) - a * math.log1p(mu / a) + y * math.log(mu / (a + mu))


def gamma_cdf(k, x):
    """Regularised lower incomplete gamma P(k, x)."""
    if x <= 0:
        return 0.0
    lead = math.exp(k * math.log(x) - x - math.lgamma(k))
    if x < k + 1:
        term = total = 1.0 / k
        n = k
        while term > total * 1e-12:
            n += 1
            term *= x / n
            total += term
        return min(1.0, total * lead)
    b = x + 1 - k                          # continued fraction for the upper tail
    c, d = 1e300, 1 / b
    h = d
    for i in range(1, 500):
        an = -i * (i - k)
        b += 2
        d = 1 / ((an * d + b) or 1e-300)
        c = (b + an / c) or 1e-300
        h *= d * c
        if abs(d * c - 1) < 1e-12:
            break
    return max(0.0, 1 - lead * h)


def gamma_quantile(k, p):
    """x with P(k, x) = p, for a Gamma of shape k and rate 1 (bisection on log x)."""
    lo = (math.log(p) + math.lgamma(k + 1)) / k          # P(k, x) <= x^k / Gamma(k+1), so this is a lower bound
    hi = max(lo, math.log(k + 1)) + 1
    while gamma_cdf(k, math.exp(hi)) < p:
        hi += 1
    if hi - lo > 60:
        lo = hi - 60
    for _ in range(40):
        mid = (lo + hi) / 2
        if gamma_cdf(k, math.exp(mid)) < p:
            lo = mid
        else:
            hi = mid
    return math.exp((lo + hi) / 2)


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


class Model:
    """fit(records, groups, now) then ask for scores.

    records: {builder id: (group id or "", {year: [homes, conciliations, minor, major]}, licensed?)}
    groups:  {group id: {year: [...]}} as HCRA counts them. Members' own rows can't simply be added up:
             companies that enrol the same homes together each list all of them.
    now:     the date as a decimal year; only years up to it are used (2024.0 = data to the end of 2023)
    since:   {builder or group id: decimal year of the first licence}, for the years-in-business points
    """

    def __init__(self, records, groups, now, since=None, params=None):
        self.params = params or PARAMS
        self.since = since or {}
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
        self.homes, self.oe, self.goe, self.ghomes = {}, {}, {}, {}
        for g, y in groups.items():
            self.goe[g], self.ghomes[g] = self._observed(y), self._homes(y)
        for i, (g, y, _) in records.items():
            self.oe[i], self.homes[i] = self._observed(y), self._homes(y)
        this_year = self.years[-1]            # homes from this year are too new to show problems
        old = lambda y: sum(r[0] for k, r in y.items() if k in self.weight and k < this_year)
        self.old, self.gold = {i: old(r[1]) for i, r in records.items()}, {g: old(y) for g, y in groups.items()}
        ref = [i for i, (_, _, lic) in records.items() if lic and self.homes[i] > 0 and self.old_homes(i) >= MIN_HISTORY]
        self.ref = sorted(self.rate(i) for i in ref)
        self.middle = self.ref[len(self.ref) // 2] if self.ref else 1.0
        self.ref_years = [self.years_in_business(i) for i in ref if self.since.get(i)]
        self.totals = sorted(self.record_score(self.rate(i)) + self.age_points(i) for i in ref)

    def _homes(self, y):
        return sum(y[k][0] for k in self.years if k in y)

    def _observed(self, y):
        """(problems, problems expected at Ontario's rate), both weighted toward recent years."""
        o = e = 0.0
        for k in self.years:
            o += self.weight[k] * problems(y.get(k, (0,) * 4))
            e += self.weight[k] * at_risk(y, k) * self.year_rate[k]
        return o, e

    def size(self, i):
        """Homes of the builder or, if larger, its whole group."""
        return max(self.homes.get(i, 0), self.ghomes.get(self.records[i][0], 0))

    def old_homes(self, i):
        """The same, leaving out homes delivered this year."""
        return max(self.old.get(i, 0), self.gold.get(self.records[i][0], 0))

    def prior(self, i):
        """Expected rate (Ontario = 1) before looking at the builder's own record."""
        g = self.records[i][0]
        if g not in self.goe:
            return 1.0
        (o, e), (go, ge) = self.oe[i], self.goe[g]
        k, r = self._posterior(max(go - o, 0), max(ge - e, 0), 1.0)
        return k / r                          # so a company with no homes of its own gets its group's rate

    def _posterior(self, o, e, prior):
        a, d = self.params["a"], 1 / (1 + e / self.params["fade"])
        return a + d * o, a / prior + d * e

    def posterior(self, i):
        """Shape and rate of the Gamma distribution for the builder's problem rate."""
        return self._posterior(*self.oe[i], self.prior(i))

    def group_posterior(self, g):
        """The same for a whole group, treated like one builder."""
        return self._posterior(*self.goe[g], 1.0)

    def rate(self, i):
        k, r = self.posterior(i)
        return k / r

    def own_share(self, i):
        """How much of the estimate comes from the builder's own record (its credibility), 0 to 1."""
        e = self.oe[i][1]
        x = e / (1 + e / self.params["fade"]) * self.prior(i)
        return x / (x + self.params["a"])

    def share_worse(self, rate):
        """Share of established licensed builders with a higher rate (ties count half)."""
        return 1 - rank(self.ref, rate)

    def record_score(self, rate):
        """1 to 5 from the warranty record alone."""
        return 1 + 4 * self.share_worse(rate)

    def years_in_business(self, i):
        return max(0.0, self.now - self.since[i]) if self.since.get(i) else 0.0

    def age_points(self, i):
        return min(AGE_MAX, AGE_POINTS * self.years_in_business(i) / 10)

    def score(self, post, i=None):
        """{"s": score, "rec": score without the years-in-business points, "lo"/"hi": likely range, "x": rate,
        middle builder = 1, "p": % of established builders with a worse record}. i: whose years in business."""
        k, r = post
        s = lambda rate: 1 + 4 * rank(self.totals, self.record_score(rate) + self.age_points(i))
        tail, kr = (1 - RANGE) / 2, k * RANGE_STRENGTH
        q = lambda p: gamma_quantile(kr, p) / kr * k / r
        mid = s(k / r)
        return {"s": mid, "rec": self.record_score(k / r), "lo": min(mid, s(q(1 - tail))), "hi": max(mid, s(q(tail))),
                "x": k / r / self.middle, "p": 100 * self.share_worse(k / r)}
