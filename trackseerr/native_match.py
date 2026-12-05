"""Matches playlist tracks against the NATIVE library (no media server involved).

This is what keeps "missing tracks" / monitoring / wanted working when no media server is configured: the
matcher is the one the iTunes import uses (normalized artist + album + title against indexed library files).
"""

from typing import Sequence

from trackseerr.itunes_import import TrackMatcher
from trackseerr.media_match import split_artist_credits
from trackseerr.media_servers.song_scoring import clean_title
from trackseerr.models import Track
from trackseerr.playlist_identity import LibraryHit, hit_from_track
from trackseerr.storage import Database
from trackseerr.track_matching import _title_qualifiers, find_owned_for_item


def _match_owned_fallback(
    db: Database, track: Track, first_artist: str
) -> tuple[str, str] | None:
    """Match an owned file by artist and normalized title regardless of album."""
    if not track.title:
        return None
    for artist in dict.fromkeys([track.artist, first_artist]):
        if not artist:
            continue
        row = find_owned_for_item(db, {"artist": artist}, track.title)
        if row is not None:
            return (str(row["id"]), "same_song")
    return None


def _match_request_link(db: Database, track: Track) -> tuple[str, str] | None:
    """Match via a music_requests row whose catalog_track_id points to an owned track."""
    if not track.artist or not track.title:
        return None
    if not hasattr(db, "get_request_linked_owned_track"):
        return None
    track_id = db.get_request_linked_owned_track(track.artist, track.title)
    if track_id is not None:
        return (track_id, "request_link")
    return None


def _match_credited_artist(
    db: Database, track: Track, first_artist: str
) -> tuple[str, str] | None:
    """Match an owned file whose track credits the playlist's artist."""
    if not track.title or not hasattr(db, "find_library_tracks_by_clean_title"):
        return None
    wanted_qualifiers = _title_qualifiers(track.title)
    titles = list(dict.fromkeys([track.title, clean_title(track.title) or track.title]))
    for artist in dict.fromkeys([track.artist, first_artist]):
        if not artist:
            continue
        for title in titles:
            if not title:
                continue
            rows = db.find_library_tracks_by_clean_title(title, credited_artist=artist)
            for row in rows:
                if row.get("has_file") and _title_qualifiers(row["title"]) == wanted_qualifiers:
                    return (str(row["id"]), "credited_artist")
    return None


def _match_with_fallbacks(db: Database, matcher: TrackMatcher, track: Track) -> tuple[str, str] | None:
    """Try ``TrackMatcher`` with raw metadata, then cleaned title and/or first credited artist."""
    cleaned_title = clean_title(track.title) or track.title
    credits = split_artist_credits(track.artist)
    first_artist = credits[0] if credits else track.artist
    attempts = [
        (track.title, track.artist),
        (cleaned_title, track.artist),
        (track.title, first_artist),
        (cleaned_title, first_artist),
    ]
    for title, artist in dict.fromkeys(attempts):
        if not title:
            continue
        matched = matcher.match(
            {
                "name": title,
                "artist": artist,
                "album_artist": "",
                "album": track.album,
            }
        )
        if matched is not None:
            return matched
    matched = _match_owned_fallback(db, track, first_artist)
    if matched is not None:
        return matched
    matched = _match_request_link(db, track)
    if matched is not None:
        return matched
    return _match_credited_artist(db, track, first_artist)


def resolve_playlist_library_hits(
    db: Database, tracks: Sequence[Track]
) -> tuple[dict[int, LibraryHit], set[int]]:
    """Resolve ``tracks`` against the native library once, returning ``(library_hits, library_missing)``."""
    matcher = TrackMatcher(db, [])
    hits: dict[int, LibraryHit] = {}
    missing: set[int] = set()
    for idx, track in enumerate(tracks):
        pin_hit = db.get_library_pin(track.title, track.artist) if hasattr(db, "get_library_pin") else None
        if pin_hit is not None:
            hits[idx] = pin_hit
            continue
        matched = _match_with_fallbacks(db, matcher, track)
        if matched is None:
            missing.add(idx)
            continue
        track_id, via = matched
        row = db.get_library_track(track_id)
        hit = hit_from_track(db, row, via=via) if row else None
        if hit is not None:
            hits[idx] = hit
        else:
            missing.add(idx)
    return hits, missing


def match_playlist_tracks_native(db: Database, tracks: list[Track]) -> tuple[list[Track], list[Track]]:
    """Splits ``tracks`` into ``(matched, missing)`` by looking each one up in the native library."""
    matcher = TrackMatcher(db, [])
    matched: list[Track] = []
    missing: list[Track] = []
    for track in tracks:
        if hasattr(db, "get_library_pin") and db.get_library_pin(track.title, track.artist) is not None:
            matched.append(track)
            continue
        if _match_with_fallbacks(db, matcher, track) is not None:
            matched.append(track)
        else:
            missing.append(track)
    return matched, missing
