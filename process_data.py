#!/usr/bin/env python3
"""Turn the raw HCRA Ontario Builder Directory cache into the static site's data files.

Outputs (all under docs/data/):
  index.json       meta + one compact row per licensed builder and related-company group (loaded first)
  index-more.json  the same rows for every other builder (expired, revoked, ...), loaded in the background
  d/NN.json        64 detail shards (contact, licence, convictions, notices, people, ...), lazy-loaded
  p/NN.json        64 people shards: each shared or convicted person's builders and convictions
  recent.json      HCRA's recent regulatory actions feed + observed licence-status changes
  projects.json    every condo project HCRA lists, with its builder ("who built my condo?")
  insights.json    province-wide figures for the Insights page
  feed.xml         Atom feed of HCRA actions and serious licence-status changes

History it keeps (repo root, appended only when something changes):
  rating_history.json  each builder's rating, warranty figures and warning flags over time
  condo_history.json   each condo project's status over time
It also reads yearly.json (homes and claims by calendar year, kept by scrape.py).

Before writing anything it compares the new figures with the last build and stops with an
error if the data looks broken (see sanity_problems); pass --force to override.

The rating is this project's own calculation, NOT an HCRA rating. It is a statistical model of the
warranty record plus a small allowance for years in business (rating_model.py), and peer_ranks turns it into a
second score against similar builders. Shown next to them, never in them: licence and money problems as a warning
level (warnings_for), Tarion's Homeowners' Choice Awards as a badge (awards.json, edited by hand) and Toronto
building orders and permits on condo projects (toronto_orders.py), reported trouble at projects (project_reports.py) and
project locations (project_places.py). project_pages.py turns the result into the plain pages under docs/project and docs/builder.
"""

import argparse
import bisect
import json
import math
import os
import re
import statistics
import sys
import urllib.parse
from datetime import date, datetime, timezone

import builder_pages as bp
import rating_model as rm
import project_pages
import toronto_orders as to
import town_facts

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(ROOT, "docs", "data")
SHARDS = 64
LEGACY_FETCH_DATE = "2024-01-28"

UMBRELLA = "NULL/UMBRELLA"
TARION_CONVICTION = "NULL/TarionConviction"

# ---- rating parameters (documented on the site) -------------------------------------------
MIN_OWN_HOMES = 25          # below this, prefer the related-group record when it is larger
AVERAGE_TRIM = 0.001        # share of homes, with the worst records, left out of the displayed Ontario average
RECENT_YEARS = 10
OWED_BIG = 25000            # owed to Tarion at/above this AND ...
OWED_BIG_PER_HOME = 50      # ... at least this per home on record is a serious warning

# HCRA labels its home counts "under warranty", but its yearly figures (api/builderProperties) show
# they are the homes delivered in the current calendar year and the 10 before it, and that claims
# and conciliations are counted over the same years. The oldest year drops out every January.
HOMES_WINDOW_YEARS = 10

# "Similar builders" for the percentile shown beside a rating: same kind, home type and size band.
PEER_BANDS = ((50, 200), (200, 1000), (1000, None))   # homes; smaller records say too little to rank
PEER_TYPE_SHARE = 0.9       # this share of one home type makes a builder "mostly" that type
PEER_MIN = 30               # with fewer peers than this, compare across home types instead

FLAG_CONVICTED = 1
FLAG_CHARGED = 2
FLAG_CONDITIONS = 4
FLAG_NOP = 8
FLAG_INSOLVENT = 16
FLAG_OWES = 32
FLAG_CONDO_CANCELLED = 64
FLAG_BARRED = 128
# People warnings (see link_people).
FLAG_LINKED = 256           # shares a principal/director/officer with a builder that has a serious record
FLAG_PERSON_CONVICTED = 512  # one of its principals/directors/officers has a personal conviction
FLAG_PHOENIX = 1024         # first licensed after a builder sharing its people had a serious record

SITE_URL = "https://brianhuang822.github.io/hcraontarioViewer/"
CONTROL_ROLES = ("Principal", "Director", "Officer")   # sales contacts are not linked
# Why another builder counts as a "serious record" for people links, most serious first.
LINK_REASONS = {
    "revoked": "licence revoked",
    "refused": "licence refused",
    "suspended": "licence suspended",
    "unlicensed": "convicted of building without a licence",
    "convicted": "convicted under the warranty/licensing acts",
    "insolvency": "insolvency proceeding",
    "nop": "HCRA proposal to refuse/revoke/suspend",
    "owes": "owes Tarion for claims it paid",
}
LINK_FLAG_REASONS = ("revoked", "refused", "suspended", "unlicensed", "convicted", "insolvency")
LINK_OWED_MIN = 10000       # small Tarion balances are not treated as a serious record for links
LINK_SHOW_MAX = 40          # linked builders listed per profile (the total is always given)
PERSON_BUILDERS_MAX = 150   # builders listed per person
SERIOUS_STATUS_RE = re.compile(r"Revoked|Refused|Suspended|NOP|Condition|Appeal|Cancelled")
BARRED_STATUSES = ("Revoked", "Refused", "Suspended")

# ---- history --------------------------------------------------------------------------------
RATING_HISTORY = "rating_history.json"
YEARLY = "yearly.json"
OLDER = "older_years.json"             # 2014-2015 figures HCRA no longer shows (tools/recover_older_years.py)
TORONTO_ORDERS = "toronto_orders.json"  # building orders and permits at new buildings (toronto_orders.py)
REPORTS = "project_reports.json"        # reported trouble at pre-construction projects (project_reports.py)
PLACES = "project_places.json"          # where active projects are (project_places.py)
NEARBY = "project_nearby.json"          # tracks and other developments near active projects (project_nearby.py)
LINKS = "link_check.json"              # links that don't work (link_check.py)
TOWNS = "town_facts.json"               # property tax, growth and other facts about towns (town_facts.py)
STATIONS = "transit_stations.json"      # stations, open or not yet, kept by hand (tools/transit_stations.py)
HOME_TYPES = "project_types.json"       # what the homes are: apartments, townhouses, ... (project_types.py)
BUILDER_PAGES = "builder_pages.json"   # the page on each builder's site that lists its homes (builder_pages.py)
RATING_METHOD_SINCE = "2026-12-21"   # ratings saved in the history before this used an older method
RATING_METHOD = 5                    # raise when the score's meaning changes, so watchlists can say so
CONDO_HISTORY = "condo_history.json"
RATING_MOVE_MIN = 0.25      # a rating move this big is recorded even if the inputs didn't change
CONDO_UNCHANGED_YEARS = 2   # pending/in-progress projects unchanged this long are pointed out
MOVERS_MIN_HOMES = 50       # Insights "biggest moves": own record of at least this many homes, then and now
MOVERS_MIN_DELTA = 0.5
MOVERS_YEARS = 2             # ... comparing today with the end of the calendar year this many years back
CONFIDENCE_WIDTHS = (1.5, 2.5)   # likely range at most this wide: high, medium confidence (else low)
CONFIDENCE_HOMES = 100           # fewer homes than this (with related companies): medium confidence at most

# ---- sanity checks before publishing ------------------------------------------------------------
# A build is refused when a figure falls this far below the last published build: that is
# far more likely to be a failed fetch or an API change than a real shift in a week.
SANITY_MIN_RATIO = {"total": 0.9, "licensed": 0.8, "popHomes": 0.7, "projects": 0.8, "persons": 0.8}
SANITY_MIN_RATED_SHARE = 0.5     # of licensed builders, once there are enough to judge
SANITY_RATED_SHARE_DROP = 0.15   # max fall in the rated share vs the last build

# Licence and money warnings are shown next to the score and never change it. As a set they didn't improve its
# forecast of warranty problems, but some come before a lost licence or insolvency (tools/check_signals.py).
WARN_SOME, WARN_SERIOUS = 1, 2
BARRED_WARNINGS = {"Revoked": "Licence revoked", "Suspended": "Licence suspended", "Refused": "Licence refused",
                   TARION_CONVICTION: "Charged or convicted while unlicensed"}
AWARDS = "awards.json"


# ---- helpers --------------------------------------------------------------------------------
def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def norm_keys(d):
    """The API renamed fields between 2024 and 2026 ("Umbrella ID" -> "Umbrella_ID",
    "VB_NAME" -> "VB_Name", ...). Canonical form: spaces -> underscores, upper case."""
    if not isinstance(d, dict):
        return {}
    return {str(k).strip().replace(" ", "_").upper(): v for k, v in d.items()}


def norm_list(v):
    return [norm_keys(x) for x in v] if isinstance(v, list) else []


def num(v):
    if v is None:
        return 0.0
    try:
        f = float(str(v).replace(",", "").replace("$", "").strip() or 0)
    except ValueError:
        return 0.0
    return f if math.isfinite(f) and f > 0 else 0.0


def count(v):
    return int(round(num(v)))


def text(v):
    if v is None:
        return ""
    s = str(v).strip()
    return "" if s.upper() in ("NULL", "NONE", "N/A") else s


_DATE_PATTERNS = [
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})"), "ymd"),
    (re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})"), "mdy"),
]


def iso_date(v):
    s = text(v)
    if not s:
        return ""
    for rx, kind in _DATE_PATTERNS:
        m = rx.match(s)
        if m:
            if kind == "ymd":
                y, mo, d = m.groups()
            else:
                mo, d, y = m.groups()
            if int(y) >= 9000:     # HCRA's placeholder for "never", e.g. first licensed 9999-12-30
                return ""
            try:
                return date(int(y), int(mo), int(d)).isoformat()
            except ValueError:
                return ""
    return ""


