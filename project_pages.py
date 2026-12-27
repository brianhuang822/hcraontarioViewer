#!/usr/bin/env python3
"""The site's plain pages: one per condo project ("is this project OK?") and one per licensed builder with a record.

process_data.py calls this. The app only shows a builder or project after JavaScript has run and behind a "#" address,
which search engines ignore, so these pages hold the same facts as ordinary HTML:

  docs/project/<name>-<hash>.html   active, cancelled and recently finished condo projects, any with reported trouble or a
                                    Toronto building order, and communities on builders' sites whose place is known.
                                    Older finished ones and the other communities are only in the app's search.
  docs/builder/<id>.html            licensed builders and groups with a score, a warning or an active project, except those
                                    whose name is only a person's own name
  docs/project/, docs/builder/      an index of each, by city, so that crawlers can follow links to every page
  docs/sitemap.xml                  all of them

Pages change only when their facts do, so nothing here depends on today's date except whether a status is old.
page.js adds the date of the data. No phone numbers, e-mail addresses or names of people are put on these pages.
"""

import hashlib
import html
import os
import re
import unicodedata
import urllib.parse
from datetime import date

import project_nearby as pn
import project_places as pp
import project_reports as pr
import project_types as pt
import toronto_orders as to

SITE = "https://brianhuang822.github.io/hcraontarioViewer/"
OBD = "https://obd.hcraontario.ca/profile/"
NOT_LISTED = "Not in HCRA's list"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
RECENT_YEARS = 10           # finished projects older than this get no page unless something is on record
OLD_STATUS_YEARS = 2        # pending or in progress with no change for this long is pointed out
# These words mark a business. A name without one is taken for a person's own name, and gets no page.
BUSINESS = re.compile(r"\b(inc|ltd|limited|corp|corporation|incorporated|lp|llp|partnership|company|co|homes?|group|developments?|developers?|construction|builders?"
                      r"|building|contracting|contractors?|properties|projects|design|estates|communities|holdings|investments|condos?|condominiums?|residences|enterprises"
                      r"|realty|carpentry|renovations?|living|urban|custom|capital|towns?|village|park|street|road|avenue)\b", re.I)
e = lambda v: html.escape(str(v if v is not None else ""), quote=True)


# ---- names, matching ----------------------------------------------------------------------------
def slug(name):
    """'L’Éclat & Co.' -> 'l-eclat-co'. projectPage() in app.js must give the same result."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:50].strip("-") or "project"


def page_hash(key):
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:6]


def worth_a_page(row, today):
    name, st, on, x = row[0], row[1], row[6], row[9]
    return name != "*" and bool(is_active(st, name) or "cancel" in st.lower() or x.get("r") or x.get("o")
                                or (on and on >= f"{int(today[:4]) - RECENT_YEARS}{today[4:]}"))


def page_of(row):
    return f"project/{slug(row[0])}-{row[9]['h']}.html"


def is_active(status, name):
    return status.startswith(("Pending", "In Progress")) and name not in ("", "*")


def plain(name):
    """The part of a project's name that identifies it: 'The Aston Residences (3180 Yonge St)' -> 'aston'."""
    s = re.split(r"\s+[–-]\s+", re.sub(r"\(.*?\)", " ", (name or "").lower()))[0]
    s = re.sub(r"[^a-z0-9]+", " ", re.sub(r"['’]", "", s))
    return " ".join(re.sub(r"^\s*the\b|\b(?:condos?|condominiums?|residences?)\b", " ", s).split())


def _addresses(addr):
    parts = [addr] + re.split(r"\s*[,;/]\s*|\s+and\s+(?=\d)", addr or "")
    return {k for p in parts for k in to.address_keys(p)}


def _streets(keys):
    drop = set(to.SHORT.values())
    return {" ".join(w for w in k.split()[1:] if w not in drop) for k in keys} - {""}


def _same_city(a, b):
    return not a or not b or a.lower() == b.lower() or (to.in_toronto(a) and to.in_toronto(b))


def _telling(names):
    """The words that tell builders apart: 'StateView Homes' -> {'stateview'}."""
    return {w for w in re.findall(r"[a-z0-9]{3,}", names.lower()) if not BUSINESS.fullmatch(w) and w not in ("the", "and", "ontario", "general", "partner")}


