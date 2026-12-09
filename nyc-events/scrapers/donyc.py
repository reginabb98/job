"""Scraper for venues that block direct scraping but are listed on doNYC
(donyc.com), an events aggregator.

doNYC's site is a SvelteKit app: each venue page embeds its event list as a
JavaScript object literal (not strict JSON) in an inline <script>, 10 events
per page, paginated with ?page=N. We pull every page and read the fields we
need with small regexes rather than trying to evaluate the JS.
"""
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from .base import Event

NYC = ZoneInfo("America/New_York")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# Display name -> doNYC venue slug (https://donyc.com/venues/<slug>)
VENUES = {
    "Baby's All Right": "baby-s-all-right",
    "Union Pool": "union-pool",
    "Arlene's Grocery": "arlene-s-grocery",
    "Le Poisson Rouge": "le-poisson-rouge",
    # TV Eye's own site now returns 403 to scrapers; doNYC lists it fine.
    "TV Eye": "tv-eye",
    "National Sawdust": "national-sawdust",
    "Pioneer Works": "pioneer-works",
    "Union Hall": "union-hall",
    "The Bell House": "the-bell-house",
    "Brooklyn Steel": "brooklyn-steel",
    "Music Hall of Williamsburg": "music-hall-of-williamsburg",
    # doNYC now lists this room as "Bowery Palace"; same address (327 Bowery).
    "Bowery Electric": "bowery-electric",
    "Webster Hall": "webster-hall",
    "Brooklyn Paramount": "brooklyn-paramount",
    "Irving Plaza": "irving-plaza",
    "The Gramercy Theatre": "gramercy-theatre",
    # Formerly Avant Gardner / The Brooklyn Mirage complex on Stewart Ave.
    "Pacha NYC": "avant-gardner",
}

MAX_PAGES = 15  # 150 events per venue is far more than any of them list

# One embedded event object. Each ends with its nested venue:{...} object.
_EVENT_RE = re.compile(r'\{id:\d+,type:"event".*?venue:\{[^{}]*\}\}', re.S)
_STR = r'"((?:[^"\\]|\\.)*)"'


def _field(blob: str, key: str) -> str:
    m = re.search(rf'\b{key}:{_STR}', blob)
    if not m:
        return ""
    try:
        return json.loads(f'"{m.group(1)}"')  # decode \" é etc.
    except ValueError:
        return m.group(1)


def _parse_page(html: str) -> list[dict]:
    out = []
    for blob in _EVENT_RE.findall(html):
        # Skip long-running "multi_day" listings (weekly open mics, months-long
        # residencies) — they'd show up on every single day of the feed.
        if _field(blob, "event_type") == "multi_day":
            continue
        begin = _field(blob, "tz_adjusted_begin_time")
        if not begin:
            continue
        try:
            local = datetime.fromisoformat(begin).astimezone(NYC)
        except ValueError:
            continue
        genres = re.search(r'\bgenres:\[([^\]]*)\]', blob)
        venue = re.search(r'venue:\{(.*)\}\}$', blob, re.S)
        vblob = venue.group(1) if venue else ""
        out.append({
            "venue": _field(vblob, "title"),
            "district": _field(vblob, "district_name"),
            "area": _field(vblob, "area_name"),
            "title": _field(blob, "title"),
            "permalink": _field(blob, "permalink"),
            "image": _field(blob, "image_url"),
            "category": _field(blob, "category"),
            "genres": re.findall(_STR, genres.group(1)) if genres else [],
            "local": local,
        })
    return out


def _has_next(html: str) -> bool:
    return bool(re.search(r'has_next:true', html))


def fetch_listing(path: str) -> list[dict]:
    """All events on a doNYC listing path (e.g. 'venues/tv-eye'), every page."""
    events = []
    for page in range(1, MAX_PAGES + 1):
        resp = requests.get(f"https://donyc.com/{path}", params={"page": page},
                            headers={"User-Agent": UA}, timeout=20)
        resp.raise_for_status()
        events.extend(_parse_page(resp.text))
        if not _has_next(resp.text):
            break
    return events