def clean_city(v):
    s = text(v)
    # The province suffix needs a separator: "London" must not lose its "on".
    s = re.sub(r"(?:,\s*|\s+)(ON|ONT|Ontario)\.?$", "", s, flags=re.I).strip(" ,")
    if s and (s.isupper() or s.islower()):
        s = " ".join(w.capitalize() if not re.match(r"^(of|the|and)$", w, re.I) or i == 0 else w.lower()
                     for i, w in enumerate(re.split(r"\s+", s.lower())))
        s = "-".join(p[:1].upper() + p[1:] for p in s.split("-"))
    return s


def clean_url(v):
    s = text(v)
    if not s or " " in s or "." not in s:
        return ""
    if not re.match(r"^https?://", s, re.I):
        s = "https://" + s
    return s if re.match(r"^https?://[^\s<>\"'@/]+(/[^\s<>\"']*)?$", s, re.I) else ""        # no e-mail addresses


def mend(url, checked):
    """(address to link to, "") for a link, or ("", "down" or "sold") if it doesn't work. checked: link_check.json."""
    _, state, _, better = checked.get(url) or ("", "", 0, "")
    return ("", state) if state else (better or url, "")


def shard_of(key):
    """Must match shardOf() in docs/app.js."""
    h = 0
    for ch in key:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return h % SHARDS


def business_since(rows):
    """{id: (first licence date, True if it's a related company's)} from [(id, group id, kind, first date)]: the
    earliest first licence among a builder and its related companies. HCRA has 1900 where the date is unknown."""
    ok = [(i, uid, kind, d) for i, uid, kind, d in rows if d and d >= "1950"]
    group = {}
    for _, uid, kind, d in ok:
        if uid and kind == "b":
            group[uid] = min(group.get(uid, d), d)
    own = {i: d for i, _, _, d in ok}
    out = {}
    for i, uid, kind, _ in rows:
        dates = [d for d in (own.get(i), group.get(i if kind == "u" else uid)) if d]
        if dates:
            out[i] = (min(dates), min(dates) != own.get(i))
    return out


def years_ago(iso, today):
    if not iso:
        return None
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return None
    return (today - d).days / 365.25


# ---- extraction -------------------------------------------------------------------------------
def summary_stats(s):
    """Warranty statistics from a builderSummary / umbrellaSummary row (normalised keys)."""
    owed = num(s.get("TOTAL_OUTSTANDING_AMOUNT")) or num(s.get("OUTSTANDINGAMT"))
    tab = num(s.get("TAB")) or num(s.get("OUTSTANDINGAMTTAB"))
    breach = num(s.get("BREACH"))
    return {
        "h": count(s.get("SUMM_TOTAL")),
        "fh": count(s.get("SUMM_FREEHOLD")),
        "co": count(s.get("SUMM_CONDO")),
        "cc": count(s.get("SUMM_CC")),
        "mi": count(s.get("SUMM_MINOR")),
        "ma": count(s.get("SUMM_MAJOR")),
        "mia": round(num(s.get("SUMM_MINOR_AMT")), 2),
        "maa": round(num(s.get("SUMM_MAJOR_AMT")), 2),
        "tca": round(num(s.get("SUMM_TOTAL_CLAIMS")), 2),
        "owed": round(max(owed, tab + breach), 2),
        "tab": round(tab, 2),
        "breach": round(breach, 2),
    }


def mend_debt(group, companies):
    """HCRA's total for what a group of companies owes Tarion can be far too high: $7.5 billion for one that had $80 million in
    claims (December 2026). Two in three totals are exactly the sum of the companies' own debts, so where one is higher it's
    replaced by that sum. The exception is a group with claims that its listed companies don't have, as long as the total is in
    line with them. HCRA's figure is kept in "hcra"."""
    total = lambda k: round(sum(c[k] for c in companies), 2)
    if not group or not 0 < total("owed") < group["owed"] - 1:
        return
    if group["tca"] > total("tca") + 1 and group["owed"] <= 1.5 * group["tca"]:
        return
    group["hcra"] = group["owed"]
    group.update({k: total(k) for k in ("owed", "tab", "breach")})


def is_convicted(disposition):
    d = (disposition or "").lower()
    return "convict" in d or "suspended sentence" in d or d.startswith("fine")


def extract_charges(rows):
    out = []
    seen = set()
    for c in rows:
        key = (text(c.get("CHARGE_ID")), text(c.get("CHARGE_TYPE")), text(c.get("CHARGE_DATE")))
        if key in seen:
            continue
        seen.add(key)
        disp = text(c.get("DISPOSITION_TYPE"))
        withdrawn = "withdrawn" in disp.lower() or "stayed" in disp.lower() or "dismiss" in disp.lower()
        out.append({
            "t": text(c.get("CHARGE_TYPE")),
            "cd": iso_date(c.get("CHARGE_DATE")),
            "dd": iso_date(c.get("DISPOSITION_DATE")),
            "dt": disp,
            "fine": round(num(c.get("TOTAL_FINE_AMOUNT")) or num(c.get("THE_FINE_")), 2),
            "s": "convicted" if is_convicted(disp) else "withdrawn" if withdrawn else "charged",
        })
    out.sort(key=lambda x: x["dd"] or x["cd"], reverse=True)
    return out


def extract_nops(rows):
    out = []
    for n in rows:
        if text(n.get("SHOW_ON_OBD_FLAG")).lower() == "false":
            continue
        url = text(n.get("SHAREPOINT_URL"))
        out.append({
            "d": iso_date(n.get("DATE_ISSUED")) or iso_date(n.get("CREATED_ON_DATE")),
            "a": text(n.get("LICENCE_ACTION")) or text(n.get("ACTION_VALUE")),
            "h": text(n.get("OBD_HEADER_VALUE")),
            "b": text(n.get("PROFILE_BANNER")),
            "doc": text(n.get("DOCUMENT_NAME")),
            "url": url if url.startswith("https://") else "",
        })
    out.sort(key=lambda x: x["d"], reverse=True)
    return out


def extract_conditions(rows):
    out = [{"d": iso_date(c.get("HCRA_EFFECTIVEDATE")), "t": text(c.get("HCRA_DESCRIPTION"))} for c in rows]
    return [c for c in out if c["t"]]


def extract_insolvency(rows):
    out = []
    for r in rows:
        url = text(r.get("DOC_SHAREPOINT_URL"))
        out.append({
            "type": text(r.get("INSOLVENCY_PROCEEDING_TYPE")),
            "firm": text(r.get("INSOLVENCY_FIRM")),
            "d": iso_date(r.get("DECISION_DATE")) or iso_date(r.get("DATE_HCRA_INFORMED")),
            "end": iso_date(r.get("INSOLVENCY_DISSOLVED_DATE")),
            "proj": text(r.get("PROJECT_NAMES")),
            "url": url if url.startswith("https://") else "",
        })
    return out


def extract_condos(rows):
    out = []
    for p in rows:
        out.append({
            "n": text(p.get("CONDO_PROJECT_NAME")),
            "st": text(p.get("PROJECT_STATUS")),
            "loc": clean_city(p.get("LOCATION")),
            "addr": text(p.get("ADDRESS")),
            "u": count(p.get("#_OF_UNITS")),
            "term": count(p.get("#_OF_TERMINATIONS")),
            "why": text(p.get("HCRA_CANCELLATIONREASON")).replace(";", "; "),
            "d": iso_date(p.get("LAST_STATUS_UPDATE")),
        })
    out.sort(key=lambda x: x["d"], reverse=True)
    return out


def extract_people(rows):
    """Active principals, directors and officers: {person id: {"n": name, "r": set(roles)}}.

    Person IDs are HCRA's own (TOUNIQUENUMBER), so links never rely on name matching.
    Contact details are deliberately not kept.
    """
    people = {}
    for p in rows:
        role = text(p.get("RELATIONSHIP_TYPE"))
        pid = text(p.get("TOUNIQUENUMBER"))
        status = text(p.get("STATUS"))
        if role not in CONTROL_ROLES or not pid.isdigit() or (status and status != "Active"):
            continue
        e = people.setdefault(pid, {"n": text(p.get("TO")), "r": set()})
        e["r"].add(role)
    return people


def link_reasons(status, kind, charges, insolvency, owed):
    """Codes from LINK_REASONS that make a builder a 'serious record' for people links."""
    out = []
    for st in ("Revoked", "Refused", "Suspended"):
        if status == st:
            out.append(st.lower())
    convicted = any(c["s"] == "convicted" for c in charges)
    if kind == "x" and convicted:
        out.append("unlicensed")
    elif convicted:
        out.append("convicted")
    if insolvency:
        out.append("insolvency")
    if "NOP" in status or "Under Appeal" in status:
        out.append("nop")
    if owed >= LINK_OWED_MIN:
        out.append("owes")
    return out


def role_rank(roles):
    return min(CONTROL_ROLES.index(r) for r in roles) if roles else 9


def link_people(people_of, reasons_of, group_of):
    """For each builder, the other builders it shares people with that have a serious record.

    Returns {builder id: [(other id, [reason codes], [person ids], same_group), ...]} sorted
    with links outside the builder's related-company group first, then most serious first.
    Same-group links are kept and marked: a group sibling's revocation is still worth knowing.
    """
    builders_of = {}
    for bid, people in people_of.items():
        for pid in people:
            builders_of.setdefault(pid, []).append(bid)
    bad_of_person = {pid: [b for b in bids if reasons_of.get(b)] for pid, bids in builders_of.items()}
    order = {code: i for i, code in enumerate(LINK_REASONS)}
    links = {}
    for bid, people in people_of.items():
        found = {}
        for pid in people:
            for other in bad_of_person.get(pid, ()):
                if other != bid:
                    found.setdefault(other, []).append(pid)
        if not found:
            continue
        g = group_of.get(bid)
        rows = []
        for other, pids in found.items():
            same = bool(g) and group_of.get(other) == g
            rows.append((other, reasons_of[other], sorted(pids), same))
        rows.sort(key=lambda r: (r[3], min(order[c] for c in r[1]), -len(r[2]), r[0]))
        links[bid] = rows
    return links, builders_of


