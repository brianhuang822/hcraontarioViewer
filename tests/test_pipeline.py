import json
import math
import os
import shutil
import subprocess
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import process_data as pdm  # noqa: E402
import scrape  # noqa: E402

TODAY = date(2026, 12, 21)
POP = {"cc": 0.007, "mi": 0.0025, "ma": 0.0002, "homes": 300000}


def stats(h=0, cc=0, mi=0, ma=0, owed=0):
    return {"h": h, "fh": h, "co": 0, "cc": cc, "mi": mi, "ma": ma, "mia": 0, "maa": 0, "tca": 0,
            "owed": owed, "tab": 0, "breach": 0}


def rate(status="Licensed", own=None, group=None, charges=(), conditions=(), nops=(), insolvency=(), condos=()):
    return pdm.rate_entity(status, own, group, list(charges), list(conditions), list(nops),
                           list(insolvency), list(condos), POP, TODAY)


# ---- normalisation -------------------------------------------------------------------------
def test_norm_keys_unifies_2024_and_2026_api_field_names():
    old = pdm.norm_keys({"Umbrella ID": "1", "VB_NAME": "x", "Total Outstanding Amount": 5, "# of Units": 3})
    new = pdm.norm_keys({"Umbrella_ID": "1", "VB_Name": "x", "Total_Outstanding_Amount": 5, "#_of_Units": 3})
    assert old == new


@pytest.mark.parametrize("raw,expected", [
    ("2024-11-04", "2024-11-04"),
    ("1977-10-12 00:00:00", "1977-10-12"),
    ("2026-12-09T22:24:12.000Z", "2026-12-09"),
    ("2023-08-14 19:37:02.000 +0000", "2023-08-14"),
    ("11/15/2013", "2013-11-15"),
    ("NULL", ""),
    (None, ""),
    ("garbage", ""),
])
def test_iso_date(raw, expected):
    assert pdm.iso_date(raw) == expected


def test_num_handles_strings_nulls_and_negatives():
    assert pdm.num("382892.49") == pytest.approx(382892.49)
    assert pdm.num(None) == 0 and pdm.num("") == 0 and pdm.num("abc") == 0
    assert pdm.num(-5) == 0


def test_clean_url_only_allows_http_s():
    assert pdm.clean_url("www.example.com") == "https://www.example.com"
    assert pdm.clean_url("javascript:alert(1)") == ""
    assert pdm.clean_url("http://x.ca/\"onmouseover=1") == ""
    assert pdm.clean_url("not a url") == ""


def test_clean_city():
    assert pdm.clean_city("NORTH YORK") == "North York"
    assert pdm.clean_city("Collingwood, ON") == "Collingwood"
    assert pdm.clean_city("Niagara-on-the-Lake") == "Niagara-on-the-Lake"
    # Regression: names ending in "on" used to lose it ("LONDON" -> "Lond").
    for raw, want in [("LONDON", "London"), ("BRAMPTON", "Brampton"), ("Kingston", "Kingston"),
                      ("HAMILTON ON", "Hamilton"), ("Milton, Ont.", "Milton"), ("Burlington, Ontario", "Burlington")]:
        assert pdm.clean_city(raw) == want


def test_conviction_classification():
    rows = [pdm.norm_keys(r) for r in (
        {"CHARGE_ID": "1", "CHARGE_TYPE": "a", "DISPOSITION_TYPE": "Convicted Fine", "DISPOSITION_DATE": "2020-01-01"},
        {"CHARGE_ID": "2", "CHARGE_TYPE": "b", "DISPOSITION_TYPE": "Withdrawn"},
        {"CHARGE_ID": "3", "CHARGE_TYPE": "c", "DISPOSITION_TYPE": None, "CHARGE_DATE": "6/23/2026"},
        {"CHARGE_ID": "3", "CHARGE_TYPE": "c", "DISPOSITION_TYPE": None, "CHARGE_DATE": "6/23/2026"},  # duplicate
    )]
    out = pdm.extract_charges(rows)
    assert sorted(c["s"] for c in out) == ["charged", "convicted", "withdrawn"]


