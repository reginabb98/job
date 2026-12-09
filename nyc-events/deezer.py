"""Deezer lookups: find an artist, their fan count, and their related artists.

Replaces Last.fm, which put artist lookups behind a paid Pro plan in Dec 2026.
Deezer's public API is free and needs no key. Two things we use it for:

- fan count  -> how big an act is (the popularity badge, hiding tiny openers)
- related    -> "people who like X also like Y", which powers the recs in
                taste.py (similar_to_your_artists)

Everything is cached in data/deezer_cache.json so each artist is looked up
once; the daily GitHub Action restores that file between runs.
"""
import json
import re
import time
import unicodedata
from pathlib import Path

import requests

CACHE_FILE = Path(__file__).parent / "data" / "deezer_cache.json"
API = "https://api.deezer.com"

# Deezer allows 50 requests / 5 seconds; stay comfortably under it.
MIN_GAP = 0.12
_last_call = 0.0
_cache = None
_dirty = 0
_disabled = None


def norm(name: str) -> str:
    """Comparable form of an artist name: no accents, case, punctuation or
    leading 'The'."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    s = s.lower().replace("&", "and")
    s = re.sub(r"^the\s+", "", s.strip())
    return re.sub(r"[^a-z0-9]", "", s)


def _load():
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(CACHE_FILE.read_text())
        except (OSError, ValueError):
            _cache = {}
        _cache.setdefault("artists", {})
        _cache.setdefault("related", {})
    return _cache


def save():
    if _cache is not None:
        CACHE_FILE.parent.mkdir(exist_ok=True)
        CACHE_FILE.write_text(json.dumps(_cache, separators=(",", ":"), sort_keys=True))


def _get(path: str, params=None):
    global _last_call, _disabled
    if _disabled:
        return None
    for attempt in range(3):
        wait = MIN_GAP - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()
        try:
            resp = requests.get(f"{API}{path}", params=params, timeout=10)
            data = resp.json()
        except Exception as e:
            print(f"[deezer] {path} failed: {e}")
            return None
        err = data.get("error") if isinstance(data, dict) else None
        if not err:
            return data
        if err.get("code") == 4:  # quota exceeded -> back off and retry
            time.sleep(5 * (attempt + 1))
            continue
        if err.get("code") == 800:  # "no data" — e.g. artist with no related
            return {"data": []}
        print(f"[deezer] {path}: {err}")
        return None
    _disabled = "rate limited repeatedly"
    print("[deezer] DISABLED for this run — rate limited repeatedly")
    return None


def _mark_dirty():
    global _dirty
    _dirty += 1
    if _dirty % 50 == 0:
        save()


def find_artist(name: str):
    """{"id", "name", "fans"} for the artist whose name matches exactly
    (ignoring case/accents/'The'), or None. Exact matching matters: listings
    contain junk like "TBD" or "Karaoke Night" that fuzzy search would happily
    map to some random artist."""
    key = norm(name)
    if not key or len(key) < 2:
        return None
    cache = _load()["artists"]
    if key in cache:
        return cache[key]
    data = _get("/search/artist", {"q": name, "limit": 8})
    if data is None:
        return None  # network/API trouble: don't cache, retry next run
    found = None
    for a in data.get("data", []):
        if norm(a.get("name")) == key:
            if found is None or a.get("nb_fan", 0) > found["fans"]:
                found = {"id": a["id"], "name": a["name"], "fans": a.get("nb_fan", 0)}
    cache[key] = found
    _mark_dirty()
    return found


def related(name: str) -> list[str]:
    """Normalized names of artists Deezer considers similar to `name`."""
    artist = find_artist(name)
    if not artist:
        return []
    cache = _load()["related"]
    sid = str(artist["id"])
    if sid in cache:
        return cache[sid]
    data = _get(f"/artist/{sid}/related", {"limit": 40})
    if data is None:
        return []
    names = [norm(a["name"]) for a in data.get("data", []) if a.get("name")]
    cache[sid] = names
    _mark_dirty()
    return names


def fans(name: str):
    artist = find_artist(name)
    return artist["fans"] if artist else None
