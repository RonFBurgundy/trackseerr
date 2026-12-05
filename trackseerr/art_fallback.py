"""Fallback artwork lookup via Deezer when Cover Art Archive or local art is unavailable."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import logging
import sqlite3
import threading
from typing import Any, Optional

import requests

from trackseerr.clients.mbid_enricher import artist_name_key
from trackseerr.lidarr_release import titles_match
from trackseerr.mb_metadata_store import get_shared_discovery_client
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

_KV_PREFIX = "art_fallback:album:"
_RETRY_COOLDOWN = timedelta(days=30)

_lock = threading.Lock()
_executor: Optional[ThreadPoolExecutor] = None
_in_flight: set[str] = set()


def _is_rate_limited(db: Database, kv_key: str) -> bool:
    """True when ``kv_key`` was stamped less than 30 days ago."""
    raw = db.get_kv(kv_key)
    if not raw:
        return False
    try:
        stamped = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if stamped.tzinfo is None:
        stamped = stamped.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamped) < _RETRY_COOLDOWN


def find_deezer_album_cover(db: Database, album: dict[str, Any]) -> Optional[str]:
    """Searches Deezer for an exact artist + album title match and returns its http(s) cover URL."""
    artist_id = album.get("artist_id")
    album_title = str(album.get("title") or "").strip()
    if not artist_id or not album_title:
        return None

    artist_row = db.get_library_artist(str(artist_id))
    artist_name = str((artist_row or {}).get("name") or "").strip()
    if not artist_name:
        return None

    wanted_artist = artist_name_key(artist_name)
    if not wanted_artist:
        return None

    client = get_shared_discovery_client(db)
    results = client.search(f"{artist_name} {album_title}", item_type="album", limit=10)
    if not isinstance(results, list):
        return None

    for item in results:
        if not isinstance(item, dict) or item.get("item_type") != "album":
            continue
        if not titles_match(item.get("title"), album_title):
            continue
        if artist_name_key(item.get("artist") or "") != wanted_artist:
            continue
        cover_url = item.get("cover_url")
        if isinstance(cover_url, str) and cover_url.startswith(("http://", "https://")):
            return cover_url
    return None


def request_album_cover_fallback(db: Database, album: dict[str, Any]) -> bool:
    """Queues a bounded background Deezer cover lookup for ``album``, rate-limited to once per 30 days."""
    global _executor
    album_id = str(album.get("id") or "").strip()
    if not album_id:
        return False

    kv_key = f"{_KV_PREFIX}{album_id}"
    if _is_rate_limited(db, kv_key):
        return False

    with _lock:
        if album_id in _in_flight:
            return False
        _in_flight.add(album_id)
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="art-fallback")
        executor = _executor

    def _job() -> None:
        artist_row = db.get_library_artist(str(album.get("artist_id") or "")) if album.get("artist_id") else None
        artist_name = str((artist_row or {}).get("name") or "Unknown Artist")
        album_title = str(album.get("title") or "Unknown Album")
        try:
            cover_url = find_deezer_album_cover(db, album)
            if cover_url:
                db.set_library_album_cover_url(album_id, cover_url)
                fresh_row = db.get_library_album(album_id)
                if fresh_row is not None:
                    from trackseerr.art_pipeline import cache_remote_art

                    cache_remote_art(db, "album", fresh_row, db.get_media_management_settings())
                logger.info("Album cover from Deezer for %s - %s", artist_name, album_title)
            else:
                logger.debug("No Deezer album cover found for %s - %s", artist_name, album_title)
            db.set_kv(kv_key, datetime.now(timezone.utc).isoformat())
        except (requests.RequestException, ValueError, KeyError, sqlite3.Error) as exc:
            logger.warning("Album cover fallback failed for %s (%s - %s): %s", album_id, artist_name, album_title, exc)
        finally:
            with _lock:
                _in_flight.discard(album_id)

    try:
        executor.submit(_job)
        return True
    except RuntimeError as exc:
        with _lock:
            _in_flight.discard(album_id)
        logger.warning("Art fallback pool unavailable: %s", exc)
        return False


def shutdown() -> None:
    """Stops the art-fallback executor without waiting for queued lookups."""
    global _executor
    with _lock:
        executor, _executor = _executor, None
        _in_flight.clear()
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)
