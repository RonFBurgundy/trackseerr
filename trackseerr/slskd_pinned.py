"""Retry loop and presence wake-up for pinned sole-source Soulseek files."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from trackseerr.acquisition_coordinator import acquisition_coordinator
from trackseerr.clients.acquisition import get_acquisition_driver
from trackseerr.exclusions import find_exclusion
from trackseerr.item_history import TRIGGER_SYSTEM, GrabTrigger
from trackseerr.models import AcquisitionSearchResult, RequestStatus
from trackseerr.read_only import ReadOnlyBlocked, is_read_only, log_blocked
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

_PIN_MAX_AGE = timedelta(days=365)
_ACTIVE_DOWNLOAD_STATUSES = ["queued", "downloading", "importing", "completed", "warning"]
_OPEN_REQUEST_STATUSES = frozenset(
    {
        RequestStatus.PENDING.value,
        RequestStatus.APPROVED.value,
        RequestStatus.PROCESSING.value,
    }
)
_PRESENCE_CHECK_INTERVAL_SECONDS = 900.0
_PRESENCE_CHECK_USER_CAP = 20

_last_presence_check_at: float | None = None


class _PresenceCache:
    """Per-run user presence cache that stops probing when the first probe returns None."""

    def __init__(self, driver: Any) -> None:
        self._driver = driver
        self._cache: dict[str, bool | None] = {}
        self._checked_any = False
        self._unsupported = driver is None or not hasattr(driver, "get_user_status")

    @property
    def unsupported(self) -> bool:
        return self._unsupported

    def is_online(self, username: str) -> bool | None:
        clean = username.strip()
        key = clean.lower()
        if self._unsupported or not key:
            return None
        if key in self._cache:
            return self._cache[key]
        status = _check_user_online(self._driver, clean)
        if not self._checked_any:
            self._checked_any = True
            if status is None:
                self._unsupported = True
        self._cache[key] = status
        return status


@dataclass
class _RetryContext:
    db: Database
    presence: _PresenceCache
    active_tracks: set[str]
    active_requests: set[str]
    active_releases: set[str]
    gated_peers: set[str]
    cooldowns_minutes: tuple[int, ...]
    now: datetime
    counts: dict[str, int]


def _is_folder_pin(release_id: str) -> bool:
    return "::dir::" in release_id.lower()


def _is_pin_expired(created_at: str | None, now: datetime) -> bool:
    if not created_at:
        return False
    try:
        dt = datetime.fromisoformat(str(created_at))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (now - dt) > _PIN_MAX_AGE


def _active_download_keys(db: Database) -> tuple[set[str], set[str], set[str]]:
    active = db.list_active_downloads(statuses=_ACTIVE_DOWNLOAD_STATUSES)
    track_ids = {str(d["track_id"]) for d in active if d.get("track_id")}
    request_ids = {str(d["request_id"]) for d in active if d.get("request_id")}
    release_ids = {str(d["download_hash"]).lower() for d in active if d.get("download_hash")}
    return track_ids, request_ids, release_ids


def _slskd_client_config(db: Database) -> dict[str, Any] | None:
    clients = acquisition_coordinator.clients_for_protocol("slskd", db)
    return clients[0] if clients else None


def _slskd_driver(db: Database) -> Any | None:
    client_cfg = _slskd_client_config(db)
    if client_cfg is None:
        return None
    return get_acquisition_driver(client_cfg)


def _slskd_cooldowns(client_cfg: dict[str, Any] | None) -> tuple[int, ...]:
    from trackseerr.acquisition_worker import _slskd_strike_policy

    return tuple(_slskd_strike_policy(client_cfg)["cooldowns_minutes"])


def _check_user_online(driver: Any, username: str) -> bool | None:
    if driver is None or not username or not hasattr(driver, "get_user_status"):
        return None
    try:
        return driver.get_user_status(username)
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        logger.debug("slskd user status check failed for %s: %s", username, exc)
        return None


def _is_request_open(req: dict[str, Any] | None) -> bool:
    return req is not None and str(req.get("status") or "").lower() in _OPEN_REQUEST_STATUSES


def _is_unmonitored_library_track(
    db: Database, track: dict[str, Any] | None, pin: dict[str, Any]
) -> bool:
    if track is None or not track.get("monitored"):
        return True
    album_id = track.get("album_id") or pin.get("album_id")
    album = db.get_library_album(str(album_id)) if album_id else None
    if album is not None and not album.get("monitored"):
        return True
    artist_id = track.get("artist_id") or (album.get("artist_id") if album else None)
    artist = db.get_library_artist(str(artist_id)) if artist_id else None
    return artist is not None and not artist.get("monitored")


def _is_pin_blocklisted_or_excluded(
    db: Database, pin: dict[str, Any], track: dict[str, Any] | None
) -> bool:
    release_id = str(pin["release_id"])
    pin_title = str(pin.get("title") or "")
    if db.is_blocklisted(release_title=pin_title or None, release_guid=release_id, info_hash=None):
        return True
    excl_title = str((track.get("title") if track else None) or pin_title)
    pin_artist = str(pin.get("artist") or "")
    return find_exclusion(db, artist=pin_artist or None, title=excl_title or None, album=None) is not None


def _is_pin_wanted(db: Database, pin: dict[str, Any], track: dict[str, Any] | None) -> bool:
    request_id = pin.get("request_id")
    if request_id:
        return _is_request_open(db.get_request(str(request_id)))
    if pin.get("track_id"):
        return not _is_unmonitored_library_track(db, track, pin)
    return True


def _should_drop_pin(
    db: Database, pin: dict[str, Any], files: list[dict[str, Any]], now: datetime
) -> bool:
    if _is_folder_pin(str(pin["release_id"])):
        return True
    if any(bool(f.get("cutoff_met")) for f in files) or _is_pin_expired(pin.get("created_at"), now):
        return True
    track_id = pin.get("track_id")
    track = db.get_library_track(str(track_id)) if track_id else None
    if _is_pin_blocklisted_or_excluded(db, pin, track):
        return True
    return not _is_pin_wanted(db, pin, track)


def _has_active_download(
    ctx: _RetryContext,
    release_id: str,
    track_id: str | None,
    request_id: str | None,
) -> bool:
    if track_id and str(track_id) in ctx.active_tracks:
        return True
    if request_id and str(request_id) in ctx.active_requests:
        return True
    return release_id.lower() in ctx.active_releases


def _should_skip_pin(ctx: _RetryContext, pin: dict[str, Any]) -> bool:
    release_id = str(pin["release_id"])
    track_id = pin.get("track_id")
    request_id = pin.get("request_id")
    album_id = pin.get("album_id")
    username = str(pin.get("username") or "").strip().lower()

    if username and username in ctx.gated_peers:
        return True
    if _has_active_download(ctx, release_id, track_id, request_id):
        return True
    if ctx.db.find_pending_releases(
        request_id=str(request_id) if request_id else None,
        album_id=str(album_id) if album_id else None,
        track_id=str(track_id) if track_id else None,
    ):
        return True
    return ctx.db.slskd_cooldown(release_id) is not None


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


def _record_grab_active(
    ctx: _RetryContext,
    release_id: str,
    track_id: str | None,
    request_id: str | None,
) -> None:
    if track_id:
        ctx.active_tracks.add(str(track_id))
    if request_id:
        ctx.active_requests.add(str(request_id))
    ctx.active_releases.add(release_id.lower())
    ctx.db.stamp_slskd_pin_tried(release_id)


def _retry_single_pin(ctx: _RetryContext, pin: dict[str, Any]) -> None:
    db = ctx.db
    release_id = str(pin["release_id"])
    track_id = pin.get("track_id")
    request_id = pin.get("request_id")
    username = str(pin.get("username") or "")

    files = db.list_library_files_for_track(str(track_id)) if track_id and not _is_folder_pin(release_id) else []
    if _should_drop_pin(db, pin, files, ctx.now):
        db.delete_slskd_pin(release_id)
        ctx.counts["dropped"] += 1
        return

    if _should_skip_pin(ctx, pin):
        return

    if ctx.presence.is_online(username) is False:
        db.strike_slskd_pin(release_id, cooldowns_minutes=ctx.cooldowns_minutes)
        ctx.counts["struck"] += 1
        return

    cand = _build_pinned_candidate(pin)
    ctx.counts["tried"] += 1
    try:
        res = acquisition_coordinator.grab_candidate(
            db,
            cand,
            parsed_quality=pin.get("quality"),
            score=int(pin.get("score") or 0),
            artist=str(pin.get("artist") or ""),
            album=None,
            item_type="track",
            request_id=request_id,
            track_id=str(track_id) if track_id else None,
            album_id=pin.get("album_id"),
            upgrade=bool(files),
            trigger=GrabTrigger(TRIGGER_SYSTEM),
        )
    except ReadOnlyBlocked:
        return

    if res.get("success"):
        _record_grab_active(ctx, release_id, track_id, request_id)
        logger.info("Retrying rare source %s for '%s'", username, cand.title)
        ctx.counts["grabbed"] += 1
    else:
        db.strike_slskd_pin(release_id, cooldowns_minutes=ctx.cooldowns_minutes)
        ctx.counts["struck"] += 1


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

    now = datetime.now(timezone.utc)
    client_cfg = _slskd_client_config(db)
    driver = get_acquisition_driver(client_cfg) if client_cfg is not None else None
    client_id = str(client_cfg["id"]) if client_cfg and client_cfg.get("id") else None
    gated_peers = db.excluded_slskd_peers(client_id, now.isoformat()) if client_id else set()
    active_tracks, active_requests, active_releases = _active_download_keys(db)

    ctx = _RetryContext(
        db=db,
        presence=_PresenceCache(driver),
        active_tracks=active_tracks,
        active_requests=active_requests,
        active_releases=active_releases,
        gated_peers=gated_peers,
        cooldowns_minutes=_slskd_cooldowns(client_cfg),
        now=now,
        counts=counts,
    )
    for pin in pins:
        _retry_single_pin(ctx, pin)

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
            SELECT MIN(username) AS username
            FROM slskd_pinned_sources
            WHERE retry_after IS NOT NULL AND retry_after > CURRENT_TIMESTAMP
            GROUP BY LOWER(username)
            ORDER BY MIN(CASE WHEN last_tried_at IS NULL THEN 0 ELSE 1 END) ASC,
                     MIN(last_tried_at) ASC,
                     MIN(created_at) ASC
            LIMIT ?
            """,
            (_PRESENCE_CHECK_USER_CAP,),
        ).fetchall()

    presence = _PresenceCache(driver)
    woken = 0
    for row in rows:
        username = str(row["username"] or "").strip()
        if not username:
            continue
        if presence.is_online(username) is True:
            woken += db.make_slskd_pins_due_for_user(username)
        if presence.unsupported:
            break
    return woken
