#!/usr/bin/env python3
"""Where a community is, from its page on the builder's site: its city, and a map pin or street address if there is one.

Used by project_types.py, which reads those pages. HCRA's list has no detached or other freehold communities, so the
builder's page is the only source. Those pages often show the sales office instead of the site, so a pin or address only
counts when no sales office, showroom or head office is mentioned just before it, and when it isn't on the builder's
other pages too. project_places.py then checks that it's near the community's city. With no pin or address left, only
the city is used, and with no clear city, nothing.

Standard library only.
"""

import html
import re
import urllib.parse

import project_places as pp

STREET = (r"(?:Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Boulevard|Blvd|Crescent|Cres|Court|Crt|Ct|Parkway|Pkwy|Place|Pl|Way|Lane|Ln|Trail|Line|Highway|Hwy"
          r"|Side ?road|Circle|Terrace|Gate|Heights|Gardens)\b\.?(?:\s+(?:North|South|East|West|N|S|E|W)\b\.?)?")
NAME = r"(?:(?:St\. |Mc|O['’])?[A-Z0-9][\w'’-]*\s+){1,3}"
ADDRESS = re.compile(rf"(?<![\d$#.,/-])\b(\d{{1,5}}[A-Z]?(?:\s?[-–]\s?\d{{1,5}})?\s+{NAME}{STREET})")
CORNER = re.compile(rf"\b({NAME}{STREET}\s*(?:&|and|at)\s*{NAME}{STREET})")
# A place where homes are sold or the company works, not where they're built.
OFFICE = re.compile(r"(?:sales|presentation|d[ée]cor|design|discovery|experience|welcome|new home|home|head|corporate|main|mailing|our) (?:office|cent(?:re|er)|studio|gallery|address|pavilion)|show ?room|"
                    r"visit (?:us|our)|contact us|\bget in touch\b|\bhours\b|\bby appointment\b|\breal estate\b|\bbrokerage\b|\bheadquarters\b|\brealt(?:y|or)", re.I)
PHONE = re.compile(r"\(?\b\d{3}\)?[-. ]\s?\d{3}[-. ]\d{4}\b")
POSTAL = re.compile(r"\b[KLMNP]\d[A-Z] ?\d[A-Z]\d\b", re.I)
UNIT = re.compile(r"[\s,.]*(?:unit|suite|ste|floor|#)\b", re.I)
PINS = (
    (re.compile(r"!2d(-[78]\d\.\d{3,})!3d([45]\d\.\d{3,})"), True),                                     # an embedded Google map
    (re.compile(r"(?:[?&](?:q|ll|query|daddr|destination)=)(?:loc:)?([45]\d\.\d{3,}),\s*\+?(-[78]\d\.\d{3,})"), False),
    (re.compile(r"!3d([45]\d\.\d{3,})!4d(-[78]\d\.\d{3,})"), False),                                    # a link to a place on Google Maps
    (re.compile(r"\blat(?:itude)?[\"']?\s*[:=]\s*[\"']?([45]\d\.\d{3,})[\"']?[\s,;&}]{1,12}[\w\"'-]{0,14}?\b(?:lng|lon|long|longitude)[\"']?\s*[:=]\s*[\"']?(-[78]\d\.\d{3,})", re.I), False),
    (re.compile(r"data-lat(?:itude)?=[\"']([45]\d\.\d{3,})[\"'][^>]{0,80}?data-(?:lng|lon|long|longitude)=[\"'](-[78]\d\.\d{3,})", re.I), False))
WIDE = 6000                 # metres: an embedded map that shows more than this is of the whole town, and its middle isn't the site
# Names that are more often something else on these pages, so they only count in the page's title, address or community name.
LOOSE = {"toronto", "simcoe", "durham", "york", "wellington", "brant", "lincoln", "king", "essex", "kent", "maple", "concord", "sharon", "clarence", "delhi", "carp",
         "weston", "sutton", "vineland", "belmont", "ontario", "halton", "oxford", "hastings", "perth", "hanover", "dundas", "norfolk", "orleans", "rockwood", "arthur", "paris", "angus", "wyoming", "baltimore", "newcastle", "hamilton township"}
NOT_CITY = rf"(?!['’]s|\s+(?:{STREET}|County|Region|Regional|University|College|Airport|Hospital|GO\b|Conservation|Valley|Bay|River|Creek|Hills?\b|Golf|Homes|Mills|Park|Village|Centre|Mall|Grove|Landing|Estates|Trails?|Woods|Meadows|Ridge))"


def city_words(cities):
    """A pattern for the names of Ontario's towns: those in cities (from HCRA's list) and the villages in project_places."""
    names = {c.strip().lower() for c in cities if len(c.strip()) > 3 and not re.search(r"\d", c)} | set(pp.TOWN) | {c.lower() for c in pp.INSIDE}
    return re.compile(r"(?<![\w-])(" + "|".join(sorted(map(re.escape, names), key=len, reverse=True)) + r")(?![\w-])" + NOT_CITY, re.I)


