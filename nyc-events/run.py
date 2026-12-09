"""Run all scrapers, annotate with taste/distance, and write data/events.json."""
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from scrapers import bowery_presents, elsewhere, public_records, broadway, donyc
from scrapers import metrograph, film_forum, ifc_center, nitehawk
from scrapers.base import time_sort_key, extract_trailing_year, format_time_display
import genres
import taste
import venues

DATA_FILE = Path(__file__).parent / "data" / "events.json"

SCRAPERS = [
    bowery_presents,
    elsewhere,
    public_records,
    broadway,
    donyc,
    metrograph,
    film_forum,
    ifc_center,
    nitehawk,
]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _loose_key(d: dict):
    if d["type"] != "concert":
        return ("id", d["id"])
    # split_artists drops "X Presents:" prefixes and "(The Hall)" suffixes, so
    # "Scenic Route Presents: Mark William Lewis, ..." == "Mark William Lewis, ..."
    headliner = (taste.split_artists(d["name"]) or [d["name"]])[0]
    return (_norm(d["venue"]), d["date"], _norm(headliner)[:24])


def main():
    all_events = []
    for module in SCRAPERS:
        name = module.__name__.split(".")[-1]
        try:
            events = module.scrape()
            print(f"[run] {name}: {len(events)} events")
            all_events.extend(events)
        except Exception as e:
            print(f"[run] {name} FAILED: {e}")

    seen = {}
    seen_loose = set()
    for e in all_events:
        d = e.to_dict()
        d["time"] = format_time_display(d["time"])
        d["time_minutes"] = time_sort_key(d["time"])
        # The same show can arrive twice — from a venue's own listing and from
        # doNYC's city-wide calendar, with slightly different titles/times.
        # Keep the first one (venue scrapers run first and have better data).
        loose = _loose_key(d)
        if loose in seen_loose:
            continue
        seen_loose.add(loose)
        if d["type"] == "movie":
            d["name"], d["year"] = extract_trailing_year(d["name"], d.get("year", ""))
        d["distance_mi"] = venues.distance_miles(d["venue"])
        d["transit_min"] = venues.transit_minutes(d["venue"])
        d["borough"] = d.get("borough") or venues.borough(d["venue"])
        taste.annotate(d)
        if d["type"] == "concert":
            d["genres"] = genres.concert_genres(d)
            d["tags"] = genres.display_tags(d)
        seen[d["id"]] = d  # de-dupe by content hash

    # Defensive floor against any scraper date-parsing bug (a hardcoded or
    # misinferred year can stamp a listing into the past) — a couple days
    # of slack covers today's already-started shows without needing
    # per-event timezone math.
    cutoff = (date.today() - timedelta(days=2)).isoformat()
    seen = {k: d for k, d in seen.items() if d["date"] >= cutoff}

    result = sorted(seen.values(), key=lambda d: (d["date"], d["time_minutes"]))

    DATA_FILE.parent.mkdir(exist_ok=True)
    DATA_FILE.write_text(json.dumps({
        "generated_at": datetime.now().isoformat(),
        "events": result,
    }, indent=2))
    print(f"[run] wrote {len(result)} events to {DATA_FILE}")


if __name__ == "__main__":
    main()