def match_reports(projects, reports, builders=None):
    """{project number: [(report, True if it's this project, False if it's only the same site)]}. Names alone mislead
    ("Bay St. Condo"), and so does an address alone (a new owner), so the same project needs two signs. builders: {id: names}.
    When one match is held by the reported builder, a match held by someone else is taken for a new owner's."""
    out, known = {}, []
    for i, p in enumerate(projects):
        keys = _addresses(p[3])
        known.append((i, p, plain(p[0]), keys, _streets(keys)))
    for r in reports:
        name, keys = plain(r["n"]), _addresses(r["addr"])
        streets, found = _streets(keys), []
        for i, p, pname, pkeys, pstreets in known:
            units = bool(r["u"] and p[4]) and abs(r["u"] - p[4]) <= max(2, 0.05 * p[4])
            exact = bool(name) and pname == name
            if exact and units:
                found.append((i, True))
                continue
            if not _same_city(p[2], r["city"]):
                continue
            here, street = bool(keys & pkeys), bool(streets & pstreets)
            inside = len(name) >= 7 and f" {name} " in f" {pname} "
            shared = {w for w in set(name.split()) & set(pname.split()) if len(w) > 3} - {w for s in streets for w in s.lower().split()}
            if (here and (exact or inside or units or (pname and f" {pname} " in f" {name} "))) or (exact and (street or len(name) >= 5)) \
                    or (inside and (street or units)) or (street and units and shared):
                found.append((i, True))
            elif here and not p[1].startswith(("Completed", "Cancelled")):
                found.append((i, False))
        by = _telling(r["by"])
        held = {i for i, same in found if same and by & _telling((builders or {}).get(projects[i][5], ""))}
        for i, same in found:
            out.setdefault(i, []).append((r, same and (not held or i in held)))
    for i, rows in out.items():
        rows.sort(key=lambda x: (not x[1], x[0]["d"]), reverse=False)
        if any(same for _, same in rows):
            out[i] = [x for x in rows if x[1]]
    return out


def stage_of(addr, city, stages):
    """How far a Toronto project has got at the city, [stage, date, status there], or None."""
    found = [stages[k] for k in to.address_keys(addr) if k in stages] if to.in_toronto(city) else []
    return max(found, key=lambda v: (to.STAGES.index(v[0]), v[1])) if found else None


def add_facts(projects, keys, reports, stages, places, communities, today, builders=None, types=None, links=None):
    """Give every project row its last item, a dict: "h" page hash (if it has a page), "o" Toronto building orders, "s" permit stage,
    "r" [[status, date, link, 1 if it's this project, its name there], ...], "at" [latitude, longitude, kind], "u" its page
    on the builder's site and "t" [types of home, how that's known] (project_types.of). Then add rows for reported projects
    HCRA doesn't list, and for communities named on builders' sites. projects: rows of 9 with the orders (or None) as the tenth. communities: [(name, link, builder id, ids of the
    builder's group)]. links: {(project, builder id): its page on the builder's site}."""
    matched = match_reports(projects, reports, builders)
    told = {id(r) for rows in matched.values() for r, same in rows if same}
    row_of, rows_by = {}, {}
    for i, p in enumerate(projects):
        rows_by.setdefault(p[5], []).append(p)
        x = {}
        if p[9] is not None:
            x["o"] = p[9]
        p[9] = x
        for name in {plain(p[0]), slug(p[0])}:
            row_of.setdefault((name, p[5]), []).append(p)
        stage = stage_of(p[3], p[2], stages)
        if stage and is_active(p[1], p[0]):
            x["s"] = stage
        if i in matched:
            x["r"] = [[r["st"], r["d"], r["url"], int(same), r["n"]] for r, same in matched[i]]
        at = places.get(pp.place_key(p[3], p[2]))
        if at and len(at) > 1 and (is_active(p[1], p[0]) or "r" in x):
            x["at"] = at[1:]
        if worth_a_page(p, today):
            x["h"] = page_hash(keys[i])
    for r in reports:
        if id(r) in told:
            continue
        x = {"h": page_hash(r["url"]), "r": [[r["st"], r["d"], r["url"], 1, r["n"]]],
             "by": re.sub(r"\s*\(([^)]*)\)", lambda m: m[0] if BUSINESS.search(m[1]) else "", r["by"])}      # no names of people
        stage, at = stage_of(r["addr"], r["city"], stages), places.get(pp.place_key(r["addr"], r["city"]))
        if stage:
            x["s"] = stage
        if at and len(at) > 1:
            x["at"] = at[1:]
        projects.append([re.sub(r"\s*\([^)]*\)$", "", r["n"]), NOT_LISTED, r["city"], r["addr"], r["u"], "", "", 0, "", x])
    linked, pages = set((links or {}).values()), (types or {}).get("pages", {})
    for name, link, bid, ids in communities:
        rows = [p for i in ids for p in row_of.get((plain(name), i), []) if plain(name)]
        row = community(name, link, bid, pages.get(link, []), places)
        rows = rows or [p for i in ids for p in rows_by.get(i, []) if same_place(p, row)]       # listed under another name
        for p in rows:
            p[9].setdefault("u", link)
        if not rows and link not in linked:     # a project with this page is listed already
            projects.append(row)
    for p in projects:
        if (p[0], p[5]) in (links or {}) and p[1]:
            p[9].setdefault("u", links[p[0], p[5]])
        kind = pt.of(p[0], p[2], p[3] if p[1] else "", p[4], p[9].get("u"), types or {})     # a community's address can be one of its lots
        if kind:
            p[9]["t"] = kind
    projects.sort(key=lambda p: p[0].lower())


