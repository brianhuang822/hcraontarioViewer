import io
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(1, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import builder_pages as bp  # noqa: E402
import community_places as cp  # noqa: E402
import link_check as lc  # noqa: E402
import process_data as pdm  # noqa: E402
import scrape  # noqa: E402
import project_nearby as near  # noqa: E402
import project_pages as pages  # noqa: E402
import project_places as places  # noqa: E402
import project_reports as reports  # noqa: E402
import project_types as kinds  # noqa: E402
import toronto_orders as to  # noqa: E402
import town_facts as tf  # noqa: E402

TODAY = date(2026, 12, 21)


def stats(h=0, cc=0, mi=0, ma=0, owed=0):
    return {"h": h, "fh": h, "co": 0, "cc": cc, "mi": mi, "ma": ma, "mia": 0, "maa": 0, "tca": 0,
            "owed": owed, "tab": 0, "breach": 0}


def warn(status="Licensed", own=None, group=None, shown=None, charges=(), conditions=(), insolvency=(), condos=()):
    """(flags, warnings, highest level) for a builder; shown is the record its figures come from."""
    flags, out = pdm.warnings_for(status, own, group, shown or own, list(charges), list(conditions),
                                  list(insolvency), list(condos), TODAY)
    return flags, out, max((w[0] for w in out), default=0)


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
    ("9999-12-30", ""),      # HCRA's placeholder for "never licensed"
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
def test_whose_figures_are_shown():
    shown = lambda own, group, number=None: pdm.rate_entity(own, group, number)
    assert shown(stats(h=0), None) == (None, None) and shown(None, None) == (None, None)
    own, group = stats(h=30, cc=1), stats(h=20000, cc=20)
    assert shown(own, group, 3) == ("o", own)                 # a number of its own: its own homes, however large the group is
    assert shown(own, group) == ("g", group)            # none yet (its homes are from this year): the group's
    assert shown(stats(h=0), group) == ("g", group)
    assert shown(stats(h=0), group, 3) == ("o", stats(h=0))      # scored on homes of years that HCRA has dropped
    bad = stats(h=0, cc=75)
    assert shown(bad, None) == shown(bad, stats()) == ("o", bad) and shown(bad, group) == ("g", group)      # problems but no homes
    assert shown(own, None) == ("o", own) and shown(own, stats(h=30)) == ("o", own)


def test_a_groups_blank_record_is_filled_from_its_companies():
    group = stats()
    assert pdm.fill_blank_group(group, [stats(h=30, cc=1), stats(h=10, owed=5)]) and group == {**stats(h=40, cc=1, owed=5), "sum": 1}
    kept = stats(h=7)
    assert not pdm.fill_blank_group(kept, [stats(h=30)]) and kept == stats(h=7)
    assert not pdm.fill_blank_group(stats(), [stats()]) and not pdm.fill_blank_group(stats(), []) and not pdm.fill_blank_group(None, [stats(h=3)])


def test_builders_of_the_same_size_are_compared_by_plain_counts():
    units = {f"F{i}": (100 + i, "f", i % 4) for i in range(40)}                       # 100 to 139 freehold homes, 0 to 3 problems
    units |= {f"C{i}": (100, "c", 50) for i in range(40)} | {"small": (49, "f", 99), "big": (201, "f", 99)}
    compare = pdm.same_size(units)
    assert compare(100, "f", "F0") == [39, "f", 50, 200, 2, 3]                        # not itself, condo builders or other sizes
    assert compare(100, "m", "X") == [80, "", 50, 200, 50, 50]                       # too few mixed builders: all types
    assert compare(5000, "f", "X") is None
    assert compare(101, "f", "X")[2:4] == [51, 202]


def test_clean_builder_has_no_warnings():
    assert warn(own=stats(h=3000), condos=[{"st": "Completed"}]) == (0, [], 0)


@pytest.mark.parametrize("status", ["Revoked", "Suspended", "Refused", pdm.TARION_CONVICTION])
def test_barred_status_is_serious(status):
    flags, out, level = warn(status=status, own=stats(h=3000))
    assert flags & pdm.FLAG_BARRED and level == pdm.WARN_SERIOUS and out[0][1] == pdm.BARRED_WARNINGS[status]


def test_insolvency_is_serious_until_it_ends():
    flags, _, level = warn(own=stats(h=3000), insolvency=[{"end": ""}])
    assert flags & pdm.FLAG_INSOLVENT and level == pdm.WARN_SERIOUS
    assert warn(own=stats(h=3000), insolvency=[{"end": "2020-01-01"}]) == (0, [], 0)


def test_nop_is_serious_and_conditions_are_not():
    flags, _, level = warn(status="Licensed - NOP Under Appeal", own=stats(h=3000))
    assert flags & pdm.FLAG_NOP and level == pdm.WARN_SERIOUS
    flags, _, level = warn(status="Licensed with Conditions", own=stats(h=3000))
    assert flags & pdm.FLAG_CONDITIONS and level == pdm.WARN_SOME


def test_recent_convictions_are_serious_and_old_ones_are_not():
    recent = {"s": "convicted", "dd": "2024-01-01", "cd": "2023-01-01"}
    old = {"s": "convicted", "dd": "2005-01-01", "cd": "2004-01-01"}
    assert warn(own=stats(h=3000), charges=[recent])[2] == pdm.WARN_SERIOUS
    assert warn(own=stats(h=3000), charges=[old])[2] == pdm.WARN_SOME
    flags, out, _ = warn(own=stats(h=3000), charges=[old, recent])
    assert flags & pdm.FLAG_CONVICTED and [w[0] for w in out] == [pdm.WARN_SERIOUS, pdm.WARN_SOME]


def test_owed_to_tarion_is_judged_against_size():
    assert warn(own=stats(h=100, owed=30000))[2] == pdm.WARN_SERIOUS
    assert warn(own=stats(h=30000, owed=30000))[2] == pdm.WARN_SOME


def test_group_debt_shows_when_the_groups_figures_are_used():
    group = stats(h=20000, owed=1000)
    flags, out, _ = warn(own=stats(h=0), group=group, shown=group)
    assert flags & pdm.FLAG_OWES and "group owes" in out[0][1]
    assert warn(own=stats(h=500), group=group) == (0, [], 0)


def test_unrated_builders_still_get_warnings():
    flags, out, _ = warn(status="Unlicensed", charges=[{"s": "charged", "dd": "", "cd": "2026-06-23"}])
    assert flags & pdm.FLAG_CHARGED and out == [[pdm.WARN_SOME, "1 charge not yet resolved"]]


def test_cancelled_condos_are_counted():
    flags, out, level = warn(own=stats(h=3000), condos=[{"st": "Cancelled"}] * 2 + [{"st": "Completed"}] * 172)
    assert flags & pdm.FLAG_CONDO_CANCELLED and level == pdm.WARN_SOME
    assert out == [[pdm.WARN_SOME, "2 of 174 condo projects cancelled"]]


def test_awards_reach_member_companies_and_keep_the_winning_year(tmp_path):
    _write(tmp_path / "awards.json", {"years": {
        "2019": {"sources": ["f", "w"], "rows": [["Small Volume", "Kelly Homes", 1, "900"], ["Small Volume", "Nobody", 0, ""]]},
        "2020": {"sources": ["one"], "rows": [["Small Volume", "Kelly Homes", 0, "900"]]}}})
    awards, sources = pdm.load_awards(str(tmp_path), {"900": [{"id": "B1", "n": "Kelly Homes Ltd."}]})
    assert awards["900"] == [[2020, "Small Volume", 0, "Kelly Homes", ""], [2019, "Small Volume", 1, "Kelly Homes", ""]]
    assert [r[4] for r in awards["B1"]] == ["900", "900"] and set(awards) == {"900", "B1"}
    assert sources == {"2019": ["f", "w"], "2020": ["one", "one"]}
    assert pdm.load_awards(str(tmp_path / "missing"), {}) == ({}, {})


def test_awards_file_is_complete():
    data = json.load(open(os.path.join(pdm.ROOT, "awards.json"), encoding="utf-8"))
    known = {b["ACCOUNTNUMBER"] for b in map(pdm.norm_keys, json.load(open(os.path.join(pdm.ROOT, "builders.json"), encoding="utf-8")))}
    ids = set()
    for year, block in data["years"].items():
        assert block["sources"] and all(u.startswith("https://") for u in block["sources"]), year
        for cat, name, won, eid in block["rows"]:
            assert cat in ("Small Volume", "Medium Volume", "Large Volume", "High-Rise") and name and won in (0, 1)
            ids.add(eid)
    # HCRA may drop or regroup a few over time. That must not block the weekly refresh, but a wave of misses means a typo.
    assert len(ids - known - {""}) <= 0.1 * len(ids)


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


def _index(out):
    """Both halves of the split index, by id; also checks the split itself."""
    first = json.load(open(out / "index.json"))
    more = json.load(open(out / "index-more.json"))
    assert all(b["k"] == "u" or b["st"].startswith("Licensed") for b in first["b"])
    assert not any(b["k"] == "u" or b["st"].startswith("Licensed") for b in more["b"])
    assert first["meta"]["more"] == len(more["b"])
    return {b["id"]: b for b in first["b"] + more["b"]}


def test_build_end_to_end(tmp_path):
    root = tmp_path
    _write(root / "fetch_manifest.json", {"_list": "2026-12-21T07:41:00Z"})
    _write(root / "builders.json", [
        {"NAME": "Big Group", "ACCOUNTNUMBER": "900", "LICENSESTATUS": "NULL/UMBRELLA"},
        {"NAME": "Project Co (Lot 1) Ltd", "ACCOUNTNUMBER": "B1", "ADDRESS_2_CITY": "TORONTO", "LICENSESTATUS": "Licensed"},
        {"NAME": "Solo Homes", "ACCOUNTNUMBER": "B2", "ADDRESS_2_CITY": "Ajax", "LICENSESTATUS": "Licensed"},
        {"NAME": "Ghost Inc", "ACCOUNTNUMBER": "B3", "LICENSESTATUS": "Expired"},
        {"NAME": "Anchor Homes", "ACCOUNTNUMBER": "B4", "LICENSESTATUS": "Licensed"},
        {"NAME": "Tiny Homes", "ACCOUNTNUMBER": "B6", "LICENSESTATUS": "Licensed"},
        {"NAME": "Gone Bust Homes", "ACCOUNTNUMBER": "B5", "LICENSESTATUS": "Revoked"},
    ])
    _write(root / "Builder" / "B6.json", {"builderSummary": [{"LICENCE_STATUS": "Licensed", "SUMM_TOTAL": 4, "WEBSITEURL": "tiny.ca"}]})
    _write(root / "Builder" / "B3.json", {"builderSummary": [{"LICENCE_STATUS": "Expired", "HCRA_LICENSERENEWEDON": "1996-05-01 00:00:00"}],
                                          "builderCondoProjects": [{"Condo_Project_Name": "Old Mill", "Project_Status": "In Progress", "Location": "OTTAWA", "Address": "1 Mill St"}]})
    _write(root / "link_check.json", {"https://tiny.ca": ["2026-12-21", "down", 2, ""], "https://solo.ca": ["2026-12-21", "", 0, "http://www.solo.ca"]})
    _write(root / "yearly.json", {"B2": ["2026-12-21", {"2016": [30], "2024": [10, 0, 6]}]})
    _write(root / "older_years.json", {"B2": [12, 1, 0, 0]})
    _write(root / "toronto_orders.json", {"fetched": "2026-12-20", "sites": {"5 KING ST W": ["2020-01-01", "", [["2021-02-03", "Stop Work", ""]]]},
                                          "stages": {"5 KING ST W": ["issued", "2020-01-01", "Inspection"]}})
    _write(root / "project_reports.json", {"fetched": "2026-12-20", "projects": [
        {"n": "King Place", "city": "Toronto", "addr": "5 King St W", "by": "Project Co", "st": "receivership", "d": "2026-05", "u": 0,
         "url": "https://gtapreconwatch.ca/project/king-place/", "src": "", "srcn": ""},
        {"n": "<b>Lost</b> Towers", "city": "Ajax", "addr": "", "by": "Nobody (Pat Doe)", "st": "cancelled", "d": "2026", "u": 40,
         "url": "https://gtapreconwatch.ca/project/lost/", "src": "", "srcn": ""}]})
    _write(root / "project_types.json", {"permits": {"5 KING ST W|toronto": {"t": 3}}, "pages": {}})
    pdo = lambda pid, name, role: {"TOUNIQUENUMBER": pid, "TO": name, "Relationship_Type": role,
                                   "STATUS": "Active", "PDO_CONTACT_INFO": "555-0100"}
    _write(root / "Builder" / "B5.json", {"builderSummary": [{"LICENCE_STATUS": "Revoked"}],
                                          "builderPDOs": [pdo("111", "Pat Doe", "Director")],
                                          "builderCondoProjects": [{"Condo_Project_Name": "Bust Towers",
                                                                    "Project_Status": "Cancelled", "Location": "OTTAWA",
                                                                    "Address": "1 Main St", "#_of_Units": 90},
                                                                   {"Condo_Project_Name": "King Place", "Project_Status": "In Progress",
                                                                    "Location": "TORONTO", "Address": "5 King Street West", "#_of_Units": 20}]})
    _write(root / "PDO" / "222.json", [{"CHARGE_ID": "C1", "CHARGE_TYPE": "ONHWPA - Sec 12", "CHARGE_DATE": "10/29/2012",
                                         "DISPOSITION_DATE": "4/2/2014", "DISPOSITION_TYPE": "Convicted Suspended Sentence"}])
    _write(root / "awards.json", {"years": {"2020": {"sources": ["https://x.ca/"], "rows": [
        ["Large Volume", "Big Group", 0, "900"], ["Small Volume", "Solo Homes", 1, "B2"], ["Small Volume", "Left", 1, "B999"]]}}})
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
                                                               "SUMM_TOTAL": 40, "SUMM_CC": 6, "WEBSITEURL": "solo.ca",
                                                               "HCRA_INITIALLICENSEDATE": "2026-12-20 00:00:00"}],
                                          "builderConvictions": [], "builderNOPs": [],
                                          "builderPDOs": [pdo("111", "Pat Doe", "Principal"),
                                                          pdo("333", "Sales Person", "Sales & Marketing Contact")]})
    out = tmp_path / "out"
    meta = pdm.build(root=str(root), out_dir=str(out), today=TODAY, verbose=False)
    index = _index(out)
    assert meta["total"] == 7 and meta["licensed"] == 4 and meta["more"] == 2
    assert index["B1"]["g"] == 1 and index["B1"]["un"] == "Big Group" and "r" not in index["B1"] and "few" not in index["B1"]
    assert index["B2"]["r"] < index["B4"]["r"] <= index["900"]["r"] and index["B2"]["c"] == "Ajax"
    assert index["B6"].get("few") == 1 and "r" not in index["B6"] and (meta["ratedLicensed"], meta["groupLicensed"], meta["fewLicensed"]) == (2, 1, 1)
    assert "r" not in index["B3"]  # no data -> not rated, never a free 5.0
    shard = json.load(open(out / "d" / f"{pdm.shard_of('B2'):02d}.json"))
    assert shard["B2"]["web"] == "http://www.solo.ca"                                            # the address that works
    b6, b3 = (json.load(open(out / "d" / f"{pdm.shard_of(i):02d}.json"))[i] for i in ("B6", "B3"))
    assert b6["wx"] == ["down", "https://tiny.ca"] and "web" not in b6
    assert b3["condos"][0]["st"] == pages.OLD and "ap" not in index["B3"]
    assert {**shard["B2"]["sb"], "one": 0} == {"basis": "o", "h": 40, "cc": 6, "mi": 0, "ma": 0, "one": 0, "old": [12, 1, 2016]} and index["B2"]["y"] == 2026
    b1 = json.load(open(out / "d" / f"{pdm.shard_of('B1'):02d}.json"))["B1"]["sb"]
    assert b1["basis"] == "g" and b1["up"] == index["900"]["r"] and b1["h"] == 5000                              # no homes of its own: its group's, labelled
    assert shard["B2"]["old"] == [12, 1, 0, 0] and shard["B2"]["own"]["h"] == 40     # 2014-2015 shown apart, not in the totals
    assert shard["B2"]["yr"] == [[2016, 30, 0, 0, 0, 0], [2024, 10, 0, 6, 0, 0]]

    # People: B2 shares director/principal 111 with revoked B5 -> linked warning, but no score change.
    # B2 was first licensed (Dec 20) after B5's revoked status was on HCRA's list (Dec 14) -> phoenix.
    assert index["B2"]["f"] & pdm.FLAG_LINKED and not index["B4"].get("f", 0) & pdm.FLAG_LINKED
    assert index["B2"]["f"] & pdm.FLAG_PHOENIX and not index["B4"].get("f", 0) & pdm.FLAG_PHOENIX
    assert shard["B2"]["lk"] == [["B5", "revoked", ["Pat Doe"], 0, "2026-12-14", "revoked", 1]]
    assert shard["B2"]["lkn"] == 1
    assert [p[0] for p in shard["B2"]["pp"]] == ["111"]   # the sales contact is dropped
    assert "555" not in json.dumps(shard["B2"])            # contact details are never published
    assert index["B2"]["w"] == pdm.WARN_SOME and len(shard["B2"]["wn"]) == 2 and "w" not in index["B1"]
    assert index["B2"]["aw"] == [1, 2020] and index["900"]["aw"] == [0, 2020] and index["B1"]["aw"] == [0, 2020, 1]
    assert index["B2"]["t"] == "f" and index["B1"]["t"] and "t" not in index["B3"]   # home type for the filter
    b4 = json.load(open(out / "d" / f"{pdm.shard_of('B4'):02d}.json"))["B4"]
    assert index["B4"]["f"] & pdm.FLAG_PERSON_CONVICTED and b4["pp"][0][4] == 1
    person = json.load(open(out / "p" / f"{pdm.shard_of('111'):02d}.json"))["111"]
    assert sorted(b for b, _ in person["b"]) == ["B2", "B5"]
    assert json.load(open(out / "p" / f"{pdm.shard_of('222'):02d}.json"))["222"]["cv"][0]["s"] == "convicted"

    # Status history, projects, insights, feed.
    b5 = json.load(open(out / "d" / f"{pdm.shard_of('B5'):02d}.json"))["B5"]
    assert b5["sh"][-1] == ["Revoked", "2026-12-14"]
    assert index["B5"]["w"] == pdm.WARN_SERIOUS and b5["wn"][0] == [pdm.WARN_SERIOUS, "Licence revoked"]
    recent = json.load(open(out / "recent.json"))
    assert recent["changes"][0]["id"] == "B5" and recent["changes"][0]["since"] == "2024-01-28"
    projects = json.load(open(out / "projects.json"))
    row = {p[0]: p for p in projects}
    assert row["Bust Towers"][:9] == ["Bust Towers", "Cancelled", "Ottawa", "1 Main St", 90, "B5", "", 0, ""] and len(projects) == 4 and meta["projects"] == 3
    assert row["Old Mill"][1] == pages.OLD and "h" not in row["Old Mill"][9] and "v" not in row["Old Mill"][9]
    king, lost = row["King Place"][9], row["<b>Lost</b> Towers"]
    assert king["o"] == [["2021-02-03", "Stop Work", ""]] and king["r"][0][0] == "receivership" and king["r"][0][3] == 1
    assert king["t"] == ["t", "p"] and lost[9]["t"] == ["a", "n"] and "Type of home: townhouse (from building permits)" in (tmp_path / pages.page_of(row["King Place"])).read_text()
    assert lost[1] == pages.NOT_LISTED and lost[9]["by"] == "Nobody" and lost[9]["v"] == 2
    assert [c.get("h") for c in b5["condos"] if c["n"] == "Bust Towers"] == [row["Bust Towers"][9]["h"]]
    made = {p.relative_to(tmp_path).as_posix(): p.read_text() for d in ("project", "builder") for p in (tmp_path / d).glob("*.html")}
    sitemap = (tmp_path / "sitemap.xml").read_text()
    index_pages = {f"{d}/index.html" for d in ("project", "builder")}
    assert set(re.findall(r"(?:project|builder)/[^<]+", sitemap)) == set(made) - index_pages and "/project/</loc>" in sitemap
    assert {f"{f.split('/')[0]}/{x}" for f in index_pages for x in re.findall(r'<li><a href="([^"]+)"', made[f])} == set(made) - index_pages     # every page is linked
    assert "Reported in receivership" in made[pages.page_of(row["King Place"])] and "&lt;b&gt;Lost" in made[pages.page_of(lost)] and "<b>Lost" not in made[pages.page_of(lost)]
    everything = "".join(made.values())
    assert "Pat Doe" not in everything and "555-0100" not in everything and "2026-12-21" not in everything      # no people, phones or build dates
    assert [c.get("to") for c in b5["condos"] if c["n"] == "Bust Towers"] == [None] and meta["torontoOrders"] == "2026-12-20"
    insights = json.load(open(out / "insights.json"))
    assert sum(insights["ratingBins"]) == insights["rated"] == meta["ratedLicensed"]
    feed = (tmp_path / "feed.xml").read_text()
    import xml.dom.minidom
    xml.dom.minidom.parseString(feed)   # well-formed
    assert "Gone Bust Homes" not in feed  # its change window (2024 -> 2026) is too wide to date
    ids = [line[4:-5] for line in feed.splitlines() if line.startswith("<id>")]
    assert ids and not any(" " in i for i in ids)  # Atom ids must be valid IRIs

    # History: one copy per record so far, none shown on profiles yet.
    rh = json.load(open(root / "rating_history.json"))
    assert rh["B2"] == [["2026-12-21", index["B2"]["r"], 40, 6, 0, 0, 0, index["B2"]["f"]]]
    assert "B3" not in rh and "rh" not in shard["B2"]
    assert json.load(open(root / "condo_history.json")) == {"bust towers|1 main st": [["Cancelled", "2026-12-21"]],
                                                                 "king place|5 king street west": [["In Progress", "2026-12-21"]],
                                                                 "old mill|1 mill st": [["In Progress", "2026-12-21"]]}

    # Same day again: nothing new. A week later with more claims: a second copy, shown on the profile.
    pdm.build(root=str(root), out_dir=str(out), today=TODAY, verbose=False)
    assert json.load(open(root / "rating_history.json")) == rh
    _write(root / "fetch_manifest.json", {"_list": "2026-12-28T07:41:00Z", "Builder/B2": "2026-12-28T07:50:00Z"})
    b2 = json.load(open(root / "Builder" / "B2.json"))
    b2["builderSummary"][0]["SUMM_MINOR"] = 3
    _write(root / "Builder" / "B2.json", b2)
    pdm.build(root=str(root), out_dir=str(out), today=TODAY, verbose=False)
    shard = json.load(open(out / "d" / f"{pdm.shard_of('B2'):02d}.json"))
    assert [h[0] for h in shard["B2"]["rh"]] == ["2026-12-21", "2026-12-28"] and shard["B2"]["rh"][-1][4] == 3
    assert "rh" not in json.load(open(out / "d" / f"{pdm.shard_of('B4'):02d}.json"))["B4"]   # unchanged

    # A list that suddenly lost most licensed builders is refused, and nothing is written.
    before = (out / "index.json").read_text()
    rows = json.load(open(root / "builders.json"))
    _write(root / "builders.json", [r for r in rows if r["ACCOUNTNUMBER"] not in ("B1", "B2")])
    with pytest.raises(pdm.DataCheckError, match="licensed fell"):
        pdm.build(root=str(root), out_dir=str(out), today=TODAY, verbose=False)
    assert (out / "index.json").read_text() == before
    assert pdm.build(root=str(root), out_dir=str(out), today=TODAY, verbose=False, force=True)["licensed"] == 2


