"""Detection and routing of slskd sharer "human check" chat challenges.

Some Soulseek sharers hold transfers until a human answers a private message. Trackseerr never answers on its own:
this module only detects and records the challenge, notifies admins, stops waiting on that sharer and keeps it out of
searches. The answer is typed by an admin and sent verbatim by :func:`reply_to_challenge`. Nothing here extracts,
parses, guesses or prefills the answer.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from trackseerr.clients.acquisition import get_acquisition_driver
from trackseerr.models import DownloadStatus, RequestStatus
from trackseerr.redaction import safe_exc
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

GATE_DAYS = 7
UNLOCK_DAYS = 7
SCAN_INTERVAL_SECONDS = 60
HOUSEKEEPING_INTERVAL_SECONDS = 50.0
QUIET_GRACE_MINUTES = 30
MAX_REPLY_CHARS = 200
_WRONG_SONG_DISCARD_PREFIX = "Discarded a file that is a different song"

_last_housekeeping_at: float | None = None

_ACTIVE_STATUSES = (
    DownloadStatus.QUEUED.value,
    DownloadStatus.DOWNLOADING.value,
    DownloadStatus.IMPORTING.value,
)
_NEWER_STATUSES = (DownloadStatus.IMPORTED.value, *_ACTIVE_STATUSES)

_MARKERS = ("human check", "reply only with", "antworte nur", "!challenge", "captcha", "verification word")
_VALIDITY_RE = re.compile(r"valid\s+for\s+(\d+)\s*(minutes?|hours?)", re.IGNORECASE)

ResearchFn = Callable[[Database, dict[str, Any], str], None]


def looks_like_challenge(text: str) -> bool:
    """True when the message contains any challenge marker (case-insensitive)."""
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _MARKERS)


def challenge_expiry(text: str, received_at: datetime) -> Optional[datetime]:
    """When the challenge lapses, from its ``valid for <N> minutes|hours`` window; None if not stated."""
    match = _VALIDITY_RE.search(text or "")
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    delta = timedelta(hours=amount) if unit.startswith("hour") else timedelta(minutes=amount)
    return received_at + delta


def _sharer_of(download_hash: Any) -> str:
    return str(download_hash or "").split("::", 1)[0].strip().lower()


def _has_unread(conversation: dict[str, Any]) -> bool:
    if conversation.get("hasUnAcknowledgedMessages"):
        return True
    try:
        return int(conversation.get("unAcknowledgedMessageCount") or 0) > 0
    except (TypeError, ValueError):
        return False


def _parse_timestamp(raw: str, fallback: datetime) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return fallback
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=fallback.tzinfo)


def _newer_download_state(conn: sqlite3.Connection, dl: dict[str, Any]) -> Optional[str]:
    """Return 'imported' when a newer download imported, 'active' when one is in flight, else None."""
    track_id = dl.get("track_id")
    album_id = dl.get("album_id")
    request_id = dl.get("request_id")
    if not (track_id or album_id or request_id):
        return None
    col, val = (
        ("track_id", track_id) if track_id
        else ("album_id", album_id) if album_id
        else ("request_id", request_id)
    )
    placeholders = ", ".join("?" for _ in _NEWER_STATUSES)
    created_at = dl.get("created_at")
    if created_at is not None:
        rows = conn.execute(
            f"SELECT status, item_type, error_message FROM active_downloads WHERE {col} = ? AND id != ? "
            f"AND status IN ({placeholders}) "
            "AND (created_at > ? OR (created_at = ? AND rowid > "
            "COALESCE((SELECT rowid FROM active_downloads WHERE id = ?), 0)))",
            (val, dl["id"], *_NEWER_STATUSES, created_at, created_at, dl["id"]),
        ).fetchall()
    else:
        rows = conn.execute(
            f"SELECT status, item_type, error_message FROM active_downloads WHERE {col} = ? AND id != ? "
            f"AND status IN ({placeholders})",
            (val, dl["id"], *_NEWER_STATUSES),
        ).fetchall()
    has_imported = False
    has_active = False
    for status, item_type, error_message in rows:
        if (error_message or "").startswith(_WRONG_SONG_DISCARD_PREFIX):
            continue
        if status == DownloadStatus.IMPORTED.value:
            if col != "album_id" or item_type == "album":
                has_imported = True
        elif status in _ACTIVE_STATUSES:
            has_active = True
    if has_imported:
        return "imported"
    if has_active:
        return "active"
    return None


def _challenge_item_state(db: Database, download_id: str | None) -> Optional[str]:
    """Return 'satisfied', 'active', 'orphan', 'rejected', or None for a challenge's download."""
    if not download_id:
        return "orphan"
    dl = db.get_active_download(download_id)
    if dl is None:
        return "orphan"
    track_id = dl.get("track_id")
    album_id = dl.get("album_id")
    request_id = dl.get("request_id")
    if not (track_id or album_id or request_id):
        return None
    if not track_id and not album_id and request_id:
        req = db.get_request(str(request_id))
        if req is None or req.get("status") in (RequestStatus.REJECTED.value, "cancelled", "denied"):
            return "rejected"
        if req.get("status") == RequestStatus.AVAILABLE.value:
            return "satisfied"

    with db.reader() as conn:
        if _has_library_file(conn, track_id, album_id):
            return "satisfied"
        newer_state = _newer_download_state(conn, dl)
        if newer_state == "imported":
            return "satisfied"
        return newer_state