def proper(town):
    """'niagara-on-the-lake' -> 'Niagara-on-the-Lake'."""
    return {"lasalle": "LaSalle"}.get(town, re.sub(r"[^\W\d_]+", lambda m: m[0] if m.start() and m[0] in ("on", "the", "of") else m[0].capitalize(), town))


def community(name, link, bid, page, places):
    """The row of a community that's only on its builder's site. page: what project_types.py read there."""
    town, spot = (page + [""] * 4)[2:4]
    at, x = places.get(pp.place_key(spot, town), []) if spot else [], {"u": link}
    if len(at) > 1:
        x.update(at=at[1:], h=page_hash(link))
    pin = pp.PIN.fullmatch(spot)
    if pin and len(at) == 1:                    # the pin and the town don't agree, so either could be wrong
        town = ""
    return [name, "", proper(town), "" if pin else spot, 0, bid, "", 0, "", x]


def same_place(p, row):
    """Is a community this project of the same group: at the same address, or within 100 m of an active one?"""
    a, b = p[9].get("at"), row[9].get("at")
    return bool(row[3] and set(to.address_keys(p[3])) & set(to.address_keys(row[3]))) \
        or bool(a and b and is_active(p[1], p[0]) and "street" not in (a[2], b[2]) and pp.km(a, b) < 0.1)


# ---- what the pages say -------------------------------------------------------------------------
def when(iso):
    p = (iso or "").split("-")
    return "" if not p[0] else p[0] if len(p) == 1 else f"{MONTHS[int(p[1]) - 1]} {p[0]}" if len(p) == 2 else f"{MONTHS[int(p[1]) - 1]} {int(p[2])}, {p[0]}"


def licence(b):
    """(level, sentence) about a builder's licence today."""
    st = b["st"]
    if b["k"] == "u":
        return "info", "HCRA lists this project under a group of related companies. Check that the exact company on your contract is licensed."
    if st == "Licensed":
        return "ok", "Licensed by HCRA."
    if st.startswith("Licensed"):
        return "bad" if "NOP" in st else "warn", f"HCRA lists it as “{st.replace('NOP', 'notice of proposal').replace('a License', 'the licence')}”."
    st = "Charged or convicted, unlicensed" if b["k"] == "x" else st
    return "bad", f"Not licensed now: HCRA lists it as “{st}”. An unlicensed company can't legally build or sell new homes."


def permit(stage, city, active):
    if not to.in_toronto(city):
        return "info", f"Not checked. This site only has permits for Toronto, so ask {city or 'the city'}'s building department or the builder for the permit number."
    if not stage:
        return "info", "No building permit or planning file found at this address. The address may be written differently at the city, so ask for the permit number."
    kind, on, status = stage
    said = f" The city lists it as “{status}”." if status and status not in ("Permit Issued", "Inspection", "Revision Issued") else ""
    if kind == "issued":
        return "warn" if "Revocation" in status else "ok", f"Building permit issued {when(on)}.{said}"
    if kind == "partial":
        return "info", f"Only a partial permit so far, issued {when(on)}, often for digging and foundations.{said}"
    if kind == "applied":
        return "info", f"Applied for {when(on)}, not issued yet.{said}"
    if kind == "closed":
        return "info", f"The building permit here was closed {when(on)}, which usually means the building is finished."
    return "info", f"No building permit found, only a planning application from {when(on)} ({status})."


def orders_text(orders):
    if orders is None:
        return None
    if not orders:
        return "ok", "None found while it was being built."
    still = sum(not o[2] for o in orders)
    return "warn", f"{len(orders)} issued while it was being built" + (f", {still} still open." if still else ", all closed.") + " An order doesn't say who was at fault."


def score_text(b, sb):
    if "r" in b:
        lo, hi = sb["rng"]
        return ("warn" if b["r"] < 2 else "ok" if b["r"] >= 3 else "info",
                f"{b['r']:.1f} out of 5, where 3 is the middle builder (likely range {lo:.1f} to {hi:.1f}). "
                f"Based on {sb['h']:,} homes: {_n(sb['cc'], 'conciliation')} against it, {_n(sb['mi'] + sb['ma'], 'paid claim')}.")
    return "info", "Too little warranty history to score." if b.get("few") else "Not scored."


def _n(k, word):
    return f"no {word}s" if not k else f"1 {word}" if k == 1 else f"{k:,} {word}s"


def old_status(since, today):
    return bool(since) and since <= f"{int(today[:4]) - OLD_STATUS_YEARS}{today[4:]}"


STATES = {"c": "being built or tested", "p": "planned, with main construction not started", "h": "planned, but on hold"}
GUIDELINES = '<a href="https://www.toronto.ca/wp-content/uploads/2017/08/8fcc-Fed-of-Cdn-Municipalities-Guidelines.pdf" rel="noopener">guidelines for building near railways</a>'


