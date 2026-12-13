"""List, preview, and apply MusicBrainz editions for a library album."""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from typing import Any, Optional

from trackseerr import artist_refresh, match_suggestions
from trackseerr.models import LibraryTrack
from trackseerr.text_fold import fold_text

logger = logging.getLogger(__name__)

_OPEN_REQUEST_STATUSES = ("pending", "approved", "processing")
_SUMMARY_ACTIONS = ("same", "update", "add", "keep", "remove")


def edition_row(release: dict[str, Any]) -> dict[str, Any]:
    """Builds the normalized edition summary dict for a single MusicBrainz release."""
    media = [m for m in (release.get("media") or []) if isinstance(m, dict)]
    disc_track_counts = [len(m.get("tracks") or []) for m in media]
    raw_count = release.get("track_count")
    track_count = int(raw_count) if raw_count is not None else sum(disc_track_counts)
    formats = sorted(
        {
            str(m["format"]).strip()
            for m in media
            if m.get("format") and str(m["format"]).strip()
        }
    )
    return {
        "release_id": str(release.get("id") or ""),
        "title": release.get("title"),
        "date": release.get("date"),
        "country": release.get("country"),
        "status": release.get("status"),
        "track_count": track_count,
        "disc_track_counts": disc_track_counts,
        "formats": formats,
    }


def _require_linked_album(db: Any, album_id: str) -> tuple[dict[str, Any], str]:
    album = db.get_library_album(album_id)
    if album is None:
        raise ValueError("Album not found")
    rg = str(album.get("mb_release_group_id") or "").strip()
    if not rg:
        raise ValueError("This album isn't linked to MusicBrainz yet. Use Find match first.")
    return album, rg


def _album_tracks_with_files(db: Any, album_id: str) -> list[dict[str, Any]]:
    with db.reader() as conn:
        rows = conn.execute(
            """
            SELECT t.*,
                   (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id)) AS has_file
            FROM library_tracks t
            WHERE t.album_id = ?
            ORDER BY t.disc_number ASC, t.track_number ASC, t.id ASC
            """,
            (str(album_id),),
        ).fetchall()
        return [db._map_library_track(row) for row in rows]


def _open_request_track_ids(db: Any, album_id: str) -> set[str]:
    placeholders = ", ".join("?" for _ in _OPEN_REQUEST_STATUSES)
    with db.reader() as conn:
        rows = conn.execute(
            f"""
            SELECT DISTINCT mr.catalog_track_id
            FROM music_requests mr
            JOIN library_tracks t ON t.id = mr.catalog_track_id
            WHERE t.album_id = ? AND mr.status IN ({placeholders})
            """,
            (str(album_id), *_OPEN_REQUEST_STATUSES),
        ).fetchall()
        return {str(row[0]) for row in rows if row[0]}


def _tracklist_signature(release: dict[str, Any]) -> tuple[tuple[int, int, str], ...]:
    sig: list[tuple[int, int, str]] = []
    for rt in match_suggestions._release_tracks(release):
        disc = int(rt.get("disc_number") or 1)
        num = int(rt.get("track_number") or 0)
        rec = str(rt.get("mb_recording_id") or "").strip()
        ident = rec or fold_text(str(rt.get("title") or ""))
        sig.append((disc, num, ident))
    return tuple(sig)


def _pick_representative(group: list[dict[str, Any]], current_release_id: Optional[str]) -> dict[str, Any]:
    if current_release_id:
        for rel in group:
            if str(rel.get("id") or "") == current_release_id:
                return rel
    official = [r for r in group if (r.get("status") or "").casefold() == "official"]
    if official:
        return min(
            official,
            key=lambda r: (0 if r.get("date") else 1, str(r.get("date") or ""), str(r.get("id") or "")),
        )
    return group[0]


def _count_files_matched(filed_tracks: list[dict[str, Any]], rel_tracks: list[dict[str, Any]]) -> int:
    used: set[int] = set()
    matched = 0
    for track in filed_tracks:
        found = match_suggestions._map_track(track, rel_tracks, used)
        if found is not None:
            used.add(found[0])
            matched += 1
    return matched


def _edition_group_entry(
    group: list[dict[str, Any]],
    current_release_id: Optional[str],
    filed_tracks: list[dict[str, Any]],
) -> dict[str, Any]:
    rep = _pick_representative(group, current_release_id)
    entry = edition_row(rep)
    release_ids = [str(r["id"]) for r in group if r.get("id")]
    countries = sorted({str(r["country"]).strip() for r in group if r.get("country") and str(r["country"]).strip()})
    dates = sorted(str(r["date"]).strip() for r in group if r.get("date") and str(r["date"]).strip())
    is_current = bool(current_release_id and current_release_id in release_ids)
    rel_tracks = match_suggestions._release_tracks(rep)
    entry.update(
        {
            "release_ids": release_ids,
            "countries": countries,
            "earliest_date": dates[0] if dates else None,
            "release_count": len(group),
            "is_current": is_current,
            "files_matched": _count_files_matched(filed_tracks, rel_tracks),
            "files_total": len(filed_tracks),
        }
    )
    return entry