def problem_date(codes, charges, nops, insolvency, status_hist):
    """Earliest date by which a builder's serious record (LINK_FLAG_REASONS) is documented.

    Returns (iso date, kind) or None. kind is "conv" (conviction), "ins" (insolvency),
    "nop" (HCRA proposal to refuse/revoke/suspend) or "revoked"/"refused"/"suspended" (that
    status was first seen in HCRA's list on that date; the action itself may be older).
    Every kind is a date the problem had happened by, which is what an "after" test needs.
    """
    found = []
    codes = set(codes)
    if codes & {"revoked", "refused", "suspended"}:
        found += [(n["d"], "nop") for n in nops if n["d"]]
        found += [(d, st.lower()) for st, d in status_hist if st in BARRED_STATUSES][:1]
    if "insolvency" in codes:
        found += [(i["d"], "ins") for i in insolvency if i["d"]]
    if codes & {"convicted", "unlicensed"}:
        found += [(c["dd"] or c["cd"], "conv") for c in charges if c["s"] == "convicted" and (c["dd"] or c["cd"])]
    return min(found) if found else None


def phoenix_links(first_licensed, rows, dates):
    """Other ids among link rows whose serious record is dated before this builder was first licensed."""
    if not first_licensed:
        return set()
    return {other for other, codes, _, _ in rows
            if any(c in LINK_FLAG_REASONS for c in codes)
            and dates.get(other) and dates[other][0] < first_licensed}


# ---- history ----------------------------------------------------------------------------------
def rating_snapshot(rating, own, flags):
    """[rating, homes, conciliations, minor, major, owed, flags] or None for an empty record."""
    own = own or {}
    row = [rating, own.get("h", 0), own.get("cc", 0), own.get("mi", 0), own.get("ma", 0),
           int(round(own.get("owed", 0))), flags]
    return None if rating is None and not any(row[1:]) else row


def update_rating_history(history, snaps, on):
    """Append [date] + snapshot when an entity's inputs or warning flags change, or its rating moves
    by RATING_MOVE_MIN or more (smaller moves are the Ontario average drifting, not news).
    A second build on the same date replaces that date's entry. Returns the number of entities updated."""
    n = 0
    for eid, snap in snaps.items():
        hist = history.get(eid)
        if snap is None and not hist:
            continue
        if snap is None:
            snap = [None, 0, 0, 0, 0, 0, 0]
        if hist:
            last = hist[-1]
            if on < last[0]:
                continue
            if last[0] == on:
                if last[1:] == snap:
                    continue
                n += 1
                hist.pop()
                if not hist or _rating_changed(hist[-1][1:], snap):
                    hist.append([on] + snap)
                continue
            if not _rating_changed(last[1:], snap):
                continue
        history.setdefault(eid, []).append([on] + snap)
        n += 1
    return n


def _rating_changed(old, new):
    if old[1:] != new[1:]:
        return True
    if (old[0] is None) != (new[0] is None):
        return True
    return old[0] is not None and abs(old[0] - new[0]) >= RATING_MOVE_MIN - 1e-9


def condo_key(name, addr):
    return f"{name.strip().lower()}|{addr.strip().lower()}"


def update_condo_history(history, statuses, on):
    """history: {project key: [[status, first seen], ...]}; statuses: {key: status}."""
    n = 0
    for key, st in statuses.items():
        hist = history.setdefault(key, [])
        if hist and hist[-1][1] > on:
            continue
        if not hist or hist[-1][0] != st:
            if hist and hist[-1][1] == on:
                hist.pop()
                if hist and hist[-1][0] == st:
                    continue
            hist.append([st, on])
            n += 1
    return n


def dump_by_line(obj, path):
    """A dict as JSON with one key per line, so weekly git diffs show what changed. Returns True if written."""
    text = "{\n" + ",\n".join(json.dumps(k) + ":" + json.dumps(v, separators=(",", ":"), ensure_ascii=False)
                                for k, v in sorted(obj.items())) + "\n}\n"
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)
    return True


# ---- sanity checks ------------------------------------------------------------------------------
class DataCheckError(Exception):
    pass


def sanity_problems(meta, prev):
    """Reasons to refuse publishing this build, comparing it with the last published meta."""
    out = []
    lic = meta.get("licensed") or 0
    # Builders with too little history to score still have a warranty record, so they count here.
    recorded = lambda m: (m.get("ratedLicensed") or 0) + (m.get("fewLicensed") or 0)
    share = recorded(meta) / lic if lic else 0
    if lic >= 1000 and share < SANITY_MIN_RATED_SHARE:
        out.append(f"only {share:.0%} of licensed builders have a warranty record (expected at least {SANITY_MIN_RATED_SHARE:.0%})")
    if not prev:
        return out

    def get(m, k):
        return (m.get("people") or {}).get(k) if k == "persons" else m.get(k)
    for k, ratio in SANITY_MIN_RATIO.items():
        old, new = get(prev, k), get(meta, k)
        if old and new is not None and new < old * ratio:
            out.append(f"{k} fell from {old:,} to {new:,} (more than {1 - ratio:.0%})")
    plic = prev.get("licensed") or 0
    if plic and lic:
        pshare = recorded(prev) / plic
        if share < pshare - SANITY_RATED_SHARE_DROP:
            out.append(f"share of licensed builders with a warranty record fell from {pshare:.0%} to {share:.0%}")
    if (prev.get("listDate") or "") > (meta.get("listDate") or ""):
        out.append(f"builder list date went backwards ({prev.get('listDate')} -> {meta.get('listDate')})")
    return out


# ---- rating -----------------------------------------------------------------------------------
def decimal_year(iso):
    d = date.fromisoformat(iso)
    return d.year + (d.timetuple().tm_yday - 1) / 366


def yearly_rows(entry):
    """{2019: [freehold, condo, conciliations, minor, major, minor $, major $]} from a yearly.json entry."""
    return {int(y): v + [0] * (7 - len(v)) for y, v in entry[1].items()}


def use_yearly(own, entry, fetched, list_year):
    """(stats, yearly rows) with the counts taken from the year-by-year record, for the calendar
    year of the builder list and the 10 before it. The rows also keep the years HCRA has dropped since. Falls back to (own, None) when the yearly record
    is older than the summary and no longer adds up to it."""
    if not own or not entry:
        return own, None
    rows = yearly_rows(entry)
    if fetched > entry[0]:
        y0 = int(fetched[:4])
        t = [sum(v[c] for y, v in rows.items() if y0 - HOMES_WINDOW_YEARS <= y <= y0) for c in range(5)]
        if [t[0] + t[1], t[2], t[3], t[4]] != [own["h"], own["cc"], own["mi"], own["ma"]]:
            return own, None
    rows = {y: v for y, v in rows.items() if rm.OLDER_YEARS[-1] < y <= list_year}
    shown = [v for y, v in rows.items() if y >= list_year - HOMES_WINDOW_YEARS]
    fh, co, cc, mi, ma, mia, maa = (sum(v[c] for v in shown) for c in range(7))
    return dict(own, h=fh + co, fh=fh, co=co, cc=cc, mi=mi, ma=ma, mia=round(mia, 2), maa=round(maa, 2),
                tca=round(mia + maa, 2)), rows


def model_years(own, rows, list_year, older=None):
    """{year: [homes, conciliations, minor, major]} for the model. Without a year-by-year record the
    totals are spread evenly over the window. older: the 2014-2015 total, for builders with homes since."""
    if rows is not None:
        years = {y: [v[0] + v[1], v[2], v[3], v[4]] for y, v in rows.items()}
        return rm.add_older(years, older) if own["h"] else years
    if not own or not (own["h"] or own["cc"] or own["mi"] or own["ma"]):
        return {}
    n = HOMES_WINDOW_YEARS + 1
    return {y: [own[k] / n for k in ("h", "cc", "mi", "ma")] for y in range(list_year - HOMES_WINDOW_YEARS, list_year + 1)}


def population_rates(stats_iter):
    """Ontario average problems per home among licensed builders, for display. Leaves out the builders with
    the worst records that hold AVERAGE_TRIM of the homes: one insolvent builder had 18% of all conciliations."""
    rows = sorted((s for s in stats_iter if s["h"] > 0), key=lambda s: rm.problems([0, s["cc"], s["mi"], s["ma"]]) / s["h"])
    homes = sum(s["h"] for s in rows)
    left = limit = homes * (1 - AVERAGE_TRIM)
    out = {"cc": 0.0, "mi": 0.0, "ma": 0.0}
    for s in rows:
        part = min(1.0, left / s["h"])      # whoever straddles the line counts in proportion
        for k in out:
            out[k] += s[k] * part / limit
        left -= s["h"]
        if left <= 0:
            break
    return {**out, "homes": homes}


def warranty_result(model, eid, kind):
    """The model's score for a builder ("b") or related-company group ("u"), "few" when there's too
    little history to score (under rm.MIN_HISTORY homes delivered before this year, related companies
    included, and no problems),
    or None without any homes on record."""
    if kind == "u":
        if model.ghomes.get(eid, 0) <= 0:
            return None
        size, old, seen, post = model.ghomes[eid], model.gold[eid], model.goe[eid][0], model.group_posterior(eid)
    else:
        if eid not in model.records or model.size(eid) <= 0:
            return None
        g = model.records[eid][0]
        size, old, seen = model.size(eid), model.old_homes(eid), model.oe[eid][0] + model.goe.get(g, (0, 0))[0]
        post = model.posterior(eid)
    if old < rm.MIN_HISTORY and not seen:
        return "few" if size < rm.MIN_HISTORY else "new"      # "new": enough homes, but too recent to show problems
    out = model.score(post, eid)
    out["own"] = model.own_share(eid) if kind == "b" else None
    out["size"] = old
    return out