# ---- rating ---------------------------------------------------------------------------------
def test_average_record_scores_base():
    s = stats(h=10000, cc=70, mi=25, ma=2)
    score, rr, combined = pdm.warranty_score(s, POP)
    assert combined == pytest.approx(1.0, abs=0.02)
    assert score == pytest.approx(pdm.BASE_SCORE, abs=0.05)


def test_small_clean_builder_is_near_average_not_five():
    score, _, _ = pdm.warranty_score(stats(h=5), POP)
    assert 3.4 < score < 3.8


def test_large_clean_builder_scores_well():
    score, _, _ = pdm.warranty_score(stats(h=3000), POP)
    assert score > 4.3


def test_bad_record_scores_low():
    score, _, _ = pdm.warranty_score(stats(h=200, cc=20, mi=8), POP)
    assert score < 1.5


def test_no_homes_is_not_rated():
    rating, basis, _, _ = rate(own=stats(h=0))
    assert rating is None and basis is None


def test_group_record_used_when_own_record_is_thin():
    rating, basis, sb, _ = rate(own=stats(h=0), group=stats(h=20000, cc=20, mi=10, ma=1))
    assert basis == "g" and rating is not None and rating > 4
    assert sb["h"] == 20000


def test_own_record_preferred_when_large_enough():
    _, basis, _, _ = rate(own=stats(h=pdm.MIN_OWN_HOMES), group=stats(h=20000))
    assert basis == "o"


def test_revoked_is_capped():
    rating, _, sb, flags = rate(status="Revoked", own=stats(h=3000))
    assert rating == 1.0 and sb["cap"] and flags & pdm.FLAG_BARRED


def test_insolvency_caps_at_1_5():
    rating, _, _, flags = rate(own=stats(h=3000), insolvency=[{"end": ""}])
    assert rating == 1.5 and flags & pdm.FLAG_INSOLVENT


def test_nop_and_conditions_penalties():
    base, _, _, _ = rate(own=stats(h=3000))
    with_nop, _, _, flags = rate(status="Licensed - NOP Under Appeal", own=stats(h=3000))
    assert flags & pdm.FLAG_NOP and with_nop == pytest.approx(base - 1.0, abs=0.06)
    with_cond, _, _, flags = rate(status="Licensed with Conditions", own=stats(h=3000))
    assert flags & pdm.FLAG_CONDITIONS and with_cond == pytest.approx(base - 0.5, abs=0.06)


def test_recent_convictions_weigh_more_than_old():
    recent = [{"s": "convicted", "dd": "2024-01-01", "cd": "2023-01-01"}]
    old = [{"s": "convicted", "dd": "2005-01-01", "cd": "2004-01-01"}]
    r_recent, _, _, _ = rate(own=stats(h=3000), charges=recent)
    r_old, _, _, _ = rate(own=stats(h=3000), charges=old)
    assert r_recent < r_old


def test_owed_penalty_scales_with_size():
    small, _, sb_small, _ = rate(own=stats(h=100, owed=30000))
    big, _, sb_big, _ = rate(own=stats(h=30000, owed=30000))
    assert dict(sb_small["adj"])[next(iter(dict(sb_small["adj"])))] == -1.0
    assert dict(sb_big["adj"])[next(iter(dict(sb_big["adj"])))] == -0.5


def test_group_basis_inherits_group_owed():
    _, basis, sb, flags = rate(own=stats(h=0), group=stats(h=20000, owed=1000))
    assert basis == "g" and flags & pdm.FLAG_OWES
    assert any("Group owes" in a[0] for a in sb["adj"])


def test_flags_without_rating_still_reported():
    rating, _, sb, flags = rate(status="Unlicensed", own=None,
                                charges=[{"s": "charged", "dd": "", "cd": "2026-06-23"}])
    assert rating is None and flags & pdm.FLAG_CHARGED and sb["adj"]