def nearby(row, near):
    """[(heading, sentence as HTML)] about what's around a project whose place is known exactly, and the notes its sources
    ask for. near: project_nearby.json, with the list of stations as "stations" and the day it was checked as "checked"."""
    at, out, notes = row[9].get("at"), [], []
    if not at or at[2] not in pn.EXACT:
        return out, ""
    by = lambda found: f" ({e(found[1])})" if found[1] not in ("", "Unknown") else ""
    rail = near.get("rail", {}).get(pn.spot(at))
    if rail:
        main, yard, other = (rail[1].get(k) for k in ("main", "yard", "other"))
        text = []
        if main and main[0] <= 300:
            text.append(f"A main railway line is {pn.far(main[0])} away{by(main)}. Canada's {GUIDELINES} call for a noise study within 300 m of a busy one"
                        + (", and a vibration study within 75 m" if main[0] <= 75 else "") + ". Ask the builder for it, and what was done about it.")
        elif main:
            text.append(f"The nearest main railway line is {pn.far(main[0])} away{by(main)}.")
        else:
            text.append("No main railway line within 1 km.")
        if yard and re.search(r"GO Transit|VIA|O-Train|Heritage", yard[1]):         # the guideline is about freight
            if yard[0] <= 300:
                text.append(f"There's a yard for passenger trains {pn.far(yard[0])} away{by(yard)}, so ask about noise from it too.")
        elif yard:
            text.append(f"There's a freight yard {pn.far(yard[0])} away{by(yard)}. " + ("The guidelines call for a noise study within 1 km of one."
                        if main and main[0] <= 300 else f"Canada's {GUIDELINES} call for a noise study within 1 km of one."))
        if other and other[0] <= 75:
            text.append(f"A smaller track is {pn.far(other[0])} away{by(other)}, so ask how often trains use it.")
        out.append(("Railway", " ".join(text)))
        notes.append(RAIL_NOTE)
    now, later, covered = pn.stations(at, near.get("stations", ()))
    if covered:
        out.append(("Stations open now", f"The nearest is {e(now[1])} ({e(now[2])}), {pn.far(now[0])} away." if now else "No GO train, subway or light rail station within 5 km."))
        if later:
            out.append(("Stations not open yet", "; ".join(f"{e(name)} ({e(line)}), {pn.far(m)} away: {STATES[state]}" for m, name, line, state in later)
                        + f". Status in {when(near['checked'][:7])}. No opening date is certain, so don't pay extra for one."))
        notes += {OTTAWA_NOTE if s[2] == "O-Train" else METROLINX_NOTE for s in [now, *later] if s}
    other = near.get("toronto", {}).get(pn.spot(at))
    if other:
        n, homes, top = other
        names = ", ".join(f"{e(a)} ({_n(h, 'home')}, {'approved' if ok else 'under review'})" for a, h, ok in top)
        text = f"{n} other housing developments 150 to 500 m away are approved or under review but not finished, with {homes:,} homes in all. The largest: {names}." if n > 1 else \
            f"One other housing development 150 to 500 m away isn't finished: {names}." if n else \
            "The city's list has no unfinished housing development 150 to 500 m away. Closer ones aren't counted, because they could be this project."
        if homes >= 500:
            text += " Expect construction around you, and many similar homes for sale or rent when yours is ready."
        out.append(("Other developments", text))
    return out, "".join(sorted(notes))


