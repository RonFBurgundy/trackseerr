"""Sanitized Gateway Library Availability Layer.

Provides fast, non-sensitive availability resolution for web-facing Gateway / frontend discovery.
Strictly avoids leaking internal disk paths or credentials, returning standardized status flags.
"""

import logging
from typing import Any, Optional

from trackseerr.storage import Database, clean_library_name

logger = logging.getLogger(__name__)


def _artist_row(
    db: Database,
    artist_clean: str,
    fid: Optional[str],
) -> Optional[dict[str, Any]]:
    artist_row = db.get_library_artist_by_name(artist_clean)
    if not artist_row and fid:
        with db.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_artists WHERE foreign_artist_id = ? LIMIT 1",
                (fid,),
            )
            r = cur.fetchone()
            if r:
                artist_row = db._map_library_artist(r)
    return artist_row


def _attach_album_collecting(conn: Any, track_rows: list[dict[str, Any]]) -> None:
    """Sets ``album_collecting`` on each track row with one query for all their albums (no per-track lookup)."""
    album_ids = sorted({str(r["album_id"]) for r in track_rows if r.get("album_id")})
    collecting: set[str] = set()
    if album_ids:
        marks = ",".join("?" * len(album_ids))
        collecting = {
            str(r[0])
            for r in conn.execute(
                f"SELECT id FROM library_albums WHERE collecting_since IS NOT NULL AND id IN ({marks})", album_ids
            ).fetchall()
        }
    for r in track_rows:
        r["album_collecting"] = bool(r.get("album_id")) and str(r["album_id"]) in collecting


def _build_track_availability(db: Database, track_row: dict[str, Any]) -> dict[str, Any]:
    file_row = db.get_library_file_for_track(track_row["id"])
    if "album_collecting" not in track_row:  # callers with many rows batch this themselves
        with db.reader() as conn:
            _attach_album_collecting(conn, [track_row])
    collecting = bool(track_row["album_collecting"])
    if file_row:
        cutoff_met = bool(file_row.get("cutoff_met", True))
        return {
            "in_library": True,
            "monitored": bool(track_row.get("monitored", True)),
            "status": "available" if cutoff_met else "cutoff_unmet",
            "quality": file_row.get("quality_name"),
            "file_count": 1,
            "track_count": 1,
            "collecting": collecting,
        }
    return {
        "in_library": True,
        "monitored": bool(track_row.get("monitored", True)),
        "status": "missing",
        "quality": None,
        "file_count": 0,
        "track_count": 1,
        "collecting": collecting,
    }


def _build_album_availability(db: Database, album_row: dict[str, Any]) -> dict[str, Any]:
    with db.reader() as conn:
        rows = conn.execute(
            """
            SELECT t.id, f.id AS file_id, f.quality_name
            FROM (
                SELECT id, disc_number, track_number
                FROM library_tracks
                WHERE album_id = ?
                ORDER BY disc_number ASC, track_number ASC
                LIMIT 500
            ) t
            LEFT JOIN library_files f ON f.track_id = t.id
            ORDER BY t.disc_number ASC, t.track_number ASC
            """,
            (str(album_row["id"]),),
        ).fetchall()

    seen_tracks: set[str] = set()
    tracks_with_files: set[str] = set()
    first_quality: Optional[str] = None
    for track_id, file_id, quality_name in rows:
        tid = str(track_id)
        seen_tracks.add(tid)
        if file_id is not None and tid not in tracks_with_files:
            tracks_with_files.add(tid)
            if not first_quality and quality_name:
                first_quality = quality_name

    track_count = max(len(seen_tracks), int(album_row.get("total_tracks") or 0))
    file_count = len(tracks_with_files)

    if file_count >= track_count and file_count > 0:
        status_str = "available"
    elif 0 < file_count < track_count:
        status_str = "partial"
    else:
        status_str = "missing"

    return {
        "in_library": True,
        "album_id": str(album_row["id"]),
        "monitored": bool(album_row.get("monitored", True)),
        "status": status_str,
        "quality": first_quality,
        "file_count": file_count,
        "track_count": track_count,
        "collecting": bool(album_row.get("collecting_since")),
    }