def test_cancelled_condo_penalty_scales_with_share():
    base, _, _, _ = rate(own=stats(h=3000))
    few, _, _, _ = rate(own=stats(h=3000), condos=[{"st": "Cancelled"}] * 2 + [{"st": "Completed"}] * 172)
    all_, _, _, _ = rate(own=stats(h=3000), condos=[{"st": "Cancelled"}] * 2)
    assert base - few == pytest.approx(0.5, abs=0.06)
    assert base - all_ == pytest.approx(1.5, abs=0.06)


def test_cancelled_condo_penalty_is_capped():
    condos = [{"st": "Cancelled"}] * 5
    base, _, _, _ = rate(own=stats(h=3000))
    pen, _, _, flags = rate(own=stats(h=3000), condos=condos)
    assert flags & pdm.FLAG_CONDO_CANCELLED and base - pen == pytest.approx(1.5, abs=0.06)


# ---- shard hash must match the browser --------------------------------------------------------
def test_shard_hash_matches_javascript():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    ids = ["B10", "B61297", "12544958", "3337", "B47650", "None", "Bé"]
    app = os.path.join(os.path.dirname(pdm.__file__), "docs", "app.js")
    src = open(app, encoding="utf-8").read()
    start = src.index("function shardOf(id)")
    end = src.index("\n}\n", start) + 2
    js = f"const SHARDS={pdm.SHARDS};{src[start:end]};console.log(JSON.stringify({json.dumps(ids)}.map(shardOf)))"
    out = json.loads(subprocess.check_output([node, "-e", js], text=True))
    assert out == [pdm.shard_of(i) for i in ids]


# ---- end-to-end build on a tiny fixture -----------------------------------------------------------
def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f)


