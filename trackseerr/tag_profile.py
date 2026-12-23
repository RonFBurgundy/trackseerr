"""Shared tag-profile helpers for import, manual import, and Retag."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

import httpx

from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID
from trackseerr.library import normalize_tag_date, primary_artist
from trackseerr.tag_options import id3_version_number, pick_genres, sort_name

logger = logging.getLogger(__name__)


# Edition lookup could not tell which date the release has (lookup failed, empty list, release absent).
_EDITION_UNAVAILABLE: Any = object()


def _match_edition_date(releases: Any, rel_id: Any) -> Any:
    """Edition date of ``rel_id``; ``None`` when the release has no date; ``_EDITION_UNAVAILABLE`` when absent."""
    for rel in releases or ():
        if isinstance(rel, dict) and rel.get("id") == rel_id:
            raw_date = rel.get("date")
            return (normalize_tag_date(raw_date) or None) if raw_date else None
    return _EDITION_UNAVAILABLE


def _lookup_edition_date(
    album: dict[str, Any],
    enricher: Any | None,
    cache: dict[Any, str | None] | None,
) -> Any:
    rel_id = album.get("mb_release_id")
    rg_id = album.get("mb_release_group_id")
    if not rel_id or not rg_id or enricher is None:
        return None  # nothing to look up: the caller keeps the original date

    album_id = album.get("id")
    cache_key = album_id if album_id is not None else (rg_id, rel_id)
    if cache is not None and cache_key in cache:
        return cache[cache_key]

    try:
        releases = enricher.get_release_group_releases(rg_id)
        edition_date = _match_edition_date(releases, rel_id)
    except (httpx.HTTPError, OSError, ValueError, KeyError, sqlite3.Error) as exc:
        logger.warning("Edition date lookup failed for album %s: %s", album_id or rel_id, exc)
        return _EDITION_UNAVAILABLE

    # An unavailable result (the enricher swallows errors and returns []) is never cached, so a later run retries.
    if cache is not None and edition_date is not _EDITION_UNAVAILABLE:
        cache[cache_key] = edition_date
    return edition_date


def album_tag_dates(
    album: dict[str, Any] | None,
    settings: dict[str, Any] | None,
    enricher: Any | None = None,
    cache: dict[Any, str | None] | None = None,
) -> tuple[str | None, str | None]:
    """Return ``(date, originaldate)`` for an album under the active tag settings."""
    if not album:
        return None, None

    raw_original = album.get("release_date") or album.get("year")
    original = (normalize_tag_date(raw_original) or None) if raw_original is not None else None

    date = original
    if (settings or {}).get("tag_date_source") == "edition":
        edition_date = _lookup_edition_date(album, enricher, cache)
        if edition_date is _EDITION_UNAVAILABLE:
            logger.debug("Edition date unavailable for album %s; leaving the year tag unchanged", album.get("id"))
            date = None
        elif edition_date:
            date = edition_date

    return date, original


def _is_compilation_album(album: dict[str, Any] | None, artist: dict[str, Any] | None) -> bool:
    """True for compilations and Various Artists albums, whose artist genres are meaningless junk."""
    if str((album or {}).get("album_type") or "").lower() == "compilation":
        return True
    row = artist or {}
    return row.get("mbid") == VARIOUS_ARTISTS_MBID or str(row.get("name") or "").strip().lower() == "various artists"


def tag_extras(
    *,
    album: dict[str, Any] | None,
    album_artist_name: str | None,
    track_artist_name: str | None,
    artist: dict[str, Any] | None,
    settings: dict[str, Any] | None,
    enricher: Any | None = None,
    cache: dict[Any, str | None] | None = None,
    track_artist_row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute extra tag values (dates, genre, sort names), omitting None/empty values."""
    cfg = settings or {}
    extras: dict[str, Any] = {}

    date, originaldate = album_tag_dates(album, cfg, enricher=enricher, cache=cache)
    if date is not None:
        extras["date"] = date
    if originaldate is not None:
        extras["originaldate"] = originaldate

    if _is_compilation_album(album, artist):
        genres_csv = (track_artist_row or {}).get("genres")
    else:
        genres_csv = (album or {}).get("genres") or (artist or {}).get("genres")
    picked = pick_genres(genres_csv, cfg.get("tag_genre") or "off")
    if picked:
        extras["genre"] = picked

    if cfg.get("tag_sort_names"):
        for key, value in (
            ("artistsort", primary_artist(track_artist_name)),
            ("albumartistsort", primary_artist(album_artist_name)),
            ("albumsort", (album or {}).get("title")),
        ):
            sorted_val = sort_name(value)
            if sorted_val is not None:
                extras[key] = sorted_val

    return extras


def id3_version_for(settings: dict[str, Any] | None) -> int:
    """Return numeric ID3v2 minor version (3 or 4) from media management settings."""
    return id3_version_number((settings or {}).get("id3_version"))