def confidence(wr):
    """0 low, 1 medium, 2 high, from how wide the likely range of the score is. With few homes a single
    problem can decide the score, so those never get high confidence, however narrow the range."""
    width = wr["hi"] - wr["lo"]
    level = 2 if width <= CONFIDENCE_WIDTHS[0] else 1 if width <= CONFIDENCE_WIDTHS[1] else 0
    return min(level, 0 if wr["size"] < rm.MIN_HISTORY else 1 if wr["size"] < CONFIDENCE_HOMES else 2)


def unsure(rng):
    """The likely range runs from "worse than most" (under 2) to "better than most" (4 or more), so the score
    can't say on which side of the middle this builder belongs."""
    return rng[0] < 2 and rng[1] >= 4


def rate_entity(own, group, wr):
    """Returns (rating or None, basis 'o'/'g'/None, breakdown dict or None, stats shown or None).

    The rating is the model's score: the warranty record plus a small allowance for years in business. wr is
    the warranty_result: the model's score, "few", "new" or None. The basis says whose homes the figures shown are: the builder's own, or its group's when it
    has under MIN_OWN_HOMES itself."""
    basis, stats = None, None
    if own and own["h"] >= MIN_OWN_HOMES:
        basis, stats = "o", own
    elif group and group["h"] > (own["h"] if own else 0):
        basis, stats = "g", group
    elif own and own["h"] > 0:
        basis, stats = "o", own
    if stats is None or not isinstance(wr, dict):
        return None, None, None, stats
    r1 = lambda v: round(v, 1)
    breakdown = {
        "basis": basis,
        "h": stats["h"], "cc": stats["cc"], "mi": stats["mi"], "ma": stats["ma"],
        "x": round(wr["x"], 2),             # estimated problem rate, middle established builder = 1
        "p": round(wr["p"]),                # % of established licensed builders with a worse record
        "rec": r1(wr["rec"]),               # the score before the years-in-business points
        "rng": [r1(wr["lo"]), r1(wr["hi"])],
        "final": r1(wr["s"]),
        "type": peer_type(stats),
    }
    if wr["own"] is not None:
        breakdown["own"] = round(100 * wr["own"])   # % of the estimate that comes from its own record
    return breakdown["final"], basis, breakdown, stats


def warnings_for(status, own, group, stats, charges, conditions, insolvency, condos, today):
    """Licence and money warnings: (flags, [[level, text], ...] with the serious ones first).

    Everything is the entity's own record, except what its group owes Tarion when the figures shown
    are the group's (stats is group)."""
    flags, out = 0, []
    if status in BARRED_WARNINGS:
        flags |= FLAG_BARRED
        out.append([WARN_SERIOUS, BARRED_WARNINGS[status]])
    if "NOP" in status or "Under Appeal" in status:
        flags |= FLAG_NOP
        out.append([WARN_SERIOUS, "HCRA has proposed to refuse, revoke or suspend the licence"])
    if any(not i["end"] for i in insolvency):
        flags |= FLAG_INSOLVENT
        out.append([WARN_SERIOUS, "Insolvency proceeding under way"])
    plural = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"
    convicted = [c for c in charges if c["s"] == "convicted"]
    if convicted:
        flags |= FLAG_CONVICTED
        recent = sum(1 for c in convicted if (years_ago(c["dd"] or c["cd"], today) or 99) <= RECENT_YEARS)
        if recent:
            out.append([WARN_SERIOUS, f"{plural(recent, 'conviction')} under Ontario new-home law in the last {RECENT_YEARS} years"])
        if len(convicted) > recent:
            out.append([WARN_SOME, plural(len(convicted) - recent, "older conviction")])
    pending = sum(1 for c in charges if c["s"] == "charged")
    if pending:
        flags |= FLAG_CHARGED
        out.append([WARN_SOME, f"{plural(pending, 'charge')} not yet resolved"])
    if conditions or "Condition" in status:
        flags |= FLAG_CONDITIONS
        out.append([WARN_SOME, "Conditions on the licence"])
    owed, who = own["owed"] if own else 0, "Owes"
    if stats is not None and stats is group and group["owed"] > owed:
        owed, who = group["owed"], "Its related-company group owes"
    if owed > 0:
        flags |= FLAG_OWES
        per_home = owed / stats["h"] if stats and stats["h"] else float("inf")
        serious = owed >= OWED_BIG and per_home >= OWED_BIG_PER_HOME
        out.append([WARN_SERIOUS if serious else WARN_SOME, f"{who} Tarion ${owed:,.0f} for claims it paid (over 30 days)"])
    cancelled = sum(1 for c in condos if "cancel" in c["st"].lower())
    if cancelled:
        flags |= FLAG_CONDO_CANCELLED
        out.append([WARN_SOME, f"{cancelled} of {plural(len(condos), 'condo project')} cancelled"])
    out.sort(key=lambda w: -w[0])
    return flags, out


def load_awards(root, members):
    """awards.json -> {id: [[year, category, won, builder as announced, group it came through or ""], ...]},
    newest first. An award to a related-company group also shows on its member companies."""
    data = load_json(os.path.join(root, AWARDS), {}) or {}
    out, sources = {}, {}
    for year, block in (data.get("years") or {}).items():
        sources[year] = [block["sources"][0], block["sources"][-1]]      # finalists, winners
        for cat, name, won, eid in block["rows"]:
            if not eid:
                continue
            out.setdefault(eid, []).append([int(year), cat, won, name, ""])
            for m in members.get(eid, []):
                out.setdefault(m["id"], []).append([int(year), cat, won, name, eid])
    for rows in out.values():
        rows.sort(key=lambda r: (-r[0], -r[2]))
    return out, sources


def peer_type(stats):
    """'f' mostly freehold, 'c' mostly condo, 'm' mixed."""
    h = stats["fh"] + stats["co"]
    if h and stats["fh"] / h >= PEER_TYPE_SHARE:
        return "f"
    if h and stats["co"] / h >= PEER_TYPE_SHARE:
        return "c"
    return "m"


def clean_share(sb):
    """The least % of homes that can have no problem on record: one home can have several."""
    return max(0.0, 100 * (1 - (sb["cc"] + sb["mi"] + sb["ma"]) / sb["h"])) if sb["h"] else 100.0


def peer_ranks(rows):
    """Where each rating sits among similar builders.

    rows: [(id, rating, homes, home type, counts as a peer, % of homes without a problem)]. Returns
    {id: {"s": score against them, 1 to 5, 3 = the middle one, "p": % of peers rated lower (ties count half),
    "n": peers, "t": home type or "" when compared across types, "lo"/"hi": size band, "med": the peers' median
    rating, "ok": their average % of homes without a problem}}. Records under the smallest band get none."""
    def band(h):
        return next((b for b in PEER_BANDS if h >= b[0] and (b[1] is None or h < b[1])), None)
    pools, clean = {}, {}
    for eid, r, h, t, is_peer, ok in rows:
        b = band(h)
        if b and is_peer:
            for key in ((b, t), (b, "")):
                pools.setdefault(key, []).append(r)
                clean.setdefault(key, []).append(ok)
    for v in pools.values():
        v.sort()
    out = {}
    for eid, r, h, t, is_peer, _ in rows:
        b = band(h)
        if not b:
            continue
        for key in ((b, t), (b, "")):
            pool = pools.get(key, [])
            n = len(pool) - (1 if is_peer else 0)     # everyone but this builder
            if n < PEER_MIN:
                continue
            lower = bisect.bisect_left(pool, r)
            ties = bisect.bisect_right(pool, r) - lower - (1 if is_peer else 0)
            share = (lower + ties / 2) / n
            out[eid] = {"s": round(1 + 4 * share, 1), "p": round(100 * share), "n": n, "t": key[1],
                        "lo": b[0], "hi": b[1], "med": round(statistics.median(pool), 1),
                        "ok": round(statistics.mean(clean[key]), 1)}
            break
    return out


def toronto_site(condo, sites):
    """City building orders at a condo project: [[issued, kind, closed], ...], or None if the city's data doesn't
    have its building. Permits often stay open for years, so orders after HCRA listed it as completed are left out."""
    site = sites.get(to.address_key(condo["addr"])) if to.in_toronto(condo["loc"]) else None
    done = condo["d"] if condo["st"].startswith("Completed") else ""
    if not site or (done and done < site[0]):      # a permit issued after it was finished is for something else
        return None
    return [o for o in site[2] if not done or o[0] <= done]


def is_active(condo):
    """A condo project HCRA lists as pending or in progress, with a name to look it up by."""
    return project_pages.is_active(condo["st"], condo["n"])