def list_editions(db: Any, enricher: Any, album_id: str) -> dict[str, Any]:
    """Lists MusicBrainz editions for an album, grouped by identical tracklist."""
    album, rg = _require_linked_album(db, album_id)
    current_release_id = str(album.get("mb_release_id") or "").strip() or None
    pinned = bool(album.get("edition_pinned"))

    releases = enricher.get_release_group_releases(rg) or []
    if not releases:
        return {
            "album_id": album_id,
            "release_group_id": rg,
            "current_release_id": current_release_id,
            "pinned": pinned,
            "musicbrainz_unavailable": True,
            "editions": [],
        }

    groups: dict[tuple[tuple[int, int, str], ...], list[dict[str, Any]]] = defaultdict(list)
    for rel in releases:
        if rel.get("id"):
            groups[_tracklist_signature(rel)].append(rel)

    filed_tracks = [t for t in _album_tracks_with_files(db, album_id) if t.get("has_file")]
    files_total = len(filed_tracks)
    editions = [_edition_group_entry(grp, current_release_id, filed_tracks) for grp in groups.values()]
    editions.sort(
        key=lambda ed: (
            0 if ed["is_current"] else 1,
            -ed["files_matched"],
            abs((ed["track_count"] or 0) - files_total),
            0 if (ed.get("status") or "").casefold() == "official" else 1,
            0 if ed["earliest_date"] else 1,
            str(ed["earliest_date"] or ""),
            ed["release_id"],
        )
    )
    return {
        "album_id": album_id,
        "release_group_id": rg,
        "current_release_id": current_release_id,
        "pinned": pinned,
        "musicbrainz_unavailable": False,
        "editions": editions,
    }


def _find_release_in_group(enricher: Any, rg: str, release_id: str) -> dict[str, Any]:
    for rel in enricher.get_release_group_releases(rg) or []:
        if str(rel.get("id") or "") == release_id:
            return rel
    raise ValueError("That edition isn't part of this album")


def _matched_row(track: dict[str, Any], rt: dict[str, Any], idx: int) -> dict[str, Any]:
    cur_title = str(track.get("title") or "")
    cur_disc = int(track.get("disc_number") or 1)
    cur_num = int(track.get("track_number") or 1)
    cur_rec = str(track.get("mb_recording_id") or "").strip() or None

    new_title = str(rt.get("title") or "")
    new_disc = int(rt.get("disc_number") or 1)
    new_num = int(rt.get("track_number") or (idx + 1))
    new_rec = str(rt.get("mb_recording_id") or "").strip() or None

    rec_differs = new_rec is not None and cur_rec != new_rec
    same = cur_title == new_title and cur_disc == new_disc and cur_num == new_num and not rec_differs
    return {
        "action": "same" if same else "update",
        "track_id": str(track["id"]),
        "has_file": bool(track.get("has_file")),
        "current_title": cur_title,
        "current_disc": cur_disc,
        "current_number": cur_num,
        "new_title": new_title,
        "new_disc": new_disc,
        "new_number": new_num,
        "recording_id": new_rec,
        "reason": None,
    }


def _unmatched_lib_row(track: dict[str, Any], open_request_ids: set[str]) -> dict[str, Any]:
    track_id = str(track["id"])
    has_file = bool(track.get("has_file"))
    reason: Optional[str] = None
    if has_file:
        reason = "has a file"
    elif track.get("monitored_by_hand"):
        reason = "monitored by hand"
    elif track_id in open_request_ids:
        reason = "requested"
    return {
        "action": "keep" if reason else "remove",
        "track_id": track_id,
        "has_file": has_file,
        "current_title": str(track.get("title") or ""),
        "current_disc": int(track.get("disc_number") or 1),
        "current_number": int(track.get("track_number") or 1),
        "new_title": None,
        "new_disc": None,
        "new_number": None,
        "recording_id": str(track.get("mb_recording_id") or "").strip() or None,
        "reason": reason,
    }


