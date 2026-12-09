"""Match scraped events against taste_profile.json and (optionally) filter
out very small/unknown concert acts using Last.fm listener counts.
"""
import json
import re
from pathlib import Path

import deezer
import lastfm_filter
import movie_taste
import tmdb_filter

PROFILE_FILE = Path(__file__).parent / "taste_profile.json"
VIBES_FILE = Path(__file__).parent / "artist_vibes.json"
CONCERT_GENRE_PROFILE_FILE = Path(__file__).parent / "data" / "concert_genre_profile.json"

GENRE_MATCH_THRESHOLD = 0.10

_profile = None
_vibes = None
_concert_genre_profile = None


def _load_profile():
    global _profile
    if _profile is None:
        _profile = json.loads(PROFILE_FILE.read_text())
    return _profile


def _load_vibes():
    global _vibes
    if _vibes is None:
        _vibes = json.loads(VIBES_FILE.read_text()) if VIBES_FILE.exists() else {}
    return _vibes


def _load_concert_genre_profile():
    global _concert_genre_profile
    if _concert_genre_profile is None:
        _concert_genre_profile = (json.loads(CONCERT_GENRE_PROFILE_FILE.read_text())
                                   if CONCERT_GENRE_PROFILE_FILE.exists() else {})
    return _concert_genre_profile


def split_artists(event_name: str) -> list[str]:
    """Break a listing name like 'Wombo, shower curtain (The Rooftop)' or
    'X with special guests Y and Z' into individual artist name guesses."""
    name = re.sub(r"\s*\[[^\]]*\]\s*$", "", event_name)  # strip trailing "[35mm Print]"
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name)  # strip trailing "(Room)"
    name = re.sub(r"^.*?\bpresents?\b.*?:", "", name, flags=re.I)  # drop "X presents Y:" prefix entirely
    parts = re.split(r",|&|:|\bwith\b|\bx\b|\bb2b\b|/|\bft\.?\b|\bfeat\.?\b", name, flags=re.I)
    return [p.strip() for p in parts if p.strip()]


def _candidate_matches(candidate: str, artist: str) -> bool:
    c, a = candidate.lower().strip(), artist.lower().strip()
    if c == a:
        return True
    return bool(re.match(rf"^{re.escape(a)}\b", c))


def taste_match(event_name: str):
    """Return ('loved'|'exploring'|'throwback_vibe', matched_artist) or (None, None).

    Matches against individual split-out artist names (not a raw substring
    search on the whole listing) so short/common band names like "Hole" or
    "Garbage" don't false-positive on unrelated listings ("The Hole", "King
    Garbage").
    """
    profile = _load_profile()
    candidates = split_artists(event_name)

    for tier, key in [
        ("loved", "loved_artists"),
        ("exploring", "exploring_rockier_alt"),
        ("throwback_vibe", "throwback_alt_reference_points"),
        ("casual", "casually_liked"),
    ]:
        for artist in profile.get(key, []):
            for candidate in candidates:
                if _candidate_matches(candidate, artist):
                    return tier, artist
    return None, None


def is_low_profile(event_name: str, threshold: int) -> bool:
    """True if none of the event's artists meet the Last.fm listener threshold
    (and Last.fm lookup is actually configured/available)."""
    if not lastfm_filter.is_configured():
        return False  # can't verify -> don't hide anything

    for artist in split_artists(event_name):
        listeners = lastfm_filter.get_artist_listeners(artist)
        if listeners is None:
            continue  # unknown to Last.fm -> don't penalize on this artist alone
        if listeners >= threshold:
            return False
    return True


