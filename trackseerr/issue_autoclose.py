"""Automatic issue lifecycle updates when fixes start or replacement files import."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Optional, Sequence

from trackseerr.redaction import safe_exc

logger = logging.getLogger(__name__)

FILE_ISSUE_TYPES: frozenset[str] = frozenset(
    {"corrupted_file", "audio_quality", "wrong_release", "incorrect_tags", "low_rating"}
)
_EXCLUDED_REPLACEMENT_TYPES: frozenset[str] = frozenset({"request_stuck", "playlist_match"})
_OPEN_STATUSES: frozenset[str] = frozenset({"open", "in_progress"})


def _resolve_issue(db: Any, issue: dict[str, Any], comment: str) -> bool:
    """Add a system resolution comment and mark ``issue`` resolved via compare-and-set."""
    issue_id = str(issue["id"])
    db.add_issue_comment(issue_id, None, comment, is_admin=True, is_system=True, staff=True)
    return bool(
        db.set_issue_status(
            issue_id,
            "resolved",
            None,
            True,
            expected_status=str(issue["status"]),
        )
    )


def _advance_album_issue(db: Any, issue: dict[str, Any], comment: str) -> None:
    """Comment on an album-level issue and move it from ``open`` to ``in_progress``."""
    issue_id = str(issue["id"])
    db.add_issue_comment(issue_id, None, comment, is_admin=True, is_system=True, staff=True)
    if issue.get("status") == "open":
        db.set_issue_status(issue_id, "in_progress", None, True, expected_status="open")


def _can_resolve_download_issue(issue: dict[str, Any], track_id: str) -> bool:
    """True when a download's linked replacement issue is eligible for auto-resolution."""
    if issue.get("status") not in _OPEN_STATUSES:
        return False
    if issue.get("issue_type") in _EXCLUDED_REPLACEMENT_TYPES:
        return False
    linked_track = issue.get("track_id")
    linked_album = issue.get("album_id")
    return linked_track == track_id or (not linked_track and not linked_album)


def resolve_after_replacement(
    db: Any,
    track_id: str,
    old_quality: str,
    new_quality: Optional[str],
    codec: Optional[str],
    download_id: Optional[str],
) -> list[str]:
    """Resolve track issues (and comment on album issues) after a replacement file imports."""
    try:
        track = db.get_library_track(track_id)
        album_id = str(track["album_id"]) if track and track.get("album_id") else None
        track_title = str(track["title"]) if track and track.get("title") else track_id
        new_label = new_quality or codec or "new file"
        track_comment = f"Replaced: {old_quality} -> {new_label}. Closed automatically."
        album_comment = f"Replaced {track_title}: {old_quality} -> {new_label}."

        issues = db.list_open_issues_for_items(
            track_ids=[track_id],
            album_ids=[album_id] if album_id else (),
        )
        resolved_ids: list[str] = []
        handled_ids: set[str] = set()

        for issue in issues:
            issue_id = str(issue["id"])
            if issue.get("issue_type") not in FILE_ISSUE_TYPES:
                continue
            if issue.get("track_id") == track_id:
                handled_ids.add(issue_id)
                if _resolve_issue(db, issue, track_comment):
                    resolved_ids.append(issue_id)
            elif album_id and issue.get("album_id") == album_id and not issue.get("track_id"):
                handled_ids.add(issue_id)
                _advance_album_issue(db, issue, album_comment)

        if download_id:
            dl_issue_id = db.get_download_replacement_issue(download_id)
            if dl_issue_id and str(dl_issue_id) not in handled_ids:
                dl_issue = db.get_issue(str(dl_issue_id))
                if dl_issue and _can_resolve_download_issue(dl_issue, track_id):
                    if _resolve_issue(db, dl_issue, track_comment):
                        resolved_ids.append(str(dl_issue["id"]))

        return resolved_ids
    except sqlite3.Error as exc:
        logger.warning("Issue auto-close failed for track %s: %s", track_id, safe_exc(exc))
        return []


def note_fix_started(
    db: Any,
    actor_id: Optional[str],
    *,
    track_ids: Sequence[str] = (),
    album_id: Optional[str] = None,
    text: str,
) -> int:
    """Record a system comment and move open issues to ``in_progress`` when a fix action starts."""
    try:
        resolved_track_ids = list(track_ids)
        if album_id and not resolved_track_ids:
            resolved_track_ids = [
                str(t["id"]) for t in db.list_library_tracks(album_id=album_id, limit=10000)
            ]
        if not resolved_track_ids and not album_id:
            return 0
        issues = db.list_open_issues_for_items(
            track_ids=resolved_track_ids,
            album_ids=[album_id] if album_id else (),
        )
        count = 0
        for issue in issues:
            issue_id = str(issue["id"])
            db.add_issue_comment(issue_id, actor_id, text, is_admin=True, is_system=True, staff=True)
            if issue.get("status") == "open":
                db.set_issue_status(issue_id, "in_progress", actor_id, True, expected_status="open")
            count += 1
        return count
    except sqlite3.Error as exc:
        logger.warning("Failed to note fix started on issues: %s", safe_exc(exc))
        return 0
