"""Turn each concert's messy genre info into a short list of broad buckets
("Indie", "Electronic", "Jazz"...) that the site can show as filter chips.

Sources, in the order we trust them:
  1. Last.fm artist tags (most specific, but only when the API key works)
  2. The venue/aggregator's own genre label (DoNYC, Elsewhere)
Both are free text, so we match keywords rather than exact names.
"""

# Bucket -> keywords that put a raw tag in it. Order matters: the first bucket
# whose keyword appears in a tag wins, so more specific buckets come first
# ("indie pop" is Indie, not Pop; "punk rock" is Punk, not Rock).
BUCKETS = [
    ("Comedy", ["comedy", "stand-up", "standup"]),
    ("Performance", ["theatre", "theater", "performing arts", "cabaret",
                     "burlesque", "drag", "dance performance"]),
    ("Jazz", ["jazz", "bebop", "post-bop", "swing"]),
    ("Experimental", ["experimental", "avant", "noise", "improv", "drone",
                      "contemporary classical", "classical", "new music",
                      "eai", "electroacoustic", "minimalism"]),
    ("Metal", ["metal", "doom", "sludge", "grindcore"]),
    ("Punk", ["punk", "hardcore", "emo", "screamo", "post-hardcore"]),
    ("Hip Hop", ["hip hop", "hip-hop", "hiphop", "rap", "trap"]),
    ("R&B / Soul", ["r&b", "rnb", "soul", "funk", "neo-soul", "motown"]),
    ("Electronic", ["electronic", "house", "techno", "dance", "edm", "ambient",
                    "electro", "dj", "dubstep", "drum and bass", "trance",
                    "idm", "downtempo", "synth"]),
    ("Indie", ["indie", "alternative", "shoegaze", "dream pop", "bedroom pop",
               "post-punk", "lo-fi", "slowcore", "art pop"]),
    ("Folk", ["folk", "americana", "singer-songwriter", "bluegrass", "blues",
              "acoustic"]),
    ("Country", ["country", "western swing", "honky"]),
    ("Latin", ["latin", "reggaeton", "salsa", "cumbia", "bossa", "brazil",
               "mpb", "tango"]),
    ("World", ["world", "afro", "reggae", "dub", "african", "griot",
               "bhangra", "k-pop", "j-pop", "arabic", "balkan"]),
    ("Rock", ["rock", "psych", "garage", "grunge", "krautrock", "surf"]),
    ("Pop", ["pop"]),
]

# Last.fm tags that say nothing about sound ("seen live", places, decades).
_NOISE = {"seen live", "favorites", "favourite", "american", "british", "usa",
          "uk", "nyc", "new york", "brooklyn", "male vocalists",
          "female vocalists", "canadian", "australian", "under 2000 listeners"}

MAX_BUCKETS = 3


def bucket_tag(tag: str):
    t = tag.strip().lower()
    if not t or t in _NOISE:
        return None
    for name, keywords in BUCKETS:
        if any(k in t for k in keywords):
            return name
    return None


def concert_genres(event: dict) -> list[str]:
    """Up to MAX_BUCKETS broad genres for a concert, most relevant first."""
    raw = list(event.get("artist_tags") or [])[:6]
    raw += [g.strip() for g in (event.get("genre") or "").split(",")]
    out = []
    for tag in raw:
        b = bucket_tag(tag)
        if b and b not in out:
            out.append(b)
        if len(out) >= MAX_BUCKETS:
            break
    return out


def display_tags(event: dict, limit: int = 3) -> list[str]:
    """Specific, readable tags to print on the card (e.g. "shoegaze"),
    falling back to the broad buckets when Last.fm has nothing."""
    tags = [t for t in (event.get("artist_tags") or [])
            if t.strip().lower() not in _NOISE and bucket_tag(t)]
    if tags:
        return [t.lower() for t in tags[:limit]]
    return [g.lower() for g in event.get("genres", [])[:limit]]