def test_build_end_to_end(tmp_path):
    root = tmp_path
    _write(root / "builders.json", [
        {"NAME": "Big Group", "ACCOUNTNUMBER": "900", "LICENSESTATUS": "NULL/UMBRELLA"},
        {"NAME": "Project Co (Lot 1) Ltd", "ACCOUNTNUMBER": "B1", "ADDRESS_2_CITY": "TORONTO", "LICENSESTATUS": "Licensed"},
        {"NAME": "Solo Homes", "ACCOUNTNUMBER": "B2", "ADDRESS_2_CITY": "Ajax", "LICENSESTATUS": "Licensed"},
        {"NAME": "Ghost Inc", "ACCOUNTNUMBER": "B3", "LICENSESTATUS": "Expired"},
        {"NAME": "Anchor Homes", "ACCOUNTNUMBER": "B4", "LICENSESTATUS": "Licensed"},
        {"NAME": "Gone Bust Homes", "ACCOUNTNUMBER": "B5", "LICENSESTATUS": "Revoked"},
    ])
    pdo = lambda pid, name, role: {"TOUNIQUENUMBER": pid, "TO": name, "Relationship_Type": role,
                                   "STATUS": "Active", "PDO_CONTACT_INFO": "555-0100"}
    _write(root / "Builder" / "B5.json", {"builderSummary": [{"LICENCE_STATUS": "Revoked"}],
                                          "builderPDOs": [pdo("111", "Pat Doe", "Director")],
                                          "builderCondoProjects": [{"Condo_Project_Name": "Bust Towers",
                                                                    "Project_Status": "Cancelled", "Location": "OTTAWA",
                                                                    "Address": "1 Main St", "#_of_Units": 90}]})
    _write(root / "PDO" / "222.json", [{"CHARGE_ID": "C1", "CHARGE_TYPE": "ONHWPA - Sec 12", "CHARGE_DATE": "10/29/2012",
                                         "DISPOSITION_DATE": "4/2/2014", "DISPOSITION_TYPE": "Convicted Suspended Sentence"}])
    _write(root / "status_history.json", {"B5": [["Licensed", "2024-01-28"], ["Revoked", "2026-12-14"]],
                                          "B2": [["Licensed", "2024-01-28"]]})
    # A large, exactly-average builder so the fixture's "Ontario average" is realistic.
    _write(root / "Builder" / "B4.json", {"builderSummary": [{"LICENCE_STATUS": "Licensed", "SUMM_TOTAL": 20000,
                                                               "SUMM_CC": 140, "SUMM_MINOR": 50, "SUMM_MAJOR": 4}],
                                          "builderPDOs": [{"TOUNIQUENUMBER": "222", "TO": "Sam Roe",
                                                           "Relationship Type": "Officer", "STATUS": "Active"}]})
    _write(root / "Umbrella" / "900.json", {
        "umbrellaSummary": [{"UmbrellaName": "Big Group", "SUMM_TOTAL": 5000, "SUMM_CC": 5, "SUMM_MINOR": 2,
                             "SUMM_MAJOR": 0, "OutstandingAmt": None}],
        "umbrellaMembers": [{"MemberName": "Project Co (Lot 1) Ltd", "MemberVBNum": "B1", "MemberLicenceStatus": "Licensed"}],
    })
    # 2024-style keys for B1, 2026-style for B2
    _write(root / "Builder" / "B1.json", {"builderSummary": [{"Umbrella": "Big Group", "Umbrella ID": "900",
                                                               "LICENCE_STATUS": "Licensed", "SUMM_TOTAL": 0}]})
    _write(root / "Builder" / "B2.json", {"builderSummary": [{"Umbrella_ID": None, "LICENCE_STATUS": "Licensed",
                                                               "SUMM_TOTAL": 40, "SUMM_CC": 6, "WEBSITEURL": "solo.ca"}],
                                          "builderConvictions": [], "builderNOPs": [],
                                          "builderPDOs": [pdo("111", "Pat Doe", "Principal"),
                                                          pdo("333", "Sales Person", "Sales & Marketing Contact")]})
    out = tmp_path / "out"
    meta = pdm.build(root=str(root), out_dir=str(out), today=TODAY, verbose=False)
    index = {b["id"]: b for b in json.load(open(out / "index.json"))["b"]}
    assert meta["total"] == 6 and meta["licensed"] == 3
    assert index["B1"]["g"] == 1 and index["B1"]["un"] == "Big Group" and index["B1"]["r"] > 3.5
    assert index["B2"]["r"] < 3.5 and index["B2"]["c"] == "Ajax"
    assert "r" not in index["B3"]  # no data -> not rated, never a free 5.0
    shard = json.load(open(out / "d" / f"{pdm.shard_of('B2'):02d}.json"))
    assert shard["B2"]["web"] == "https://solo.ca"
    assert shard["B2"]["sb"]["final"] == index["B2"]["r"]

    # People: B2 shares director/principal 111 with revoked B5 -> linked flag, but no score change.
    assert index["B2"]["f"] & pdm.FLAG_LINKED and not index["B4"].get("f", 0) & pdm.FLAG_LINKED
    assert shard["B2"]["lk"] == [["B5", "revoked", ["Pat Doe"], 0]] and shard["B2"]["lkn"] == 1
    assert [p[0] for p in shard["B2"]["pp"]] == ["111"]   # the sales contact is dropped
    assert "555" not in json.dumps(shard["B2"])            # contact details are never published
    assert not any("LINK" in a[0] or "people" in a[0].lower() for a in shard["B2"]["sb"]["adj"])
    b4 = json.load(open(out / "d" / f"{pdm.shard_of('B4'):02d}.json"))["B4"]
    assert index["B4"]["f"] & pdm.FLAG_PERSON_CONVICTED and b4["pp"][0][4] == 1
    person = json.load(open(out / "p" / f"{pdm.shard_of('111'):02d}.json"))["111"]
    assert sorted(b for b, _ in person["b"]) == ["B2", "B5"]
    assert json.load(open(out / "p" / f"{pdm.shard_of('222'):02d}.json"))["222"]["cv"][0]["s"] == "convicted"

    # Status history, projects, insights, feed.
    b5 = json.load(open(out / "d" / f"{pdm.shard_of('B5'):02d}.json"))["B5"]
    assert b5["sh"][-1] == ["Revoked", "2026-12-14"]
    recent = json.load(open(out / "recent.json"))
    assert recent["changes"][0]["id"] == "B5" and recent["changes"][0]["since"] == "2024-01-28"
    projects = json.load(open(out / "projects.json"))
    assert projects == [["Bust Towers", "Cancelled", "Ottawa", "1 Main St", 90, "B5", "", 0]]
    insights = json.load(open(out / "insights.json"))
    assert sum(insights["ratingBins"]) == insights["rated"] == meta["ratedLicensed"]
    feed = (tmp_path / "feed.xml").read_text()
    import xml.dom.minidom
    xml.dom.minidom.parseString(feed)   # well-formed
    assert "Gone Bust Homes" not in feed  # its change window (2024 -> 2026) is too wide to date
    ids = [line[4:-5] for line in feed.splitlines() if line.startswith("<id>")]
    assert ids and not any(" " in i for i in ids)  # Atom ids must be valid IRIs