def add_sale_links(index, detail_of, pages, checked=None):
    """Where to see what a licensed builder or group is selling. Adds to its detail "gw" (its group's most used
    website, when HCRA has none for it), "pg" ([link, name] of the page there that lists its homes) and "pl" ([name, link]
    of the communities in its menu). Adds to its index entry "pg": 1 when there is a page for homes to buy or named
    communities (a page just called "Projects" may be finished work) and "ap", its active condo projects at HCRA."""
    current = [b for b in index if b["k"] == "u" or b["st"].startswith("Licensed")]
    used = {}
    for b in current:
        web = detail_of(b["id"]).get("web")
        if web and b.get("u"):
            used.setdefault(b["u"], {}).setdefault(bp.site_key(web), []).append(web)
    group_web = {g: min(max(sorted(sites.items()), key=lambda s: len(s[1]))[1], key=lambda u: (len(u), u)) for g, sites in used.items()}
    for b in current:
        d = detail_of(b["id"])
        web = d.get("web") or group_web.get(b["id"] if b["k"] == "u" else b.get("u"))
        if web and not d.get("web"):
            d["gw"] = web
        _, link, name, _, named = (pages.get(bp.site_key(web)) or ("", "", "", 0, []))[:5]
        link, named = link and mend(link, checked or {})[0], [c for c in named if mend(c[1], checked or {})[0]]
        if link:
            d["pg"] = [link, name]
        named = [c for c in named if not bp.GENERIC.search(c[0])]
        if named:
            d["pl"] = named
        if named or bp.BEST.search(name):
            b["pg"] = 1
        active = sum(is_active(c) for c in d.get("condos", ()))
        if active:
            b["ap"] = active


def project_links(projects, detail_of, pages, checked=None):
    """{(project, builder id): link} of the active condo projects found by name on their builder's site."""
    out = {}
    for p in projects:
        d = detail_of(p[5])
        found = (pages.get(bp.site_key(d.get("web") or d.get("gw"))) or [])[5:]
        if project_pages.is_active(p[1], p[0]) and found and p[0] in found[0] and mend(found[0][p[0]], checked or {})[0]:
            out[p[0], p[5]] = found[0][p[0]]
    return out


def communities(index, detail_of):
    """[(name, link, builder id, ids of its related companies)] of the communities in builders' menus, each link once.
    A group comes before its companies, and a licensed company before an unlicensed one."""
    family = {}
    for b in index:
        family.setdefault(b.get("u") or b["id"], []).append(b["id"])
    out, seen = [], set()
    for b in sorted(index, key=lambda b: (b["k"] != "u", b["id"])):
        for name, link in detail_of(b["id"]).get("pl", ()):
            if link not in seen:
                seen.add(link)
                out.append((name, link, b["id"], sorted({b["id"], b.get("u") or b["id"], *family.get(b.get("u") or b["id"], ())})))
    return out


def status_label(st):
    return {UMBRELLA: "Related-company group", TARION_CONVICTION: "Charged/convicted (unlicensed)"}.get(st, st)