def checks(row, b, d, today):
    """[(level, heading, sentence as HTML)] for a project, most important first. Levels: bad, warn, info, ok."""
    name, st, city, addr, units, bid, on, term, since, x = row
    active, out = is_active(st, name), []
    for kind, day, url, same, other in x.get("r", ()):
        words, gone = pr.STATUSES[kind]
        text = f"{words}{f' ({when(day)})' if day else ''}, according to <a href=\"{e(url)}\" rel=\"noopener\">GTA Pre-Con Watch</a>, which lists its sources."
        if same:
            out.append(("bad" if gone or kind in ("receivership", "ccaa") else "warn", "Reported trouble", text))
        else:
            out.append(("warn", "Report about this site", f"“{e(other)}” here was {text[0].lower() + text[1:]} That may be an earlier plan or owner, not this project."))
    if not b:
        out.append(("info", "Builder", (f"Reported as {e(x['by'])}. " if x.get("by") else "") + "HCRA's condo list doesn't have this project, so its builder's licence and record aren't linked here. Search the builder's name on this site."))
    else:
        level, text = licence(b)
        if not active and level == "bad" and (st or "u" not in x):      # normal once a project company has finished its only building
            level = "info"
        elif active and level == "bad":
            text += " If the building is already finished, HCRA may just not have updated the project."
        out.append((level, "Builder's licence", e(text)))
        for level, text in d.get("wn", ()):
            if text != "Licence " + st.lower():
                out.append(("bad" if level == 2 else "warn", "Builder warning", e(text) + "."))
    if st == NOT_LISTED:
        out.append(("info", "Status at HCRA", "Not in HCRA's list of condo projects. That can mean it was never offered as a condo, or is listed under another name."))
    elif active:
        text = f"Listed as {st.replace('In Progress', 'in progress').replace('Pending', 'pending')}." + (f" No change since at least {when(since)}." if since else "")
        old, waiting = old_status(since, today), st.startswith("Pending")
        if old:
            text += " That's a long wait, so ask what's holding it up." if waiting else \
                " Large buildings can take that long, but HCRA's list can also be out of date, so ask when it will be finished."
        out.append(("warn" if old and waiting else "info", "Status at HCRA", e(text)))
    elif not st and x.get("u"):
        out.append(("info", "Where it's listed", f'On <a href="{e(x["u"])}" rel="noopener nofollow">the builder\'s own website</a>, and it may be sold out. HCRA only lists condo projects, and this isn\'t one of them under this name. Ontario has no public list of new houses, so nothing official says how far along it is.'))
    elif st:
        cancelled = "cancel" in st.lower()
        out.append(("bad" if st.startswith("Cancelled") else "warn" if cancelled else "info", "Status at HCRA",
                    e(f"{st}{f', {when(on)}' if on else ''}." + (f" {term:,} purchase agreements ended." if term else ""))))
    if active or st == NOT_LISTED:
        level, text = permit(x.get("s"), city, active)
        out.append((level, "Building permit", e(text)))
    if b:
        level, text = score_text(b, d.get("sb") or {})
        out.append((level, "Builder's warranty record", e(text)))
    found = orders_text(x.get("o"))
    if found:
        out.append((found[0], "Toronto building orders", e(found[1])))
    return out


def verdict(row, found):
    """(level, headline, sentence)."""
    st, x = row[1], row[9]
    levels = [level for level, _, _ in found]
    if st.startswith("Cancelled") or any(same and pr.STATUSES[k][1] for k, _, _, same, _ in x.get("r", ())):
        return "bad", "Don't expect to buy here", "It's listed or reported as cancelled, or as no longer for sale."
    if st.startswith("Completed"):
        if any(k == "Reported trouble" for _, k, _ in found):
            return "warn", "Finished, with trouble reported", "Ask your lawyer what the insolvency means for the building and any unsold units."
        return "info", "Finished", "HCRA lists this project as completed. Its builder's record is below."
    if "bad" in levels:
        return "bad", "Stop and check first", "At least one serious problem is on record. Don't pay a deposit until a lawyer has looked at it."
    if "warn" in levels:
        return "warn", "Check before you pay", "Something here needs an answer from the builder or your lawyer."
    if not st and x.get("u"):
        return "info", "No warning about the builder", "Nothing on record about its builder is a red flag. There are no public records about this community itself."
    if not is_active(st, row[0]):
        return "info", "Little on record", "HCRA gives no status for this project."
    return "ok", "No warning found", "Nothing here is a red flag. That isn't proof the project is fine: these records have gaps."


def judge(projects, by_id, detail_of, today):
    """Add "v" to the rows the app shows a warning for: 2 for "bad" and 1 for "warn", as on their page."""
    for p in projects:
        if is_active(p[1], p[0]) or p[1] == NOT_LISTED or (not p[1] and p[9].get("u")):
            b = by_id.get(p[5])
            level = {"bad": 2, "warn": 1}.get(verdict(p, checks(p, b, detail_of(p[5]) if b else {}, today))[0])
            if level:
                p[9]["v"] = level


