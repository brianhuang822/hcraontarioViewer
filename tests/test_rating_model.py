import math
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import fit_rating  # noqa: E402
import rating_model as rm  # noqa: E402

NOW = 2026.97
YEARS = range(2016, 2027)


def poisson(rng, mu):
    n, p, target = 0, rng.random(), math.exp(-mu)
    while p > target:
        n, p = n + 1, p * rng.random()
    return n


def make_world(drift):
    """1,500 made-up builders whose true problem rates are known. Smaller builders are worse on average,
    and companies in the same group are alike. drift: how much a builder's rate changes from year to year.
    The true rates returned are the latest ones."""
    rng = random.Random(4)
    records, truth, groups = {}, {}, {}
    for n in range(1500):
        g = f"G{n // 3}" if n < 600 else ""
        per_year = math.exp(rng.uniform(math.log(2), math.log(200)))
        if n % 3 == 0 or not g:
            shared = rng.gammavariate(1.5, 1 / 1.5)
        rate = 0.02 * (per_year / 20) ** -0.5 * shared * rng.gammavariate(2.0, 0.5)
        years = {y: [poisson(rng, per_year), 0, 0, 0] for y in YEARS}
        for y in YEARS:
            rate *= math.exp(rng.gauss(0, drift)) if drift else 1
            years[y][1] = poisson(rng, rate * rm.at_risk(years, y))
        records[f"B{n}"], truth[f"B{n}"] = (g, years, True), rate
        if g:
            total = groups.setdefault(g, {y: [0, 0, 0, 0] for y in YEARS})
            for y in YEARS:
                total[y] = [a + b for a, b in zip(total[y], years[y])]
    return records, groups, truth, rm.Model(records, groups, NOW)


@pytest.fixture(scope="module")
def world():
    return make_world(0)


@pytest.fixture(scope="module")
def changing_world():
    return make_world(0.6)


def rank_agreement(a, b):
    order = lambda v: {i: k for k, i in enumerate(sorted(v, key=v.get))}
    ra, rb, n = order(a), order(b), len(a)
    return 1 - 6 * sum((ra[i] - rb[i]) ** 2 for i in ra) / (n * (n * n - 1))


def test_nelder_mead_finds_a_minimum():
    x = rm.nelder_mead(lambda p: (p[0] - 3) ** 2 + 10 * (p[1] + p[0]) ** 2, [0.0, 0.0])
    assert x == pytest.approx([3, -3], abs=0.02)


def test_trimmed_rate_ignores_a_collapse():
    normal = [(1, 100)] * 200
    assert rm.trimmed_rate(normal + [(900, 100)]) == pytest.approx(0.01)
    assert rm.trimmed_rate([]) == 0


def test_a_conciliation_and_a_claim_in_the_same_year_count_once():
    assert rm.problems([10, 2, 1, 0]) == 2 and rm.problems([10, 1, 2, 0]) == 2      # the claims the conciliations explain
    assert rm.problems([10, 0, 3, 0]) == 3 and rm.problems([10, 0, 0, 0]) == 0
    assert rm.problems([10, 1, 0, 1]) == 2 and rm.problems([10, 0, 1, 1]) == 3      # a major structural claim still counts double


def test_older_years_are_split_and_never_overwrite():
    assert rm.add_older({2016: [5, 0, 0, 0]}, [10, 2, 0, 1]) == {2014: [5, 1, 0, 0.5], 2015: [5, 1, 0, 0.5], 2016: [5, 0, 0, 0]}
    years = {2016: [5, 0, 0, 0]}
    assert rm.add_older(years, None) is years and rm.add_older(years, [0, 0, 0, 0]) is years


def test_window_runs_from_the_first_saved_year_to_this_one():
    assert list(rm.window(2026.97)) == [2014, 2015, *YEARS]
    assert list(rm.window(2027.0))[-1] == 2026       # "2027.0" means data to the end of 2026


def test_model_ranks_builders_better_than_raw_rates(world):
    records, _, truth, model = world
    raw = {i: sum(r[1] for r in y.values()) / max(1, sum(r[0] for r in y.values())) for i, (_, y, _) in records.items()}
    model_fit = rank_agreement({i: model.rate(i) for i in records}, truth)
    assert model_fit > 0.7 and model_fit > rank_agreement(raw, truth) + 0.02


