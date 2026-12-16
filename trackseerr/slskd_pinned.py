"""Retry loop and presence wake-up for pinned sole-source Soulseek files."""

from __future__ import annotations

import logging
import time
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from trackseerr.acquisition_coordinator import acquisition_coordinator
from trackseerr.clients.acquisition import get_acquisition_driver
from trackseerr.collecting import find_collecting_album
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
_presence_cursors: weakref.WeakKeyDictionary[Any, dict[str, int]] = weakref.WeakKeyDictionary()
_fallback_presence_cursor: dict[str, int] = {}
_presence_seq: int = 0


class _PresenceCache:
    """Per-run user presence cache that stops probing only on an explicit unsupported signal."""

    def __init__(self, driver: Any) -> None:
        self._driver = driver
        self._cache: dict[str, bool | None] = {}
        self._unsupported = (
            driver is None
            or not hasattr(driver, "get_user_status")
            or getattr(driver, "user_status_unsupported", False) is True
        )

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
        status, errored = _probe_user_online(self._driver, clean)
        if status is None and not errored and bool(getattr(self._driver, "user_status_unsupported", False)):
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
    active_albums: set[str] = field(default_factory=set)  # albums downloading as one release (no song id)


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


def _live_active_downloads(db: Database) -> list[dict[str, Any]]:
    from trackseerr.backlog_worker import _pending_active_downloads

    rows = [d for d in db.list_active_downloads(statuses=_ACTIVE_DOWNLOAD_STATUSES) if not d.get("hidden_from_queue")]
    return _pending_active_downloads(rows)


def _active_download_keys(db: Database) -> tuple[set[str], set[str], set[str]]:
    active = _live_active_downloads(db)
    track_ids = {str(d["track_id"]) for d in active if d.get("track_id")}
    request_ids = {str(d["request_id"]) for d in active if d.get("request_id")}
    release_ids = {str(d["download_hash"]).lower() for d in active if d.get("download_hash")}
    return track_ids, request_ids, release_ids


def _active_album_download_ids(db: Database) -> set[str]:
    """Albums with an active album-level download (an album id and no track id)."""
    from trackseerr.backlog_worker import _warned_unplaced

    active = _live_active_downloads(db)
    return {
        str(d["album_id"])
        for d in active
        if d.get("album_id") and not d.get("track_id") and not _warned_unplaced(d)
    }


def _slskd_clients(db: Database) -> list[dict[str, Any]]:
    return acquisition_coordinator.clients_for_protocol("slskd", db)


def _slskd_client_config(db: Database) -> dict[str, Any] | None:
    clients = _slskd_clients(db)
    return clients[0] if clients else None


def _slskd_driver(db: Database) -> Any | None:
    client_cfg = _slskd_client_config(db)
    if client_cfg is None:
        return None
    return get_acquisition_driver(client_cfg)


def _gated_slskd_peers(db: Database, clients: list[dict[str, Any]], now_iso: str) -> set[str]:
    gated: set[str] = set()
    for client_cfg in clients:
        cid = client_cfg.get("id")
        if cid:
            gated.update(db.excluded_slskd_peers(str(cid), now_iso))
    return gated


def _slskd_cooldowns(clients: list[dict[str, Any]]) -> tuple[int, ...]:
    from trackseerr.acquisition_worker import _slskd_strike_policy

    default = tuple(_slskd_strike_policy(None)["cooldowns_minutes"])
    for client_cfg in clients:
        cooldowns = tuple(_slskd_strike_policy(client_cfg)["cooldowns_minutes"])
        if cooldowns != default:
            return cooldowns
    return default


def _probe_user_online(driver: Any, username: str) -> tuple[bool | None, bool]:
    if driver is None or not username or not hasattr(driver, "get_user_status"):
        return None, False
    try:
        return driver.get_user_status(username), False
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        logger.debug("slskd user status check failed for %s: %s", username, exc)
        return None, True


def _check_user_online(driver: Any, username: str) -> bool | None:
    status, _ = _probe_user_online(driver, username)
    return status