def test_a_number_near_the_cut_keeps_what_was_published(tmp_path, monkeypatch):
    _write(tmp_path / "fetch_manifest.json", {"_list": "2026-12-28T07:41:00Z"})
    _write(tmp_path / "builders.json", [{"NAME": f"{i} Homes", "ACCOUNTNUMBER": i, "LICENSESTATUS": "Licensed"} for i in ("A", "B", "C")])
    for i, problems in (("A", 0), ("B", 5), ("C", 40)):
        _write(tmp_path / "Builder" / f"{i}.json", {"builderSummary": [{"LICENCE_STATUS": "Licensed", "SUMM_TOTAL": 500, "SUMM_CC": problems}]})
    out = tmp_path / "out"
    def built(b=None, method=pdm.RATING_METHOD):
        if b:                                   # as if this was the last build
            last = json.load(open(out / "index.json"))
            next(x for x in last["b"] if x["id"] == "B")["r"], last["meta"]["method"] = b, method
            _write(out / "index.json", last)
        pdm.build(root=str(tmp_path), out_dir=str(out), today=TODAY, verbose=False)
        return [_index(out)[i]["r"] for i in "ABC"]
    assert built() == built() == built(2) == [4, 3, 2]                   # clearly in the middle, whatever it was before
    monkeypatch.setattr(pdm.rm, "HOLD", 0.6)
    assert built(2) == [4, 2, 2] and built(2, pdm.RATING_METHOD - 1) == [4, 3, 2]      # another method's number isn't held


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


def test_problem_date_picks_earliest_documented_event():
    nops = [{"d": "2021-05-01"}]
    conv = [{"s": "convicted", "dd": "2019-03-02", "cd": "2018-01-01"}, {"s": "withdrawn", "dd": "2010-01-01", "cd": ""}]
    hist = [["Licensed", "2024-01-28"], ["Revoked", "2026-12-14"]]
    assert pdm.problem_date(["revoked"], [], nops, [], hist) == ("2021-05-01", "nop")
    assert pdm.problem_date(["revoked"], [], [], [], hist) == ("2026-12-14", "revoked")
    assert pdm.problem_date(["revoked", "convicted"], conv, nops, [], hist) == ("2019-03-02", "conv")
    assert pdm.problem_date(["insolvency"], [], [], [{"d": ""}, {"d": "2015-06-30"}], []) == ("2015-06-30", "ins")
    assert pdm.problem_date(["revoked"], [], [], [], [["Licensed", "2024-01-28"]]) is None   # no date: no claim


def test_phoenix_links_need_a_record_dated_before_first_licence():
    rows = [("X", ["revoked"], ["1"], False), ("Y", ["owes"], ["1"], False), ("Z", ["insolvency"], ["2"], True)]
    dates = {"X": ("2020-01-01", "nop"), "Y": ("2000-01-01", "nop"), "Z": ("2023-06-01", "ins")}
    assert pdm.phoenix_links("2022-01-01", rows, dates) == {"X"}        # Y's reason doesn't count; Z is later
    assert pdm.phoenix_links("2024-01-01", rows, dates) == {"X", "Z"}   # same-group counts too
    assert pdm.phoenix_links("2019-01-01", rows, dates) == set()
    assert pdm.phoenix_links("", rows, dates) == set()


def test_rating_history_replaces_the_same_day():
    h = {}
    snap = [3.5, 100, 1, 0, 0, 0, 0]
    assert pdm.update_rating_history(h, {"B1": snap, "B2": None}, "2024-01-28") == 1
    assert pdm.update_rating_history(h, {"B1": [4] + snap[1:]}, "2026-12-21") == 0             # only the method changed
    assert pdm.update_rating_history(h, {"B1": [4, 120, 1, 0, 0, 0, 0]}, "2026-12-21") == 1
    assert pdm.update_rating_history(h, {"B1": [3, 120, 1, 0, 0, 0, 0]}, "2026-12-21") == 1    # rebuilt same day
    assert pdm.update_rating_history(h, {"B1": [3, 120, 1, 0, 0, 0, 0]}, "2026-12-21") == 0    # nothing new: not counted
    assert h == {"B1": [["2024-01-28"] + snap, ["2026-12-21", 3, 120, 1, 0, 0, 0, 0]]}
    pdm.update_rating_history(h, {"B1": snap}, "2026-12-21")       # same day, back to the old values
    assert h["B1"] == [["2024-01-28"] + snap]
    pdm.update_rating_history(h, {"B1": snap[:-1] + [256]}, "2026-12-26")   # a new red flag alone counts
    assert len(h["B1"]) == 2
    pdm.update_rating_history(h, {"B1": snap}, "2026-01-01")       # older data never rewrites history
    assert len(h["B1"]) == 2 and pdm.rating_snapshot(None, None, 0) is None
    now = [4] + snap[1:-1] + [256]
    assert pdm.update_rating_history(h, {"B1": now}, "2027-01-04", {"B1": 4}) == 0             # 3.5 was scored another way
    again = json.loads(json.dumps(h))
    assert pdm.update_rating_history(again, {"B1": now}, "2027-01-04", {"B1": 5}) == 1         # but 5 was published last week
    h["B1"][-1][:2] = ["2026-12-28", 5]
    assert pdm.update_rating_history(h, {"B1": now}, "2027-01-04") == 1 and h["B1"][-1][:2] == ["2027-01-04", 4]      # a new number is news


def test_condo_history_tracks_first_seen_of_each_status():
    h = {}
    pdm.update_condo_history(h, {"a|1": "In Progress"}, "2024-01-28")
    pdm.update_condo_history(h, {"a|1": "In Progress", "b|2": "Pending"}, "2026-12-21")
    pdm.update_condo_history(h, {"a|1": "Completed"}, "2026-12-28")
    pdm.update_condo_history(h, {"a|1": "Completed"}, "2027-01-04")
    assert h == {"a|1": [["In Progress", "2024-01-28"], ["Completed", "2026-12-28"]], "b|2": [["Pending", "2026-12-21"]]}


