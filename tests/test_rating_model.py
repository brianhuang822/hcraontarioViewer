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


def test_gamma_quantile_known_values():
    assert rm.gamma_quantile(1, 0.9) == pytest.approx(-math.log(0.1))            # exponential distribution
    assert rm.gamma_quantile(5, 0.5) == pytest.approx(4.670909, rel=1e-6)        # half the median of chi-square(10)
    assert rm.gamma_cdf(0.1, rm.gamma_quantile(0.1, 0.1)) == pytest.approx(0.1)
    assert rm.gamma_cdf(300, rm.gamma_quantile(300, 0.9)) == pytest.approx(0.9)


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


def test_company_size_does_not_change_the_starting_point():
    # A small and a large builder without related companies both start at Ontario's average.
    records = {"small": ("", {2024: [30, 0, 0, 0]}, True), "large": ("", {2024: [9000, 60, 0, 0]}, True)}
    m = rm.Model(records, {}, NOW)
    assert m.prior("small") == m.prior("large") == 1.0
    assert m.rate("small") < 1                         # a clean record only ever helps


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


def _covered(records, truth, model, strength):
    unit = sum(truth.values()) / sum(model.rate(i) for i in records)      # the model's rates are relative
    inside = 0
    for i in records:
        k, r = model.posterior(i)
        q = lambda p: rm.gamma_quantile(k * strength, p) / (r * strength)
        inside += q(0.1) <= truth[i] / unit <= q(0.9)
    return inside / len(records)


def test_likely_range_holds_whether_or_not_builders_change(world, changing_world):
    for records, _, truth, model in (world, changing_world):
        assert _covered(records, truth, model, rm.RANGE_STRENGTH) >= rm.RANGE
    # Taking a long record at face value (no fading) is what made the ranges too narrow before.
    records, groups, truth, _ = changing_world
    face_value = rm.Model(records, groups, NOW, params={**rm.PARAMS, "fade": 1e9})
    assert _covered(records, truth, face_value, 1.0) < 0.7


def test_fitting_trusts_long_records_when_builders_never_change(world):
    alone = {i: r for i, r in world[0].items() if not r[0]}      # related companies differ, so leave them out
    fitted, _, rows = fit_rating.fit(alone, {}, (2021, 2023))
    assert set(fitted) == set(rm.PARAMS) and rows == 2 * len(alone) == 1800
    assert fitted["fade"] > 20                          # real builders do change: PARAMS has it under 1
    assert rm.PARAMS["fade"] < 1


def test_scores_run_from_worst_to_best_with_three_in_the_middle(world):
    model = world[3]
    scores = sorted(1 + 4 * model.share_worse(model.rate(i)) for i in world[0])
    assert scores[len(scores) // 2] == pytest.approx(3, abs=0.15) and scores[0] < 1.05 and scores[-1] > 4.95


def _score_with(world, years, group=""):
    records, groups, _, _ = world
    model = rm.Model({**records, "X": (group, years, True)}, groups, NOW)
    return model.score(model.posterior("X")), model


def test_record_details_move_the_score_the_right_way(world):
    flat = lambda n, cc=0, when=2025: {y: [n, cc if y == when else 0, 0, 0] for y in YEARS}
    clean, _ = _score_with(world, flat(30))
    recent, model = _score_with(world, flat(30, 6, 2025))
    old, _ = _score_with(world, flat(30, 6, 2017))
    assert clean["s"] > old["s"] > recent["s"]                                       # recent problems weigh more
    major, _ = _score_with(world, {**flat(30), 2025: [30, 0, 0, 3]})
    minor, _ = _score_with(world, {**flat(30), 2025: [30, 0, 3, 0]})
    assert minor["s"] > major["s"]                                                   # structural claims count double
    small, _ = _score_with(world, flat(3))
    big, _ = _score_with(world, flat(300))
    assert big["s"] > small["s"] and big["hi"] - big["lo"] < small["hi"] - small["lo"]   # more homes, more certainty
    assert all(r["lo"] <= r["s"] <= r["hi"] for r in (clean, recent, old, major, minor, small, big))
    assert model.own_share("X") > 0.5


def test_a_long_clean_record_is_not_sunk_by_related_companies(world):
    records, groups, _, _ = world
    bad = {y: [100, 40, 20, 5] for y in YEARS}
    clean = {y: [150, 0, 0, 0] for y in YEARS}
    both = {y: [a + b for a, b in zip(bad[y], clean[y])] for y in YEARS}
    model = rm.Model({**records, "X": ("GX", clean, True), "Y": ("GX", bad, True)}, {**groups, "GX": both}, NOW)
    x, y = (model.score(model.posterior(i))["s"] for i in ("X", "Y"))
    assert x > 3 and y < 1.5


def test_years_in_business_help_a_little(world):
    records, groups, _, _ = world
    same = {y: [30, 1 if y == 2024 else 0, 0, 0] for y in YEARS}
    three = {"new": 2024.0, "mid": 2002.0, "old": 1976.0, "older": 1960.0}
    rng = random.Random(2)
    since = {**{i: rng.uniform(1976, 2026) for i in records}, **three}
    recs = {**records, **{i: ("", same, True) for i in [*three, "unknown"]}}
    model = rm.Model(recs, groups, NOW, since)
    s = {i: model.score(model.posterior(i), i) for i in [*three, "unknown"]}
    assert len({round(v["rec"], 9) for v in s.values()}) == 1                    # the same warranty record
    assert s["unknown"]["s"] <= s["new"]["s"] < s["mid"]["s"] < s["old"]["s"] == s["older"]["s"]   # capped at 50 years
    assert s["older"]["s"] - s["unknown"]["s"] < 0.6
    every = sorted(model.score(model.posterior(i), i)["s"] for i in recs if model.old_homes(i) >= rm.MIN_HISTORY)
    assert every[len(every) // 2] == pytest.approx(3, abs=0.05)                  # 3 is still the middle
    assert all(v["lo"] <= v["s"] <= v["hi"] for v in s.values())


def test_short_record_leans_on_its_group(world):
    records, groups, truth, _ = world
    rate = lambda g: sum(r[1] for r in groups[g].values()) / sum(r[0] for r in groups[g].values())
    size = {g: sum(r[0] for r in y.values()) for g, y in groups.items()}
    big = sorted((g for g in groups if size[g] > 800), key=rate)
    good, _ = _score_with(world, {2026: [2, 0, 0, 0]}, big[0])
    bad, _ = _score_with(world, {2026: [2, 0, 0, 0]}, big[-1])
    assert good["s"] > bad["s"] + 1


def test_new_company_gets_its_groups_score(world):
    records, groups, _, _ = world
    group = {y: [40, 1 if y == 2022 else 0, 0, 0] for y in YEARS}
    model = rm.Model({**records, "X": ("GX", {}, True), "Y": ("GX", group, True)}, {**groups, "GX": group}, NOW)
    x, g, y = (model.score(p) for p in (model.posterior("X"), model.group_posterior("GX"), model.posterior("Y")))
    assert x["s"] == pytest.approx(g["s"]) and g["s"] == pytest.approx(y["s"])


def test_group_without_its_own_record_is_added_up():
    y = {2024: [10, 1, 0, 0]}
    model = rm.Model({"A": ("G", y, True), "B": ("G", y, True)}, {}, NOW)
    assert model.ghomes["G"] == 20 and model.size("A") == 20