def genre_similarity_match(event_name: str):
    """For an artist not in your explicit taste_profile lists: check their
    Last.fm tags against your loved/exploring genre affinity profile
    (built by build_concert_genre_profile.py). Returns
    (matched_artist, tags, score, similar_artists) or (None, None, None, None).

    similar_artists names up to 3 of your loved/exploring artists that share
    the overlapping tags, so the match can say *who* it resembles instead of
    a vague "close to what you already like".

    Requires Last.fm configured and a genre profile built — degrades to no
    match without either.
    """
    if not lastfm_filter.is_configured():
        return None, None, None, None
    genre_profile = _load_concert_genre_profile()
    if not genre_profile:
        return None, None, None, None

    profile = _load_profile()
    avoid = [g.lower() for g in profile.get("avoid_genres", [])]

    best = (None, None, 0, [])
    for candidate in split_artists(event_name):
        tags = lastfm_filter.get_artist_tags(candidate)
        if not tags:
            continue
        tags_lower = " ".join(tags).lower()
        if any(g in tags_lower for g in avoid):
            continue

        score = 0
        overlap_count = {}
        overlap_weight = {}
        for t in tags:
            entry = genre_profile.get(t)
            if not entry:
                continue
            score += entry["weight"]
            for a in entry.get("artists", []):
                overlap_count[a] = overlap_count.get(a, 0) + 1
                overlap_weight[a] = overlap_weight.get(a, 0) + entry["weight"]

        # Rank by how many tags each artist actually shares with this
        # candidate (not just first-tag order) — a single shared common tag
        # like "experimental" shouldn't outrank someone sharing 2+ tags.
        ranked = sorted(overlap_count, key=lambda a: (-overlap_count[a], -overlap_weight[a]))
        similar_artists = ranked[:3]

        if score > best[2]:
            best = (candidate, tags, score, similar_artists)

    if best[2] >= GENRE_MATCH_THRESHOLD:
        return best
    return None, None, None, None


def is_disliked_genre(genre: str) -> bool:
    if not genre:
        return False
    profile = _load_profile()
    avoid = [g.lower() for g in profile.get("avoid_genres", [])]
    genre_lower = genre.lower()
    return any(g in genre_lower for g in avoid)


def popularity_label(fans):
    """Rough size tier from a Deezer fan count, for display. (Deezer counts run
    ~10-20x smaller than Last.fm listeners, hence the lower cut-offs.)"""
    if fans is None:
        return None
    if fans < 500:
        return "Just starting out"
    if fans < 5_000:
        return "Building a following"
    if fans < 50_000:
        return "Well-established"
    if fans < 500_000:
        return "Well-known"
    return "Major artist"


# --- Recommendations: "people who like your artists also like this one" ----
# Each artist in taste_profile.json is a seed. Deezer gives every artist ~20
# related artists. A show is recommended when its artist is related to your
# seeds — directly (it's on a seed's list, or a seed is on its list) or
# indirectly (it shares 2+ related artists with a seed: Rhye and Charlotte
# Day Wilson are both "related" to Arlo Parks and Jordan Rakei).
SEED_WEIGHTS = {
    "loved_artists": 3,
    "exploring_rockier_alt": 2,
    "casually_liked": 2,
    "throwback_alt_reference_points": 1,
}
REC_THRESHOLD = 5     # one thin link (e.g. a single shared neighbor) isn't enough
STRONG_REC = 20       # several of your artists point at it (top ~third of picks)
LOW_PROFILE_FANS = 150
OPENER_WEIGHT = 0.7   # a match on the 2nd/3rd act counts for less than the headliner

# Taste-profile names that Deezer resolves to the wrong act (checked by hand):
# "GIFT" -> The Gift (Portuguese pop), "Inside Out" -> 1990 hardcore band.
SEED_SKIP = {"gift", "insideout"}

# Bits of listing text that look like artist names but aren't
# ("Friends & Family: An R&B Night", "X and special guests").
NOT_ARTISTS = {"family", "friends", "guests", "specialguests", "specialguest", "more",
               "tba", "tbd", "andmore", "live", "dj", "djs", "band", "hosts", "host",
               "residents", "lineup", "openers", "opener", "allages", "soldout"}
_seeds = None


def _load_seeds():
    """[(display_name, weight, normalized_name, related_set)] for every
    artist in your taste profile (looked up once, then cached)."""
    global _seeds
    if _seeds is None:
        profile = _load_profile()
        _seeds = []
        for key, weight in SEED_WEIGHTS.items():
            for name in profile.get(key, []):
                if deezer.norm(name) in SEED_SKIP:
                    continue
                lookup = lastfm_filter.ARTIST_NAME_OVERRIDES.get(name.lower(), name)
                rel = set(deezer.related(lookup))
                if rel:
                    _seeds.append((name, weight, deezer.norm(lookup), rel))
        print(f"[taste] {len(_seeds)} of your artists have Deezer related-artist data")
    return _seeds