# ---- HTML -----------------------------------------------------------------------------------------
ICON = {"bad": ("✕", "Problem"), "warn": ("!", "Check"), "info": ("i", "Note"), "ok": ("✓", "OK")}
HEAD = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{about}">
<link rel="canonical" href="{site}{path}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{about}">
<meta name="color-scheme" content="light dark">
<link rel="stylesheet" href="../style.css">
<script src="../page.js" defer></script>
</head>
<body class="plain">
<header class="top"><div class="wrap top-inner"><div><p class="brand"><a href="../" class="home">Ontario Builder Lookup</a> <span class="tag">Unofficial</span></p></div>
<nav class="tabs" aria-label="Site"><a href="../">Builders</a><a href="../#/condos">Projects</a><a href="../#/map">Map</a><a href="../#/deposits">Deposits</a><a href="../#/about">How it works</a></nav></div></header>
<main class="wrap page">
"""
FOOT = """<p class="fetch-note">From HCRA's public <a href="https://obd.hcraontario.ca/" rel="noopener">Ontario Builder Directory</a>, refreshed weekly<span id="asof"></span>. Not affiliated with or endorsed by HCRA or Tarion. The score is this site's own calculation. Always check the official profile before you sign anything.{more}</p>
</main>
</body>
</html>
"""
TORONTO_NOTE = ' Contains information licensed under the <a href="https://open.toronto.ca/open-data-licence/" rel="noopener">Open Government Licence – Toronto</a>.'
RAIL_NOTE = ' Railway tracks: contains information licensed under the <a href="https://www.ontario.ca/page/open-government-licence-ontario" rel="noopener">Open Government Licence – Ontario</a>.'
METROLINX_NOTE = ' Stations: contains information licensed under the <a href="https://www.metrolinx.com/en/about-us/open-data" rel="noopener">Open Government Licence – Ontario – Metrolinx</a>.'
OTTAWA_NOTE = ' Stations: contains information licensed under the <a href="https://ottawa.ca/en/city-hall/get-know-your-city/open-data#open-data-licence-version-2-0" rel="noopener">Open Government Licence – City of Ottawa</a>.'
PERMIT_NOTES = {
    "hamilton": ' Type of home: contains public sector Data made available under the <a href="https://www.hamilton.ca/city-council/data-maps/open-data/open-data-licence-terms-and-conditions" rel="noopener">City of Hamilton’s Open Data Licence</a>.',
    "cambridge": ' Type of home: contains information licensed under the <a href="https://www.cambridge.ca/mayor-city-council-government/open-data/" rel="noopener">Open Government License – City of Cambridge</a>.',
    "kitchener": ' Type of home: contains information licensed under the <a href="https://www.kitchener.ca/council-and-city-administration/data-and-maps/open-data-licence/" rel="noopener">Open Government Licence – The Corporation of the City of Kitchener</a>.'}
KNOWN_BY = {"p": "from building permits", "n": "from its name", "w": "from the builder's site", "s": "judging by its size"}
WATCH_NOTE = ' Reported trouble: <a href="https://gtapreconwatch.ca/" rel="noopener">GTA Pre-Con Watch</a>, <a href="https://creativecommons.org/licenses/by-nc/4.0/" rel="noopener">CC BY-NC 4.0</a>.'


def head(title, about, path):
    return HEAD.format(title=e(title), about=e(about), path=path, site=SITE)


def link(url, text, cls=""):
    return f'<a{f" class={chr(34)}{cls}{chr(34)}" if cls else ""} href="{e(url)}"{"" if url.startswith("..") else " rel=" + chr(34) + "noopener nofollow" + chr(34)}>{text}</a>'


def item(level, heading, text):
    return f'<li class="chk {level}"><span class="chk-i" aria-hidden="true">{ICON[level][0]}</span><div><b>{e(heading)}</b> <span class="sr-only">({ICON[level][1]})</span><p>{text}</p></div></li>'


def project_html(row, b, d, others, today, builder_page="", near=None):
    """The page of one project. builder_page: the path of its builder's page, if it has one. near: see nearby()."""
    name, st, city, addr, units, bid, on, term, since, x = row
    found = checks(row, b, d, today)
    level, headline, sentence = verdict(row, found)
    own_site = not st and "u" in x              # a community that's only on its builder's site
    where = ", ".join(v for v in (addr if addr != "*" else "", city) if v)
    who = (b.get("op") or b["n"]) if b else x.get("by", "")
    kind = pt.label(x.get("t"))
    title = f"{name}{f', {where}' if where else ''}: builder and warnings"      # the address tells phases apart
    about = f"{name}{f' at {where}' if where else ''}" + (f", by {who}" if who else "") + f". {headline}. Builder's licence and warranty record" + ("" if own_site else ", status at HCRA") + (", Toronto building permit" if to.in_toronto(city) else "") + " and reported problems."
    rows = "".join(item(*f) for f in found)
    around, sources = nearby(row, near or {})
    q = urllib.parse.quote_plus(" ".join(v for v in (name, addr if addr != "*" else "", city, "" if own_site else "condo", who) if v))
    go = [link(f"../#/b/{urllib.parse.quote(b['id'])}", f"Full record of {e(b['n'])}", "btn primary") if b else "",
          link(x["u"], "Page on the builder's site ↗", "btn") if x.get("u") else "",
          link(f"https://www.google.com/search?q={q}", "Search the web ↗", "btn"),
          link(f"https://www.openstreetmap.org/?mlat={x['at'][0]}&mlon={x['at'][1]}#map=16/{x['at'][0]}/{x['at'][1]}", "Map" + (" (approximate)" if x["at"][2] == "street" else "") + " ↗", "btn") if x.get("at") else ""]
    ask = "" if st.startswith("Completed") else f"""<h2>Before you sign</h2>
<ul class="ask"><li>The seller named on the contract should be a licensed company. {f"HCRA lists <b>{e(b['n'])}</b> ({e(b['id'])}) for this project." if b and b["k"] != "u" else "Look its exact name up on this site."}</li>
<li>Ask for the building permit number, and what happens to your deposit if the permit never comes.</li>
<li>{"A new freehold house has no cooling-off period until 2028, so have a lawyer read the contract before you sign. If it's a condo, you can cancel within 10 days." if own_site else "You can cancel a new condo purchase within 10 days, so have a lawyer read the contract right away."}</li>
<li><a href="../#/deposits{f"/{e(urllib.parse.quote(b['id']))}" if b and b["k"] != "u" else ""}">Check how much of your deposit is protected</a>.</li></ul>
"""
    more = f'<h2>Other projects by {e(who)}</h2>\n<ul class="also">{"".join(f"<li>{link("../" + page_of(o), e(o[0]))} <span class={chr(34)}muted{chr(34)}>{e(", ".join(v for v in (o[2], o[1]) if v))}</span></li>" for o in others)}</ul>\n' if others else ""
    by = link("../" + builder_page, e(who)) if builder_page else e(who)
    return head(title, about, page_of(row)) + f"""<p class="crumb"><a href="../#/condos">{"Projects" if own_site else "Condo projects"}</a></p>
<h1>{e(name)}</h1>
<p class="muted">{e(where)}{f" · {units:,} units" if units else ""}{f" · by {by}" if who else ""}</p>
{f'<p class="muted">Type of home: {e(kind.lower())} ({KNOWN_BY[x["t"][1]]})</p>' if kind else ""}
<div class="verdict {level}"><b>{e(headline)}</b><p>{e(sentence)}</p></div>
<h2>What the records say</h2>
<ul class="checks">{rows}</ul>
{f'<h2>What&#x27;s nearby</h2>{chr(10)}<ul class="checks">{"".join(item("info", h, t) for h, t in around)}</ul>{chr(10)}<p class="muted">Distances are in a straight line from the {"middle of the corner" if x["at"][2] == "corner" else "pin on the builder&#x27;s map" if x["at"][2] == "pin" else "address"}.</p>{chr(10)}' if around else ""}<div class="d-actions">{"".join(go)}</div>
{ask}{more}""" + FOOT.format(more=(TORONTO_NOTE if to.in_toronto(city) else PERMIT_NOTES.get(pt.city_of(city), "") if x.get("t", "  ")[1] == "p" else "") + sources + (WATCH_NOTE if "r" in x else ""))


