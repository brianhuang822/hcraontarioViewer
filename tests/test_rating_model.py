import math
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rating_model as rm  # noqa: E402

NOW = 2026.97
YEARS = range(2016, 2027)


def poisson(rng, mu):
    n, p, target = 0, rng.random(), math.exp(-mu)
    while p > target:
        n, p = n + 1, p * rng.random()
    return n


@pytest.fixture(scope="module")
def world():
    """1,500 made-up builders whose true problem rates are known. Smaller builders are worse on average,
    and companies in the same group are alike."""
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
            years[y][1] = poisson(rng, rate * rm.at_risk(years, y))
        records[f"B{n}"], truth[f"B{n}"] = (g, years, True), rate
        if g:
            total = groups.setdefault(g, {y: [0, 0, 0, 0] for y in YEARS})
            for y in YEARS:
                total[y] = [a + b for a, b in zip(total[y], years[y])]
    return records, groups, truth, rm.Model(records, groups, NOW)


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


def test_window_covers_this_year_and_the_ten_before():
    assert list(rm.window(2026.97)) == list(YEARS)
    assert list(rm.window(2027.0))[-1] == 2026       # "2027.0" means data to the end of 2026


def test_model_ranks_builders_better_than_raw_rates(world):
    records, _, truth, model = world
    raw = {i: sum(r[1] for r in y.values()) / max(1, sum(r[0] for r in y.values())) for i, (_, y, _) in records.items()}
    model_fit = rank_agreement({i: model.rate(i) for i in records}, truth)
    assert model_fit > 0.7 and model_fit > rank_agreement(raw, truth) + 0.02


def test_likely_range_covers_the_truth_about_as_often_as_it_says(world):
    records, _, truth, model = world
    unit = sum(truth.values()) / sum(model.rate(i) for i in records)      # the model's rates are relative
    inside = 0
    for i in records:
        k, r = model.posterior(i)
        inside += rm.gamma_quantile(k, 0.1) / r <= truth[i] / unit <= rm.gamma_quantile(k, 0.9) / r
    assert 0.74 < inside / len(records) < 0.88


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


def test_short_record_leans_on_its_group(world):
    records, groups, truth, _ = world
    rate = lambda g: sum(r[1] for r in groups[g].values()) / sum(r[0] for r in groups[g].values())
    size = {g: sum(r[0] for r in y.values()) for g, y in groups.items()}
    big = sorted((g for g in groups if size[g] > 800), key=rate)
    good, _ = _score_with(world, {2026: [2, 0, 0, 0]}, big[0])
    bad, _ = _score_with(world, {2026: [2, 0, 0, 0]}, big[-1])
    assert good["s"] > bad["s"] + 1


def test_group_without_its_own_record_is_added_up():
    y = {2024: [10, 1, 0, 0]}
    model = rm.Model({"A": ("G", y, True), "B": ("G", y, True)}, {}, NOW)
    assert model.ghomes["G"] == 20 and model.size("A") == 20
