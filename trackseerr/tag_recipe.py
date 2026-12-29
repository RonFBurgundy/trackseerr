"""One tag recipe: the catalog-driven tag dict shared by Retag, Self-Heal and imports.

Retag compares files against ``catalog_tags``; imports (downloads, Manual Import, Inbox) write the
same dict for a file matched to a catalog track, so a fresh import never shows Retag differences.
Only the tag dict lives here: file placement, hardlink handling and ``prepare_file_for_tagging``
stay with the callers.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Optional

from trackseerr.album_titles import album_titles_match
from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID
from trackseerr.compilation_artist import compilation_display_artist
from trackseerr.library import build_tags_to_write, primary_artist
from trackseerr.redaction import safe_exc
from trackseerr.storage_common import clean_library_name
from trackseerr.tag_profile import tag_extras
from trackseerr.track_credits import tag_credit_style

logger = logging.getLogger(__name__)


def album_total_discs(db: Any, album_id: str) -> int:
    """Disc count of an album: the highest catalog disc number, minimum 1."""
    discs: list[int] = []
    for trk in db.list_library_tracks(album_id=album_id, limit=1000):
        try:
            discs.append(int(trk.get("disc_number") or 1))
        except (TypeError, ValueError):
            pass
    return max([1, *discs])


def resolve_album_artist_mbid(
    db: Any,
    album: dict[str, Any],
    artist: dict[str, Any],
    artist_cache: Optional[dict[str, dict[str, Any]]] = None,
) -> Optional[str]:
    if str(album.get("album_type") or "").strip().lower() == "compilation":
        return VARIOUS_ARTISTS_MBID
    alb_artist_id = album.get("artist_id")
    if not alb_artist_id or alb_artist_id == artist.get("id"):
        return artist.get("mbid")
    cache = artist_cache if artist_cache is not None else {}
    if alb_artist_id not in cache:
        alb_art = db.get_library_artist(alb_artist_id)
        if alb_art:
            cache[alb_artist_id] = alb_art
    album_artist = cache.get(alb_artist_id) or artist
    return album_artist.get("mbid") if album_artist else None


def resolve_album_artist(
    db: Any,
    enricher: Any,
    album: dict[str, Any],
    artist: dict[str, Any],
    media_settings: dict[str, Any] | None,
    base_mbid: str | None,
) -> tuple[str, str | None]:
    """Return (album_artist, album_artist_mbid), clearing the MBID when series/label overrides."""
    display_artist = compilation_display_artist(db, enricher, album, artist, media_settings or {})
    if display_artist:
        return display_artist, ""
    return artist["name"], base_mbid


def resolve_track_credit(
    db: Any,
    track_id: Any,
    title: str,
    media_settings: Optional[dict[str, Any]],
) -> tuple[Optional[str], str, Optional[str]]:
    m_settings = media_settings if media_settings is not None else db.get_media_management_settings()
    try:
        credits = db.list_track_artists(str(track_id))
    except sqlite3.Error as exc:
        logger.warning("Loading track artists for track %s failed: %s", track_id, exc)
        credits = []
    return tag_credit_style(credits, title, m_settings)


def catalog_tags(
    db: Any,
    enricher: Any,
    album: dict[str, Any],
    artist: dict[str, Any],
    track: dict[str, Any],
    media_settings: Optional[dict[str, Any]],
    *,
    total_discs: int,
    album_artist_name: str,
    album_artist_mbid: Optional[str],
    edition_cache: Optional[dict[Any, Optional[str]]] = None,
) -> dict[str, Any]:
    """The tag dict Retag proposes for ``track`` (a catalog row) of ``album`` by ``artist``."""
    m_settings = media_settings if media_settings is not None else db.get_media_management_settings()
    track_artist, track_title, track_mbid = resolve_track_credit(
        db, track["id"], str(track["title"]), m_settings
    )
    effective_artist = track_artist or artist["name"]
    tags = build_tags_to_write(
        artist=effective_artist,
        album_artist=album_artist_name,
        album=album["title"],
        title=track_title or track["title"],
        track_number=track.get("track_number"),
        total_tracks=album.get("total_tracks"),
        disc_number=track.get("disc_number"),
        total_discs=total_discs,
        musicbrainz_artistid=track_mbid or artist.get("mbid"),
        musicbrainz_albumartistid=album_artist_mbid,
        musicbrainz_albumid=album.get("mb_release_id"),
        musicbrainz_releasegroupid=album.get("mb_release_group_id"),
        musicbrainz_trackid=track.get("mb_recording_id"),
    )
    track_artist_row = db.get_library_artist(str(track["artist_id"])) if track.get("artist_id") else None
    tags.update(
        tag_extras(
            album=album,
            album_artist_name=album_artist_name,
            track_artist_name=effective_artist,
            artist=artist,
            track_artist_row=track_artist_row,
            settings=m_settings,
            enricher=enricher,
            cache=edition_cache,
        )
    )
    return tags


def _library_name_for_mbid(
    db: Any,
    mbid: str,
    name_cache: Optional[dict[str, Optional[str]]],
) -> Optional[str]:
    """The library's name for an artist MBID (cached per id), or None when there is none."""
    key = mbid.casefold()
    if name_cache is not None and key in name_cache:
        return name_cache[key]
    name: Optional[str] = None
    try:
        row = db.get_library_artist_by_mbid(mbid)
        if row and str(row.get("name") or "").strip():
            name = str(row["name"]).strip()
    except sqlite3.Error as exc:
        logger.warning("Library artist lookup for MBID %s failed: %s", mbid, safe_exc(exc))
    if name_cache is not None:
        name_cache[key] = name
    return name