def _row_matches_artist(
    db: Database,
    artist_id: Any,
    target_artist_id: Optional[str],
    wanted_artist_clean: str,
) -> bool:
    if not wanted_artist_clean:
        return False
    aid = str(artist_id or "")
    if not aid:
        return False
    if target_artist_id and aid == target_artist_id:
        return True
    artist = db.get_library_artist(aid)
    if not artist:
        return False
    return (
        artist.get("clean_name") == wanted_artist_clean
        or clean_library_name(artist.get("name") or "") == wanted_artist_clean
    )


def _track_availability(
    db: Database,
    artist_clean: str,
    album_clean: str,
    track_clean: str,
    fid: Optional[str],
) -> Optional[dict[str, Any]]:
    artist_row = _artist_row(db, artist_clean, fid)
    track_row = None
    recording_id = fid.removeprefix("musicbrainz:recording:") if fid and fid.startswith("musicbrainz:recording:") else ""
    if recording_id:
        by_recording = db.get_library_track_by_mb_recording_id(recording_id)
        if by_recording and db.get_library_file_for_track(by_recording["id"]):
            return _build_track_availability(db, by_recording)
    if artist_row and album_clean:
        album_row = db.get_library_album_by_title(artist_row["id"], album_clean)
        if album_row:
            track_row = db.get_library_track_by_title(album_row["id"], track_clean)
            if track_row and not db.get_library_file_for_track(track_row["id"]):
                track_row = None  # an empty same-title row must not hide a filed one on another album

    if not track_row:
        matches = db.find_library_tracks_by_clean_title(
            track_clean,
            artist_id=str(artist_row["id"]) if artist_row else None,
            credited_artist=artist_clean,
        )
        track_row = matches[0] if matches else None

    if not track_row and artist_row and fid:
        with db.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_tracks WHERE foreign_track_id = ? AND artist_id = ? LIMIT 1",
                (fid, str(artist_row["id"])),
            )
            r = cur.fetchone()
            if r:
                track_row = db._map_library_track(r)

    if track_row:
        return _build_track_availability(db, track_row)

    return None


def _album_availability(
    db: Database,
    artist_clean: str,
    album_clean: str,
    fid: Optional[str],
) -> Optional[dict[str, Any]]:
    artist_row = _artist_row(db, artist_clean, fid)
    if artist_row:
        album_row = db.get_library_album_by_title(artist_row["id"], album_clean)
        if not album_row:
            clean_a = clean_library_name(album_clean)
            albums = db.list_library_albums(artist_id=artist_row["id"], limit=200)
            for a in albums:
                if a.get("clean_title") == clean_a or clean_library_name(a.get("title", "")) == clean_a:
                    album_row = a
                    break

        if not album_row and fid:
            with db.reader() as conn:
                cur = conn.execute(
                    "SELECT * FROM library_albums WHERE foreign_album_id = ? AND artist_id = ? LIMIT 1",
                    (fid, str(artist_row["id"])),
                )
                r = cur.fetchone()
                if r:
                    album_row = db._map_library_album(r)

        if album_row:
            return _build_album_availability(db, album_row)

    return None


def _artist_availability(
    db: Database,
    artist_clean: str,
    fid: Optional[str],
) -> Optional[dict[str, Any]]:
    artist_row = _artist_row(db, artist_clean, fid)
    if artist_row:
        return {
            "in_library": True,
            "monitored": bool(artist_row.get("monitored", True)),
            "status": "available",
            "quality": None,
            "file_count": 0,
            "track_count": 0,
        }

    return None


def _pick_best_foreign_availability(
    db: Database,
    rows: list[dict[str, Any]],
    builder: Any,
    target_artist_id: Optional[str],
    wanted_artist_clean: str,
) -> dict[str, Any]:
    ranked = [
        (
            (
                avail["file_count"] > 0,
                _row_matches_artist(db, row.get("artist_id"), target_artist_id, wanted_artist_clean),
                avail["file_count"],
                avail["monitored"],
            ),
            avail,
        )
        for row in rows
        for avail in (builder(db, row),)
    ]
    return max(ranked, key=lambda pair: pair[0])[1]