def test_link_people_marks_same_group_and_orders_by_severity():
    people_of = {"A": {"1": {"n": "Ann", "r": {"Director"}}, "2": {"n": "Bob", "r": {"Officer"}}},
                 "R": {"1": {"n": "Ann", "r": {"Director"}}},
                 "O": {"2": {"n": "Bob", "r": {"Officer"}}},
                 "C": {"3": {"n": "Cy", "r": {"Principal"}}}}
    reasons = {"R": ["owes"], "O": ["revoked"]}
    links, builders_of = pdm.link_people(people_of, reasons, {"A": "g1", "R": "g1"})
    assert [l[0] for l in links["A"]] == ["O", "R"]      # outside-group revoked before same-group owes
    assert links["A"][1][3] is True and links["A"][0][3] is False
    assert "C" not in links and builders_of["1"] == ["A", "R"]


def test_link_reasons_thresholds():
    conv = [{"s": "convicted"}]
    assert pdm.link_reasons("Revoked", "b", [], [], 0) == ["revoked"]
    assert pdm.link_reasons("NULL/TarionConviction", "x", conv, [], 0) == ["unlicensed"]
    assert pdm.link_reasons("Expired", "b", [{"s": "withdrawn"}], [], pdm.LINK_OWED_MIN - 1) == []
    assert pdm.link_reasons("Expired", "b", [], [{"end": "2020-01-01"}], pdm.LINK_OWED_MIN) == ["insolvency", "owes"]


# ---- scraper planning -----------------------------------------------------------------------------
def test_dedupe_prefers_licence_record_and_keeps_alias():
    rows = scrape.dedupe_builder_list([
        {"NAME": "Old Name", "ACCOUNTNUMBER": "B9", "LICENSESTATUS": "NULL/TarionConviction"},
        {"NAME": "New Name", "ACCOUNTNUMBER": "B9", "LICENSESTATUS": "Refused"},
        {"NAME": "Other", "ACCOUNTNUMBER": "B8", "LICENSESTATUS": "Licensed"},
    ])
    assert len(rows) == 2
    b9 = next(r for r in rows if r["ACCOUNTNUMBER"] == "B9")
    assert b9["LICENSESTATUS"] == "Refused" and b9["AKA"] == ["Old Name"]