# ---- main -------------------------------------------------------------------------------------
def build(root=ROOT, out_dir=OUT_DIR, today=None, verbose=True, force=False):
    """Build the site data. Raises DataCheckError (and writes nothing) if the result fails the
    sanity checks against the last published build, unless force is set."""
    today = today or date.today()
    log = print if verbose else (lambda *a, **k: None)
    builders = load_json(os.path.join(root, "builders.json"), [])
    manifest = load_json(os.path.join(root, "fetch_manifest.json"), {}) or {}
    yearly = load_json(os.path.join(root, YEARLY), {}) or {}
    older = load_json(os.path.join(root, OLDER), {}) or {}
    city_orders = load_json(os.path.join(root, TORONTO_ORDERS), {}) or {}
    pages = load_json(os.path.join(root, BUILDER_PAGES), {}) or {}
    list_date = (manifest.get("_list") or LEGACY_FETCH_DATE)[:10]
    list_year = int(list_date[:4])
    log(f"{len(builders)} entities in builders.json")

    # Pass 1: load raw data, extract everything.
    entities, seen_ids = [], set()
    umbrella_stats, umbrella_members, member_of = {}, {}, {}
    for row in builders:
        eid = text(row.get("ACCOUNTNUMBER"))
        if not eid or eid in seen_ids:   # old lists repeat a few ids
            continue
        seen_ids.add(eid)
        status = text(row.get("LICENSESTATUS")) or "Unknown"
        kind = "u" if status == UMBRELLA else "x" if status == TARION_CONVICTION else "b"
        folder = "Umbrella" if kind == "u" else "Builder"
        raw = load_json(os.path.join(root, folder, f"{eid}.json"), {}) or {}
        if not isinstance(raw, dict):
            raw = {}
        fetched = (manifest.get(f"{folder}/{eid}") or (LEGACY_FETCH_DATE if raw else ""))[:10]
        e = {"id": eid, "k": kind, "st": status, "row": row, "raw": raw, "fx": fetched}

        if kind == "u":
            s = norm_keys((raw.get("umbrellaSummary") or [{}])[0])
            e["summ"] = s
            e["own"], e["yr"] = use_yearly(summary_stats(s) if s else None, yearly.get(eid), fetched, list_year)
            umbrella_stats[eid] = e["own"]
            mems = []
            for m in norm_list(raw.get("umbrellaMembers")):
                mid = text(m.get("MEMBERVBNUM"))
                if not mid:
                    continue
                mems.append({"id": mid, "n": text(m.get("MEMBERNAME")),
                             "op": text(m.get("MEMBEROPERATINGNAME")), "st": text(m.get("MEMBERLICENCESTATUS"))})
                member_of.setdefault(mid, eid)
            umbrella_members[eid] = mems
            e["condos"] = extract_condos(norm_list(raw.get("umbrellaCondoProjects")))
            e["charges"], e["conditions"], e["nops"], e["insolvency"] = [], [], [], []
        else:
            s = norm_keys((raw.get("builderSummary") or [{}])[0])
            e["summ"] = s
            e["own"], e["yr"] = use_yearly(summary_stats(s) if s else None, yearly.get(eid), fetched, list_year)
            e["charges"] = extract_charges(norm_list(raw.get("builderConvictions")) + norm_list(raw.get("unlicensedSummary")))
            e["conditions"] = extract_conditions(norm_list(raw.get("builderConditions")))
            e["nops"] = extract_nops(norm_list(raw.get("builderNOPs")))
            e["insolvency"] = extract_insolvency(norm_list(raw.get("builderInsolvency")))
            e["condos"] = extract_condos(norm_list(raw.get("builderCondoProjects")))
            e["people"] = extract_people(norm_list(raw.get("builderPDOs")))
            pdo_fx = manifest.get(f"Builder/{eid}#pdos")
            e["pfx"] = (pdo_fx or (LEGACY_FETCH_DATE if "builderPDOs" in raw else ""))[:10]
        entities.append(e)

    names = {e["id"]: text(e["row"].get("NAME")) for e in entities}
    pop = population_rates(e["own"] for e in entities if e["k"] == "b" and e["own"] and e["st"].startswith("Licensed"))
    log(f"Ontario average per 100 homes, without the worst 0.1% of homes: conciliations {pop['cc']*100:.3f}, "
        f"minor {pop['mi']*100:.3f}, major {pop['ma']*100:.4f} ({pop['homes']:,} homes in all)")

    # Related-company group of each entity.
    for e in entities:
        uid = text(e["summ"].get("UMBRELLA_ID")) if e["k"] != "u" else ""
        if uid in ("None", "null", "0"):
            uid = ""
        e["uid"] = uid or (member_of.get(e["id"], "") if e["k"] != "u" else "")

    companies = {}
    for e in entities:
        if e["uid"] and e["own"]:
            companies.setdefault(e["uid"], []).append(e["own"])
    for uid, own in umbrella_stats.items():
        mend_debt(own, companies.get(uid, []))
    mended = [own["owed"] for own in umbrella_stats.values() if own and own.get("hcra")]
    log(f"Groups: HCRA's total owed to Tarion doesn't fit their companies' records for {len(mended)}, so the companies are added up")

    # The warranty model (rating_model.py), today and as of a past year for the "biggest moves" list.
    by_group = {e["id"]: model_years(e["own"], e["yr"], list_year, older.get(e["id"])) for e in entities if e["k"] == "u"}
    by_group = {g: y for g, y in by_group.items() if y}
    by_builder = {}
    for e in entities:
        if e["k"] == "b":
            y = model_years(e["own"], e["yr"], list_year, older.get(e["id"]))
            if y or e["uid"] in by_group:
                by_builder[e["id"]] = (e["uid"], y, e["st"].startswith("Licensed"))
    since = business_since([(e["id"], e["uid"], e["k"], iso_date(e["summ"].get("HCRA_INITIALLICENSEDATE"))) for e in entities])
    first_year = {i: decimal_year(d) for i, (d, _) in since.items()}
    model = rm.Model(by_builder, by_group, decimal_year(list_date), first_year)
    past = rm.Model(by_builder, by_group, float(list_year - MOVERS_YEARS + 1), first_year)
    log(f"Rating model: {len(model.ref):,} established licensed builders")

    # People: links between builders through shared principals/directors/officers.
    people_of = {e["id"]: e["people"] for e in entities if e.get("people")}
    reasons_of = {}
    for e in entities:
        if e["k"] == "u":
            continue
        r = link_reasons(e["st"], e["k"], e["charges"], e["insolvency"], e["own"]["owed"] if e["own"] else 0)
        if r:
            reasons_of[e["id"]] = r
    group_of = {e["id"]: e["uid"] for e in entities if e["uid"]}
    links, builders_of = link_people(people_of, reasons_of, group_of)
    person_charges = {}
    for pid in builders_of:
        rows = norm_list(load_json(os.path.join(root, "PDO", f"{pid}.json"), []))
        if rows:
            charges = extract_charges(rows)
            if charges:
                person_charges[pid] = charges
    status_of = {e["id"]: e["st"] for e in entities}
    log(f"People: {len(builders_of):,} principals/directors/officers across {len(people_of):,} builders; "
        f"{sum(1 for v in builders_of.values() if len(v) > 1):,} tied to 2+ builders; "
        f"{sum(1 for v in person_charges.values() if any(c['s'] == 'convicted' for c in v)):,} with personal convictions; "
        f"{len(links):,} builders share people with a builder that has a serious record")

    history = load_json(os.path.join(root, "status_history.json"), {}) or {}

    # When each builder with a serious record had it on record, for the phoenix-pattern flag.
    pdates = {}
    for e in entities:
        codes = reasons_of.get(e["id"])
        if codes and any(c in LINK_FLAG_REASONS for c in codes):
            d = problem_date(codes, e["charges"], e["nops"], e["insolvency"], history.get(e["id"]) or [])
            if d:
                pdates[e["id"]] = d

    # Condo project statuses over time (written to disk only if the build passes its checks).
    condo_hist = load_json(os.path.join(root, CONDO_HISTORY), {}) or {}
    condo_status = {}
    for e in sorted(entities, key=lambda e: e["k"] == "u"):
        for c in e["condos"]:
            if c["n"]:
                condo_status.setdefault(condo_key(c["n"], c["addr"]), c["st"])
    condo_changes = update_condo_history(condo_hist, condo_status, list_date)
    left_over, current = set(), set()
    for e in sorted(entities, key=lambda e: e["k"] == "u"):       # builders first: a group's list repeats its companies' projects
        ended = max(iso_date(e["summ"].get("EXPIRY_DATE")), iso_date(e["summ"].get("HCRA_LICENSERENEWEDON")))
        licensed, units = e["st"].startswith("Licensed"), project_pages.planned(e["condos"])
        for c in e["condos"]:
            key = (c["n"], c["addr"], c["loc"])
            if e["k"] == "u":
                old = key in left_over and key not in current
            else:
                old = not licensed and project_pages.never_closed(c["st"], ended, today.isoformat(), (e["own"] or {}).get("h", 0), units)
                (left_over if old else current).add(key)
            if old:
                c["st"] = project_pages.OLD
    log(f"Projects: {len(left_over):,} pending or in progress at HCRA are shown as old records, because their builder's licence ended"
        f" over {project_pages.OLD_YEARS} years ago, or over a year ago after it delivered its homes")
    for e in entities:
        for c in e["condos"]:
            h = condo_hist.get(condo_key(c["n"], c["addr"])) if c["n"] else None
            # HCRA gives no date for pending / in-progress projects: say how long we've seen the status.
            if h and h[-1][0] == c["st"] and not c["d"] and h[-1][1] < list_date:
                c["sn"] = h[-1][1]
            found = toronto_site(c, city_orders.get("sites") or {})
            if found is not None:
                c["to"] = found           # [] when the city has the building but no order against it
    rating_hist = load_json(os.path.join(root, RATING_HISTORY), {}) or {}
    snaps = {}
    awards, award_sources = load_awards(root, umbrella_members)
    gone = sorted(i for i in awards if i not in status_of)
    if gone:
        log(f"Awards: {len(gone)} ids in {AWARDS} are no longer in HCRA's list: {', '.join(gone[:10])}")

    checked_links = load_json(os.path.join(root, LINKS), {}) or {}
    # Pass 2: rate, build outputs.
    index, shards = [], [dict() for _ in range(SHARDS)]
    for e in entities:
        row, s, own = e["row"], e["summ"], e["own"]
        uid = e["uid"]
        uname = text(s.get("UMBRELLA")) or (names.get(uid, "") if uid else "")
        group = umbrella_stats.get(uid) if uid else None

        wr = warranty_result(model, e["id"], "u" if e["k"] == "u" else "b")
        rating, basis, breakdown, stats = rate_entity(own, group, wr)
        flags, warn = warnings_for(e["st"], own, group, stats, e["charges"], e["conditions"],
                                   e["insolvency"], e["condos"], today)
        lk = links.get(e["id"], [])
        serious_links = sum(1 for r in lk if any(c in LINK_FLAG_REASONS for c in r[1]))
        if serious_links:
            flags |= FLAG_LINKED
            warn.append([WARN_SOME, f"Shares a principal, director or officer with {serious_links} "
                                    f"builder{'' if serious_links == 1 else 's'} that had a serious record"])
        people = e.get("people") or {}
        if any(any(c["s"] == "convicted" for c in person_charges.get(pid, [])) for pid in people):
            flags |= FLAG_PERSON_CONVICTED
            warn.append([WARN_SOME, "A current principal, director or officer has a personal conviction"])
        first = iso_date(s.get("HCRA_INITIALLICENSEDATE"))
        phx = phoenix_links(first, lk, pdates) if e["k"] == "b" else set()
        if phx:
            flags |= FLAG_PHOENIX
            warn.append([WARN_SOME, "First licensed after a linked builder's serious record"])
        snaps[e["id"]] = rating_snapshot(rating, own, flags)

        basis_h = breakdown["h"] if breakdown and "h" in breakdown else (own["h"] if own else 0)
        entry = {"id": e["id"], "k": e["k"], "n": text(row.get("NAME")) or "Unknown", "st": e["st"]}
        op = text(row.get("OPERATINGNAME"))
        if op and op != entry["n"]:
            entry["op"] = op
        if row.get("AKA"):
            entry["aka"] = " · ".join(row["AKA"])
        city = clean_city(row.get("ADDRESS_2_CITY")) or clean_city(s.get("CITY"))
        if city:
            entry["c"] = city
        if rating is not None:
            entry["r"] = rating
            entry["cf"] = confidence(wr)
            if unsure(breakdown["rng"]):
                entry["wd"] = 1      # the site greys the score out
            if basis == "g":
                entry["g"] = 1
        elif wr in ("few", "new"):
            entry["few"] = 1 if wr == "few" else 2      # some homes, but too few (1) or too new (2) for a score
        entry["h"] = own["h"] if own else 0
        # The site takes it that a record with homes counts them from meta.homesSince, and one without
        # from its fetch year; s0 is the first year when that isn't so.
        old_copy = bool(e["fx"]) and int(e["fx"][:4]) != list_year
        if old_copy and (e["yr"] is None) == bool(entry["h"]):
            entry["s0"] = (int(e["fx"][:4]) if e["yr"] is None else list_year) - HOMES_WINDOW_YEARS
        if basis == "g":
            entry["gh"] = basis_h
        if stats and stats["h"]:
            entry["t"] = peer_type(stats)     # mostly freehold, mostly condo or mixed
        if flags:
            entry["f"] = flags
        if warn:
            entry["w"] = max(w[0] for w in warn)
        aw = awards.get(e["id"])
        if aw:
            best = max(aw, key=lambda a: (a[2], a[0], not a[4]))
            # [1, last year it won] or [0, last year a finalist], then 1 if its group was named and not the company
            entry["aw"] = [best[2], best[0]] + ([1] if best[4] else [])
        if uid:
            entry["u"] = uid
            if uname:
                entry["un"] = uname
        if first:
            entry["y"] = int(first[:4])
        if e["k"] == "u":
            entry["m"] = len(umbrella_members.get(e["id"], []))
        if e["fx"]:
            entry["fx"] = e["fx"][:7]
        index.append(entry)

        detail = {"fx": e["fx"]}
        for k_src, k_dst in (("ADDRESS", "addr"), ("TELEPHONE", "ph"), ("EMAIL", "em")):
            v = text(s.get(k_src))
            if v:
                detail[k_dst] = v
        web = clean_url(s.get("WEBSITEURL"))
        if web:
            works, why = mend(web, checked_links)
            if works:
                detail["web"] = works
            else:
                detail["wx"] = [why, web]
        lic = {"first": first, "exp": iso_date(s.get("EXPIRY_DATE")),
               "renew": text(s.get("RENL_IN_PROCESS_FLAG")) == "Y"}
        if any(lic.values()):
            detail["lic"] = lic
        if own:
            detail["own"] = own
        if e["yr"]:
            detail["yr"] = [[y] + v[:5] for y, v in sorted(e["yr"].items()) if any(v[:5])]
            if own["h"] and older.get(e["id"]):
                detail["old"] = older[e["id"]]     # 2014-2015: [homes, conciliations, minor, major]
        if breakdown:
            if e["id"] in since:
                d, via = since[e["id"]]     # years in business, and 1 if counted from a related company's licence
                breakdown["age"] = [d, int(model.years_in_business(e["id"]))] + ([1] if via and e["k"] != "u" else [])
            detail["sb"] = breakdown
        if warn:
            detail["wn"] = warn
        if stats and stats is group and group["owed"] > (own["owed"] if own else 0):
            detail["go"] = group["owed"]     # its group owes Tarion this much
        if aw:
            detail["aw"] = aw
        for k in ("charges", "conditions", "nops", "insolvency", "condos"):
            if e[k]:
                detail[k] = e[k]
        if e["k"] == "u":
            detail["mem"] = sorted(umbrella_members.get(e["id"], []), key=lambda m: m["n"].lower())
        if people:
            pp = []
            for pid, pe in people.items():
                cv = person_charges.get(pid, [])
                pp.append([pid, pe["n"], ", ".join(r for r in CONTROL_ROLES if r in pe["r"]),
                           len(builders_of.get(pid, [])) - 1,
                           sum(1 for c in cv if c["s"] == "convicted"), sum(1 for c in cv if c["s"] == "charged")])
            pp.sort(key=lambda x: (-x[4], role_rank(people[x[0]]["r"]), x[1].lower()))
            detail["pp"] = pp
            detail["pfx"] = e.get("pfx", "")
        if lk:
            if phx:   # keep the rows behind the phoenix flag within the shown slice
                lk = sorted(lk, key=lambda r: r[0] not in phx)
            # [other id, reason codes, shared names, same group, problem on record by, how dated, before our licence]
            detail["lk"] = [[o, ",".join(codes), [people[p]["n"] for p in pids], int(same),
                             *pdates.get(o, ("", "")), int(o in phx)]
                            for o, codes, pids, same in lk[:LINK_SHOW_MAX]]
            detail["lkn"] = len(lk)
        hist = history.get(e["id"]) or []
        if len(hist) > 1:
            detail["sh"] = hist
        shards[shard_of(e["id"])][e["id"]] = detail

    # How each rating compares with similar builders (licensed builders, or other groups for a group).
    by_id = {b["id"]: b for b in index}
    add_sale_links(index, lambda eid: shards[shard_of(eid)][eid], pages, checked_links)
    for kind in ("b", "u"):
        rows = []
        for b in index:
            sb = shards[shard_of(b["id"])][b["id"]].get("sb") if b["k"] == kind and "r" in b else None
            if sb and (kind == "u" or b["st"].startswith("Licensed")):
                # A company rated on its group's record is ranked, but isn't counted as a peer:
                # one group's record would otherwise be counted once per project company.
                rows.append((b["id"], b["r"], sb["h"], sb["type"], sb["basis"] == "o", clean_share(sb)))
        for eid, rank in peer_ranks(rows).items():
            shards[shard_of(eid)][eid]["sb"]["peer"] = rank
            by_id[eid]["v"] = rank["s"]       # score against similar builders

    # Ratings and warranty figures over time (written to disk only if the build passes its checks).
    for uid, own in umbrella_stats.items():
        for row in rating_hist.get(uid, ()) if own and own.get("hcra") else ():
            if row[6] == int(round(own["hcra"])):          # saved before mend_debt() was added
                row[6] = int(round(own["owed"]))
    rating_changes = update_rating_history(rating_hist, snaps, list_date)
    for eid, hist in rating_hist.items():
        if len(hist) > 1 and eid in snaps:
            shards[shard_of(eid)][eid]["rh"] = hist

    # Recent regulatory actions feed.
    recent = []
    for r in norm_list(load_json(os.path.join(root, "recent_actions.json"), [])):
        url = text(r.get("SHAREPOINT_URL"))
        recent.append({
            "d": iso_date(r.get("DATE_ISSUED")) or iso_date(r.get("CREATED_ON_DATE")),
            "id": text(r.get("LICENCE_NUMBER")) or text(r.get("CUSTOMER_VALUE")),
            "n": text(r.get("CUSTOMER_VALUE")),
            "a": text(r.get("LICENCE_ACTION")) or text(r.get("ACTION_VALUE")),
            "h": text(r.get("OBD_HEADER_VALUE")),
            "st": text(r.get("LICENSE_STATUS_DISPLAY_OBD")),
            "doc": text(r.get("DOCUMENT_NAME")),
            "url": url if url.startswith("https://") else "",
        })
    recent = [r for r in recent if r["d"]]
    recent.sort(key=lambda r: r["d"], reverse=True)

    # Licence-status changes this site has observed (see scrape.update_status_history).
    names_by_id = {b["id"]: b["n"] for b in index}
    changes = []
    for eid, hist in history.items():
        for (prev_st, prev_d), (st, d) in zip(hist, hist[1:]):
            if SERIOUS_STATUS_RE.search(st) or SERIOUS_STATUS_RE.search(prev_st):
                changes.append({"d": d, "since": prev_d, "id": eid, "n": names_by_id.get(eid, eid),
                                "from": prev_st, "to": st})
    changes.sort(key=lambda c: (c["d"], c["id"]), reverse=True)

    # People shards: each person tied to 2+ builders, or with a personal record.
    pshards = [dict() for _ in range(SHARDS)]
    for pid, bids in builders_of.items():
        cv = person_charges.get(pid)
        if len(bids) < 2 and not cv:
            continue
        rows = sorted(bids, key=lambda b: (not status_of.get(b, "").startswith("Licensed"),
                                            -len(reasons_of.get(b, [])), b))
        first = people_of[bids[0]][pid]
        entry = {"n": first["n"],
                 "b": [[b, ", ".join(r for r in CONTROL_ROLES if r in people_of[b][pid]["r"])]
                       for b in rows[:PERSON_BUILDERS_MAX]]}
        if len(rows) > PERSON_BUILDERS_MAX:
            entry["bn"] = len(rows)
        if cv:
            entry["cv"] = cv
        pshards[shard_of(pid)][pid] = entry

    # Condo projects ("who built my condo?"). Group-level lists repeat their members' projects,
    # so a project is kept once, under the most specific builder that lists it.
    # Row: [name, status, city, address, units, builder id, HCRA status date, terminations,
    #       status unchanged since at least (this site's observation, when HCRA gives no date),
    #       everything else as a dict: see project_pages.add_facts]
    projects, keys, seen_proj = [], [], set()
    for e in sorted(entities, key=lambda e: e["k"] == "u"):
        for c in e["condos"]:
            key = condo_key(c["n"], c["addr"])
            if not c["n"] or key in seen_proj:
                continue
            seen_proj.add(key)
            keys.append(key)
            projects.append([c["n"], c["st"], c["loc"], c["addr"], c["u"], e["id"], c["d"], c["term"], c.get("sn", ""), c.get("to")])
    detail_of = lambda eid: shards[shard_of(eid)][eid]
    listed = len(projects)
    reports = load_json(os.path.join(root, REPORTS), {}) or {}
    project_pages.add_facts(projects, keys, reports.get("projects") or [], city_orders.get("stages") or {},
                            load_json(os.path.join(root, PLACES), {}) or {}, communities(index, detail_of), today.isoformat(),
                            {b["id"]: " ".join(b.get(k) or "" for k in ("n", "op", "un")) for b in index},
                            load_json(os.path.join(root, HOME_TYPES), {}) or {}, project_links(projects, detail_of, pages, checked_links))
    project_pages.judge(projects, {b["id"]: b for b in index}, detail_of, today.isoformat())
    page_hash = {condo_key(p[0], p[3]): p[9]["h"] for p in projects if "h" in p[9] and p[1]}
    for e in entities:
        for c in detail_of(e["id"]).get("condos", ()):
            if condo_key(c["n"], c["addr"]) in page_hash:
                c["h"] = page_hash[condo_key(c["n"], c["addr"])]      # its page: see projectPage() in app.js

    # Summary stats.
    licensed = [b for b in index if b["k"] == "b" and b["st"].startswith("Licensed")]
    rated_licensed = [b["r"] for b in licensed if "r" in b]
    fetch_dates = sorted(e["fx"] for e in entities if e["fx"])
    status_counts = {}
    for b in index:
        status_counts[b["st"]] = status_counts.get(b["st"], 0) + 1
    meta = {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "listDate": list_date,
        "recentDate": (manifest.get("_recent") or "")[:10],
        "oldestFetch": fetch_dates[0] if fetch_dates else "",
        "total": len(index),
        "licensed": len(licensed),
        "ratedLicensed": len(rated_licensed),
        "fewLicensed": sum(1 for b in licensed if b.get("few")),
        "unsure": sum(1 for b in licensed if b.get("wd")),     # scores shown in grey
        "established": len(model.ref),
        "medianLicensed": round(statistics.median(rated_licensed), 2) if rated_licensed else None,
        "statusCounts": dict(sorted(status_counts.items(), key=lambda kv: -kv[1])),
        "pop": {k: round(v * 100, 4) for k, v in pop.items() if k != "homes"},
        "popHomes": pop["homes"],
        "methodSince": RATING_METHOD_SINCE,
        "method": RATING_METHOD,
        "awardSources": award_sources,
        "torontoOrders": city_orders.get("fetched", ""),
        "reports": reports.get("fetched", ""),
        "params": {"minHistory": rm.MIN_HISTORY, "halfLife": rm.HALF_LIFE, "minOwnHomes": MIN_OWN_HOMES,
                   "recentYears": RECENT_YEARS, "owedBig": OWED_BIG, "owedBigPerHome": OWED_BIG_PER_HOME,
                   "homesSince": list_year - HOMES_WINDOW_YEARS,
                   "ageTypical": round(statistics.median(model.ref_years)) if model.ref_years else None, "agePoints": rm.AGE_POINTS, "ageMax": rm.AGE_MAX,
                   "shards": SHARDS},
    }

    meta["people"] = {"persons": len(builders_of), "shared": sum(1 for v in builders_of.values() if len(v) > 1),
                      "linkOwedMin": LINK_OWED_MIN,
                      "oldestFetch": min((e["pfx"] for e in entities if e.get("pfx")), default="")}
    meta["projects"] = listed
    meta["historySince"] = min((h[0][1] for h in history.values() if h), default="")
    meta["ratingHistorySince"] = min((h[0][0] for h in rating_hist.values() if h), default="")
    meta["condoHistorySince"] = min((h[0][1] for h in condo_hist.values() if h), default="")
    # Licensed builders and groups load first; everything else follows in the background.
    first_load = [b for b in index if b["k"] == "u" or b["st"].startswith("Licensed")]
    later_load = [b for b in index if not (b["k"] == "u" or b["st"].startswith("Licensed"))]
    meta["more"] = len(later_load)
    insights = build_insights(index, licensed, rating_movers(licensed, model, past, list_year - MOVERS_YEARS))

    # Refuse to publish data that looks broken (a failed fetch, an API change) before writing anything.
    prev = (load_json(os.path.join(out_dir, "index.json"), {}) or {}).get("meta")
    problems = sanity_problems(meta, prev)
    if problems:
        msg = "Data check failed: " + "; ".join(problems)
        if not force:
            raise DataCheckError(msg + ". Nothing was written. If the change is real, rerun with --force.")
        log("WARNING (--force): " + msg)

    os.makedirs(os.path.join(out_dir, "d"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "p"), exist_ok=True)
    dump = lambda obj, p: open(p, "w", encoding="utf-8").write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))
    dump({"meta": meta, "b": first_load}, os.path.join(out_dir, "index.json"))
    dump({"b": later_load}, os.path.join(out_dir, "index-more.json"))
    dump_by_line(rating_hist, os.path.join(root, RATING_HISTORY))
    dump_by_line(condo_hist, os.path.join(root, CONDO_HISTORY))
    for i, sh in enumerate(shards):
        dump(sh, os.path.join(out_dir, "d", f"{i:02d}.json"))
    for i, sh in enumerate(pshards):
        dump(sh, os.path.join(out_dir, "p", f"{i:02d}.json"))
    dump({"date": meta["recentDate"], "items": recent, "changes": changes[:500], "changesTotal": len(changes),
          "historySince": meta["historySince"]}, os.path.join(out_dir, "recent.json"))
    dump(projects, os.path.join(out_dir, "projects.json"))
    dump(insights, os.path.join(out_dir, "insights.json"))
    dump({"date": list_date}, os.path.join(out_dir, "asof.json"))
    with open(os.path.join(os.path.dirname(out_dir.rstrip("/")), "feed.xml"), "w", encoding="utf-8") as f:
        f.write(atom_feed(recent, changes, meta["generated"], names_by_id, today))

    docs = os.path.dirname(out_dir.rstrip("/"))
    near = {**(load_json(os.path.join(root, NEARBY), {}) or {}), **(load_json(os.path.join(root, STATIONS), {}) or {})}
    towns = load_json(os.path.join(root, TOWNS), {}) or None
    if towns:
        towns["by"] = town_facts.codes(towns["towns"])
    made = project_pages.write_pages(projects, index, detail_of, docs, list_year - HOMES_WINDOW_YEARS, today.isoformat(), near, towns)
    log(f"Pages: {made['pages']:,} ({made['changed']:,} changed)")

    size = os.path.getsize(os.path.join(out_dir, "index.json")) / 1e6
    size2 = os.path.getsize(os.path.join(out_dir, "index-more.json")) / 1e6
    log(f"Wrote {len(index)} entities ({len(first_load):,} in a {size:.1f} MB first-load index, {len(later_load):,} "
        f"in a {size2:.1f} MB background index), {SHARDS} detail shards, {len(recent)} recent actions")
    log(f"History: {rating_changes:,} rating records and {condo_changes:,} condo statuses changed as of {list_date}")
    log(f"Licensed builders: {len(licensed)}, rated: {len(rated_licensed)}, too little history: {meta['fewLicensed']}, "
        f"median rating {meta['medianLicensed']}")
    lic_flags = {name: sum(1 for b in licensed if b.get("f", 0) & bit)
                 for name, bit in (("linked", FLAG_LINKED), ("personConvicted", FLAG_PERSON_CONVICTED),
                                   ("phoenix", FLAG_PHOENIX))}
    log(f"Licensed builders with people flags: {lic_flags}; {listed:,} condo projects; "
        f"{len(changes):,} serious status changes observed")
    return meta