NEIGHBORHOOD_MIN = 3.0   # an artist must be "related" to your artists this many weighted times
NEIGHBORHOOD_WEIGHT = 1.0
_hood = None


def _neighborhood():
    """Your taste neighborhood: artists that keep showing up as "related" across
    many of your artists (weighted by how much you like each). Lets us predict
    acts that aren't close to any single favorite but sit right in the middle of
    your overall taste."""
    global _hood
    if _hood is None:
        counts, voters = {}, {}
        for _, w, sn, srel in _load_seeds():
            for a in srel:
                counts[a] = counts.get(a, 0) + w
                voters[a] = voters.get(a, 0) + 1
        own = {sn for _, _, sn, _ in _load_seeds()}
        # Needs at least two of your artists pointing at it, so one favorite
        # (e.g. Bread) can't drag its whole soft-rock circle in by itself.
        _hood = {a: c for a, c in counts.items() if c >= NEIGHBORHOOD_MIN and voters[a] >= 2}
        for a in own:
            _hood[a] = max(_hood.get(a, 0), 6)
        print(f"[taste] taste neighborhood: {len(_hood)} artists")
    return _hood


def similar_to_your_artists(event_name: str):
    """(artist, score, [up to 3 of your artists it resembles]) for the best-
    matching act on the bill, or None if nothing clears REC_THRESHOLD."""
    seeds = _load_seeds()
    best = None
    for i, cand in enumerate(split_artists(event_name)[:3]):
        cn = deezer.norm(cand)
        if cn in NOT_ARTISTS or (i > 0 and len(cn) < 4):
            continue
        if not deezer.find_artist(cand):
            continue
        rel = set(deezer.related(cand))
        score, why = 0.0, {}
        for seed, w, sn, srel in seeds:
            if sn == cn:
                continue
            s = 0.0
            if cn in srel:
                s += 2 * w
            if sn in rel:
                s += 2 * w
            overlap = len(rel & srel)
            if overlap >= 2:
                s += w * overlap * 0.5
            if s:
                why[seed] = why.get(seed, 0) + s
                score += s
        # Wider prediction: how much of this act's own circle sits in your
        # taste neighborhood (counts across ALL your artists, not just one).
        hood = _neighborhood()
        hits = [a for a in rel if a in hood and a != cn]
        if len(hits) >= 3:
            score += NEIGHBORHOOD_WEIGHT * sum(min(hood[a], 6) for a in hits) / 3
        if i > 0:
            score *= OPENER_WEIGHT
        if score >= REC_THRESHOLD and (best is None or score > best[1]):
            top = sorted(why, key=lambda a: -why[a])[:3]
            best = (cand, round(score, 1), top)
    return best


CLUB_NIGHT = re.compile(r"\bdj\b|\bdjs\b|dj set|\bb2b\b|all night long|open to close|"
                        r"\bextended set\b|\brave\b|\btechno\b|\bhouse music\b", re.I)


CLUB_VENUES = {"Pacha NYC", "Nowadays", "Good Room", "House of Yes", "Superior Ingredients",
               "Basement", "Bossa Nova Civic Club", "Jupiter Disco", "Mansions", "Silo Brooklyn",
               "SILO Brooklyn", "The Brooklyn Mirage", "Le Bain @ The Standard Hotel"}


def is_club_night(event_dict: dict) -> bool:
    """DJ / club nights (the one kind of electronic you've said you skip).
    Uses the listing's own wording and doNYC's "DJ / Parties" category —
    not the broad "Electronic / Dance" label, which also covers acts like
    Rhye or Bjork."""
    genre = (event_dict.get("genre") or "").lower()
    if "dj / parties" in genre or CLUB_NIGHT.search(event_dict.get("name", "")):
        return True
    # Dance clubs: an "electronic" booking there is a DJ, even when the listing
    # just says "Shimza & Co".
    return event_dict.get("venue") in CLUB_VENUES and "electronic" in genre