def _foreign_id_availability(
    db: Database,
    fid: str,
    artist_clean: str = "",
) -> Optional[dict[str, Any]]:
    wanted_artist_clean = clean_library_name(artist_clean) if artist_clean else ""
    target_artist = db.get_library_artist_by_name(artist_clean) if artist_clean else None
    target_artist_id = str(target_artist["id"]) if target_artist else None

    with db.reader() as conn:
        track_rows = [
            db._map_library_track(r)
            for r in conn.execute(
                "SELECT * FROM library_tracks WHERE foreign_track_id = ?",
                (fid,),
            ).fetchall()
        ]
        if track_rows:
            _attach_album_collecting(conn, track_rows)
            return _pick_best_foreign_availability(
                db, track_rows, _build_track_availability, target_artist_id, wanted_artist_clean
            )

        album_rows = [
            db._map_library_album(r)
            for r in conn.execute(
                "SELECT * FROM library_albums WHERE foreign_album_id = ?",
                (fid,),
            ).fetchall()
        ]
        if album_rows:
            return _pick_best_foreign_availability(
                db, album_rows, _build_album_availability, target_artist_id, wanted_artist_clean
            )

        artist_rows = [
            db._map_library_artist(r)
            for r in conn.execute(
                "SELECT * FROM library_artists WHERE foreign_artist_id = ?",
                (fid,),
            ).fetchall()
        ]
        if artist_rows:
            chosen = next(
                (
                    art
                    for art in artist_rows
                    if wanted_artist_clean
                    and (
                        art.get("clean_name") == wanted_artist_clean
                        or clean_library_name(art.get("name") or "") == wanted_artist_clean
                    )
                ),
                artist_rows[0],
            )
            return {
                "in_library": True,
                "monitored": bool(chosen.get("monitored", True)),
                "status": "available",
                "quality": None,
                "file_count": 0,
                "track_count": 0,
            }

    return None


def get_item_availability(
    db: Database,
    artist_name: Optional[str] = None,
    album_title: Optional[str] = None,
    track_title: Optional[str] = None,
    foreign_id: Optional[str] = None,
) -> dict[str, Any]:
    """Resolves catalog presence and file availability for an artist, album, or track.

    Guarantees sanitized output with no disk paths, absolute file paths, or host credentials.

    Returns:
        dict with keys:
            - in_library: bool
            - monitored: bool
            - status: "available" | "partial" | "cutoff_unmet" | "missing" | "none"
            - quality: Optional[str]
            - file_count: int
            - track_count: int
    """
    artist_clean = artist_name.strip() if artist_name else ""
    album_clean = album_title.strip() if album_title else ""
    track_clean = track_title.strip() if track_title else ""
    fid = str(foreign_id).strip() if foreign_id else None

    # -------------------------------------------------------------------------
    # 1. Resolve Track Availability
    # -------------------------------------------------------------------------
    if track_clean and artist_clean:
        res = _track_availability(db, artist_clean, album_clean, track_clean, fid)
        if res is not None:
            return res

    # -------------------------------------------------------------------------
    # 2. Resolve Album Availability
    # -------------------------------------------------------------------------
    elif album_clean and artist_clean:
        res = _album_availability(db, artist_clean, album_clean, fid)
        if res is not None:
            return res

    # -------------------------------------------------------------------------
    # 3. Resolve Artist Availability
    # -------------------------------------------------------------------------
    elif artist_clean:
        res = _artist_availability(db, artist_clean, fid)
        if res is not None:
            return res

    # -------------------------------------------------------------------------
    # 4. Fallback: Direct foreign_id matching if names did not match
    # -------------------------------------------------------------------------
    if fid:
        res = _foreign_id_availability(db, fid, artist_clean=artist_clean)
        if res is not None:
            return res

    # -------------------------------------------------------------------------
    # 5. Default: Not in Library
    # -------------------------------------------------------------------------
    return {
        "in_library": False,
        "monitored": False,
        "status": "none",
        "quality": None,
        "file_count": 0,
        "track_count": 0,
    }