def builder_html(b, d, rows):
    """The page of a licensed builder or group. rows: its projects."""
    name, op, group = b["n"], b.get("op", ""), b["k"] == "u"
    shown = f"{op} ({name})" if op and op.lower() not in name.lower() else name
    sb, own = d.get("sb") or {}, d.get("own") or {}
    score = f"Scores {b['r']:.1f} out of 5" if "r" in b else "Too little history to score"
    title = f"{op or name}: warranty record, licence and score"
    about = f"{shown}{', ' + b['c'] if b.get('c') else ''}. {score}. {'Related companies' if group else 'Licence'}, warranty claims, warnings and active condo projects, from public HCRA data."
    out = []
    if not group:
        out.append((*licence(b), "Licence"))
    for level, text in d.get("wn", ()):
        out.append(("bad" if level == 2 else "warn", text + ".", "Warning"))
    if not d.get("wn"):
        out.append(("ok", "No licence action, conviction, insolvency, debt to Tarion or cancelled condo found in HCRA's record.", "Warnings"))
    out.append((*score_text(b, sb), "Warranty record"))
    if sb.get("basis") == "g":
        out.append(("info", "The score uses the record of its group of related companies, because its own is short.", "Whose record"))
    if b.get("y") and not group:
        out.append(("info", f"First licensed in {b['y']}.", "Years in business"))
    items = "".join(item(lv, h, e(t)) for lv, t, h in out)
    now = [p for p in rows if is_active(p[1], p[0]) and "h" in p[9]]
    then = sorted((p for p in rows if "h" in p[9] and p[1].startswith("Completed")), key=lambda p: p[6], reverse=True)
    part = lambda head_, ps: f'<h2>{head_}</h2>\n<ul class="also">{"".join(f"<li>{link("../" + page_of(p), e(p[0]))} <span class={chr(34)}muted{chr(34)}>{e(", ".join(v for v in (p[2], f"{p[4]:,} units" if p[4] else "", when(p[6])) if v))}</span></li>" for p in ps)}</ul>\n' if ps else ""
    homes = f"{own['h']:,} homes delivered since {b['_since']}" if own.get("h") else ""
    return head(title, about, f"builder/{b['id']}.html") + f"""<p class="crumb"><a href="../">{"Groups of related companies" if group else "Licensed builders"}</a></p>
<h1>{e(op or name)}</h1>
<p class="muted">{e(" · ".join(v for v in (name if op else "", b["id"], b.get("c", ""), homes) if v))}</p>
<ul class="checks">{items}</ul>
<div class="d-actions">{link(f"../#/b/{urllib.parse.quote(b['id'])}", "See the full record", "btn primary")}{link(OBD + urllib.parse.quote(b["id"]), "Official HCRA profile ↗", "btn")}</div>
{part("Condo projects pending or in progress", now[:40])}{part("Finished condo projects", then[:20])}""" + FOOT.format(more="")