def keep_credited_artist_names(
    db: Any,
    current_meta: Optional[dict[str, Any]],
    tags: dict[str, Any],
    name_cache: Optional[dict[str, Optional[str]]] = None,
) -> dict[str, Any]:
    """Keep the file's artist or album artist name when the MusicBrainz id matches and the name is what the library already calls that artist."""
    out = dict(tags)
    if not current_meta:
        return out

    pairs = (
        ("artist", current_meta.get("artist"), "musicbrainz_artistid", "artistsort"),
        (
            "albumartist",
            current_meta.get("album_artist") or current_meta.get("albumartist"),
            "musicbrainz_albumartistid",
            "albumartistsort",
        ),
    )
    for tag_key, raw_current_name, id_key, sort_key in pairs:
        current_name = str(raw_current_name or "").strip()
        current_id = str(current_meta.get(id_key) or "").strip()
        proposed_id = str(out.get(id_key) or "").strip()
        if not current_name or not current_id or current_id.casefold() != proposed_id.casefold():
            continue
        if current_id.casefold() == VARIOUS_ARTISTS_MBID.casefold():
            continue
        proposed_name = str(out.get(tag_key) or "").strip()
        if primary_artist(current_name).casefold() == primary_artist(proposed_name).casefold():
            continue
        library_name = _library_name_for_mbid(db, current_id, name_cache)
        if not library_name:
            continue
        if clean_library_name(primary_artist(current_name)) != clean_library_name(library_name):
            continue
        out[tag_key] = current_name
        current_sort = str(current_meta.get(sort_key) or "").strip()
        if current_sort:
            out[sort_key] = current_sort
    return out


CATALOG_CLEARED_TAG_KEYS = (
    "musicbrainz_albumid",
    "musicbrainz_releasegroupid",
    "musicbrainz_trackid",
    "totaltracks",
)


def clear_unlinked_catalog_tags(
    tags: dict[str, Any],
    recipe_tags: dict[str, Any],
    source_album: Optional[str] = None,
    catalog_album_title: str = "",
) -> None:
    """Clear source release/recording IDs and totaltracks when the catalog recipe has none and the
    source file came from a different (or untagged) album."""
    src = (source_album or "").strip()
    if src and catalog_album_title and album_titles_match(src, catalog_album_title):
        return
    for key in CATALOG_CLEARED_TAG_KEYS:
        if not recipe_tags.get(key):
            tags[key] = ""


def catalog_tags_for_import(
    db: Any,
    album: dict[str, Any],
    artist: dict[str, Any],
    track: dict[str, Any],
    media_settings: Optional[dict[str, Any]],
    *,
    enricher: Any = None,
) -> dict[str, Any]:
    """``catalog_tags`` with album artist, MBID and disc count resolved from catalog ids like Retag does."""
    total_discs = album_total_discs(db, str(track.get("album_id") or album["id"]))
    base_mbid = resolve_album_artist_mbid(db, album, artist)
    name, mbid = resolve_album_artist(db, enricher, album, artist, media_settings, base_mbid)
    return catalog_tags(
        db,
        enricher,
        album,
        artist,
        track,
        media_settings,
        total_discs=total_discs,
        album_artist_name=name,
        album_artist_mbid=mbid,
    )


def import_enricher(db: Any, media_settings: Optional[dict[str, Any]]) -> Any:
    """The shared MusicBrainz enricher only when a setting needs it (edition dates, series/label album artist)."""
    cfg = media_settings or {}
    if cfg.get("tag_date_source") == "edition" or cfg.get("compilation_album_artist") == "series_label":
        from trackseerr.mb_metadata_store import get_shared_enricher

        return get_shared_enricher(db)
    return None
