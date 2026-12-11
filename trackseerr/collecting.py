"""Helpers for 'Getting it myself' (collecting_since) album grab suppression."""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING, Any, Optional

from trackseerr.item_history import TRIGGER_MANUAL, GrabTrigger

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
        artist_row = db.get_library_artist_by_name(artist)
        if artist_row is not None:
            return db.get_library_album_by_title(artist_row["id"], album)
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


def blocks_automatic_grab(
    db: Optional[Database],
    trigger: GrabTrigger,
    *,
    album_id: Optional[str] = None,
    track_id: Optional[str] = None,
    artist: Optional[str] = None,
    album: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Return collecting metadata when an automatic grab should be skipped; manual grabs bypass."""
    if trigger.kind == TRIGGER_MANUAL:
        return None
    return find_collecting_album(
        db,
        album_id=album_id,
        track_id=track_id,
        artist=artist,
        album=album,
    )