def _to_event(raw: dict, venue_name: str, event_type: str = "concert") -> Event:
    labels = raw["genres"][:2]
    # Non-music nights at music venues (comedy at The Bell House / Union Hall,
    # talks at Pioneer Works) — keep doNYC's category so the site can tell.
    if raw["category"] and raw["category"] != "Music":
        labels = [raw["category"]] + labels
    return Event(
        type=event_type,
        name=raw["title"],
        venue=venue_name,
        date=raw["local"].strftime("%Y-%m-%d"),
        time=raw["local"].strftime("%-I:%M %p"),
        url=f"https://donyc.com{raw['permalink']}" if raw["permalink"] else "",
        image=raw["image"],
        genre=", ".join(labels),
    )


# --- Whole-city music calendar --------------------------------------------
# Besides the hand-picked venues above, read doNYC's full "Music" listing for
# each of the next CITY_DAYS days (~100-150 shows/day across every venue they
# track — Smalls, Carnegie Hall, Sultan Room, house shows...). The
# recommendations decide what's worth surfacing, so breadth beats curation.
CITY_DAYS = 14

# doNYC "area" -> borough. Manhattan is split into neighborhoods on doNYC.
OUTER_BOROUGHS = {"Brooklyn", "Queens", "Bronx", "The Bronx", "Staten Island"}
MANHATTAN_AREAS = {
    "Greenwich Village", "Upper West Side", "Upper East Side", "East Village / NoHo",
    "Midtown Manhattan", "Lower Manhattan", "Harlem", "Washington Heights",
    "Chelsea", "Lower East Side", "SoHo / Tribeca", "Flatiron / Gramercy",
    "Hell's Kitchen", "Murray Hill", "West Village", "Financial District",
    "Chinatown", "Inwood", "East Harlem", "Kips Bay", "Union Square",
}
# Listed under no area but clearly outside the city.
FAR_AWAY_VENUES = {"Bethel Woods", "Daryl's House", "Tarrytown Music Hall"}

# doNYC venue title -> the name this site already uses for it.
VENUE_ALIASES = {"Bowery Palace": "Bowery Electric", "Film Society of Lincoln Center": "Film at Lincoln Center",
                 "Avant Gardner": "Pacha NYC", "Gramercy Theatre": "The Gramercy Theatre"}


def _borough_for(raw: dict):
    """'Brooklyn' / 'Manhattan' / 'Queens'..., '' if unknown, or None to drop."""
    area = raw.get("area") or ""
    if area in OUTER_BOROUGHS:
        return "Bronx" if area == "The Bronx" else area
    if area in MANHATTAN_AREAS:
        return "Manhattan"
    if not area:
        return None if raw.get("venue") in FAR_AWAY_VENUES else ""
    return None  # New Jersey, Long Island, Westchester...


def scrape_city(days: int = CITY_DAYS) -> list[Event]:
    events, dropped = [], 0
    today = datetime.now(NYC).date()
    for offset in range(days):
        day = today + timedelta(days=offset)
        try:
            raws = fetch_listing(f"events/music/{day.year}/{day.month}/{day.day}")
        except Exception as e:
            print(f"[donyc] city listing failed for {day}: {e}")
            continue
        for r in raws:
            borough = _borough_for(r)
            if borough is None or not r["venue"]:
                dropped += 1
                continue
            # Recurring listings repeat across days with their *first* date;
            # only keep the ones actually happening on this day.
            if r["local"].date() != day:
                continue
            ev = _to_event(r, VENUE_ALIASES.get(r["venue"], r["venue"]))
            ev.borough, ev.neighborhood = borough, r.get("district") or ""
            events.append(ev)
    print(f"[donyc] city calendar: {len(events)} shows over {days} days ({dropped} outside NYC skipped)")
    return events


def scrape() -> list[Event]:
    all_events = []
    for venue_name, slug in VENUES.items():
        try:
            raws = fetch_listing(f"venues/{slug}")
            all_events.extend(_to_event(r, venue_name) for r in raws)
        except Exception as e:
            print(f"[donyc] failed to scrape {venue_name}: {e}")
    all_events.extend(scrape_city())
    return all_events


if __name__ == "__main__":
    for e in scrape():
        print(e.date, e.time, "-", e.venue, "-", e.name, "|", e.genre)