def _item_satisfied(db: Database, download_id: str | None) -> bool:
    """True when the download's wanted track/album/request has a cutoff-met file or a newer imported download."""
    return _challenge_item_state(db, download_id) == "satisfied"


def _has_library_file(conn: sqlite3.Connection, track_id: str | None, album_id: str | None) -> bool:
    if track_id:
        row = conn.execute(
            "SELECT 1 FROM library_files f WHERE f.track_id = ? AND f.cutoff_met = 1 LIMIT 1",
            (track_id,),
        ).fetchone()
        return row is not None
    if album_id:
        has_monitored = conn.execute(
            "SELECT 1 FROM library_tracks t WHERE t.album_id = ? AND t.monitored = 1 LIMIT 1",
            (album_id,),
        ).fetchone()
        if has_monitored is None:
            return False
        missing = conn.execute(
            "SELECT 1 FROM library_tracks t WHERE t.album_id = ? AND t.monitored = 1 "
            "AND NOT EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id AND f.cutoff_met = 1) LIMIT 1",
            (album_id,),
        ).fetchone()
        return missing is None
    return False


def _dismiss_for_state(db: Database, chal: dict[str, Any], state: str | None) -> bool:
    if state == "satisfied":
        dismiss_challenge(db, chal["id"])
        logger.info("Dismissed %s's chat check: the song came from another source", chal["username"])
        return True
    if state == "orphan":
        dismiss_challenge(db, chal["id"])
        logger.info("Dismissed %s's chat check: the linked download no longer exists", chal["username"])
        return True
    if state == "rejected":
        dismiss_challenge(db, chal["id"])
        logger.info("Dismissed %s's chat check: the request was cancelled or denied", chal["username"])
        return True
    return False


def review_hidden_challenges(db: Database, now: datetime) -> None:
    """Auto-dismisses satisfied challenges and surfaces hidden ones past the quiet grace window."""
    grace = timedelta(minutes=QUIET_GRACE_MINUTES)
    for chal in db.list_hidden_open_challenges():
        state = _challenge_item_state(db, chal.get("download_id"))
        if _dismiss_for_state(db, chal, state):
            continue
        if state == "active":
            continue
        received = _parse_timestamp(chal.get("received_at") or "", now)
        if now - received >= grace:
            if db.surface_slskd_challenge(chal["id"]):
                _notify_admins(db, chal)

    for chal in db.list_slskd_challenges(status="open"):
        state = _challenge_item_state(db, chal.get("download_id"))
        _dismiss_for_state(db, chal, state)


def _run_housekeeping_if_due(db: Database, now: datetime, now_iso: str) -> None:
    global _last_housekeeping_at
    mono_now = time.monotonic()
    if _last_housekeeping_at is not None and (mono_now - _last_housekeeping_at) < HOUSEKEEPING_INTERVAL_SECONDS:
        return
    _last_housekeeping_at = mono_now
    db.expire_slskd_challenges(now_iso)
    review_hidden_challenges(db, now)


def _record_and_route_challenge(
    db: Database,
    driver: Any,
    client_id: str,
    username: str,
    sharer_items: list[dict[str, Any]],
    message: dict[str, Any],
    now: datetime,
    now_iso: str,
    research: ResearchFn,
    routed_download_ids: set[str] | None = None,
    notified_sharers: set[str] | None = None,
) -> bool:
    text = message.get("message") or ""
    received = _parse_timestamp(message.get("timestamp") or "", now)
    expires = challenge_expiry(text, received)
    pinned_items = [
        item for item in sharer_items
        if item.get("download_hash") and db.get_slskd_pin(str(item["download_hash"])) is not None
    ]
    primary = pinned_items[0] if pinned_items else sharer_items[0]
    is_sole_source = bool(pinned_items)
    row = db.record_slskd_challenge(
        client_id,
        username,
        str(message.get("id")),
        text,
        received.isoformat(),
        expires_at=expires.isoformat() if expires else None,
        download_id=primary["id"],
        download_title=primary.get("title"),
        surfaced=is_sole_source,
    )
    if row is None:
        return False
    if db.slskd_peer_state(client_id, username, now_iso) != "unlocked":
        db.set_slskd_peer_state(client_id, username, "gated", (now + timedelta(days=GATE_DAYS)).isoformat())
    pinned_ids = {item["id"] for item in pinned_items}
    for item in sharer_items:
        if item["id"] not in pinned_ids and (routed_download_ids is None or item["id"] not in routed_download_ids):
            _route_around(db, driver, item, username, research)
            if routed_download_ids is not None:
                routed_download_ids.add(item["id"])
    sharer_key = username.lower()
    if is_sole_source and (notified_sharers is None or sharer_key not in notified_sharers):
        _notify_admins(db, row)
        if notified_sharers is not None:
            notified_sharers.add(sharer_key)
    return True