def movie_reach_label(vote_count):
    """Rough 'how big vs. niche' tier from TMDb's vote_count, for display."""
    if vote_count is None:
        return None
    if vote_count < 50:
        return "Rare / very niche"
    if vote_count < 500:
        return "Niche / arthouse"
    if vote_count < 3_000:
        return "Mid-size release"
    if vote_count < 15_000:
        return "Wide release"
    return "Blockbuster"


def annotate(event_dict: dict) -> dict:
    """Add taste_flag / matched_artist / low_profile / vibe_note (concerts) or
    movie_taste_flag / movie_rating (movies) fields to an event dict."""
    profile = _load_profile()

    if event_dict["type"] == "movie":
        tier, rating = movie_taste.match(event_dict["name"], event_dict.get("year", ""))

        # Always fetch genre/synopsis for display, regardless of tier — this
        # also backfills year for venues (Film Forum, IFC, Nitehawk) whose own
        # site doesn't show one.
        details = tmdb_filter.get_movie_details(event_dict["name"], event_dict.get("year", ""))
        if details and not event_dict.get("year"):
            event_dict["year"] = details.get("year", "")

        if tier is None:
            discover_tier, _ = movie_taste.discover_match(event_dict["name"], event_dict.get("year", ""))
            tier = discover_tier
            rating = None

        event_dict["taste_flag"] = None
        event_dict["matched_artist"] = None
        event_dict["low_profile"] = False
        event_dict["movie_taste_flag"] = tier
        event_dict["movie_rating"] = rating
        event_dict["movie_genres"] = details.get("display_genres") if details else None
        event_dict["movie_overview"] = details.get("overview") if details else None
        event_dict["movie_poster"] = details.get("poster_url") if details else None
        event_dict["movie_director"] = details.get("director") if details else None
        event_dict["movie_cast"] = details.get("cast") if details else None
        event_dict["movie_keywords"] = details.get("keywords") if details else None
        event_dict["movie_similar"] = details.get("similar") if details else None
        event_dict["movie_country"] = details.get("country") if details else None
        event_dict["movie_reach"] = movie_reach_label(details.get("vote_count")) if details else None
        return event_dict

    candidates = split_artists(event_dict["name"])
    event_dict["display_name"] = candidates[0] if candidates else event_dict["name"]

    tier, artist = taste_match(event_dict["name"])
    vibe_note = _load_vibes().get(artist) if artist else None
    because = None
    rec_score = None

    # DJ / club nights never become "similar" picks (an artist you listed
    # yourself still shows up, even if it's a DJ set).
    club = is_club_night(event_dict)
    if tier is None and not club:
        rec = similar_to_your_artists(event_dict["name"])
        if rec:
            artist, rec_score, because = rec
            tier = "similar"

    headliner = artist or (candidates[0] if candidates else event_dict["name"])
    fan_count = deezer.fans(headliner)

    event_dict["taste_flag"] = tier
    event_dict["matched_artist"] = artist
    event_dict["similar_artists"] = because      # your artists this one resembles
    event_dict["rec_score"] = rec_score
    event_dict["rec_strength"] = ("strong" if rec_score and rec_score >= STRONG_REC
                                  else "some" if rec_score else None)
    event_dict["artist_listeners"] = fan_count   # Deezer fans (kept old key for the page)
    event_dict["artist_popularity"] = popularity_label(fan_count)
    event_dict["artist_tags"] = None
    event_dict["genre_match_tags"] = None
    event_dict["genre_match_score"] = None
    event_dict["vibe_note"] = vibe_note
    event_dict["movie_taste_flag"] = None
    event_dict["movie_rating"] = None

    # Hide only tiny unknown acts that also aren't a taste match — explicit
    # favorites and "similar" recs always show, however small.
    event_dict["low_profile"] = (tier is None and fan_count is not None
                                 and fan_count < LOW_PROFILE_FANS)
    event_dict["genre_dislike"] = tier is None and club
    return event_dict