def test_dump_by_line_is_valid_json_with_one_key_per_line(tmp_path):
    p = str(tmp_path / "h.json")
    assert pdm.dump_by_line({"b": [[1, None]], "a": [["x", "2024-01-28"]]}, p)
    assert open(p).read().splitlines()[1].startswith('"a":')
    assert json.load(open(p)) == {"a": [["x", "2024-01-28"]], "b": [[1, None]]}
    assert not pdm.dump_by_line({"a": [["x", "2024-01-28"]], "b": [[1, None]]}, p)   # unchanged: not rewritten


def test_sanity_problems():
    good = {"total": 48000, "licensed": 7000, "ratedLicensed": 3200, "fewLicensed": 1900, "popHomes": 470000, "projects": 7900,
            "people": {"persons": 55000}, "listDate": "2026-12-21"}
    assert pdm.sanity_problems(good, None) == [] and pdm.sanity_problems(good, good) == []
    week = dict(good, licensed=6900, ratedLicensed=3180, listDate="2026-12-28")
    assert pdm.sanity_problems(week, good) == []
    broken = dict(good, ratedLicensed=700, fewLicensed=500, popHomes=90000, people={"persons": 100})
    msgs = " | ".join(pdm.sanity_problems(broken, good))
    assert "warranty record" in msgs and "popHomes" in msgs and "persons" in msgs
    assert pdm.sanity_problems(dict(good, listDate="2026-01-01"), good)   # older data than what's live
    assert pdm.sanity_problems({"total": 6, "licensed": 3, "ratedLicensed": 1}, None) == []   # tiny fixtures pass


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


def test_plan_adds_capped_inactive_backlog_oldest_first(tmp_path, monkeypatch):
    monkeypatch.setattr(scrape, "ROOT", str(tmp_path))
    builders = []
    for i in range(5):
        _write(tmp_path / "Builder" / f"B{i}.json", {"builderSummary": [{"LICENCE_STATUS": "Expired"}]})
        builders.append({"ACCOUNTNUMBER": f"B{i}", "LICENSESTATUS": "Expired"})
    manifest = {"Builder/B0": "2026-12-01T00:00:00Z",   # fresh: not due at a 180-day age
                "Builder/B1": "2026-01-01T00:00:00Z",   # due
                "Builder/B2": "2025-01-01T00:00:00Z"}   # due, older; B3 and B4 date from the 2024 cache
    now = scrape.datetime(2026, 12, 21, tzinfo=scrape.timezone.utc)
    plan = lambda cap: [j[2] for j in scrape.plan_entities(builders, manifest, "priority", 20, now=now,
                                                            inactive_max_age_days=180, inactive_cap=cap)]
    assert plan(0) == []
    assert plan(3) == ["B2", "B3", "B4"]          # oldest first: 2024 cache, then 2025
    assert plan(10) == ["B1", "B2", "B3", "B4"]
    assert "B0" in [j[2] for j in scrape.plan_entities(builders, manifest, "all", 20, now=now)]


def test_plan_refreshes_inactive_builders_with_something_to_show_first(tmp_path, monkeypatch):
    monkeypatch.setattr(scrape, "ROOT", str(tmp_path))
    condo = lambda status: {"builderSummary": [{}], "builderCondoProjects": [{"Condo Project Name": "Oak", "Project Status": status}]}
    records = {"B0": {"builderSummary": [{"SUMM_TOTAL": 0}]}, "B1": {"builderSummary": [{"SUMM_CC": 2}]}, "B2": condo("Completed"), "B3": condo("In Progress"), "B4": {"builderSummary": [None]}}
    for bid, data in records.items():
        _write(tmp_path / "Builder" / f"{bid}.json", data)
    assert [scrape.shown_for(records[b]) for b in ("B0", "B1", "B2", "B3", "B4")] == [0, 1, 1, 2, 0]
    builders = [{"ACCOUNTNUMBER": b, "LICENSESTATUS": "Expired"} for b in records]
    manifest = {f"Builder/{b}": f"2025-0{i + 1}-01T00:00:00Z" for i, b in enumerate(records)}          # B0 is the oldest
    now = scrape.datetime(2026, 12, 21, tzinfo=scrape.timezone.utc)
    jobs = scrape.plan_entities(builders, manifest, "priority", 27, now=now, inactive_max_age_days=180, inactive_cap=2)
    assert sorted(j[2] for j in jobs) == ["B1", "B2", "B3"]                # an unfinished project isn't part of the capped batch


def test_list_problems_refuses_a_shrunken_list():
    old = [{"ACCOUNTNUMBER": f"B{i}", "LICENSESTATUS": "Licensed" if i < 50 else "Expired"} for i in range(100)]
    assert scrape.list_problems(old, old) == [] and scrape.list_problems(old, []) == []
    assert scrape.list_problems(old[:80], old)                     # lost 20% of entities
    unlicensed = [dict(r, LICENSESTATUS="Expired") for r in old]
    assert "licensed" in scrape.list_problems(unlicensed, old)[0]


def test_empty_summary_does_not_overwrite_cached_record(tmp_path, monkeypatch):
    monkeypatch.setattr(scrape, "ROOT", str(tmp_path))
    _write(tmp_path / "Builder" / "B1.json", {"builderSummary": [{"SUMM_TOTAL": 10}]})

    class Fake:
        def get(self, path, params=None):
            return []
    with pytest.raises(RuntimeError, match="empty summary"):
        scrape.fetch_entity(Fake(), "builder", "B1", "Builder", ["builderSummary"])
    assert json.load(open(tmp_path / "Builder" / "B1.json"))["builderSummary"] == [{"SUMM_TOTAL": 10}]
    assert scrape.fetch_entity(Fake(), "builder", "B1", "Builder", ["builderConvictions"])   # other lists may be empty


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


# ---- home types ------------------------------------------------------------------------------
def test_peer_type():
    t = lambda fh, co: pdm.peer_type({"fh": fh, "co": co})
    assert (t(100, 0), t(90, 10), t(50, 50), t(5, 95), t(0, 0)) == ("f", "f", "m", "c", "m")


# ---- year-by-year figures ------------------------------------------------------------------------
def _yr(y, fh=0, co=0, cc=0, mi="0.00", ma="0.00", amt="0.00"):
    return {"FOR_CALENDAR_YEAR": y, "Freehold_Posessions": str(fh), "Condo_Unit_Posessions": co, "Chargeable_Conciliation": cc,
            "#_of_Claims_Minor": mi, "#_of_Claims_Major": ma, "Dollers_paid_in_Claims_Minor": amt, "Dollers_paid_in_Claims_Major": 0}


def test_compact_yearly_adds_split_years_and_drops_totals_and_zeros():
    rows = [_yr("2024", 5), _yr("2023", 2, 1, 1, "2.00", amt="1,500.50"), _yr("2024", 3), _yr("9999", 10, 1, 1), _yr("2020")]
    assert scrape.compact_yearly(rows) == {"2023": [2, 1, 1, 2, 0, 1500.5], "2024": [8]}


def test_plan_yearly_fetches_only_what_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(scrape, "ROOT", str(tmp_path))
    summary = lambda h, cc=0: {"builderSummary": [{"SUMM_TOTAL": h, "SUMM_CC": cc}]}
    ids = {"B1": summary(10), "B2": summary(12), "B3": summary(0), "B4": summary(500), "B5": summary(7), "B6": summary(9)}
    for i, data in ids.items():
        _write(tmp_path / "Builder" / f"{i}.json", data)
    _write(tmp_path / "Umbrella" / "9.json", {"umbrellaSummary": [{"SUMM_TOTAL": 30}]})
    builders = [{"ACCOUNTNUMBER": i, "LICENSESTATUS": "Licensed"} for i in ids] + [{"ACCOUNTNUMBER": "9", "LICENSESTATUS": scrape.UMBRELLA}]
    manifest = {f"Builder/{i}": "2027-01-10T00:00:00Z" for i in ids}
    manifest["Builder/B6"] = "2026-12-01T00:00:00Z"
    yearly = {"B1": ["2026-12-20", {"2016": [4], "2020": [10]}],   # 2016 left HCRA's window in January: still matches
              "B2": ["2026-12-20", {"2020": [10]}],                # two homes added since
              "B5": ["2025-01-01", {"2020": [7]}],                 # matches, but due for its slow recheck
              "B6": ["2026-12-20", {"2020": [8]}]}                 # newer than the summary: trusted
    now = scrape.datetime(2027, 1, 12, tzinfo=scrape.timezone.utc)
    assert scrape.plan_yearly(builders, manifest, yearly, 365, now) == [("Builder", "B4"), ("Umbrella", "9"), ("Builder", "B2"), ("Builder", "B5")]


def test_fetch_yearly_keeps_old_data_when_nothing_comes_back():
    class Client:
        def __init__(self, rows): self.rows = rows
        def get(self, path, params): return self.rows
    yearly = {"B1": ["2026-01-01", {"2020": [7]}]}
    with pytest.raises(RuntimeError):
        scrape.fetch_yearly(Client([]), "Builder", "B1", yearly)
    assert yearly["B1"][1] == {"2020": [7]}
    assert scrape.fetch_yearly(Client([]), "Builder", "B2", yearly) and yearly["B2"][1] == {}   # nothing in the window
    assert scrape.fetch_yearly(Client([_yr("2020", 8)]), "Builder", "B1", yearly) and yearly["B1"][1] == {"2020": [8]}


def test_fetch_yearly_keeps_years_hcra_has_dropped(monkeypatch):
    class Client:
        def get(self, path, params): return [_yr(str(now), 5), _yr(str(now - 1), 3)]
    now = scrape.datetime.now(scrape.timezone.utc).year
    gone, still = str(now - 11), str(now - 10)
    yearly = {"B1": ["2026-01-01", {gone: [7, 0, 1], still: [4], str(now): [2]}]}
    assert scrape.fetch_yearly(Client(), "Builder", "B1", yearly)
    # The dropped year stays. One HCRA still covers but no longer lists was corrected there, so it goes.
    assert yearly["B1"][1] == {gone: [7, 0, 1], str(now - 1): [3], str(now): [5]}
    assert not scrape.fetch_yearly(Client(), "Builder", "B1", yearly)       # nothing changed


def test_dropped_and_recovered_years_count_in_the_model_but_not_in_the_totals():
    own = stats(h=10)
    entry = ["2027-01-10", {"2016": [30, 0, 1], "2020": [10]}]
    out, rows = pdm.use_yearly(own, entry, "2027-01-09", 2027)
    assert out["h"] == 10 and out["cc"] == 0 and list(rows) == [2016, 2020]
    years = pdm.model_years(out, rows, 2027, [8, 0, 2, 0])
    assert years == {2014: [4, 0, 1, 0], 2015: [4, 0, 1, 0], 2016: [30, 1, 0, 0], 2020: [10, 0, 0, 0]}
    assert pdm.model_years(dict(out, h=0), {}, 2027, [8, 0, 2, 0]) == {}            # nothing delivered since: not revived


def test_remainder_of_the_2024_snapshot():
    import recover_older_years as roy
    yearly = ["2026-12-20", {"2016": [10, 0, 1], "2023": [5], "2025": [50]}]
    summary = {"SUMM_TOTAL": 40, "SUMM_CC": 3, "SUMM_MINOR": 0, "SUMM_MAJOR": 0}
    assert list(roy.remainder(summary, yearly)) == [25, 2, 0, 0]
    assert not roy.remainder(dict(summary, SUMM_CC=0), yearly)              # would be negative: not trusted


# ---- builders' own sites -----------------------------------------------------------------------------
def test_find_pages_picks_the_link_that_lists_homes():
    page = """<a href="/">Home</a><a href="/projects/">Projects</a><a href="/past-communities">Past Communities</a>
              <a class="x" href="/communities"><span>Our&nbsp;Communities</span></a><a href="https://other.ca/communities">Communities</a>
              <a href="/social">Communities</a><a href="/a.pdf">New Homes</a>"""
    assert bp.find_pages("https://www.x.ca/", page) == ("https://www.x.ca/communities", "Our Communities", [])
    assert bp.find_pages("https://x.ca", '<a href="projects">Projects</a>') == ("https://x.ca/projects", "Projects", [])
    assert bp.find_pages("https://x.ca", '<a href="/current">Current Developments</a>')[0] == "https://x.ca/current"
    for nothing in ("", '<a href="javascript:go()">Communities</a>', '<a href="/">Communities</a>', '<a href="/news">Community News</a>', '<a href="#">Communities</a>',
                    '<a href="/x">Sold Out Communities</a>', '<a href="http://[bad">Communities</a>', '<a>Communities</a>', '<a href="/c/${url}">Communities</a>',
                    '<a href="/community-involvement">Community</a>', '<a href="/x">Pre-Construction Services</a>'):
        assert bp.find_pages("https://x.ca/", nothing) == ("", "", []), nothing


def test_find_pages_reads_the_communities_menu():
    page = """<ul><li><a href="/about">About</a><ul><li><a href="/team">Eagle Team</a></ul>
              <li><button>Communities</button><ul>
                <li><a href="/elm"><b>Elm</b><b>Grove</b></a><li><a href="/oak">Oak Ridge</a></li><li><a href="/plans">Floor Plans</a>
                <li><a href="#">Coming Soon</a><ul><li><a href="/pine#top">Pine Hill</a></li></ul></li>
                <li><a href="/sold">Sold Out: Ash</a></li><li><a href="https://other.ca/x">Elsewhere</a></li></ul></li>
              <li><a href="/faq">Questions</a></li></ul>"""
    assert bp.find_pages("https://x.ca/", page) == ("", "", [["Elm Grove", "https://x.ca/elm"], ["Oak Ridge", "https://x.ca/oak"], ["Pine Hill", "https://x.ca/pine"]])
    long = "<ul><li><a>Communities</a><ul>" + "".join(f'<li><a href="/{i}">Place {i}</a></li>' for i in range(40)) + "</ul></li></ul>"
    assert bp.find_pages("https://x.ca/", long)[2] == []           # a site map, not a short list


def test_builder_page_schedule_and_failures():
    today, elm = date(2026, 12, 22), [["Elm", "e"]]
    saved = {"new.ca": ["2026-12-20", "u", "n", 0, []], "old.ca": ["2026-11-20", "u", "n", 0, []], "failed.ca": ["2026-12-15", "u", "n", 1, []]}
    assert bp.due([*saved, "never.ca"], saved, today) == ["never.ca", "old.ca", "failed.ca"]
    assert bp.updated(None, ("u", "n", elm), "d") == ["d", "u", "n", 0, elm]
    assert bp.updated(["c", "u", "n", 1, elm], None, "d") == ["d", "u", "n", 2, elm]          # one bad day doesn't lose the link
    assert bp.updated(["c", "u", "n", 2, elm], None, "d") == ["d", "", "", 3, []]
    assert bp.updated(["c", "u", "n", 2, elm, {"Elm": "e"}], None, "d") == ["d", "", "", 3, [], {}]
    row = ["c", "u", "n", 0, elm, {"Elm": "e"}]
    for _ in range(9):
        row = bp.updated(row, "blocked", "d")
    assert row == ["d", "u", "n", 2, elm, {"Elm": "e"}]                                        # the site is up: links stay
    assert bp.due(["new.ca"], {"new.ca": saved["new.ca"]}, today, {"new.ca": ["Elm"]}) == ["new.ca"]           # its projects were never looked for
    assert bp.due(["new.ca"], {"new.ca": saved["new.ca"] + [{}]}, today, {"new.ca": ["Elm"]}) == []
    assert bp.site_key("https://WWW.X.ca/en") == "x.ca" and bp.site_key(None) == bp.site_key("") == ""