def build_insights(index, licensed, movers=None):
    """Province-wide figures for the Insights page (licensed builders unless noted)."""
    rated = [b for b in licensed if "r" in b]
    bins = [0] * 8   # 0.5-wide bins: [1.0,1.5) ... [4.5,5.0]
    for b in rated:
        bins[min(7, max(0, int((b["r"] - 1) / 0.5 + 1e-9)))] += 1
    flag_names = [("owes", FLAG_OWES), ("conditions", FLAG_CONDITIONS), ("convicted", FLAG_CONVICTED),
                  ("insolvent", FLAG_INSOLVENT), ("condo", FLAG_CONDO_CANCELLED), ("nop", FLAG_NOP),
                  ("charged", FLAG_CHARGED), ("linked", FLAG_LINKED), ("personConvicted", FLAG_PERSON_CONVICTED),
                  ("phoenix", FLAG_PHOENIX)]
    flags = [[name, sum(1 for b in licensed if b.get("f", 0) & bit)] for name, bit in flag_names]
    flags.sort(key=lambda x: -x[1])
    by_city = {}
    for b in licensed:
        if b.get("c"):
            by_city.setdefault(b["c"], []).append(b)
    cities = []
    for city, bs in by_city.items():
        rs = [b["r"] for b in bs if "r" in b]
        cities.append([city, len(bs), len(rs), round(statistics.median(rs), 1) if rs else None,
                       sum(1 for b in bs if b.get("f")), sum(b["h"] for b in bs)])
    cities.sort(key=lambda c: -c[1])
    years = {}
    for b in index:
        if b["k"] == "b" and b.get("y"):
            years[b["y"]] = years.get(b["y"], 0) + 1
    conf = {name: sum(1 for b in rated if b.get("cf") == i) for i, name in enumerate(("low", "medium", "high"))}
    flagged = sum(1 for b in licensed if b.get("f", 0) & ~FLAG_BARRED)
    few = sum(1 for b in licensed if b.get("few"))
    return {"ratingBins": bins, "rated": len(rated), "few": few, "unrated": len(licensed) - len(rated) - few, "flagged": flagged,
            "serious": sum(1 for b in licensed if b.get("w") == WARN_SERIOUS),
            "flags": flags, "cities": cities[:40], "firstLicensed": sorted(years.items()),
            "confidence": conf, "unsure": sum(1 for b in rated if b.get("wd")), "groupBasis": sum(1 for b in rated if b.get("g")),
            "movers": movers}