def index_html(folder, title, about, intro, rows):
    """A list of links by city. rows: [(city, file name, text, note)]."""
    cities = {}
    for city, name, text, note in rows:
        cities.setdefault(city or "City not given", []).append((text.lower(), name, text, note))
    parts = "".join(f"<h2>{e(c)}</h2>\n<ul class=\"also\">" + "".join(f'<li><a href="{e(name)}">{e(text)}</a>{f" <span class={chr(34)}muted{chr(34)}>{e(note)}</span>" if note else ""}</li>' for _, name, text, note in sorted(cities[c]))
                    + "</ul>\n" for c in sorted(cities, key=lambda c: (c == "City not given", c.lower())))
    return head(title, about, folder + "/") + f"<h1>{e(title)}</h1>\n<p class=\"muted\">{intro}</p>\n{parts}" + FOOT.format(more=WATCH_NOTE if folder == "project" else "")


def write_pages(projects, index, detail_of, docs, since, today=None, near=None):
    """Write every page that changed, delete pages no longer needed, and write the sitemap. Returns counts for the log."""
    today = today or date.today().isoformat()
    by_id = {b["id"]: b for b in index}
    group_of = lambda bid: (by_id.get(bid) or {}).get("u") or bid
    of_builder, of_group, pages = {}, {}, {}
    with_page = [b for b in index if (b["st"].startswith("Licensed") or b["k"] == "u" and b.get("m", 0) > 1) and ("r" in b or b.get("w") or b.get("ap"))
                 and (BUSINESS.search(b["n"]) or BUSINESS.search(b.get("op", "")))]
    page_for = {b["id"]: f"builder/{b['id']}.html" for b in with_page}
    rows = [p for p in projects if "h" in p[9]]
    for p in rows:
        if p[5]:
            of_builder.setdefault(p[5], []).append(p)
            of_group.setdefault(group_of(p[5]), []).append(p)
    rank = lambda p: (not is_active(p[1], p[0]), p[6] and -int(p[6].replace("-", "")), p[0].lower())
    for group in of_group.values():
        group.sort(key=lambda p: (rank(p)[0], rank(p)[1] or 0, rank(p)[2]))
    for p in rows:
        b = by_id.get(p[5])
        others = [o for o in of_group.get(group_of(p[5]), ()) if o is not p and o[0] != p[0]][:8] if b else []
        pages[page_of(p)] = project_html(p, b, detail_of(p[5]) if b else {}, others, today, page_for.get(p[5], ""), near)
    for b in with_page:
        own = of_group.get(b["id"], []) if b["k"] == "u" else of_builder.get(b["id"], [])
        pages[page_for[b["id"]]] = builder_html({**b, "_since": since}, detail_of(b["id"]), own)
    pages["project/index.html"] = index_html(
        "project", "Ontario condo projects and new communities by city", "Condo projects in Ontario by city (active, cancelled and recently finished ones) and new communities on builders' websites, each with its builder's record and warnings.",
        'Active, cancelled and recently finished condo projects, and communities on builders’ websites. <a href="../#/condos">Search them, or see them on a map</a>.',
        [(p[2], page_of(p)[8:], p[0], ", ".join(v for v in (p[1] or "On the builder's website", pt.label(p[9].get("t")).lower()) if v)) for p in rows])
    pages["builder/index.html"] = index_html(
        "builder", "Ontario home builders by city", "Licensed home builders in Ontario by city, each with its licence, warranty record and score.",
        'Licensed builders and groups with a score, a warning or an active condo project. <a href="../">Search all of them</a>.',
        [(b.get("c"), page_for[b["id"]][8:], b.get("op") or b["n"], f"{b['r']:.1f}/5" if "r" in b else "") for b in with_page])
    changed = 0
    for folder in ("project", "builder"):
        os.makedirs(os.path.join(docs, folder), exist_ok=True)
        for old in os.listdir(os.path.join(docs, folder)):
            if old.endswith(".html") and f"{folder}/{old}" not in pages:
                os.remove(os.path.join(docs, folder, old))
    for path, text in pages.items():
        full = os.path.join(docs, path)
        try:
            with open(full, encoding="utf-8") as f:
                if f.read() == text:
                    continue
        except OSError:
            pass
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
        changed += 1
    with open(os.path.join(docs, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                + "".join(f"<url><loc>{e(SITE + p)}</loc></url>\n" for p in [""] + sorted(p.removesuffix("index.html") for p in pages)) + "</urlset>\n")
    return {"pages": len(pages), "changed": changed}