def test_find_projects_matches_names_not_lookalikes():
    page = """<a href="/c/fox-grove">Learn more</a><a href="/c/tyler">Tyler Towns</a><a href="/c/sky-terraces-phase-1">Sky Terraces</a>
              <a href="/c/niagara-phase-3">The Niagara Phase 3</a><a href="/2024/06/harbour-cove">Harbour Cove</a><a href="/up/braestone.svg">Braestone</a>
              <a href="/in-a-tough-market-one-ten-avenue-road-is-the-exception">Read</a><a href="/c/luna">Luna</a><a href="/c/lunar-new-year-sale-event">x</a>
              <a href="/c/hedge">Jacksons Point: Hedge Road Landing</a><a href="/c/markham-gold-phase-ii">Markham Gold</a>"""
    names = ["Fox Grove Phase 2", "Tyler Towns", "Sky Terraces - Phase 2", "The Niagara Phase 3", "The Niagara Phase 4", "Harbour Cove", "Braestone", "One Ten",
             "Luna Condos", "Lunar", "Hedge Road Landing", "Markham Gold", "Townhomes", "Elm"]
    assert bp.find_projects(names, "https://x.ca/", page) == {
        "Fox Grove Phase 2": "https://x.ca/c/fox-grove", "Tyler Towns": "https://x.ca/c/tyler", "The Niagara Phase 3": "https://x.ca/c/niagara-phase-3",
        "Luna Condos": "https://x.ca/c/luna", "Hedge Road Landing": "https://x.ca/c/hedge", "Markham Gold": "https://x.ca/c/markham-gold-phase-ii"}
    assert bp.find_projects(["60 on Broadway", "Inverlynn Estate"], "https://60onbroadway.com/", "") == {"60 on Broadway": "https://60onbroadway.com/"}
    assert bp.phases("Phase II") == bp.phases("sky-phase-2") == {2} and bp.phases("Phase One") == bp.phases(None) == set()


def test_builder_site_check_reads_the_list_page_and_spots_bot_checks(monkeypatch):
    site = {"https://x.ca/robots.txt": "", "https://x.ca/": '<a href="/communities">Communities</a><a href="/elm">Elm Grove</a>',
            "https://x.ca/communities": '<a href="/oak">Oak Ridge</a>'}

    def get(url, limit):
        page = site.get(url)
        if isinstance(page, Exception) or page is None:
            raise page or OSError(url)
        return url, page
    monkeypatch.setattr(bp, "get", get)
    found = ("https://x.ca/communities", "Communities", [])
    assert bp.check("https://x.ca/", ["Elm Grove", "Oak Ridge", "Pine"]) == (*found, {"Elm Grove": "https://x.ca/elm", "Oak Ridge": "https://x.ca/oak"})
    site["https://x.ca/communities"] = bp.Blocked()                  # keeps what it knew, but only for projects still looked for
    known = {"Oak Ridge": "https://x.ca/oak", "Finished": "https://x.ca/f"}
    assert bp.check("https://x.ca/", ["Elm Grove", "Oak Ridge"], known)[3] == {"Elm Grove": "https://x.ca/elm", "Oak Ridge": "https://x.ca/oak"}
    site["https://x.ca/"] = bp.Blocked()
    assert bp.check("https://x.ca/") == "blocked"
    site["https://x.ca/"] = None
    assert bp.check("https://x.ca/") is None


def test_a_bot_check_is_not_a_page(monkeypatch):
    class Reply(io.BytesIO):
        def geturl(self):
            return "https://x.ca/"
    for title, blocked in (("One moment, please...", True), ("Just a moment...", True), ("X Homes", False)):
        monkeypatch.setattr(bp.urllib.request, "urlopen", lambda *a, **k: Reply(f"<html><title>{title}</title><a href='/a'>A</a>".encode()))
        if blocked:
            with pytest.raises(bp.Blocked):
                bp.get("https://x.ca/", 1000)
        else:
            assert "X Homes" in bp.get("https://x.ca/", 1000)[1]


def test_project_links_are_for_active_projects():
    detail = {"A": {"web": "https://x.ca"}, "B": {"gw": "https://www.x.ca/en"}, "C": {}}
    row = lambda name, status, bid: [name, status, "", "", 0, bid, "", 0, ""]
    projects = [row("Elm", "In Progress", "A"), row("Elm", "Completed", "A"), row("Oak", "Pending", "B"), row("Elm", "Pending", "C"), row("Ash", "Pending", "A")]
    pages = {"x.ca": ["2026-12-24", "", "", 0, [], {"Elm": "https://x.ca/elm", "Oak": "https://x.ca/oak"}]}
    assert pdm.project_links(projects, lambda i: detail[i], pages) == {("Elm", "A"): "https://x.ca/elm", ("Oak", "B"): "https://x.ca/oak"}
    assert pdm.project_links(projects, lambda i: detail[i], {"x.ca": ["2026-12-24", "", "", 0, []]}) == {}


def test_sale_links_use_the_groups_site_when_a_company_has_none():
    index = [{"id": "G", "k": "u", "st": pdm.UMBRELLA}, {"id": "A", "k": "b", "st": "Licensed", "u": "G"}, {"id": "B", "k": "b", "st": "Licensed", "u": "G"},
             {"id": "C", "k": "b", "st": "Expired", "u": "G"}]
    condo = lambda n, st: {"n": n, "st": st}
    detail = {"G": {}, "A": {"web": "https://www.x.ca/en"}, "C": {"web": "https://c.ca"},
              "B": {"condos": [condo("Tower", "In Progress"), condo("*", "Pending"), condo("Done", "Completed")]}}
    pdm.add_sale_links(index, detail.get, {"x.ca": ["2026-12-22", "https://x.ca/communities", "Communities", 0, [["Elm", "https://x.ca/elm"]]]})
    assert detail["G"]["gw"] == detail["B"]["gw"] == "https://www.x.ca/en" and "gw" not in detail["A"]
    assert detail["B"]["pl"] == [["Elm", "https://x.ca/elm"]]
    assert detail["B"]["pg"] == ["https://x.ca/communities", "Communities"] and index[2]["pg"] == index[2]["ap"] == 1
    assert "pg" not in index[3] and "gw" not in detail["C"]                      # not licensed: no sales links


# ---- Toronto building orders ------------------------------------------------------------------------
def test_toronto_address_key():
    k = to.address_key
    assert k("10 Prince Arthur Avenue, Unit 5") == k("10 PRINCE ARTHUR AVE") == "10 PRINCE ARTHUR AVE"
    assert k("500 Wellington St. W.") == k("500 WELLINGTON STREET WEST") and k("1710-1736 BAYVIEW AVE.") == "1710 BAYVIEW AVE"
    assert k("Bayview Ave") == k("0 Bonis Ave") == k("") == k(None) == ""


def test_toronto_join_and_project_match():
    permit = {"STREET_NUM": "10", "STREET_NAME": "MAIN", "STREET_TYPE": "ST", "STREET_DIRECTION": "W", "ISSUED_DATE": "2017-03-01", "COMPLETED_DATE": "2021-05-01"}
    order = lambda on, **kw: {"STREETNUM": "10", "STREET": "MAIN ST W", "INDATE": on, "FINALDATE": "", "FOLDERSECTION": "STR",
                              "SUBTYPE": "Order to Comply", "WORK": "", "DESCRIPTION": "Pat Doe said the slab cracked", "UNIT": "", **kw}
    sites = to.join([permit], [order("2019-01-02", FINALDATE="2019-02-01T00:00:00"), order("2020-06-01"), order("2016-01-01"), order("2022-01-01"),
                               order("2019-01-03", UNIT="4"), order("2019-01-04", DESCRIPTION="Leak in suite 1203"), order("2019-01-05", FOLDERSECTION="SNP")])
    assert sites == {"10 MAIN ST W": ["2017-03-01", "2021-05-01", [["2019-01-02", "Order to Comply", "2019-02-01"], ["2020-06-01", "Order to Comply", ""]]]}
    condo = lambda **kw: {"loc": "North York", "addr": "10 Main Street West", "st": "Completed", "d": "2020-01-01", **kw}
    assert pdm.toronto_site(condo(), sites) == [["2019-01-02", "Order to Comply", "2019-02-01"]]      # the other came after completion
    assert len(pdm.toronto_site(condo(st="In Progress"), sites)) == 2
    assert pdm.toronto_site(condo(loc="Ottawa"), sites) is None and pdm.toronto_site(condo(d="2010-01-01"), sites) is None
    assert pdm.toronto_site(condo(addr="12 Main St W"), sites) is None


def test_toronto_addresses_and_stages():
    assert to.address_keys("212-216 Dundas St.E.") == ["212 DUNDAS ST E", "214 DUNDAS ST E", "216 DUNDAS ST E"]
    assert to.address_keys("46 & 54 Touraine") == ["46 TOURAINE", "54 TOURAINE"] and to.address_keys("1474 St. Clair Ave, W") == ["1474 ST CLAIR AVE W"]
    assert to.address_keys("Yonge and Marlborough") == to.address_keys("*") == to.address_keys(None) == []
    permit = lambda n, kind="New Building", applied="2024-01-02", issued="", status="Under Review ": {
        "STREET_NUM": n, "STREET_NAME": "MAIN", "STREET_TYPE": "ST", "STREET_DIRECTION": "", "PERMIT_TYPE": kind, "APPLICATION_DATE": applied, "ISSUED_DATE": issued, "STATUS": status}
    plan = {"STREET_NUM": "5", "STREET_NAME": "MAIN", "STREET_TYPE": "ST", "STREET_DIRECTION": "", "APPLICATION_TYPE": "OZ", "DATE_SUBMITTED": "2022-03-04T00:00:00", "STATUS": "Closed"}
    got = to.stages([permit("1"), permit("1", "Partial Permit", issued="2024-05-01"), permit("2", issued="2025-01-01", status="Inspection"), permit("2"),
                     permit("3", status="Abandoned"), permit("4", "Partial Permit"), permit("9")], [plan], {f"{n} MAIN ST" for n in range(1, 8)},
                    {"6 MAIN ST": ["2018-01-01", "2020-01-01", []], "7 MAIN ST": ["2018-01-01", "", []]})
    assert got == {"1 MAIN ST": ["partial", "2024-05-01", "Under Review"], "2 MAIN ST": ["issued", "2025-01-01", "Inspection"],
                   "5 MAIN ST": ["planning", "2022-03-04", "rezoning, closed"], "6 MAIN ST": ["closed", "2020-01-01", ""]}


# ---------- project checks (project_reports.py, project_places.py, project_pages.py) ----------
def _report(**kw):
    return {"n": "Oak Towers", "city": "Toronto", "addr": "10 Main St", "by": "Acme Homes", "st": "receivership", "d": "2026-01-02", "u": 0,
            "url": "https://gtapreconwatch.ca/project/oak/", "src": "", "srcn": "", **kw}


def _project(name, addr="10 Main Street", city="Toronto", st="In Progress", units=0, bid="B1"):
    return [name, st, city, addr, units, bid, "", 0, "", None]


def test_reports_are_parsed_strictly():
    head = "name,city,address,builder,status,status_date,units,project_url,primary_source_url,primary_source_publisher\n"
    row = lambda **kw: ",".join({**dict(zip(head.strip().split(","), ["Oak", "Toronto", "1 A St", "Acme", "stalled", "2026-01", "12", reports.SITE + "project/oak/", "https://x.ca/a", "X"])), **kw}.values()) + "\n"
    got = reports.parse("\ufeff" + head + row() + row(status="thriving") + row(project_url="https://evil.example/") + row(status_date="soon", units="?", primary_source_url="javascript:alert(1)"))
    assert [(r["n"], r["st"], r["d"], r["u"], r["src"]) for r in got] == [("Oak", "stalled", "2026-01", 12, "https://x.ca/a"), ("Oak", "stalled", "", 0, "")]


def test_reports_failure_keeps_the_last_copy(tmp_path, monkeypatch, capsys):
    out = tmp_path / "r.json"
    out.write_text(json.dumps({"fetched": "2026-12-01", "projects": [_report()]}))
    monkeypatch.setattr(reports, "OUT", str(out))
    def down(*a, **k): raise OSError("down")
    monkeypatch.setattr(reports.urllib.request, "urlopen", down)
    assert reports.main() == 0 and "2026-12-01" in out.read_text() and "::warning::" in capsys.readouterr().out


def test_report_matching_needs_two_signs():
    same = lambda p, r, names=None: pages.match_reports([p], [r], names).get(0, [(None, None)])[0][1]
    assert same(_project("Oak Towers"), _report()) is True
    assert same(_project("Maple Court"), _report()) is False                                       # new name at the same address
    assert same(_project("Maple Court", st="Completed"), _report()) is None
    assert same(_project("Maple Court", units=100), _report(u=101)) is True                         # same address and size
    assert same(_project("Oak Towers", city="Ottawa"), _report()) is None
    assert same(_project("Bay St. Condo", addr="1001 Bay Street", st="Completed"), _report(n="1255 Bay St", addr="1255 Bay St")) is None
    # Another company now has one of the two projects at this site: its report is about the old owner's.
    two = [_project("Oak Towers", bid="B1"), _project("Oak Towers Toronto", bid="B2")]
    got = pages.match_reports(two, [_report()], {"B1": "Acme (Oak) Ltd.", "B2": "Fresh Start Homes"})
    assert got[0][0][1] is True and got[1][0][1] is False


def test_project_verdicts():
    good = {"id": "B1", "k": "b", "n": "Acme Homes", "st": "Licensed", "r": 4, "h": 500}
    detail = {"sb": {"basis": "o", "h": 500, "cc": 0, "mi": 1, "ma": 0}}
    def judged(b=good, d=detail, x=None, **kw):
        row = _project("Oak Towers", **kw)
        row[9] = x or {}
        return pages.verdict(row, pages.checks(row, b, d, "2026-12-21"))[0]
    assert judged() == "ok" and judged(st="Completed") == "info" and judged(st="Cancelled") == "bad"
    assert judged({**good, "st": "Expired"}) == "bad" and judged({**good, "st": "Expired"}, st="Completed") == "info"
    assert judged({**good, "r": 1}) == "warn" and judged({**good, "r": 2}) == "ok" and judged(d={**detail, "wn": [[2, "Insolvency proceeding under way"]]}) == "bad"
    shell = {k: v for k, v in good.items() if k != "r"}                                             # no score of its own
    up = lambda n: {"sb": {**detail["sb"], "basis": "g", "up": n}}
    assert judged(shell, up(1)) == "warn" and judged(shell, up(2)) == "ok"
    assert judged({**good, "r": 3}, {"sb": {**detail["sb"], "up": 1}}) == "ok"                         # its own record comes first
    assert judged({**shell, "few": 1, "h": 9, "pb": 3}) == "warn" and judged({**shell, "few": 1, "h": 9, "pb": 2}) == "ok"
    r = lambda kind, same: {"r": [[kind, "2026-01-02", "https://gtapreconwatch.ca/project/oak/", same, "Oak"]]}
    assert judged(x=r("receivership", 1)) == "bad" and judged(x=r("receivership", 0)) == "warn" and judged(x=r("stalled", 1)) == "warn"
    old = _project("Oak Towers", st="Pending")
    old[8], old[9] = "2024-01-28", {}
    assert pages.verdict(old, pages.checks(old, good, detail, "2026-12-21"))[0] == "warn"
    old[1] = "In Progress"                                                                          # large buildings take years
    assert pages.verdict(old, pages.checks(old, good, detail, "2026-12-21"))[0] == "ok"