def rating_movers(licensed, model, past, year, top=10):
    """How licensed builders' scores moved since the end of `year`: the same
    method run on the record up to then. Only builders with MOVERS_MIN_HOMES+ homes of their own both
    then and now, so small samples don't dominate."""
    if not model.ref or not past.ref:
        return None
    rows = []
    for b in licensed:
        i = b["id"]
        if "r" not in b or min(past.homes.get(i, 0), model.homes.get(i, 0)) < MOVERS_MIN_HOMES:
            continue
        was, now = (round(m.score(m.posterior(i), i)["s"], 1) for m in (past, model))
        rows.append([i, was, now, round(past.homes[i]), round(model.homes[i])])
    move = lambda r: round(r[2] - r[1], 1)
    up = sorted((r for r in rows if move(r) >= MOVERS_MIN_DELTA), key=lambda r: (-move(r), -r[4], r[0]))
    down = sorted((r for r in rows if move(r) <= -MOVERS_MIN_DELTA), key=lambda r: (move(r), -r[4], r[0]))
    return {"since": f"{year}-12-31", "n": len(rows), "up": len(up), "down": len(down), "minDelta": MOVERS_MIN_DELTA,
            "minHomes": MOVERS_MIN_HOMES, "topUp": up[:top], "topDown": down[:top]}


def _xml(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def atom_feed(recent, changes, generated, names_by_id, today, days=120):
    """Atom feed of HCRA actions and serious status changes seen in the last `days` days.

    Status changes whose observation window is longer than a month (e.g. the initial
    comparison against the 2024 snapshot) are left out: their date isn't meaningful.
    """
    cutoff = (date.fromordinal(today.toordinal() - days)).isoformat()
    items = []
    for r in recent:
        if r["d"] >= cutoff:
            title = f"{r['n'] or r['id']}: {r['a'] or r['h'] or 'HCRA action'}"
            link = SITE_URL + "#/b/" + r["id"] if r["id"] else SITE_URL + "#/recent"
            body = " · ".join(x for x in (r["h"], r["st"], r["doc"]) if x)
            items.append((r["d"], f"a-{r['id']}-{r['d']}-{r['a']}", title, link, body, r["url"]))
    for c in changes:
        try:
            window = date.fromisoformat(c["d"]).toordinal() - date.fromisoformat(c["since"]).toordinal()
        except ValueError:
            continue
        if c["d"] >= cutoff and window <= 31:
            title = f"{c['n']}: licence status {c['from']} → {c['to']}"
            body = f"Changed between {c['since']} and {c['d']} (as observed in the HCRA builder list)."
            items.append((c["d"], f"s-{c['id']}-{c['d']}-{c['to']}", title, SITE_URL + "#/b/" + c["id"], body, ""))
    items.sort(key=lambda x: x[0], reverse=True)
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           '<feed xmlns="http://www.w3.org/2005/Atom">',
           "<title>Ontario Builder Lookup (unofficial): HCRA actions and licence changes</title>",
           f'<link href="{SITE_URL}#/recent"/>',
           f'<link rel="self" href="{SITE_URL}feed.xml"/>',
           f"<id>{SITE_URL}feed.xml</id>",
           f"<updated>{generated}</updated>",
           "<author><name>Ontario Builder Lookup (unofficial; data from HCRA)</name></author>"]
    for d, uid, title, link, body, doc in items[:200]:
        out.append("<entry>")
        out.append(f"<title>{_xml(title)}</title>")
        out.append(f'<link href="{_xml(link)}"/>')
        if doc:
            out.append(f'<link rel="related" href="{_xml(doc)}"/>')
        out.append(f"<id>{_xml(SITE_URL + '#' + urllib.parse.quote(uid, safe='-_.'))}</id>")
        out.append(f"<updated>{d}T00:00:00Z</updated>")
        out.append(f"<summary>{_xml(body)}</summary>")
        out.append("</entry>")
    out.append("</feed>")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build docs/data from the raw HCRA cache.")
    ap.add_argument("--force", action="store_true",
                    help="publish even if the data checks fail (e.g. HCRA really did delist many builders)")
    args = ap.parse_args(argv)
    try:
        build(force=args.force)
    except DataCheckError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