def _build_preview(
    db: Any, enricher: Any, album_id: str, release_id: str
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    album, rg = _require_linked_album(db, album_id)
    release = _find_release_in_group(enricher, rg, release_id)
    rel_tracks = match_suggestions._release_tracks(release)
    lib_tracks = _album_tracks_with_files(db, album_id)
    open_req_ids = _open_request_track_ids(db, album_id)

    # Map filed tracks first so a file claims its slot before an empty duplicate.
    ordered_lib = sorted(
        lib_tracks,
        key=lambda t: (0 if t.get("has_file") else 1, int(t.get("disc_number") or 1), int(t.get("track_number") or 1)),
    )
    used: set[int] = set()
    matched_by_idx: dict[int, dict[str, Any]] = {}
    matched_lib_ids: set[str] = set()
    for track in ordered_lib:
        found = match_suggestions._map_track(track, rel_tracks, used)
        if found is not None:
            used.add(found[0])
            matched_by_idx[found[0]] = track
            matched_lib_ids.add(str(track["id"]))

    rows: list[dict[str, Any]] = []
    for idx, rt in enumerate(rel_tracks):
        if idx in matched_by_idx:
            rows.append(_matched_row(matched_by_idx[idx], rt, idx))
        else:
            rows.append(
                {
                    "action": "add",
                    "track_id": None,
                    "has_file": False,
                    "current_title": None,
                    "current_disc": None,
                    "current_number": None,
                    "new_title": str(rt.get("title") or ""),
                    "new_disc": int(rt.get("disc_number") or 1),
                    "new_number": int(rt.get("track_number") or (idx + 1)),
                    "recording_id": str(rt.get("mb_recording_id") or "").strip() or None,
                    "reason": None,
                }
            )
    for track in lib_tracks:
        if str(track["id"]) not in matched_lib_ids:
            rows.append(_unmatched_lib_row(track, open_req_ids))

    summary = {action: 0 for action in _SUMMARY_ACTIONS}
    for row in rows:
        summary[row["action"]] += 1

    preview = {"edition": edition_row(release), "rows": rows, "summary": summary}
    return album, rel_tracks, preview


def preview_edition(db: Any, enricher: Any, album_id: str, release_id: str) -> dict[str, Any]:
    """Previews tracklist changes when switching an album to a specific MusicBrainz release."""
    _album, _rel_tracks, preview = _build_preview(db, enricher, album_id, release_id)
    return preview


def _edition_event_message(edition: dict[str, Any], track_count: int) -> str:
    year = str(edition["date"])[:4] if edition.get("date") else ""
    country = str(edition["country"]).strip() if edition.get("country") else ""
    meta = " ".join(part for part in (year, country) if part)
    noun = "song" if track_count == 1 else "songs"
    if meta:
        return f"Changed edition to {meta} · {track_count} {noun}"
    return f"Changed edition to {track_count} {noun}"


def apply_edition(
    db: Any,
    enricher: Any,
    album_id: str,
    release_id: str,
    *,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Applies a MusicBrainz edition to an album and pins it."""
    album, rel_tracks, preview = _build_preview(db, enricher, album_id, release_id)
    duration_by_pos = {
        (int(rt.get("disc_number") or 1), int(rt.get("track_number") or (i + 1))): rt.get("duration_seconds")
        for i, rt in enumerate(rel_tracks)
    }
    album_monitored = bool(album.get("monitored"))
    artist_id = str(album.get("artist_id") or "")

    for row in preview["rows"]:
        action = row["action"]
        if action == "update":
            db.set_track_position(
                row["track_id"],
                title=row["new_title"],
                disc_number=row["new_disc"],
                track_number=row["new_number"],
                mb_recording_id=row["recording_id"],
            )
        elif action == "add":
            dur = duration_by_pos.get((int(row["new_disc"]), int(row["new_number"])))
            db.upsert_library_track(
                LibraryTrack(
                    id=str(uuid.uuid4()),
                    album_id=album_id,
                    artist_id=artist_id,
                    title=row["new_title"],
                    track_number=row["new_number"],
                    disc_number=row["new_disc"],
                    duration_seconds=dur,
                    monitored=album_monitored,
                    mb_recording_id=row["recording_id"],
                )
            )
        elif action == "remove":
            db.delete_library_track(row["track_id"])

    db.set_album_edition(album_id, release_id, pinned=True)
    artist_refresh._store_total_tracks(db, album_id, len(rel_tracks), authoritative=True)

    summary = preview["summary"]
    db.record_item_event(
        "edition_changed",
        album_id=album_id,
        artist_id=artist_id or None,
        album_title=album.get("title"),
        trigger="manual",
        actor_user_id=actor_user_id,
        message=_edition_event_message(preview["edition"], len(rel_tracks)),
        details=summary,
    )
    return {"album_id": album_id, "release_id": release_id, "summary": summary}