def test_plan_prioritises_licensed_and_skips_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(scrape, "ROOT", str(tmp_path))
    _write(tmp_path / "Builder" / "B5.json", {"builderSummary": [{"LICENCE_STATUS": "Licensed"}]})
    _write(tmp_path / "Builder" / "B6.json", {"builderSummary": [{"LICENCE_STATUS": "Expired"}]})
    builders = [
        {"ACCOUNTNUMBER": "B4", "LICENSESTATUS": "Licensed"},             # new, licensed
        {"ACCOUNTNUMBER": "B5", "LICENSESTATUS": "Expired"},              # status changed
        {"ACCOUNTNUMBER": "B6", "LICENSESTATUS": "Expired"},              # unchanged, inactive
        {"ACCOUNTNUMBER": "B7", "LICENSESTATUS": "Licensed"},             # fresh
        {"ACCOUNTNUMBER": "B5b", "LICENSESTATUS": "Revoked"},             # fresh but status changed
        {"ACCOUNTNUMBER": "77", "LICENSESTATUS": "NULL/UMBRELLA"},        # group
    ]
    _write(tmp_path / "Builder" / "B5b.json", {"builderSummary": [{"LICENCE_STATUS": "Licensed"}]})
    manifest = {"Builder/B7": "2099-01-01T00:00:00Z", "Builder/B7#pdos": "2099-01-01T00:00:00Z",
                "Builder/B5b": "2099-01-01T00:00:00Z"}
    jobs = scrape.plan_entities(builders, manifest, "priority", 20)
    ids = [j[2] for j in jobs]
    assert ids[0] == "B4" and "B5" in ids and "77" in ids and "B5b" in ids
    assert "B6" not in ids and "B7" not in ids
    assert "B6" in [j[2] for j in scrape.plan_entities(builders, manifest, "all", 20)]


def test_plan_refreshes_people_of_fresh_licensed_builder(tmp_path, monkeypatch):
    monkeypatch.setattr(scrape, "ROOT", str(tmp_path))
    _write(tmp_path / "Builder" / "B7.json", {"builderSummary": [{"LICENCE_STATUS": "Licensed"}],
                                              "builderPDOs": []})
    builders = [{"ACCOUNTNUMBER": "B7", "LICENSESTATUS": "Licensed"}]
    manifest = {"Builder/B7": "2099-01-01T00:00:00Z"}   # record fresh, people list from 2024
    jobs = scrape.plan_entities(builders, manifest, "priority", 20)
    assert jobs == [(0, "builder", "B7", "Builder", ["builderPDOs"], ["Builder/B7#pdos"])]


def test_stagger_spreads_due_dates_but_is_stable():
    ages = [scrape.stagger_days(f"Builder/B{i}", 28) for i in range(2000)]
    assert min(ages) >= 14 and max(ages) <= 28
    assert sum(a < 21 for a in ages) > 700 and sum(a >= 21 for a in ages) > 700
    assert scrape.stagger_days("Builder/B1", 28) == scrape.stagger_days("Builder/B1", 28)


def test_plan_people_only_licensed_control_roles(tmp_path, monkeypatch):
    monkeypatch.setattr(scrape, "ROOT", str(tmp_path))
    _write(tmp_path / "Builder" / "B1.json", {"builderPDOs": [
        {"TOUNIQUENUMBER": "10", "Relationship_Type": "Director"},
        {"TOUNIQUENUMBER": "11", "Relationship Type": "Sales & Marketing Contact"},
        {"TOUNIQUENUMBER": "12", "Relationship_Type": "Officer"}]})
    _write(tmp_path / "Builder" / "B2.json", {"builderPDOs": [{"TOUNIQUENUMBER": "13", "Relationship_Type": "Director"}]})
    builders = [{"ACCOUNTNUMBER": "B1", "LICENSESTATUS": "Licensed"}, {"ACCOUNTNUMBER": "B2", "LICENSESTATUS": "Expired"}]
    assert scrape.plan_people(builders, {"PDO/12": "2099-01-01T00:00:00Z"}, 90) == ["10"]


def test_status_history_records_changes_once():
    h = {}
    scrape.update_status_history(h, [{"ACCOUNTNUMBER": "B1", "LICENSESTATUS": "Licensed"}], "2024-01-28")
    n = scrape.update_status_history(h, [{"ACCOUNTNUMBER": "B1", "LICENSESTATUS": "Revoked"},
                                         {"ACCOUNTNUMBER": "B2", "LICENSESTATUS": "Licensed"}], "2026-12-21")
    scrape.update_status_history(h, [{"ACCOUNTNUMBER": "B1", "LICENSESTATUS": "Revoked"}], "2026-12-28")
    assert n == 1 and h["B1"] == [["Licensed", "2024-01-28"], ["Revoked", "2026-12-21"]]
    assert h["B2"] == [["Licensed", "2026-12-21"]]