def scan_client(
    db: Database, cfg: dict[str, Any], driver: Any, now: datetime, research: ResearchFn
) -> int:
    """Scans one slskd client's chat for challenges from sharers we are downloading from; returns new challenges."""
    client_id = str(cfg.get("id"))
    now_iso = now.isoformat()
    _run_housekeeping_if_due(db, now, now_iso)

    items_by_sharer: dict[str, list[dict[str, Any]]] = {}
    active = db.list_active_downloads(
        statuses=[DownloadStatus.QUEUED.value, DownloadStatus.DOWNLOADING.value]
    )
    for item in active:
        if str(item.get("client_id")) != client_id:
            continue
        sharer = _sharer_of(item.get("download_hash"))
        if sharer:
            items_by_sharer.setdefault(sharer, []).append(item)
    if not items_by_sharer:
        return 0

    routed_download_ids: set[str] = set()
    notified_sharers: set[str] = set()
    new_count = 0
    for conversation in driver.list_conversations():
        username = str(conversation.get("username") or "").strip()
        sharer_items = items_by_sharer.get(username.lower())
        if not username or not sharer_items or not _has_unread(conversation):
            continue
        for message in driver.get_conversation_messages(username):
            if message.get("direction") != "in" or message.get("acknowledged"):
                continue
            if not looks_like_challenge(message.get("message") or ""):
                continue
            if _record_and_route_challenge(
                db, driver, client_id, username, sharer_items, message, now, now_iso, research,
                routed_download_ids, notified_sharers,
            ):
                new_count += 1
    return new_count


def _route_around(db: Database, driver: Any, item: dict[str, Any], username: str, research: ResearchFn) -> None:
    """Stops waiting on the sharer: cancels and fails the download (no blocklisting) and searches elsewhere."""
    if not driver.cancel(item["download_hash"]):
        logger.warning("slskd did not cancel the transfer %s held by %s's challenge", item["download_hash"], username)
    message = f"{username} asked for a chat reply before sharing. Trying another source."
    db.update_download_status(item["id"], status=DownloadStatus.FAILED.value, error_message=message)
    db.record_event(
        "download_failed",
        f"{item.get('title') or item['id']}: {message}",
        source="AcquisitionWorker",
        severity="warning",
        details={"download_id": item["id"], "username": username},
    )
    research(db, item, f"{username} asked for a chat reply")


def _notify_admins(db: Database, row: dict[str, Any]) -> None:
    try:
        from trackseerr.models import NotificationEvent
        from trackseerr.notifications import notification_dispatcher

        notification_dispatcher.dispatch(
            NotificationEvent.SLSKD_CHALLENGE,
            {
                "username": row.get("username"),
                "download_title": row.get("download_title") or "a download",
            },
            db=db,
        )
    except (sqlite3.Error, ValueError) as exc:
        logger.warning("Could not dispatch slskd_challenge notification: %s", safe_exc(exc))


def reply_to_challenge(
    db: Database, challenge_id: str, text: str, now: datetime, research: ResearchFn
) -> dict[str, Any]:
    """Sends the admin-typed ``text`` verbatim to the sharer and unlocks it. The caller supplies the text."""
    row = db.get_slskd_challenge(challenge_id)
    if row is None:
        raise LookupError(f"Unknown slskd challenge: {challenge_id}")
    if row["status"] != "open":
        raise ValueError(f"Challenge is {row['status']}, not open")
    reply = text.strip()
    if not reply:
        raise ValueError("Reply must not be empty")
    if len(reply) > MAX_REPLY_CHARS:
        raise ValueError(f"Reply must be at most {MAX_REPLY_CHARS} characters")
    cfg = db.get_download_client(row["client_id"])
    if cfg is None:
        raise LookupError(f"Download client {row['client_id']} no longer exists")
    driver = get_acquisition_driver(cfg)
    username = row["username"]
    if not driver.send_private_message(username, reply):
        raise RuntimeError("slskd did not accept the message")
    updated = db.set_slskd_challenge_status(challenge_id, "replied", reply_text=reply) or row
    db.set_slskd_peer_state(row["client_id"], username, "unlocked", (now + timedelta(days=UNLOCK_DAYS)).isoformat())
    if not driver.acknowledge_conversation(username):
        logger.warning("slskd did not mark the conversation with %s as read", username)
    item = db.get_active_download(row["download_id"]) if row.get("download_id") else None
    if item is not None and item.get("status") not in _ACTIVE_STATUSES:
        research(db, item, "sharer unlocked")
    return updated


def dismiss_challenge(db: Database, challenge_id: str) -> dict[str, Any]:
    """Dismisses a challenge without answering; the sharer stays gated until its gate lapses."""
    updated = db.set_slskd_challenge_status(challenge_id, "dismissed")
    if updated is None:
        raise LookupError(f"Unknown slskd challenge: {challenge_id}")
    return updated