def _is_request_open(req: dict[str, Any] | None) -> bool:
    if req is None:
        return False
    status = str(req.get("status") or "").lower()
    if status in _OPEN_REQUEST_STATUSES:
        return True
    return status == RequestStatus.AVAILABLE.value and not req.get("cutoff_met", 1)


def _has_open_request_for_track(db: Database, track_id: str) -> bool:
    with db.reader() as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM music_requests
            WHERE catalog_track_id = ?
              AND (
                  LOWER(status) IN ('pending', 'approved', 'processing')
                  OR (LOWER(status) = 'available' AND COALESCE(cutoff_met, 1) = 0)
              )
            LIMIT 1
            """,
            (track_id,),
        ).fetchone()
    return row is not None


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
    if db.is_blocklisted(release_title=pin_title or None, release_guid=release_id, info_hash=release_id):
        return True
    excl_title = str((track.get("title") if track else None) or pin_title)
    pin_artist = str(pin.get("artist") or "")
    album_id = (track.get("album_id") if track else None) or pin.get("album_id")
    album = db.get_library_album(str(album_id)) if album_id else None
    album_title = str(album.get("title") or "") if album else ""
    album_mbid = (
        str(album.get("mb_release_group_id") or album.get("foreign_album_id") or "")
        if album
        else ""
    )
    return (
        find_exclusion(
            db,
            artist=pin_artist or None,
            title=excl_title or None,
            album=album_title or None,
            album_mbid=album_mbid or None,
        )
        is not None
    )


def _is_pin_wanted(db: Database, pin: dict[str, Any], track: dict[str, Any] | None) -> bool:
    request_id = pin.get("request_id")
    track_id = pin.get("track_id")
    if not request_id and not track_id:
        return True
    if request_id and _is_request_open(db.get_request(str(request_id))):
        return True
    if track_id:
        if not _is_unmonitored_library_track(db, track, pin):
            return True
        return _has_open_request_for_track(db, str(track_id))
    return False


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


def _pending_row_matches_pin(
    row: dict[str, Any],
    request_id: str | None,
    album_id: str | None,
    track_id: str | None,
) -> bool:
    if request_id and str(row.get("request_id") or "") == request_id:
        return True
    if track_id and str(row.get("track_id") or "") == track_id:
        return True
    if album_id and str(row.get("album_id") or "") == album_id:
        item_type = str(row.get("item_type") or "").strip().lower()
        return item_type == "album" or (not item_type and not row.get("track_id"))
    return False


def _resolve_pin_ids(db: Database, pin: dict[str, Any]) -> tuple[str | None, str | None]:
    track_id = str(pin["track_id"]) if pin.get("track_id") else None
    album_id = str(pin["album_id"]) if pin.get("album_id") else None
    request_id = str(pin["request_id"]) if pin.get("request_id") else None
    if request_id and (not track_id or not album_id):
        req_track_id, req_album_id = db.get_request_catalog_link(request_id)
        track_id = track_id or req_track_id
        album_id = album_id or req_album_id
    return track_id, album_id


def _is_collecting_pin(
    db: Database,
    pin: dict[str, Any],
    track_id: str | None,
    album_id: str | None,
    request_id: str | None,
) -> bool:
    artist = str(pin.get("artist") or "") or None
    album_title: str | None = None
    if request_id and not album_id and not track_id:
        req = db.get_request(request_id)
        if req:
            artist = artist or req.get("artist")
            album_title = req.get("album") or (req.get("title") if req.get("item_type") == "album" else None)
    return (
        find_collecting_album(
            db,
            album_id=album_id,
            track_id=track_id,
            artist=artist,
            album=album_title,
        )
        is not None
    )


def _should_skip_pin(ctx: _RetryContext, pin: dict[str, Any]) -> bool:
    release_id = str(pin["release_id"])
    request_id = str(pin["request_id"]) if pin.get("request_id") else None
    track_id, album_id = _resolve_pin_ids(ctx.db, pin)
    username = str(pin.get("username") or "").strip().lower()

    if username and username in ctx.gated_peers:
        return True
    if _is_collecting_pin(ctx.db, pin, track_id, album_id, request_id):
        return True
    if _has_active_download(ctx, release_id, track_id, request_id):
        return True
    if album_id and album_id in ctx.active_albums:
        return True  # the album is already downloading as one release
    # A parked release for the pin's song OR for its whole album holds the pin back, so look up both levels.
    pending = ctx.db.find_pending_releases(request_id=request_id, track_id=track_id)
    if album_id:
        pending += ctx.db.find_pending_releases(album_id=album_id)
    if any(_pending_row_matches_pin(row, request_id, album_id, track_id) for row in pending):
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


def _is_own_account_pin(presence: _PresenceCache, username: str) -> bool:
    check = getattr(presence._driver, "is_own_username", None)
    return bool(callable(check) and check(username) is True)


def _retry_single_pin(ctx: _RetryContext, pin: dict[str, Any]) -> None:
    db = ctx.db
    release_id = str(pin["release_id"])
    request_id = str(pin["request_id"]) if pin.get("request_id") else None
    track_id, album_id = _resolve_pin_ids(db, pin)
    username = str(pin.get("username") or "")

    files = db.list_library_files_for_track(track_id) if track_id and not _is_folder_pin(release_id) else []
    if _is_own_account_pin(ctx.presence, username) or _should_drop_pin(db, pin, files, ctx.now):
        db.delete_slskd_pin(release_id)
        ctx.counts["dropped"] += 1
        return

    if _should_skip_pin(ctx, pin):
        db.stamp_slskd_pin_tried(release_id)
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
            track_id=track_id,
            album_id=album_id,
            upgrade=bool(files),
            trigger=GrabTrigger(TRIGGER_SYSTEM),
        )
    except ReadOnlyBlocked:
        return

    if res.get("success"):
        _record_grab_active(ctx, release_id, track_id, request_id)
        logger.info("Retrying rare source %s for '%s'", username, cand.title)
        ctx.counts["grabbed"] += 1
    elif res.get("collecting"):
        db.stamp_slskd_pin_tried(release_id)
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
    clients = _slskd_clients(db)
    driver = get_acquisition_driver(clients[0]) if clients else None
    gated_peers = _gated_slskd_peers(db, clients, now.isoformat())
    active_tracks, active_requests, active_releases = _active_download_keys(db)

    ctx = _RetryContext(
        db=db,
        presence=_PresenceCache(driver),
        active_tracks=active_tracks,
        active_requests=active_requests,
        active_releases=active_releases,
        gated_peers=gated_peers,
        cooldowns_minutes=_slskd_cooldowns(clients),
        now=now,
        counts=counts,
        active_albums=_active_album_download_ids(db),
    )
    for pin in pins:
        _retry_single_pin(ctx, pin)

    return counts


def _presence_cursor_for(db: Database) -> dict[str, int]:
    try:
        cursor = _presence_cursors.get(db)
        if cursor is None:
            cursor = {}
            _presence_cursors[db] = cursor
        return cursor
    except TypeError:
        return _fallback_presence_cursor


def _select_presence_users(db: Database, cursor: dict[str, int]) -> list[str]:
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
            """
        ).fetchall()
    usernames = [u for row in rows if (u := str(row["username"] or "").strip())]
    active_keys = {u.lower() for u in usernames}
    for stale in [k for k in cursor if k not in active_keys]:
        del cursor[stale]
    ordered = sorted(
        usernames,
        key=lambda u: (0 if u.lower() not in cursor else 1, cursor.get(u.lower(), 0)),
    )
    return ordered[:_PRESENCE_CHECK_USER_CAP]


def check_pinned_users_online(db: Database) -> int:
    """Checks presence for up to 20 users with cooled-down pins at most once every 15 minutes."""
    global _last_presence_check_at, _presence_seq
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

    cursor = _presence_cursor_for(db)
    usernames = _select_presence_users(db, cursor)
    presence = _PresenceCache(driver)
    woken = 0
    for username in usernames:
        online = presence.is_online(username)
        if presence.unsupported:
            break
        _presence_seq += 1
        cursor[username.lower()] = _presence_seq
        if online is True:
            woken += db.make_slskd_pins_due_for_user(username)
    return woken
