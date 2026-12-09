"""Retry loop and presence wake-up for pinned sole-source Soulseek files."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any, Optional

import httpx

from trackseerr.acquisition_coordinator import acquisition_coordinator
from trackseerr.clients.acquisition import get_acquisition_driver
from trackseerr.item_history import TRIGGER_SYSTEM, GrabTrigger
from trackseerr.models import AcquisitionSearchResult
from trackseerr.read_only import ReadOnlyBlocked, is_read_only, log_blocked
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

_PIN_MAX_AGE = timedelta(days=365)
_ACTIVE_DOWNLOAD_STATUSES = ["queued", "downloading", "importing"]
_PRESENCE_CHECK_INTERVAL_SECONDS = 900.0
_PRESENCE_CHECK_USER_CAP = 20

_last_presence_check_at: Optional[float] = None


def _is_pin_expired(created_at: Optional[str], now: datetime) -> bool:
    if not created_at:
        return False
    try:
        dt = datetime.fromisoformat(str(created_at))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (now - dt) > _PIN_MAX_AGE


def _active_download_keys(db: Database) -> tuple[set[str], set[str]]:
    active = db.list_active_downloads(statuses=_ACTIVE_DOWNLOAD_STATUSES)
    track_ids = {str(d["track_id"]) for d in active if d.get("track_id")}
    release_ids = {str(d["download_hash"]) for d in active if d.get("download_hash")}
    return track_ids, release_ids


def _slskd_driver(db: Database) -> Optional[Any]:
    clients = acquisition_coordinator.clients_for_protocol("slskd", db)
    if not clients:
        return None
    return get_acquisition_driver(clients[0])


def _check_user_online(driver: Any, username: str) -> Optional[bool]:
    if driver is None or not username or not hasattr(driver, "get_user_status"):
        return None
    try:
        return driver.get_user_status(username)
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        logger.debug("slskd user status check failed for %s: %s", username, exc)
        return None


def _build_pinned_candidate(pin: dict[str, Any]) -> AcquisitionSearchResult:
    size_bytes = int(pin.get("size_bytes") or 0)
    return AcquisitionSearchResult(
        download_id=str(pin["release_id"]),
        title=str(pin.get("title") or ""),
        artist=str(pin.get("artist") or ""),
        item_type="track",
        size_bytes=size_bytes,
        quality_str=pin.get("quality"),
        source="slskd",
        protocol="slskd",
        extra={
            "username": str(pin.get("username") or ""),
            "filename": str(pin.get("filename") or ""),
            "size": size_bytes,
        },
    )


def _retry_single_pin(
    db: Database,
    pin: dict[str, Any],
    driver: Any,
    active_tracks: set[str],
    active_releases: set[str],
    now: datetime,
    counts: dict[str, int],
) -> None:
    release_id = str(pin["release_id"])
    track_id = pin.get("track_id")
    username = str(pin.get("username") or "")

    files = db.list_library_files_for_track(str(track_id)) if track_id else []
    has_cutoff_file = any(bool(f.get("cutoff_met")) for f in files)
    if has_cutoff_file or _is_pin_expired(pin.get("created_at"), now):
        if track_id:
            db.drop_slskd_pins_for_track(str(track_id))
        counts["dropped"] += 1
        return

    if (track_id and str(track_id) in active_tracks) or release_id in active_releases:
        return

    if db.slskd_cooldown(release_id) is not None:
        return

    if _check_user_online(driver, username) is False:
        db.strike_slskd_pin(release_id)
        counts["struck"] += 1
        return

    cand = _build_pinned_candidate(pin)
    upgrade = bool(files) and not has_cutoff_file
    counts["tried"] += 1
    try:
        res = acquisition_coordinator.grab_candidate(
            db,
            cand,
            parsed_quality=pin.get("quality"),
            score=int(pin.get("score") or 0),
            artist=str(pin.get("artist") or ""),
            album=None,
            item_type="track",
            request_id=pin.get("request_id"),
            track_id=str(track_id) if track_id else None,
            album_id=pin.get("album_id"),
            upgrade=upgrade,
            trigger=GrabTrigger(TRIGGER_SYSTEM),
        )
    except ReadOnlyBlocked:
        return

    if res.get("success"):
        logger.info("Retrying rare source %s for '%s'", username, cand.title)
        counts["grabbed"] += 1
    else:
        db.strike_slskd_pin(release_id)
        counts["struck"] += 1


def retry_due_pins(db: Database, *, limit: int = 10) -> dict[str, int]:
    """Retries due pinned sole-source Soulseek files without re-searching."""
    counts = {"due": 0, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    if is_read_only():
        log_blocked("slskd pinned retry")
        return counts

    pins = db.list_due_slskd_pins(limit=limit)
    counts["due"] = len(pins)
    if not pins:
        return counts

    active_tracks, active_releases = _active_download_keys(db)
    driver = _slskd_driver(db)
    now = datetime.now(timezone.utc)

    for pin in pins:
        _retry_single_pin(db, pin, driver, active_tracks, active_releases, now, counts)

    return counts


def check_pinned_users_online(db: Database) -> int:
    """Checks presence for up to 20 users with cooled-down pins at most once every 15 minutes."""
    global _last_presence_check_at
    if is_read_only():
        log_blocked("slskd pinned presence check")
        return 0

    now = time.monotonic()
    if (
        _last_presence_check_at is not None
        and (now - _last_presence_check_at) < _PRESENCE_CHECK_INTERVAL_SECONDS
    ):
        return 0
    _last_presence_check_at = now

    driver = _slskd_driver(db)
    if driver is None or not hasattr(driver, "get_user_status"):
        return 0

    with db.reader() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT username
            FROM slskd_pinned_sources
            WHERE retry_after IS NOT NULL AND retry_after > CURRENT_TIMESTAMP
            LIMIT ?
            """,
            (_PRESENCE_CHECK_USER_CAP,),
        ).fetchall()

    woken = 0
    for row in rows:
        username = str(row["username"] or "").strip()
        if not username:
            continue
        if _check_user_online(driver, username) is True:
            woken += db.make_slskd_pins_due_for_user(username)
    return woken
