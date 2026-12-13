"""Helpers for 'Getting it myself' (collecting_since) album grab suppression."""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING, Any, Optional

from trackseerr.item_history import (
    TRIGGER_ISSUE,
    TRIGGER_MANUAL,
    TRIGGER_PLAYLIST,
    TRIGGER_RETRY,
    TRIGGER_UPGRADE,
    TRIGGER_WANTED,
    GrabTrigger,
)
from trackseerr.lidarr_release import titles_match
from trackseerr.storage_common import clean_library_name

if TYPE_CHECKING:
    from trackseerr.storage import Database

logger = logging.getLogger(__name__)


def _resolve_album(
    db: Database,
    *,
    album_id: Optional[str] = None,
    track_id: Optional[str] = None,
    artist: Optional[str] = None,
    album: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    if album_id:
        found = db.get_library_album(album_id)
        if found is not None:
            return found
    if track_id:
        track = db.get_library_track(track_id)
        if track and track.get("album_id"):
            found = db.get_library_album(track["album_id"])
            if found is not None:
                return found
    if artist and album:
        return _collecting_album_by_name(db, artist, album)
    return None


def _collecting_album_by_name(db: Database, artist: str, album: str) -> Optional[dict[str, Any]]:
    """Return a collecting album of any library artist named ``artist`` whose title matches ``album``."""
    artist_ids: list[str] = []
    artist_row = db.get_library_artist_by_name(artist)
    if artist_row is not None:
        artist_ids.append(str(artist_row["id"]))
    with db.reader() as conn:
        for row in conn.execute(
            "SELECT id FROM library_artists WHERE clean_name = ?", (clean_library_name(artist),)
        ).fetchall():
            if str(row["id"]) not in artist_ids:
                artist_ids.append(str(row["id"]))
        album_clean = clean_library_name(album)
        for artist_id in artist_ids:
            for row in conn.execute(
                "SELECT * FROM library_albums WHERE artist_id = ? AND collecting_since IS NOT NULL",
                (artist_id,),
            ).fetchall():
                title = row["title"]
                if clean_library_name(title) == album_clean or titles_match(title, album):
                    return dict(row)
    return None


def find_collecting_album(
    db: Optional[Database],
    *,
    album_id: Optional[str] = None,
    track_id: Optional[str] = None,
    artist: Optional[str] = None,
    album: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Return collecting metadata if the resolved library album is marked 'getting it myself'."""
    if db is None:
        return None
    try:
        target = _resolve_album(
            db,
            album_id=album_id,
            track_id=track_id,
            artist=artist,
            album=album,
        )
    except sqlite3.Error as exc:
        logger.warning("Failed to check collecting state for album: %s", exc)
        return None
    if not target or not target.get("collecting_since"):
        return None
    return {
        "album_id": target["id"],
        "title": target.get("title"),
        "collecting_since": target["collecting_since"],
    }


def resolve_request_catalog_ids(db: Any, req: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """Return ``(track_id, album_id)`` from ``req`` or via ``db.get_request_catalog_link``."""
    track_id = req.get("catalog_track_id") or req.get("track_id")
    album_id = req.get("catalog_album_id") or req.get("album_id")
    if (track_id is not None or album_id is not None) or not req.get("id"):
        return (str(track_id) if track_id else None, str(album_id) if album_id else None)
    try:
        link = db.get_request_catalog_link(str(req["id"]))
        if isinstance(link, tuple) and len(link) == 2:
            t_id, a_id = link
            return (str(t_id) if t_id else None, str(a_id) if a_id else None)
    except sqlite3.Error as exc:
        logger.warning("Failed to resolve catalog link for request %s: %s", req.get("id"), exc)
    return (None, None)


def blocks_automatic_grab(
    db: Optional[Database],
    trigger: GrabTrigger,
    *,
    album_id: Optional[str] = None,
    track_id: Optional[str] = None,
    artist: Optional[str] = None,
    album: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Return collecting metadata when an automatic grab should be skipped.

    Explicit admin actions bypass: manual, retry and issue triggers, and ``wanted``, ``upgrade`` or ``playlist``
    when ``actor_user_id`` is set (an admin pressed Search or Grab). Everything else (request, request_approved,
    rss, mix, import_list, system, and scheduled wanted/upgrade/playlist sweeps without an actor) stays blocked.
    """
    if trigger.kind in (TRIGGER_MANUAL, TRIGGER_RETRY, TRIGGER_ISSUE):
        return None
    if trigger.kind in (TRIGGER_WANTED, TRIGGER_UPGRADE, TRIGGER_PLAYLIST) and trigger.actor_user_id:
        return None
    return find_collecting_album(
        db,
        album_id=album_id,
        track_id=track_id,
        artist=artist,
        album=album,
    )