def _town(name):
    return re.sub(r"^st ", "st. ", name.lower())


def _cities(rx, text):
    """Towns named in a text, in the order they appear. A name in lower case is only a word."""
    return [_town(m[1]) for m in rx.finditer(text or "") if m[1][0].isupper()]


def find_city(rx, name, link, title, parts):
    """The town a community is in, or "". parts: the page's own words, without what's on the builder's other pages."""
    path = re.sub(r"[-_/+]+", " ", urllib.parse.unquote(urllib.parse.urlsplit(link).path)).title()
    # The builder's motto often follows the community's name in the title: "Elm Grove | New Homes in Barrie and Orillia".
    for text in (name, path, re.split(r"\s[|–—-]\s", title or "")[0], title):
        found = list(dict.fromkeys(_cities(rx, text)))
        close = [c for c in found if c not in LOOSE] or found
        if len(close) == 1 or (close and text != title):
            return close[-1] if text == path else close[0]
    count = {}
    for p in parts:
        near = set(_cities(rx, p))
        if len(near) > 2 or PHONE.search(p) or POSTAL.search(p):        # where the company builds, or its own address
            continue
        for c in near:
            if c not in LOOSE:
                count[c] = count.get(c, 0) + 1 + 2 * bool(re.search(rf"\b(?:in|of|heart of|located in|community in|homes in)\s+(?:\w+\s+){{0,2}}{re.escape(c)}\b", p, re.I))
    top = sorted(count.items(), key=lambda t: -t[1])
    return top[0][0] if top and top[0][1] >= 2 and (len(top) == 1 or top[0][1] >= 1.5 * top[1][1]) else ""


def pins(page):
    """{(latitude, longitude)} of the map pins on a page that aren't said to be an office."""
    text = html.unescape(page.replace("\\/", "/").replace('\\"', '"').replace("\\u0026", "&").replace("%2C", ",").replace("%2c", ","))
    out = {}
    for rx, flipped in PINS:
        for m in rx.finditer(text):
            scale = re.search(r"!1d(\d+)[\d.]*$", text[max(0, m.start() - 30):m.start()])
            if scale and int(scale[1]) > WIDE or re.search(r"upper_lat|listing_type|property_type", text[max(0, m.start() - 120):m.end() + 40]):
                continue                        # a map of the town, or a link to a search of homes for sale
            before = re.sub(r"<[^>]*>|\s+", " ", text[max(0, m.start() - 700):m.end() + 60])
            at = (float(m[2]), float(m[1])) if flipped else (float(m[1]), float(m[2]))
            at = (round(at[0], 5), round(at[1], 5))
            out[at] = out.get(at, False) or bool(OFFICE.search(before))
    return {at for at, office in out.items() if not office}


def addresses(rx, parts):
    """{address or corner: its town, "" if not given, or None if it's a place not in rx} on a page that aren't said to be an office.
    parts: all of the page's words, because "Sales centre" is a heading on every page of a site."""
    found, offices = {}, set()
    for i, p in enumerate(parts):
        for m in (*ADDRESS.finditer(p), *CORNER.finditer(p)):
            a = re.sub(r"^(?:(?:[A-Z]{2,}|At|Near|Located|The|Corner|Of|Off)\s+)+(?=[A-Z][a-z])", "", " ".join(m[1].split())).rstrip(".")
            rest = p[m.end():]
            after = rest if re.search(r"\w", rest) else rest + " " + "".join(parts[i + 1:i + 2])
            if UNIT.match(rest) or any(OFFICE.search(q) for q in parts[max(0, i - 3):i + 1]) or any(PHONE.search(q) for q in parts[max(0, i - 1):i + 3]):
                offices.add(a)
            town, other = rx.match(after.lstrip(" ,.–-")), re.match(r"\s*[,.]?\s*,?\s*([A-Z][a-z]+)", after)
            found[a] = _town(town[1]) if town else None if other and rest.strip()[:1] == "," and other[1] != "Ontario" else ""
    return {a: town for a, town in found.items() if a not in offices}


def place(rx, name, link, title, page, parts, common=(), elsewhere=()):
    """[town, "latitude, longitude" or address or ""] of a community, or None.
    common: words that are on most of the builder's pages. elsewhere: pins and addresses that are on another one of them."""
    city = find_city(rx, name, link, title, [p for p in parts if p not in common])
    found = {a: town for a, town in addresses(rx, parts).items() if a not in elsewhere}
    towns = {town for town in found.values() if town}
    if len(towns) == 1 and (not city or city not in towns):
        city = towns.pop()                      # "204 Example Way, Peterborough" beats a guess from the text
    if not city:
        return None
    spots = [p for p in pins(page) if p not in elsewhere]
    if len(spots) == 1:
        return [city, f"{spots[0][0]}, {spots[0][1]}"]
    found = [a for a, town in found.items() if town in ("", city)]
    return [city, found[0]] if found and len(found) <= 2 else [city, ""]