def test_fitting_trusts_long_records_when_builders_never_change(world):
    fitted, _, rows = fit_rating.fit(world[0], world[1], (2021, 2023))
    assert set(fitted) == set(rm.PARAMS) and 2 * 1200 < rows <= 2 * len(world[0])      # those with enough homes
    assert fitted["fade"] > 20                          # real builders do change: PARAMS has it under 1
    assert rm.PARAMS["fade"] < 1


def test_a_score_becomes_a_whole_number():
    assert [rm.number(s) for s in (1, 1.49, 1.5, 2.5, 3.0, 3.5, 4.49, 4.5, 5)] == [1, 1, 2, 3, 3, 4, 4, 5, 5]


def test_a_number_holds_until_the_score_is_clearly_past_the_cut():
    assert rm.number(2.55, 2) == 2 and rm.number(2.61, 2) == 3        # up
    assert rm.number(2.45, 3) == 3 and rm.number(2.39, 3) == 2        # and down
    assert rm.number(3.45, 4) == 4 and rm.number(4.55, 4) == 4
    assert rm.number(2.55, 4) == 3 and rm.number(2.55, 1) == 3 and rm.number(4.6, 1) == 5      # more than one apart: no holding
    assert rm.number(2.55, 3) == rm.number(2.55, None) == 3


def test_scores_run_from_worst_to_best_with_three_in_the_middle(world):
    model = world[3]
    scores = sorted(model.score(i) for i in model.independent)
    assert scores[len(scores) // 2] == pytest.approx(3, abs=0.02) and scores[0] < 1.05 and scores[-1] > 4.95
    n = [sum(rm.number(s) == k for s in scores) / len(scores) for k in range(1, 6)]
    assert n == pytest.approx([1 / 8, 1 / 4, 1 / 4, 1 / 4, 1 / 8], abs=0.03)


def test_a_group_counts_once_in_the_ranking(world):
    records, groups, _, model = world
    assert len(model.ref) == 900 - sum(not r[0] and not model.enough(i) for i, r in records.items()) + sum(model.enough(g) for g in groups)
    many = {f"Z{k}": ("GZ", {y: [10, 0, 0, 0] for y in YEARS}, True) for k in range(300)}
    crowd = rm.Model({**records, **many}, {**groups, "GZ": {y: [3000, 0, 0, 0] for y in YEARS}}, NOW)
    assert len(crowd.ref) == len(model.ref) + 1
    assert crowd.score("B700") == pytest.approx(model.score("B700"), abs=0.03)      # 300 clean companies of one group push nobody down


def _score(world, years):
    records, groups, _, _ = world
    return rm.Model({**records, "X": ("", years, True)}, groups, NOW).score("X")


def test_record_details_move_the_score_the_right_way(world):
    flat = lambda n, cc=0, when=2025: {y: [n, cc if y == when else 0, 0, 0] for y in YEARS}
    clean, recent, old = (_score(world, flat(30, *v)) for v in ((), (6, 2025), (6, 2017)))
    assert clean > old > recent                                                          # recent problems weigh more
    major, minor = (_score(world, {**flat(30), 2025: [30, 0, *v]}) for v in ((0, 3), (3, 0)))
    assert minor > major                                                                 # structural claims count double
    assert _score(world, flat(300)) > _score(world, flat(3)) > 2.5                       # a short clean record is no 5, and never marked down
    model = world[3]
    assert model.score("B5", 1) < model.score("B5")                                      # one more problem this year


def test_a_company_is_scored_on_its_own_homes_only(world):
    records, groups, _, _ = world
    bad, clean = {y: [100, 40, 20, 5] for y in YEARS}, {y: [150, 0, 0, 0] for y in YEARS}
    both = {y: [a + b for a, b in zip(bad[y], clean[y])] for y in YEARS}
    model = rm.Model({**records, "X": ("GX", clean, True), "Y": ("GX", bad, True), "alone": ("", clean, True), "new": ("GX", {2026: [80, 0, 0, 0]}, True)},
                     {**groups, "GX": both}, NOW)
    assert model.score("X") == model.score("alone") > 4.5 and model.score("Y") < 1.5 and model.score("GX") < 2
    assert model.enough("X") and not model.enough("new")                                 # this year's homes are too new to say anything


def test_group_without_its_own_record_is_added_up():
    y = {2024: [10, 1, 0, 0]}
    model = rm.Model({"A": ("G", y, True), "B": ("G", y, True), "C": ("G", {2024: [10, 0, 0, 0]}, False)}, {}, NOW)
    assert model.homes["G"] == 30 and model.enough("G") and not model.enough("A") and list(model.independent) == ["G"]
