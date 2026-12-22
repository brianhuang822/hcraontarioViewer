#!/usr/bin/env python3
"""The statistical part of the rating: how a builder's warranty record compares with other builders'.

A three-level Gamma-Poisson (empirical Bayes) model, refitted on every build, standard library only:

    Ontario  ->  builders of that size  ->  the rest of the builder's related companies  ->  the builder

1. Problems. Weighted count of chargeable conciliations (1), minor claims (1) and major structural claims (2).
2. Fair comparison. Problems surface a year or two after a home is delivered, so each year's problems are
   compared with the homes "at risk" that year (LAG) at that year's Ontario rate. The builders with the worst
   rates holding TRIM of the homes are left out of that rate, so one collapse can't shift everybody.
3. Recent years count more: weight halves every HALF_LIFE years.
4. Borrowing strength. A short record is pulled toward its related companies' record, and that toward the usual
   rate for builders of its size. How strongly is estimated from the data (negative-binomial likelihood).
5. Score. 1 + 4 x the share of established licensed builders with a higher expected problem rate, so 3 is the
   middle builder. The likely range runs the 80% interval of the builder's rate through the same scale.

Why these choices (tools/backtest.py re-runs the checks on past years):
  - shrinking toward similar-volume providers: George, Rockova, Rosenbaum, Satopaa & Silber, "Mortality rate
    estimation and standardization for public reporting: Medicare's Hospital Compare", JASA 2017 (arXiv:1510.00842)
  - Gamma-Poisson hierarchy for rates: Christiansen & Morris, "Hierarchical Poisson regression modeling", JASA 1997
  - older claims predict less: Pinquet, Guillen & Bolance, "Allowance for the age of claims in bonus-malus
    systems", ASTIN Bulletin 31(2), 2001
  - judging forecasts of counts: Czado, Gneiting & Held, "Predictive model assessment for count data", Biometrics 2009
"""

import bisect
import math

WINDOW_YEARS = 10                          # the current calendar year and the 10 before it, as HCRA publishes
LAG = (0.05, 0.32, 0.46, 0.13, 0.04)       # share of a home's problems surfacing 0, 1, 2, 3, 4 years after delivery
WEIGHTS = {"cc": 1.0, "mi": 1.0, "ma": 2.0}
HALF_LIFE = 3.0
TRIM = 0.01
SIZE_REF = 200                             # homes; only centres the size curve
MIN_HISTORY = 25                           # homes (with related companies) for an "established" builder
RANGE = 0.8                                # coverage of the likely range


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
    """Weighted problems in a [homes, conciliations, minor, major] row."""
    return WEIGHTS["cc"] * row[1] + WEIGHTS["mi"] * row[2] + WEIGHTS["ma"] * row[3]


def at_risk(years, y):
    """Homes whose problems would be expected to surface in year y."""
    return sum(w * years[y - k][0] for k, w in enumerate(LAG) if y - k in years)


def window(now):
    last = math.ceil(now) - 1 if now > int(now) else int(now) - 1
    return range(last - WINDOW_YEARS, last + 1)


class Model:
    """fit(records, groups, now) then ask for scores.

    records: {builder id: (group id or "", {year: [homes, conciliations, minor, major]}, licensed?)}
    groups:  {group id: {year: [...]}} as HCRA counts them. Members' own rows can't simply be added up:
             companies that enrol the same homes together each list all of them.
    now:     the date as a decimal year; only years up to it are used (2024.0 = data to the end of 2023)
    """

    def __init__(self, records, groups, now):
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
        self._fit()
        self.ref = sorted(self.rate(i) for i, (g, _, lic) in records.items()
                          if lic and self.homes[i] > 0 and self.size(i) >= MIN_HISTORY)
        self.middle = self.ref[len(self.ref) // 2] if self.ref else 1.0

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

    def _curve(self, homes):
        b0, b1, b2 = self.curve
        x = math.log(max(homes, 1) / SIZE_REF)
        if b2 > 0:
            x = min(x, -b1 / (2 * b2))        # the fitted curve must not turn back up for the largest builders
        return math.exp(b0 + b1 * x + b2 * x * x)

    def _fit(self):
        rows = [(o, e, math.log(max(self.size(i), 1) / SIZE_REF)) for i, (o, e) in self.oe.items() if e > 1e-6]
        self.curve, self.a_group, self.a = (0.0, 0.0, 0.0), 1.0, 1.0
        if len(rows) < 200:                   # too few builders to estimate anything (tests, tiny extracts)
            return

        def size_nll(p):
            if max(abs(v) for v in p) > 20:
                return 1e18
            a = math.exp(p[3])
            return -sum(nb_loglik(o, e * math.exp(p[0] + x * (p[1] + p[2] * x)), a) for o, e, x in rows)
        self.curve = tuple(nelder_mead(size_nll, [0.0, -0.5, 0.0, -1.0])[:3])

        def shape(pairs):
            f = lambda la: -sum(nb_loglik(o, mu, math.exp(la[0])) for o, mu in pairs) if abs(la[0]) < 8 else 1e18
            return math.exp(nelder_mead(f, [-1.0], maxiter=80)[0])
        solo = [i for i in self.oe if not self.records[i][0]]
        units = [(*self.goe[g], self.ghomes[g]) for g in self.goe] + [(*self.oe[i], self.homes[i]) for i in solo]
        self.a_group = shape([(o, e * self._curve(h)) for o, e, h in units if e > 1e-6])
        self.a = shape([(self.oe[i][0], self.oe[i][1] * self.prior(i)) for i in self.oe if self.oe[i][1] > 1e-6])

    def prior(self, i):
        """Expected rate (Ontario = 1) before looking at the builder's own record."""
        m = self._curve(self.size(i))
        g = self.records[i][0]
        if g not in self.goe:
            return m
        (o, e), (go, ge) = self.oe[i], self.goe[g]
        return m * (max(go - o, 0) + self.a_group) / (max(ge - e, 0) * m + self.a_group)

    def posterior(self, i):
        """Shape and rate of the Gamma distribution for the builder's problem rate."""
        o, e = self.oe[i]
        return o + self.a, e + self.a / self.prior(i)

    def group_posterior(self, g):
        o, e = self.goe[g]
        return o + self.a_group, e + self.a_group / self._curve(self.ghomes[g])

    def rate(self, i):
        k, r = self.posterior(i)
        return k / r

    def own_share(self, i):
        """How much of the estimate comes from the builder's own record (its credibility), 0 to 1."""
        e, p = self.oe[i][1], self.prior(i)
        return e * p / (e * p + self.a)

    def share_worse(self, rate):
        """Share of established licensed builders with a higher rate (ties count half)."""
        if not self.ref:
            return 0.5
        lo, hi = bisect.bisect_left(self.ref, rate * (1 - 1e-9)), bisect.bisect_right(self.ref, rate * (1 + 1e-9))
        return 1 - (lo + hi) / 2 / len(self.ref)

    def score(self, post):
        """{"s": score, "lo"/"hi": likely range, "x": rate, middle builder = 1,
        "p": % of established builders doing worse}."""
        k, r = post
        s = lambda rate: 1 + 4 * self.share_worse(rate)
        tail = (1 - RANGE) / 2
        mid = s(k / r)
        return {"s": mid, "lo": min(mid, s(gamma_quantile(k, 1 - tail) / r)),
                "hi": max(mid, s(gamma_quantile(k, tail) / r)), "x": k / r / self.middle, "p": 100 * self.share_worse(k / r)}
