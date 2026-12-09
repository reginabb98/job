"""Last.fm lookup: genre tags + listener counts per artist.

Replaces the original Spotify-based approach — Spotify removed `followers`
and `genres` from its public Web API artist responses entirely (confirmed
live, not a Premium-tier issue), so there's nothing there to build on
anymore. Last.fm's API has been stable for years and gives us both signals
for free with a single API key.

Credentials: sign up free at https://www.last.fm/api/account/create,
copy the API key it gives you, put it in lastfm_credentials.json as
{"api_key": "..."} or set LASTFM_API_KEY env var.
"""
import json
import os
from pathlib import Path

import requests

CREDS_FILE = Path(__file__).parent / "lastfm_credentials.json"
CACHE_FILE = Path(__file__).parent / "data" / "artist_lastfm_cache.json"

_cache = None

# Last.fm error codes that mean the API key itself is unusable right now
# (https://www.last.fm/api/errorcodes): 10 invalid key, 26 suspended key,
# 29 rate limit exceeded, 33 "Pro Required" (since Dec 2026 artist.getinfo
# needs a paid Last.fm Pro subscription). Once we see one, skip the rest.
FATAL_ERRORS = {10, 26, 29, 33}
_disabled_reason = None
MAX_BLOCKED_IN_A_ROW = 5
_consecutive_blocked = 0

# Last.fm matches on exact spelling including diacritics — venues/our own
# taste list often type these plain-ASCII, which returns empty results.
ARTIST_NAME_OVERRIDES = {
    "beyonce": "Beyoncé",
    "bjork": "Björk",
    "rosalia": "Rosalía",
    "hermanos gutierrez": "Hermanos Gutiérrez",
    "silvia perez cruz": "Silvia Pérez Cruz",
    "rita payes": "Rita Payés",
}


def _load_api_key():
    key = os.environ.get("LASTFM_API_KEY")
    if key:
        return key
    if CREDS_FILE.exists():
        return json.loads(CREDS_FILE.read_text()).get("api_key")
    return None


def is_configured() -> bool:
    return bool(_load_api_key())


def _load_cache():
    global _cache
    if _cache is None:
        _cache = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}
    return _cache


def _save_cache():
    CACHE_FILE.parent.mkdir(exist_ok=True)
    CACHE_FILE.write_text(json.dumps(_cache, indent=2))


def _get_artist_info(artist_name: str):
    """Return {"listeners": int, "tags": [...]} for the artist, or None."""
    key = artist_name.strip().lower()
    artist_name = ARTIST_NAME_OVERRIDES.get(key, artist_name)
    cache = _load_cache()
    if key in cache:
        return cache[key]

    global _disabled_reason
    api_key = _load_api_key()
    if not api_key or _disabled_reason:
        return None

    result = None
    try:
        resp = requests.get(
            "https://ws.audioscrobbler.com/2.0/",
            params={
                "method": "artist.getinfo",
                "artist": artist_name,
                "api_key": api_key,
                "format": "json",
            },
            timeout=10,
        )
        try:
            data = resp.json()
        except ValueError:
            data = {}
        err = data.get("error")
        if err in FATAL_ERRORS:
            # The key itself is bad (invalid / suspended / rate-limited) —
            # every further call would fail the same way, so stop now and say
            # why once, instead of logging ~1,200 identical 403s per run.
            _disabled_reason = f"error {err}: {data.get('message', 'no message')}"
            print(f"[lastfm] DISABLED for this run — {_disabled_reason}. "
                  "Concerts will have no Last.fm tags/taste matches until the "
                  "LASTFM_API_KEY secret is replaced with a working key "
                  "(error 33 = the key owner needs a Last.fm Pro subscription).")
            return None
        global _consecutive_blocked
        if resp.status_code in (403, 429):
            # A 403 without Last.fm's JSON error body means something in front
            # of the API (CDN / bot protection) refused the request — e.g. it
            # blocks the cloud servers GitHub Actions runs on. Give it a few
            # tries in case it's momentary, then stop and show what came back.
            _consecutive_blocked += 1
            if _consecutive_blocked >= MAX_BLOCKED_IN_A_ROW:
                snippet = " ".join(resp.text.split())[:300]
                _disabled_reason = (f"HTTP {resp.status_code} on {_consecutive_blocked} lookups in a row "
                                    f"(not a Last.fm key error). Server said: {snippet!r}")
                print(f"[lastfm] DISABLED for this run — {_disabled_reason}")
            return None
        _consecutive_blocked = 0
        resp.raise_for_status()
        artist = data.get("artist")
        if artist:
            listeners = int(artist.get("stats", {}).get("listeners", 0))
            tags = [t["name"] for t in artist.get("tags", {}).get("tag", [])]
            result = {"listeners": listeners, "tags": tags}
    except Exception as e:
        # Network hiccup etc. — don't cache, so the next run retries.
        print(f"[lastfm] lookup failed for {artist_name!r}: {e}")
        return None

    cache[key] = result
    _save_cache()
    return result


def get_artist_listeners(artist_name: str):
    result = _get_artist_info(artist_name)
    return result["listeners"] if result else None


def get_artist_tags(artist_name: str):
    result = _get_artist_info(artist_name)
    return result["tags"] if result else None