def test_project_page_names_match_the_app():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = open(os.path.join(os.path.dirname(pdm.__file__), "docs", "app.js"), encoding="utf-8").read()
    body = src[src.index("function projectPage("):]
    body = body[:body.index("\n}\n") + 3]
    names = ["L’Éclat & Co.", "  The One (Phase 2) ", "東京", "-", "A" * 80, "x" * 49 + " y", "Ångström–Straße ½"]
    js = f"{body} console.log(JSON.stringify({json.dumps(names)}.map(n => projectPage(n, {{ h: 'abc123' }}))))"
    assert json.loads(subprocess.check_output([node, "-e", js], text=True)) == [f"project/{pages.slug(n)}-abc123.html" for n in names]


def _app(js, *parts, before=""):
    """Run a snippet with parts of the app's code: [from, up to] markers."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = open(os.path.join(os.path.dirname(pdm.__file__), "docs", "app.js"), encoding="utf-8").read()
    code = "\n".join(src[src.index(a):src.index(b, src.index(a))] for a, b in parts)
    return json.loads(subprocess.check_output([node, "-e", f"{before}\n{code}\nconsole.log(JSON.stringify({js}))"], text=True))


def test_a_builders_verdict_is_the_same_in_the_app_and_on_its_page():
    sb = {"basis": "o", "h": 500, "cc": 0, "mi": 1, "ma": 0}
    licensed = {"id": "B1", "k": "b", "n": "Acme Homes", "st": "Licensed", "_since": 2016, "h": 500}
    cases = [({"r": 3}, {}, []), ({"r": 1}, {}, []), ({"r": 2}, {}, []), ({"few": 1}, {}, []), ({"few": 1, "h": 9, "pb": 3}, {}, []), ({"few": 1, "h": 9, "pb": 2}, {}, []),
             ({"u": "G1", "h": 1}, {"basis": "g", "up": 1}, []), ({"u": "G2", "h": 1}, {"basis": "g", "up": 2}, []), ({"u": "G1", "r": 4}, {"up": 1}, []),
             ({"r": 3, "w": 1}, {}, [[1, "Owes Tarion $1,834"]]), ({"r": 5, "w": 2}, {}, [[2, "Insolvency proceeding under way"]]),
             ({"r": 5, "w": 1, "st": "Licensed with Conditions"}, {}, [[1, "Conditions on the licence"]])]
    builders = [{**licensed, **b} for b, _, _ in cases]
    parts = (("const STATUS_TEXT", "const STATUS_GROUPS"), ("const NUMBERS", "// HCRA counts homes"), ("function verdict(b)", "// Licence and money problems are part"))
    groups = "const state = {byId: new Map([['G1', {r: 1}], ['G2', {r: 2}]])}, fmtN = String; const licensedNow = b => b.st.startsWith('Licensed');"
    app = _app(f"{json.dumps(builders)}.map(b => verdict(b).slice(0, 2))", *parts, before=groups)
    page = [pages.builder_html(b, {"sb": {**sb, **more}, "wn": wn}, []) for b, (_, more, wn) in zip(builders, cases)]
    assert [f'<div class="verdict {level}"><b>{html.escape(head)}</b>' in p for (level, head), p in zip(app, page)] == [True] * len(cases)
    assert [level for level, _ in app] == ["ok", "warn", "ok", "ok", "warn", "ok", "warn", "ok", "ok", "warn", "bad", "warn"]
    assert _app('verdict({k: "b", st: "Revoked"})[1]', *parts, before=groups) == "Not licensed now"
    assert _app("[NUMBERS.slice(1), MANY_PROBLEMS]", *parts, before=groups) == [[t[0].upper() + t[1:].replace(" builders", "") for t in pages.NUMBERS[1:]], pages.MANY_PROBLEMS]


def test_a_plain_page_counts_problems_without_homes_and_never_ticks_a_groups_score():
    text = lambda b, sb: pages.score_text({"k": "b", "st": "Licensed", "h": 0, **b}, {"cc": 0, "mi": 0, "ma": 0, **sb})
    level, said = text({"few": 1, "pb": 26}, {"basis": "o", "h": 0, "cc": 20, "mi": 6})
    assert level == "warn" and "20 conciliations, 6 paid claims, but no homes" in said
    assert text({}, {"basis": "g", "h": 900, "up": 5})[0] == "info" and text({}, {"basis": "g", "h": 900, "up": 1})[0] == "warn"
    assert text({"r": 5}, {"basis": "o", "h": 900})[0] == "ok" and text({"r": 5, "st": "Expired"}, {"basis": "o", "h": 900})[0] == "info"
    assert "years before 2017" in text({"r": 2}, {"basis": "o", "h": 30, "old": [12, 1, 2017]})[1]


def test_homes_of_dropped_years_still_count():
    own, rows = stats(h=0), {2016: [30, 0, 2, 0, 0]}
    assert pdm.model_years(own, rows, 2027, [12, 1, 0, 0]) == {2014: [6, .5, 0, 0], 2015: [6, .5, 0, 0], 2016: [30, 2, 0, 0]}
    assert pdm.model_years(own, {}, 2027, [12, 1, 0, 0]) == {}


def test_the_report_link_is_the_same_in_the_app_and_on_a_plain_page():
    form = open(os.path.join(os.path.dirname(pdm.__file__), ".github", "ISSUE_TEMPLATE", "mistake.yml"), encoding="utf-8").read()
    assert "id: page" in form and "This report is public" in form                                      # the field that the link fills in
    b = {"id": "B1", "k": "b", "n": 'Mom & "Pop" <Homes>', "st": "Licensed", "_since": 2016, "h": 0}
    page = html.unescape(re.search(r'<a href="([^"]+)" rel="noopener nofollow">Report it', pages.builder_html(b, {}, []))[1])
    app = _app(f"reportHtml({json.dumps(b['n'] + ' (B1)')}, '#/b/B1')", ("function reportHtml", "// ---------- people"),
               before="const location = {origin: 'https://brianhuang822.github.io', pathname: '/hcraontarioViewer/'}, esc = s => s.replaceAll('&', '&amp;').replaceAll('\"', '&quot;');")
    fields = lambda url: urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    app = fields(html.unescape(re.search(r'href="([^"]+)"', app)[1]))
    assert fields(page) == {"template": ["mistake.yml"], "title": ['Mistake: Mom & "Pop" <Homes> (B1)'], "page": [pages.SITE + "builder/B1.html"]}
    assert app == {**fields(page), "page": [pages.SITE + "#/b/B1"]}


def test_links_into_how_it_works_lead_somewhere():
    docs = os.path.join(os.path.dirname(pdm.__file__), "docs")
    home, app = (open(os.path.join(docs, f), encoding="utf-8").read() for f in ("index.html", "app.js"))
    parts = set(re.findall(r'id="about-(\w+)"', home))
    linked = set(re.findall(r'#/about/(\w+)"', app + home))
    assert linked and linked <= parts


def test_only_the_ends_are_coloured_and_only_with_a_licence():
    b = lambda **kw: {"k": "b", "st": "Licensed", **kw}
    rows = [b(r=1), b(r=2), b(r=4), b(r=5), b(r=5, st="Expired"), b(r=1, st="Revoked"), b(), {"k": "u", "st": "NULL/UMBRELLA", "r": 5}]
    assert _app(f"{json.dumps(rows)}.map(scoreClass)", ("const NUMBERS", "// HCRA counts homes"), ("const licensedNow", "\n")) == [
        "s-bad", "s-avg", "s-avg", "s-good", "s-avg", "s-avg", "s-none", "s-good"]


def test_the_best_score_comes_first_then_the_longest_licensed():
    b = lambda i, **kw: {"id": i, "n": i, "k": "b", "st": "Licensed", "h": 100, **kw}
    found = [b("shell-of-5", u="G5"), b("new-5", r=5, y=2020), b("nothing"), b("old-5", r=5, y=1980, h=30), b("big-4", r=4, y=1976, h=9000), b("B-5", r=5), b("A-5", r=5), b("shell-of-2", u="G2"), b("ended-5", r=5, y=1976, st="Expired")]
    order = lambda sort: _app(f"(l => (sortList(l, '{sort}'), l.map(b => b.id)))({json.dumps(found)})", ("const NUMBERS", "// HCRA counts homes"),
                              ("function homesOf(", "// ---------- data"), ("const byName", "// ---------- list rendering"), ("const licensedNow", "\n"),
                              before="const state = {byId: new Map([['G5', {r: 5}], ['G2', {r: 2}]])};")
    assert order("rating-desc") == ["old-5", "new-5", "A-5", "B-5", "big-4", "shell-of-5", "shell-of-2", "nothing", "ended-5"]
    assert order("rating-asc") == ["big-4", "old-5", "new-5", "A-5", "B-5", "shell-of-2", "shell-of-5", "nothing", "ended-5"]


def test_a_search_puts_the_closest_name_first():
    b = lambda i, n, **kw: {"id": i, "n": n, "k": "b", "h": 0, **kw}
    found = [b("other", "Oak (Mattamy) Ltd.", h=900), b("city", "Smith Homes", c="Mattamy", h=5000), b("small", "Mattamy (Oak) Limited", gh=9000, h=10),
             b("group", "Mattamy Homes", k="u", h=9000), b("trade", "123 Ontario Inc.", op="Mattamy Glen", h=20)]
    order = _app(f"(l => (sortList(l, '', ['mattamy']), l.map(b => b.id)))({json.dumps(found)})",
                 ("function homesOf(", "// ---------- data"), ("const byName", "// ---------- list rendering"))
    assert order == ["group", "trade", "small", "other", "city"]


def test_places_only_accept_the_right_street_and_town():
    at = lambda name, category="Street", lat=43.7, lng=-79.4: {"name": name, "category": category, "lat": lat, "lng": lng}
    def pick(addr, *found, town="Toronto"):
        text, number, streets = places.queries(addr)[0]
        return places.pick(found, number, streets, (43.7, -79.4), town)
    assert pick("10-14 Main St. W.", at("10 Main Street West, City Of Toronto, Ontario")) == [43.7, -79.4, "address"]
    assert pick("10 Main St. W.", at("Main Street West, City Of Toronto, Ontario")) == [43.7, -79.4, "street"]
    assert pick("10 Main St. W.", at("10 Main Street East, City Of Toronto, Ontario")) is None
    assert pick("10 Main St.", at("10 Maine Street, City Of Toronto, Ontario")) is None and pick("10 Main St.", at("Toronto", "City")) is None
    assert pick("10 Main St.", at("10 Main Street, City Of Hamilton, Ontario", lat=43.4)) is None      # the same address in another town
    assert pick("Yonge and King", at("King Street & Yonge Street, City Of Toronto, Ontario", "Intersection"))[2] == "corner"
    assert pick("15 Oak Lane", at("Oak Circle, City Of Toronto, Ontario")) is None                      # another kind of street
    assert pick("15 Oak", at("15 Oak Circle, City Of Toronto, Ontario"))[2] == "address"
    assert places.queries("*") == places.queries("") == [] and places.queries("St. Clair Ave. W.")[0][0] == "ST CLAIR AVENUE WEST"


def test_places_prefer_the_projects_own_municipality(monkeypatch):
    at = lambda name, lat: {"name": name + ", Ontario", "category": "Street", "lat": lat, "lng": -80.5}
    monkeypatch.setattr(places, "ask", lambda q: [at("1274 Bleams Road, Township Of Wilmot", 43.40), at("Bleams Road, City Of Kitchener", 43.41)])
    assert places.locate("1274 Bleams Road", "Kitchener", [(43.42, -80.5)]) == [43.41, -80.5, "street"]
    monkeypatch.setattr(places, "ask", lambda q: [at("Waterdown Road, City Of Burlington", 43.32)])
    assert places.locate("909 North Waterdown Road", "Hamilton", [(43.32, -80.5)]) is None               # another road
    assert places.locate("909 Waterdown Road", "Hamilton", [(43.32, -80.5)]) == [43.32, -80.5, "street"]   # a road on the border


def test_thornhill_is_placed_by_address(monkeypatch):
    at = lambda name, category="Street": {"name": name + ", Ontario", "category": category, "lat": 43.81, "lng": -79.42}
    known = [at("7 Clark Avenue West, City Of Vaughan"), at("7 Clark Avenue, City Of Markham"), at("7161 Yonge Street, City Of Vaughan"),
             at("Bathurst Street & Steeles Avenue West, City Of Toronto,City Of Vaughan", "Intersection"), at("Elm Road, City Of Markham"), at("Elm Road, City Of Vaughan")]
    monkeypatch.setattr(places, "ask", lambda q: known)
    town = lambda addr: (places.locate(addr, "Thornhill", [(43.81, -79.42)]) or [None])[-1]
    assert town("7 Clark Ave. W.") == "Vaughan" and town("Bathurst St. & Steeles Ave. W.") == "Vaughan"
    assert town("7161 Yonge St.") == town("7163 Yonge Street") == "Markham" and town("7162 Yonge St.") == "Vaughan"      # odd numbers are on the east side
    assert town("5 Elm Rd.") is None and town("5 Oak Rd.") is None                        # in both, or in neither
    x, y = {}, {}
    pages.located(x, "7 Clark Ave. W.", "Thornhill", {places.place_key("7 Clark Ave. W.", "Thornhill"): ["2026-12-27", 43.81, -79.42, "address", "Vaughan"]})
    pages.located(y, "1 Oak Rd.", "Ajax", {places.place_key("1 Oak Rd.", "Ajax"): ["2026-12-27", 43.81, -79.42, "address"]}, on_map=False)
    assert x == {"at": [43.81, -79.42, "address"], "in": "Vaughan"} and y == {}
    row = _project("Fir", city="Thornhill")
    row[9] = {"in": "Markham"}
    assert pages.about_town(row, _towns())[1] == tf.code_of("Markham", _towns()["by"])


# ---- dead links ----------------------------------------------------------------------------
@pytest.mark.parametrize("url, final, title, body, state", [
    ("https://x.ca", "https://www.x.ca/en/", "Oak Homes", "", "open"), ("https://x.ca", "https://x.ca/", "Slot Gacor Hari Ini", "", "sold"),
    ("https://x.ca", "https://www.hugedomains.com/domain_profile.cfm?d=x", "x", "", "sold"), ("https://x.ca", "https://x.ca/", "x.ca is for sale", "", "sold"),
    ("https://x.ca", "https://x.ca/", "", '<script>window.location.href="/lander"</script>', "sold"), ("https://x.ca", "https://x.ca/", "New homes for sale in Ajax", "", "open"),
    ("https://x.ca", "https://x.ca/", "Slotegraaf Construction, Specialists", "", "open"), ("https://x.ca", "https://x.ca/", "Welcome to nginx!", "", "down"),
    ("https://x.ca", "http://x.ca/cgi-sys/suspendedpage.cgi", "One moment", "", "down"), ("https://x.ca/oak", "https://x.ca/", "Oak Homes", "", "down"),
    ("https://x.ca", "https://x.ca/", "", '<meta http-equiv="refresh" content="0;URL=/cgi-sys/defaultwebpage.cgi">', "down"),
    ("https://x.ca/oak", "https://oakhomes.ca/", "Oak", "", "open"), ("https://x.ca/", "https://x.ca/", "Coming soon", "", "open")])
def test_what_a_link_leads_to(url, final, title, body, state):
    assert lc.judge(url, final, f"<title>{title}</title><body>{body}" + "<p>text</p>") == state
    assert lc.judge("https://x.ca", "https://x.ca/", "<title></title><body> </body>") == "down"                  # nothing on it
    assert lc.judge("https://x.ca", "https://x.ca/", '<meta http-equiv=Refresh content="0; url=https://y.ca/">') == "open" == lc.judge("https://x.ca", "https://x.ca/", "<div id=app></div><script src=app.js></script>")


def test_a_home_page_is_tried_four_ways(monkeypatch):
    assert lc.variants("https://www.x.ca") == ["https://www.x.ca", "https://x.ca", "http://www.x.ca", "http://x.ca"]
    assert lc.variants("http://x.ca/")[:2] == ["http://x.ca/", "https://x.ca/"] and lc.variants("https://x.ca/oak") == ["https://x.ca/oak"]
    monkeypatch.setattr(lc, "allowed", lambda u: "secret" not in u)
    monkeypatch.setattr(lc, "visit", lambda u: "open" if u == "http://x.ca" else "sold" if "y.ca" in u else "down")
    assert lc.check("https://www.x.ca") == ("", "http://x.ca") and lc.check("https://y.ca") == ("sold", "") and lc.check("https://z.ca/oak") == ("down", "")
    assert lc.check("https://secret.ca") == ("", "")                         # robots.txt refuses: can't tell, so it stays


def test_a_link_is_down_after_two_failures():
    first = lc.updated(None, ("down", ""), "2026-12-07")
    assert first == ["2026-12-07", "", 1, ""] and lc.updated(first, ("down", ""), "2026-12-14") == ["2026-12-14", "down", 2, ""]
    assert lc.updated(["2026-12-14", "down", 2, ""], ("", "http://x.ca"), "2026-12-21") == ["2026-12-21", "", 0, "http://x.ca"]
    assert lc.updated(["2026-12-14", "", 0, ""], ("sold", ""), "2026-12-21")[1] == "sold"
    today = date(2026, 12, 21)
    assert lc.due("u", None, today) and lc.due("u", first, today) and not lc.due("u", ["2026-12-14", "", 0, ""], today)
    assert lc.due("u", ["2026-11-01", "", 0, ""], today) and lc.due("u", ["2026-12-21", "", 1, ""], today, failing=True) and not lc.due("u", ["2026-11-01", "", 0, ""], today, failing=True)


def test_a_bad_connection_doesnt_mark_everything_down(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(lc, "ROOT", str(tmp_path))
    monkeypatch.setattr(lc.time, "sleep", lambda s: None)
    urls = [f"https://x{i}.ca" for i in range(60)]
    monkeypatch.setattr(lc, "links", lambda: dict.fromkeys(urls, "site"))
    before = {u: ["2026-01-01", "", 0, ""] if i < 30 else ["2026-01-01", "down", 3, ""] for i, u in enumerate(urls)}
    _write(tmp_path / lc.OUT, before)
    monkeypatch.setattr(lc, "check", lambda u: ("down", ""))
    lc.main([])
    assert "::warning::" in capsys.readouterr().out and json.load(open(tmp_path / lc.OUT)) == before
    monkeypatch.setattr(lc, "check", lambda u: ("down", "") if urls.index(u) >= 30 else ("", ""))         # only the dead ones fail again
    lc.main([])
    after = json.load(open(tmp_path / lc.OUT))
    assert after[urls[0]][1:3] == ["", 0] and after[urls[40]][1:3] == ["down", 4]


def test_links_that_dont_work_are_left_out():
    checked = {"https://a.ca": ["2026-12-27", "down", 2, ""], "https://b.ca": ["2026-12-27", "", 0, "http://b.ca"], "https://x.ca/elm": ["2026-12-27", "sold", 0, ""]}
    assert pdm.mend("https://a.ca", checked) == ("", "down") and pdm.mend("https://b.ca", checked) == ("http://b.ca", "") and pdm.mend("https://c.ca", checked) == ("https://c.ca", "")
    detail = {"A": {"web": "https://x.ca"}}
    pages_ = {"x.ca": ["2026-12-22", "https://x.ca/homes", "Communities", 0, [["Elm", "https://x.ca/elm"], ["Oak", "https://x.ca/oak"]], {"Elm Towers": "https://x.ca/elm"}]}
    pdm.add_sale_links([{"id": "A", "k": "b", "st": "Licensed"}], detail.get, pages_, checked)
    assert detail["A"]["pl"] == [["Oak", "https://x.ca/oak"]] and detail["A"]["pg"] == ["https://x.ca/homes", "Communities"]
    assert pdm.project_links([["Elm Towers", "In Progress", "", "", 0, "A", "", 0, ""]], detail.get, pages_, checked) == {}


def test_every_link_on_the_site_is_checked():
    want = lc.links()
    assert {"site", "page", "news", "text"} == set(want.values()) and want["https://obd.hcraontario.ca/"] == "text" and not any("{" in u or " " in u for u in want)


@pytest.mark.parametrize("group, companies, owed", [
    ((7_467_794_572, 80_000_000), [(47_000_000, 41_000_000), (777_331, 860_814)], 47_777_331),      # claims from an unlisted company, but absurd
    ((335_000, 335_000), [(43_267, 313_833)], 335_000),                                               # claims from an unlisted company
    ((4_100_000, 2_350_000), [(1_000_000, 2_000_000), (8_128, 350_000)], 1_008_128),                  # the same claims, counted over and over
    ((1_834, 26_327), [(1_834, 26_327)], 1_834), ((1_419_001, 1_257_258), [(0, 19_392)], 1_419_001), ((0, 0), [(3_438, 0)], 0)])
def test_a_group_total_that_cannot_be_right_is_added_up_from_its_companies(group, companies, owed):
    row = lambda v: {"owed": float(v[0]), "tca": float(v[1]), "tab": 0.0, "breach": float(v[0])}
    own = row(group)
    pdm.mend_debt(own, [row(c) for c in companies])
    assert own["owed"] == own["breach"] == owed and own.get("hcra", owed) == group[0]


# ---- old records -------------------------------------------------------------------------------
@pytest.mark.parametrize("status, ended, old", [
    ("In Progress", "1996-05-01", True), ("Pending", "2016-12-20", True), ("In Progress", "2016-12-22", False), ("In Progress", "2026-01-01", False),
    ("In Progress", "", False), ("Completed", "1996-05-01", False), ("Cancelled", "1996-05-01", False)])
def test_projects_nobody_closed(status, ended, old):
    assert pages.never_closed(status, ended, "2026-12-21") is old
    assert not pages.is_active(pages.OLD, "Oak") and not pages.worth_a_page([*_project("Oak", st=pages.OLD)[:9], {}], "2026-12-21")


@pytest.mark.parametrize("ended, homes, units, old", [
    ("2022-05-01", 80, 100, True), ("2022-05-01", 79, 100, False), ("2022-05-01", 0, 0, False), ("2026-06-01", 100, 100, False), ("", 100, 100, False)])
def test_projects_whose_homes_were_delivered(ended, homes, units, old):
    assert pages.never_closed("Pending", ended, "2026-12-21", homes, units) is old
    assert pages.planned([{"u": 80, "st": "Pending"}, {"u": 20, "st": "Completed"}, {"u": 50, "st": "Cancelled"}]) == 100


@pytest.mark.parametrize("homes, last, said", [(100, 2022, True), (100, 2025, False), (70, 2022, False), (400, 2022, False)])
def test_a_project_that_may_be_finished_says_so(homes, last, said):
    row = [*_project("Oak", st="Pending")[:8], "2024-01-28", {}]
    detail = {"condos": [{"u": 100, "st": "Pending"}], "yr": [[last, homes, 0, 0, 0, 0], [2026, 0, 0, 0, 0, 0]]}
    level, _, text = next(c for c in pages.checks(row, {"id": "B1", "k": "b", "n": "Oak Inc.", "st": "Licensed", "h": homes}, detail, "2026-12-21") if c[1] == "Status at HCRA")
    assert ("may be finished already" in text and f"none after {last}" in text) is said and (level == "info") is said


# ---- home types ----------------------------------------------------------------------------
@pytest.mark.parametrize("name, city, units, types", [
    ("Link Condos + Towns", "Burlington", 143, "at"), ("ZEN TOWNS", "Cambridge", 49, "t"), ("The Townmanors of Brownsville", "Schomberg", 24, "t"),
    ("Clairmont Condominium Townhomes", "Guelph", 80, "t"), ("Diamondview Singles", "Carp", 107, "h"), ("Oak Semi-Detached", "Ajax", 8, "s"),
    ("Biblio Lofts", "Ajax", 12, "a"), ("Wilson West Condos", "Toronto", 12, "a"), ("Rocky Heights Condos", "Kenora", 6, ""),      # a small "condo" can be anything
    ("Silver Creek Meadows Vacant Land Condo", "Erin", 90, ""), ("Tower Hill Estates", "Ajax", 30, ""), ("Georgetown Heights", "Georgetown", 60, "")])
def test_home_type_from_name(name, city, units, types):
    assert kinds.from_name(name, city, units) == types


def test_home_type_from_permits():
    got = {t: kinds.permit_kind(t) for t in (
        "SFD - Townhouse", "Residential Townhouse Building Permit / Rowhouse, Condo", "Apartment Building", "Mixed Use/Res w Non Res", "3+ Unit - Detached",
        "Semi-Detached Dwelling", "SFD - Semi-Detached", "Single Detached Dwelling - Condo", "SFD - Detached", "Single Family Dwelling",
        "Residential Accessory Structure Permit / Detached Garage", "Garden Suite", "Office")}
    assert list(got.values()) == ["t", "t", "a", "a", "a", "s", "s", "h", "h", "h", None, None, None]
    assert kinds.from_permits({"t": 1}, 40) == "t" and kinds.from_permits({"h": 20, "s": 8, "t": 3}, 32) == "tsh"
    assert kinds.from_permits({"h": 1}, 33) == "" and kinds.from_permits({"h": 1}, 4) == "h"        # one house at the site of a larger project
    assert kinds.from_permits({"h": 1, "a": 1}, 6) == "a"
    row = lambda address, kind: {"ORIGINALADDRESS1": address, "PERMITCLASS": kind}
    rows = [row("53 BLENHEIM", "Townhouses"), row("53 BLENHEIM - Block D", "Townhouses"), row("9 KING E", "Apartments"), row("9 KING W", "Offices")]
    wanted = {"53 BLENHEIM RD|hamilton", "9 KING ST E|hamilton", "9 KING ST W|hamilton", "53 BLENHEIM RD|toronto"}
    assert kinds.count_permits(rows, ("ORIGINALADDRESS1",), ("PERMITCLASS",), "hamilton", wanted) == {"53 BLENHEIM RD|hamilton": {"t": 2}, "9 KING ST E|hamilton": {"a": 1}}


@pytest.mark.parametrize("text, types", [
    ("Freehold Towns, Semi-Detached & Detached", "tsh"), ("New Townhomes in Guelph", "t"), ("near the surrounding towns", ""), ("Bungalows on 50’ lots", "h"),
    ("a 33-storey condominium residence", "a"), ("One and two floor condos", ""), ("Condos with a rooftop lobby and studios", "a"),
    ("two-storey semi-detached homes", "s"), ("a detached garage and a basement apartment", ""), ("bungalow townhomes", "t"),
    ("29 luxurious condominium bungalow towns", "t"), ("live-work condos, with lavish primary suites, from our design studio", ""), ("detached homes with optional accessory apartments", "h"),
    ("Finished lower level apartment suite", ""), ("8-storey commercial building", ""), ("4-storey apartment in Simcoe", "a"),
    ("Past projects include prestige condominiums. Single family developments and towns and suites", ""),
    ("a new condominium with 1 & 2 bedroom suites", "a")])
def test_home_type_from_page(text, types):
    page = f"<title>Oak</title><nav>Townhomes Detached</nav><h1>Oak</h1><p>{text}</p><script>condo suites</script><footer>Semis</footer>"
    assert kinds.from_page(kinds.Text(page).parts) == types


def test_home_type_evidence_order():
    data = {"permits": {"5 KING ST|toronto": {"a": 2}, "7 KING ST|toronto": {"t": 9}}, "pages": {"https://x.ca/oak": ["2026-12-01", "th"]}}
    of = lambda name="Oak", addr="", units=30, link=None: kinds.of(name, "Toronto", addr, units, link, data)
    assert of(addr="7 King Street") == ["t", "p"] and of("Oak Lofts", "7 King St") == ["t", "p"]
    assert of("Oak Towns", "5 King St") == ["t", "n"]                      # Toronto files stacked townhouses as apartments
    assert of("Oak Condos + Towns", "5 King St") == ["at", "p"]
    assert of("Oak Towns", link="https://x.ca/oak") == ["t", "n"] and of(link="https://x.ca/oak") == ["th", "w"]
    assert of(units=151) == ["a", "s"] and of(units=150) is None and of(link="https://x.ca/oak", units=300) == ["th", "w"]
    assert kinds.label(["th", "n"]) == "Townhouse, detached" and kinds.label(["a", "s"]) == "Probably condo apartment" and kinds.label(None) == ""


def test_home_type_failures_keep_the_last_copy(monkeypatch, capsys):
    def down(*a, **k): raise OSError("down")
    monkeypatch.setattr(kinds, "arcgis", down)
    monkeypatch.setattr(kinds.to, "rows", lambda *a, **k: [])           # an empty answer is a failure too
    old = {"5 KING ST|toronto": {"a": 2}, "9 KING ST E|hamilton": {"t": 1}}
    assert kinds.permits(old, set(old)) == old and capsys.readouterr().out.count("::warning::") == 4
    a, b, c = "https://x.ca/a", "https://x.ca/b", "https://y.ca/c"
    monkeypatch.setattr(kinds, "read_site", lambda links, stop, names, towns: {a: None, b: ["t", "ajax", ""]} if a in links else {})
    had = {a: ["2026-11-01", "h", "whitby", ""], c: ["2026-11-01", "s"], "https://gone.ca/": ["2026-11-01", "h"]}
    names = dict.fromkeys((a, b, c), "Oak")
    got, sites = kinds.pages(had, names, TODAY)
    assert got == {a: had[a], b: ["2026-12-21", "t", "ajax", ""], c: had[c]} and sites == 2                    # a couldn't be read, no time left for c
    assert kinds.pages(got, {a: "", b: ""}, TODAY)[1] == 1 and kinds.pages({b: got[b]}, {b: ""}, TODAY)[1] == 0  # a is tried again next week
    assert kinds.pages({b: ["2026-12-21", "t"]}, {b: ""}, TODAY)[1] == 1                                       # read before places were looked for


def test_home_type_labels_match_the_app():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = open(os.path.join(os.path.dirname(pdm.__file__), "docs", "app.js"), encoding="utf-8").read()
    body = src[src.index("const PROJECT_TYPES = "):src.index("const hasType = ")]
    found = [["a", "p"], ["tsh", "w"], ["a", "s"], None]
    js = f"{body} console.log(JSON.stringify([PROJECT_TYPES, ...{json.dumps(found)}.map(t => typeLabel({{ t }}))]))"
    assert json.loads(subprocess.check_output([node, "-e", js], text=True)) == [kinds.TYPES] + [kinds.label(t) for t in found]


def test_toronto_failure_keeps_the_last_copy(tmp_path, monkeypatch, capsys):
    out = tmp_path / "toronto_orders.json"
    out.write_text('{"fetched":"2026-12-01","sites":{"1 A ST":["2020-01-01","",[]]}}')
    monkeypatch.setattr(to, "OUT", str(out))
    def down(*a, **k): raise OSError("down")
    monkeypatch.setattr(to, "rows", down)
    assert to.main() == 0 and "2026-12-01" in out.read_text() and "::warning::" in capsys.readouterr().out
    monkeypatch.setattr(to, "rows", lambda *a, **k: [])          # an empty answer is a failure too
    assert to.main() == 0 and "2026-12-01" in out.read_text()


def test_use_yearly_prefers_yearly_counts_unless_stale():
    own = dict(stats(h=99, cc=1), owed=5)
    entry = ["2026-12-20", {"2014": [50], "2020": [40, 10, 2, 0, 0, 0, 0]}]
    out, rows = pdm.use_yearly(own, entry, "2024-01-28", 2026)      # older copy, other years: yearly wins
    assert (out["h"], out["fh"], out["co"], out["cc"], out["owed"]) == (50, 40, 10, 2, 5) and list(rows) == [2020]
    assert pdm.use_yearly(own, entry, "2026-12-27", 2026) == (own, None)   # summary changed since: keep it
    assert pdm.model_years(own, None, 2026)[2020][0] == pytest.approx(9)   # totals spread over 11 years


def test_ontario_average_ignores_one_collapse():
    normal = [stats(h=100, cc=1, mi=1) for _ in range(200)]
    pop = pdm.population_rates(normal + [stats(h=15, cc=900)])
    assert pop["cc"] == pytest.approx(0.01) and pop["homes"] == 20015


# ---------- deposit rules (docs/deposit.js) ----------
def _deposit(expr):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    path = os.path.join(os.path.dirname(pdm.__file__), "docs", "deposit.js")
    js = f"const d = require({json.dumps(path)}); console.log(JSON.stringify({expr}))"
    return json.loads(subprocess.check_output([node, "-e", js], text=True))


@pytest.mark.parametrize("price,signed,limit", [
    (550_000, "2026-05-01", 60_000),     # Tarion's example: 10% would be less, so the $60,000 floor applies
    (600_000, "2026-05-01", 60_000),
    (900_000, "2026-05-01", 90_000),
    (1_000_000, "2026-05-01", 100_000),
    (2_000_000, "2026-05-01", 100_000),
    (900_000, "2018-01-01", 90_000),
    (900_000, "2017-12-31", 40_000),
    (900_000, "2003-01-31", 20_000),
])
def test_freehold_deposit_limit(price, signed, limit):
    assert _deposit(f"d.freeholdLimit({price}, '{signed}')") == limit


def test_condo_and_own_land_deposits():
    condo = _deposit("d.depositCoverage({type: 'c', price: 700000, paid: 140000, signed: '2026-05-01'})")
    assert (condo["trust"], condo["covered"], condo["gap"]) == (140_000, 20_000, 120_000)
    assert condo["register"] is None and condo["yearToClaim"]
    own = _deposit("d.depositCoverage({type: 'l', paid: 60000, signed: '2026-05-01'})")
    assert (own["covered"], own["gap"], own["register"], own["yearToClaim"]) == (40_000, 20_000, None, False)


@pytest.mark.parametrize("signed,today,registered,expected", [
    ("2026-03-31", "2026-04-10", "false", None),                              # before the sign-up rule
    ("2026-04-01", "2026-05-16", "false", ("2026-05-16", "open", False)),     # day 45 still counts
    ("2026-04-01", "2026-05-17", "false", ("2026-05-16", "late", False)),     # late, but signed before 2027
    ("2026-12-31", "2027-06-01", "false", ("2027-02-14", "late", False)),
    ("2027-01-01", "2027-06-01", "false", ("2027-02-15", "late", True)),      # late now matters
    ("2027-01-01", "2027-06-01", "true", ("2027-02-15", "done", True)),
])
def test_deposit_registration_deadline(signed, today, registered, expected):
    r = _deposit(f"d.depositCoverage({{type: 'f', price: 900000, paid: 90000, signed: '{signed}', today: '{today}', registered: {registered}}}).register")
    assert (r and (r["by"], r["state"], r["cutsCoverage"])) == expected


def test_late_claims_share_the_fund():
    assert _deposit("d.lateShare(100000, 16000000)") == 93_750   # Tarion's own worked example
    assert _deposit("d.lateShare(100000, 15000000)") == 100_000


# ---------- where communities are, and what's near (community_places.py, project_nearby.py) ----------
TOWNS = cp.city_words(["ajax", "whitby", "london", "simcoe", "keswick", "barrie", "toronto"])


@pytest.mark.parametrize("name,link,title,parts,town", [
    ("Kingswood – Cobourg", "https://x.ca/a", "", [], ""),                                          # not a town in the list
    ("Oak Ajax", "https://x.ca/a", "New Homes in Whitby | Acme", [], "ajax"),
    ("Oak", "https://x.ca/communities/st-thomas/oak", "", [], ""),
    ("Oak", "https://x.ca/ajax/oak", "Oak | New Homes in London and Barrie", [], "ajax"),
    ("Simcoe Landing Keswick", "https://x.ca/a", "", [], "keswick"),                                 # Simcoe Landing is a name
    ("Emeralds of Maple Grove", "https://x.ca/a", "", [], ""),
    ("Oak", "https://x.ca/a", "Oak", ["Homes in the heart of Ajax", "Close to Whitby Mall"], "ajax"),
    ("Oak", "https://x.ca/a", "Oak", ["We build in Ajax, Whitby, London and Barrie"], ""),           # where the company works
    ("Oak", "https://x.ca/a", "Oak", ["Homes in Ajax", "Homes in Whitby"], ""),
])
def test_town_of_a_community(name, link, title, parts, town):
    assert cp.find_city(TOWNS, name, link, title, parts) == town


def test_community_addresses_leave_out_offices():
    found = lambda *parts: cp.addresses(TOWNS, list(parts))
    assert found("Oak", "Ajax, ON", "282 Monarch Avenue", "Register") == {"282 Monarch Avenue": ""}
    assert found("Located at OUT Fanshawe Park Road & Aldersbrook Gate") == {"Fanshawe Park Road & Aldersbrook Gate": ""}
    assert found("Sales Centre", "3646 Innes Road, Whitby, ON") == {} == found("Headquarters", "668 Hansen Rd,", "Ajax, ON")
    assert found("Contact Sam at 416-555-0199", "3600 Langstaff Rd., Concord") == {} == found("9 Oak St., Unit 14")
    assert found("204 Flavelle Way,", "Whitby, ON") == {"204 Flavelle Way": "whitby"}
    assert found("121 Mary Street, Creemore") == ({"121 Mary Street": "creemore"} if "creemore" in places.TOWN else {"121 Mary Street": None})


def test_place_of_a_community():
    page = '<h2>Our site</h2><script>var at = {lat: 43.8512345, lng: -79.0212345};</script>'
    of = lambda page="", parts=(), **kw: cp.place(TOWNS, "Oak Ajax", "https://x.ca/oak", "", page, list(parts), **kw)
    assert of(page) == ["ajax", "43.85123, -79.02123"] and of(page, elsewhere={(43.85123, -79.02123)}) == ["ajax", ""]      # a map of the office
    assert of(page.replace("Our site", "Visit our sales centre")) == ["ajax", ""]
    assert of(parts=["282 Monarch Avenue"]) == ["ajax", "282 Monarch Avenue"]
    assert of(parts=["282 Monarch Avenue", "284 Monarch Avenue", "286 Monarch Avenue"]) == ["ajax", ""]      # a list of lots
    assert of(parts=["204 Flavelle Way, Whitby"]) == ["whitby", "204 Flavelle Way"]                          # an address says its own town
    assert cp.place(TOWNS, "Oak", "https://x.ca/oak", "", page, []) is None
    assert cp.pins('<iframe src="https://www.google.com/maps/embed?pb=!1m18!2d-79.0212345!3d43.8512345!2m3"></iframe>') == {(43.85123, -79.02123)}
    embed = '<iframe src="https://www.google.com/maps/embed?pb=!1m18!1m12!1m3!1d%s!2d-79.7949205!3d43.7000247!2m3"></iframe>'
    assert cp.pins(embed % "2916.4") and not cp.pins(embed % "65268.92")            # zoomed out to the whole town
    assert not cp.pins('<a href="/search?property_type=7&listing_type=&lat=42.9501751&lng=-81.1703658&upper_lat=43">Homes for sale</a>')


def test_a_pin_must_be_near_its_town_and_not_at_the_office(monkeypatch):
    asked = []
    monkeypatch.setattr(places, "locate", lambda addr, city, centres: asked.append(city) or [43.8501, -79.0201, "address"])
    at = lambda spot, offices=(): places.locate_pin(spot, "ajax", [(43.85, -79.02)], offices)
    assert at("43.851, -79.021") == [43.851, -79.021, "pin"] and at("43.4, -80.4") is None
    assert at("43.851, -79.021", {("5 Main St", "")}) is None and asked == ["ajax"]
    assert at("43.87, -79.021", {("5 Main St", "Ajax")}) == [43.87, -79.021, "pin"]


def test_community_rows():
    saved = {places.place_key("282 Monarch Avenue", "ajax"): ["2026-12-27", 43.85, -79.04, "address"], places.place_key("43.4, -80.4", "ajax"): ["2026-12-27"]}
    row = lambda *page: pages.community("Oak", "https://x.ca/oak", "B1", list(page), saved)
    got = row("2026-12-27", "h", "ajax", "282 Monarch Avenue")
    assert got[2:4] == ["Ajax", "282 Monarch Avenue"] and got[9]["at"] == [43.85, -79.04, "address"] and got[9]["h"]
    assert row("2026-12-27", "h", "ajax", "43.4, -80.4")[2:4] == ["", ""]                             # its map is somewhere else
    assert row("2026-12-27", "h", "niagara-on-the-lake", "")[2] == "Niagara-on-the-Lake" and row()[2] == "" and "h" not in row()[9]
    good = {"id": "B1", "k": "b", "n": "Acme Homes", "st": "Licensed", "r": 4, "h": 500}
    detail = {"sb": {"basis": "o", "h": 500, "cc": 0, "mi": 1, "ma": 0}}
    verdict = lambda b=good, d=detail: pages.verdict(got, pages.checks(got, b, d, "2026-12-21"))[0]
    assert verdict() == "info" and verdict({**good, "st": "Expired"}) == "bad" and verdict(d={**detail, "wn": [[1, "Conditions on licence"]]}) == "warn"


def test_a_community_listed_under_another_name_is_not_added_twice():
    spots = {"https://x.ca/rose": "282 Monarch Avenue", "https://x.ca/muse": "461 Green Road", "https://x.ca/elm": "9 Elm Street"}
    saved = {places.place_key(a, "ajax"): ["2026-12-27", 43.8425, -79.0250 - i / 100, "address"] for i, a in enumerate(spots.values())}
    saved[places.place_key("212 Bayly St W", "Ajax")] = ["2026-12-27", 43.8427, -79.0250, "address"]
    rows = [_project("Rose Hill", "212 Bayly St W", "Ajax", "Pending"), _project("MUSE Condos", "461 Green Rd.", "Ajax", "Completed", bid="B2")]
    kinds_ = {"pages": {link: ["2026-12-27", "", "ajax", spot] for link, spot in spots.items()}}
    pages.add_facts(rows, ["a", "b"], [], {}, saved, [("The Roses", "https://x.ca/rose", "B1", ["B1", "B2"]), ("Muse", "https://x.ca/muse", "B1", ["B1", "B2"]),
                                                      ("Elm Park", "https://x.ca/elm", "B1", ["B1", "B2"])], "2026-12-21", types=kinds_)
    assert {p[0]: p[9].get("u") for p in rows} == {"Rose Hill": "https://x.ca/rose", "MUSE Condos": "https://x.ca/muse", "Elm Park": "https://x.ca/elm"}


def test_distance_to_the_nearest_tracks():
    track = lambda kind, lon, use="Freight", status="Operational": {"attributes": {"TRACKCLASS": kind, "USETYPE": use, "STATUS": status, "OPERATOENA": "CN"},
                                                                    "geometry": {"paths": [[[lon, 43.80], [lon, 43.90]]]}}
    at = (43.85, -79.0)
    got = near.tracks(at, [track("Main", -79.005), track("Main", -79.002), track("Main", -79.0001, "Tourist"), track("Yard", -79.0, status="Discontinued"), track("Spur", -79.02)])
    assert got == {"main": [160, "CN"], "other": [10, "CN"]}
    assert near.to_line(at, [[-79.0, 43.86], [-79.0, 43.87]]) == pytest.approx(1112, abs=1)            # past the end of the line
    assert near.far(14) == "about 10 m" and near.far(168) == "about 150 m" and near.far(990) == "about 1.0 km" and near.far(3) == "about 10 m"


def test_toronto_grid_to_latitude_and_longitude():
    lat, lon = near.degrees(314300, 4834900)                                                         # City Hall is about here
    assert near.metres((lat, lon), (43.6534, -79.3841)) < 600


def test_other_developments_count_each_site_once():
    row = lambda number, homes, status="Active": {"Pipeline Status": status, "Application Number": number, "Address": f"{homes} X BAY ST   ", "Proposed Residential Units": homes}
    spots = {"1 OZ": (314300, 4834900), "1 SA": (314310, 4834900), "2 OZ": (314600, 4834900), "3 OZ": (314650, 4835000), "4 OZ": (314600, 4835100)}
    sites = near.developments([row("1 SA", 300), row("1  OZ", 310, "Under Review"), row("2 OZ", 200), row("3 OZ", 0), row("4 OZ", 90, "Built"), row("9 OZ", 50)], spots)
    assert [s[2:] for s in sites] == [("310 Bay St", 310, 0), ("200 Bay St", 200, 1)]
    here = near.degrees(314300, 4834900)
    assert near.around(here, sites) == [1, 200, [["200 Bay St", 200, 1]]]                             # the first is this site


def test_nearby_failures_keep_the_last_copy(tmp_path, monkeypatch, capsys):
    def down(*a, **k): raise OSError("down")
    monkeypatch.setattr(near.urllib.request, "urlopen", down)
    monkeypatch.setattr(near.to, "rows", down)
    monkeypatch.setattr(near.time, "sleep", lambda s: None)
    monkeypatch.setattr(near.pp, "OUT", str(tmp_path / "places.json"))
    monkeypatch.setattr(near, "OUT", str(tmp_path / "near.json"))
    (tmp_path / "places.json").write_text(json.dumps({"1 a st|toronto": ["2026-12-01", 43.7, -79.4, "address"], "b st|toronto": ["2026-12-01", 43.8, -79.4, "street"], "2 c st|ajax": ["2026-12-01", 43.85, -79.02, "pin"]}))
    had = {"fetched": "2025-01-01", "rail": {"43.7, -79.4": ["2025-01-01", {"main": [100, "CN"]}], "1, 1": ["2025-01-01", {}]}, "toronto": {"43.7, -79.4": [1, 5, []], "1, 1": [0, 0, []]}}
    (tmp_path / "near.json").write_text(json.dumps(had))
    assert near.main() == 0 and capsys.readouterr().out.count("::warning::") == 2
    got = json.loads((tmp_path / "near.json").read_text())
    assert got["rail"] == {"43.7, -79.4": ["2025-01-01", {"main": [100, "CN"]}]} and got["toronto"] == {"43.7, -79.4": [1, 5, []]}


def test_nearby_section():
    row = _project("Oak Towers")
    data = {"checked": "2026-12-27", "stations": [["Pape", "Line 2 subway", "o", 43.68, -79.345], ["Oak", "Ontario Line subway", "c", 43.684, -79.345], ["Elm", "Ontario Line subway", "c", 43.685, -79.345],
                                                  ["Park Lawn", "GO train", "h", 43.6841, -79.345]],
            "rail": {"43.683, -79.345": ["2026-12-27", {"main": [70, "Canadian National"], "yard": [900, "Unknown"]}]}, "toronto": {"43.683, -79.345": [2, 900, [["5 A St", 800, 1], ["6 A St", 100, 0]]]}}
    row[9] = {"at": [43.683, -79.345, "address"]}
    got, sources = pages.nearby(row, data)
    text = dict(got)
    assert "about 70 m away (Canadian National)" in text["Railway"] and "vibration" in text["Railway"] and "freight yard about 900 m away. " in text["Railway"]
    assert "Pape (Line 2 subway), about 350 m away" in text["Stations open now"]
    assert "Oak (Ontario Line subway), about 100 m away: being built" in text["Stations not open yet"] and "on hold" in text["Stations not open yet"] and "Elm" not in text["Stations not open yet"]
    assert "2 other housing developments 150 to 500 m away are approved or under review but not finished, with 900 homes in all" in text["Other developments"] and "5 A St (800 homes, approved)" in text["Other developments"]
    assert "Metrolinx" in sources and "Ottawa" not in sources
    data["rail"]["43.683, -79.345"][1] = {"yard": [200, "GO Transit – Metrolinx"], "other": [60, ""]}
    data["toronto"]["43.683, -79.345"] = [1, 7, [["5 A St", 7, 1]]]
    text = dict(pages.nearby(row, data)[0])
    assert "yard for passenger trains" in text["Railway"] and "guidelines" not in text["Railway"] and "smaller track is about 60 m away, so" in text["Railway"]
    assert text["Other developments"] == "One other housing development 150 to 500 m away isn't finished: 5 A St (7 homes, approved)."
    row[9] = {"at": [43.683, -79.345, "street"]}
    assert pages.nearby(row, data) == ([], "")                                                       # not exact enough to say
    row[9] = {"at": [42.3, -83.0, "address"]}
    assert pages.nearby(row, data) == ([], "")                                                       # no list of stations there, and not checked for tracks


def test_station_list():
    with open(near.STATIONS, encoding="utf-8") as f:
        data = json.load(f)
    rows = data["stations"]
    assert len(rows) > 300 and all(len(r) == 5 and r[0] and r[2] in "ocph" and 41 < r[3] < 47 and -84 < r[4] < -74 for r in rows)
    state = {(r[0], r[1]): r[2] for r in rows}
    assert state["Ajax", "GO train"] == state["Mount Dennis", "Line 5 Eglinton"] == "o" and state["Park Lawn", "GO train"] == "h" and state["Bowmanville", "GO train"] == "c"
    assert set(pages.STATES) == {r[2] for r in rows} - {"o"}


# ---- facts about towns ----
def _return(code, name, tax, value, bills, homes, tier="LT"):
    return [{"SLC": slc, "TIER_CODE": tier, "SGC_CODE": code, "MUNICIPALITY_DESC": name, "AMOUNT": str(v)}
            for slc, v in zip(("slc.26A.L0010.C01.03", "slc.26A.L0010.C01.18", "slc.26A.L9110.C01.03", "slc.02X.L0040.C01.01", "slc.02X.L0020.C01.02"), (tax, value, bills, homes, "A Person"))]


def test_tax_rate_and_bill_from_the_latest_return():
    now = tf.returns(_return("18005", "Ajax T", 1300, 100000, 6e6, 1000) + _return("18000", "Durham R", 9, 9, 9, 9, tier="UT") + _return("34021", "St Thomas C", 0, 0, 0, 0))
    last = tf.returns(_return("18005", "Ajax T", 1200, 100000, 5e6, 1000) + _return("34021", "St Thomas C", 1700, 100000, 3e6, 0) + _return("14028", "Trent Hills M", 1600, 100000, 4e6, 1000))
    assert "18000" not in now and "Person" not in json.dumps([now, last])
    got = tf.taxes({2025: now, 2024: last, 2020: tf.returns(_return("18005", "Ajax T", 1000, 100000, 1, 1))})
    assert got["18005"] == {"n": "Ajax", "tax": [2025, 1.3, 6000], "was": 1.0}
    assert got["34021"] == {"n": "St. Thomas", "tax": [2024, 1.7, 0]}           # nothing usable for 2025, and no number of homes
    assert got["14045"]["n"] == "Trent Hills"
    assert tf.yearly(2025, 1.3, 1.0) == 5.4


def test_towns_are_compared_within_the_same_year():
    years = {2025: tf.returns(_return("01001", "A C", 1000, 100000, 4e6, 1000) + _return("01002", "B C", 1400, 100000, 5e6, 1000) + _return("01003", "Tiny Tp", 4000, 100000, 9e6, 1000)),
             2024: tf.returns(_return("01001", "A C", 900, 100000, 3e6, 1000) + _return("01004", "Late C", 1000, 100000, 3.5e6, 1000))}
    people = {"01001": [2025, 50000, 1], "01002": [2025, 50000, 1], "01003": [2025, 500, 1], "01004": [2025, 50000, 1]}
    facts = tf.taxes(years)
    for code, t in facts.items():
        t.update(pop=people[code], was=0.8, home=[90000, 20])
    middle = tf.compare(facts, years, people)
    assert middle["tax"]["2025"][:2] == [1.2, 4500] and middle["of"] == 3
    assert facts["01002"]["tax"][3:] == [50, 50] and facts["01003"]["tax"][3:] == [100, 100]
    assert facts["01004"]["tax"] == [2024, 1.0, 3500, 50, 50]                   # against A's 2024 return, not its 2025 one


def test_police_forces_of_towns():
    row = lambda geo, v: {"REF_DATE": "2025", "GEO": geo, "Statistics": "Crime severity index", "VALUE": v}
    year, towns, forces, ontario = tf.crime([row("Ontario [35]", "57.17"), row("Hamilton, Ontario, municipal [1]", "62"), row("Northumberland (Hamilton), Ontario, Ontario Provincial Police, municipal [2]", "25"),
                                             row("Northumberland (Alnwick/Haldimand), Ontario, Ontario Provincial Police, municipal [3]", "22"), row("Haldimand County, Ontario, Ontario Provincial Police, municipal [4]", "36"),
                                             row("Durham Region (Oshawa/Whitby/Ajax), Ontario, municipal [5]", "43"), row("Lanark County (Perth), Ontario, Ontario Provincial Police, municipal [6]", "64"),
                                             row("Perth, Ontario, Ontario Provincial Police, municipal [7]", "18"), row("Guelph, Ontario, municipal [8]", "58"), row("Wellington County, Ontario, Ontario Provincial Police, municipal [9]", "28"),
                                             row("Peel Region (Mississauga/Brampton), Ontario, municipal [10]", "59"), row("Caledon, Ontario, Ontario Provincial Police, municipal [11]", "39")])
    names = {"25005": "Hamilton", "14019": "Hamilton Township", "28018": "Haldimand", "18005": "Ajax", "09021": "Perth", "31030": "Perth East", "23008": "Guelph", "23025": "Centre Wellington",
             "21005": "Mississauga", "21024": "Caledon", "44065": "Lake of Bays"}
    facts = {code: {"n": n, "pop": [2025, 20000, 1]} for code, n in names.items()}
    tf.add_crime(facts, year, towns, forces)
    assert ontario == 57 and {t["n"]: t.get("crime", [0, 0, 0])[1:] for t in facts.values()} == {
        "Hamilton": [62, ""], "Hamilton Township": [25, ""], "Haldimand": [36, ""], "Ajax": [43, "Durham Region"], "Perth": [64, ""], "Perth East": [18, "Perth County"], "Guelph": [58, ""],
        "Centre Wellington": [28, "Wellington County"], "Mississauga": [59, "Peel Region"], "Caledon": [39, ""], "Lake of Bays": [0, 0]}


def _towns():
    with open(os.path.join(tf.ROOT, "town_facts.json"), encoding="utf-8") as f:
        towns = json.load(f)
    return {**towns, "by": tf.codes(towns["towns"])}


@pytest.mark.parametrize("city, town", [("Ajax", "Ajax"), ("North York", "Toronto"), ("Bowmanville", "Clarington"), ("Kemptville", "North Grenville"), ("St Thomas", "St. Thomas"), ("St. Catharines", "St. Catharines"),
                                        ("Paris", "Brant"), ("Picton", "Prince Edward County"), ("Hamilton", "Hamilton"), ("Baltimore", "Hamilton Township"), ("Sudbury", "Greater Sudbury"),
                                        ("Niagara-On-The-Lake", "Niagara-on-the-Lake"), ("Blue Mountains", "The Blue Mountains"), ("Thornhill", ""), ("Durham", ""), ("", "")])
def test_town_of_a_project(city, town):
    towns = _towns()
    assert towns["towns"].get(tf.code_of(city, towns["by"]), {}).get("n", "") == town


def test_town_facts_look_right():
    towns = _towns()
    rates = [t["tax"][1] for t in towns["towns"].values()]
    assert len(rates) > 380 and 0.3 < min(rates) and max(rates) < 5
    assert set(towns["middle"]["tax"]) == {str(t["tax"][0]) for t in towns["towns"].values()}
    assert 0.5 < towns["towns"]["20005"]["tax"][1] < 1.5 and towns["towns"]["20005"]["pop"][1] > 3e6
    assert "@" not in json.dumps(towns)                                         # the returns also name municipal staff


def test_about_the_town():
    towns = {"towns": {"18005": {"n": "Ajax", "tax": [2025, 1.34, 6191, 41, 90], "was": 1.07, "pop": [2025, 141111, 131297], "home": [119000, 29], "crime": [2025, 43, "Durham Region"]},
                       "20005": {"n": "Toronto", "tax": [2023, 0.68, 0, 2, 0], "home": [0, 0]}},
             "middle": {"tax": {"2025": [1.4, 4382, 3.4], "2023": [1.27, 3938, 2.5]}, "home": [92000, 15]}, "ontario": {"pop": [2025, 110, 100], "crime": [2025, 57]}}
    towns["by"] = tf.codes(towns["towns"])
    got, code = pages.about_town(_project("Oak", city="Ajax", st="Pending"), towns)
    text = dict(got)
    assert code == "18005" and "1.34% of a home's assessed value in 2025, about the middle" in text["Property tax"] and "$6,191 a home, condos and apartments included: among the highest" in text["Property tax"]
    assert "about $10,700 a year on an $800,000 home" in text["Tax on a new home"] and "Extra tax when you buy" not in text
    assert "About 141,000 people in July 2025, up 7% in five years (Ontario: up 10%)" in text["Growth, income and commute"] and "not just Ajax" in text["Police-reported crime"]
    text = dict(pages.about_town(_project("Elm", city="Etobicoke", st="Pending"), towns)[0])
    assert "2023 is the last year Toronto has reported" in text["Property tax"] and "average bill" not in text["Property tax"] and "Extra tax when you buy" in text and "Growth, income and commute" not in text
    assert "Tax on a new home" not in dict(pages.about_town(_project("Old", city="Ajax", st="Completed"), towns)[0])
    assert pages.about_town(_project("Fir", city="Thornhill"), towns) == ([], "") == pages.about_town(_project("Fir", city="Ajax"), None)


def test_the_page_that_compares_towns():
    towns = _towns()
    page = pages.towns_html(towns, {"18005": ["Ajax", "Ajax"], "18017": ["Bowmanville"]})
    assert page.count("<tr id=") >= 150 and page.count("<th scope=\"col\"") == 10
    ajax, clarington = (re.search(rf'<tr id="t{c}">.*?</tr>', page)[0] for c in ("18005", "18017"))
    assert ajax.count("<td") == clarington.count("<td") == 9 and '<a href="../#/condos/ajax">2</a>' in ajax and "<a" not in clarington       # a search for Clarington wouldn't find it


def test_town_facts_failures_keep_the_last_copy(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tf, "ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["town_facts.py"])
    kept = {"checked": "2026-01-01", "towns": {"18005": {"n": "Ajax", "tax": [2025, 1.3, 6000], "was": 1.0}}}
    (tmp_path / "town_facts.json").write_text(json.dumps(kept))

    def down(today, base):
        assert base == {"18005": 1.0}
        raise OSError("down")
    monkeypatch.setattr(tf, "gather", down)
    tf.main()
    assert "WARNING" in capsys.readouterr().out and json.loads((tmp_path / "town_facts.json").read_text()) == kept
    monkeypatch.setattr(tf, "gather", lambda today, base: ({}, {}, {}))         # an answer with next to nothing in it
    tf.main()
    assert "WARNING" in capsys.readouterr().out and json.loads((tmp_path / "town_facts.json").read_text()) == kept
