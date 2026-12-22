#!/usr/bin/env python3
"""Choose PARAMS for rating_model.py: the values that best predict each builder's next two years.

    python tools/fit_rating.py                    # data to the end of 2019 ... 2024 (a few seconds)
    python tools/fit_rating.py 2019 2020 2021     # chosen cutoffs only

For each cutoff the model sees only the years up to it, and is judged on the problems of the two years after
(negative-binomial likelihood). One builder's collapse can't dominate: its later problems are capped at 10 or
5x the expected number, whichever is more. Standard library only, no network.

"usual" is what a builder without any record averages (Ontario = 1). It is far above 1, because a few small
builders have very bad records. It is only used here: leave it out and the fit stops trusting records to make up
for it. Scores start everyone at Ontario's average instead, so that a short clean record isn't marked down for them.
"""

import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import backtest as bt  # noqa: E402
import rating_model as rm  # noqa: E402

CUTOFFS = (2019, 2020, 2021, 2022, 2023, 2024)


def outcomes(records, model, cut):
    """{builder: (problems in the two years after the cutoff, capped; problems expected at Ontario's rate)}."""
    ahead, zero = (cut + 1, cut + 2), (0,) * 4
    level = {y: rm.trimmed_rate((rm.problems(r[1].get(y, zero)), rm.at_risk(r[1], y)) for r in records.values()) for y in ahead}
    out = {}
    for i, (_, y, _) in records.items():
        exp = sum(rm.at_risk(y, k) * level[k] for k in ahead)
        if model.size(i) > 0 and exp >= 1e-6:      # new companies count too: their group's record is all there is
            out[i] = min(sum(rm.problems(y.get(k, zero)) for k in ahead), max(10, 5 * exp)), exp
    return out


def rows_for(records, groups, cutoffs):
    rows = []
    for cut in cutoffs:
        m = rm.Model(records, groups, cut + 1.0)
        for i, (y, exp) in outcomes(records, m, cut).items():
            (o, e), g = m.oe[i], records[i][0]
            go, ge = m.goe.get(g, (o, e))
            rows.append((o, e, max(go - o, 0), max(ge - e, 0), y, exp))
    return rows


def fit(records, groups, cutoffs=CUTOFFS, start=rm.PARAMS):
    rows = rows_for(records, groups, cutoffs)
    exp, log, log1p, lgamma = math.exp, math.log, math.log1p, math.lgamma

    def loss(p):
        if max(abs(v) for v in p) > 10:
            return 1e18
        a, fade, s, usual = (exp(v) for v in p)
        total = 0.0
        for o, e, go, ge, y, ex in rows:
            d = 1 / (1 + ge / fade)
            prior = (a + d * go) / (a / usual + d * ge)
            d = 1 / (1 + e / fade)
            mu = ex * (a + d * o) / (a / prior + d * e)
            total += s * log1p(mu / s)
            if y:
                total -= lgamma(y + s) - lgamma(s) + y * log(mu / (s + mu))
        return total
    names = ("a", "fade", "spread", "usual")
    p = [math.log(start[k]) for k in names]
    for step in (0.3, 0.15):                      # restarted once: the simplex can stall
        p = rm.nelder_mead(loss, p, step=step, tol=0.01, maxiter=350)
    return {k: round(math.exp(v), 4) for k, v in zip(names, p)}, loss(p), len(rows)


if __name__ == "__main__":
    cuts = tuple(int(a) for a in sys.argv[1:]) or CUTOFFS
    params, value, n = fit(*bt.load(), cuts)
    print(f"cutoffs {cuts}, {n:,} builder-cutoffs, loss {value:.1f}\nPARAMS = {params}")
