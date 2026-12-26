"""Service for background artist metadata refresh and filesystem reconciliation."""

from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any, Optional
import uuid

import requests

from trackseerr import art_pipeline
from trackseerr.artist_fame import fame
from trackseerr.artist_genre_fill import fame_percent
from trackseerr.redaction import safe_exc
from trackseerr.album_titles import is_placeholder_track_title
from trackseerr.album_years import merge_album_year, merge_release_date, normalize_release_date, plausible_year
from trackseerr.server_item_store import forget_server_items_for_tracks_cur
from trackseerr.mb_metadata_store import get_shared_discovery_client, get_shared_enricher
from trackseerr.track_matching import (
    reconcile_audio_file_to_track,
)
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.album_track_hydration import album_hydration_lock, pinned_release_tracks
from trackseerr.clients.mbid_enricher import MbidEnricherClient, VARIOUS_ARTISTS_MBID, artist_name_key
from trackseerr.library_monitoring import (
    album_monitored_for_option,
    normalize_secondary_types,
    hydrated_track_monitored,
    section_to_album_type,
)
from trackseerr.mediacover import mediacover_service
from trackseerr.models import (
    LibraryAlbum,
    LibraryFile,
    LibraryTrack,
)
from trackseerr.library import (
    AUDIO_EXTENSIONS,
    inspect_audio_file,
)
from trackseerr.system_paths import is_system_folder_name
from trackseerr.recycle_bin import (
    is_excluded_entry,
)
from trackseerr.storage import Database, clean_library_name
from trackseerr.track_counts import positive_int as _positive_int
from trackseerr.track_credits import store_track_credits


logger = logging.getLogger(__name__)

def _art_missing(value: Optional[str]) -> bool:
    """True when stored art is empty or not fetchable (neither http(s) nor a cached /api/library/ proxy URL)."""
    if not value:
        return True
    return not value.startswith(("http://", "https://", "/api/library/"))


def _rg_release_date(rg: dict[str, Any]) -> Optional[str]:
    """Release date of an enricher release group (``first_release_date``; legacy ``release_date`` accepted)."""
    return rg.get("first_release_date") or rg.get("release_date") or None

def _filed_track_count(db: Database, album_id: str) -> int:
    """Count of tracks on ``album_id`` that have at least one file."""
    with db.reader() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM library_tracks t WHERE t.album_id = ? "
            "AND EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id)",
            (str(album_id),),
        ).fetchone()
    return int(row[0]) if row else 0


def _store_total_tracks(db: Database, album_id: str, count: Any, authoritative: bool = False) -> None:
    """Persists a provider-reported release track count on ``library_albums.total_tracks`` (ignored when unknown).

    Rule: the stored value only ever grows (``max(existing, new)``), because a provider may describe a shorter edition
    (Deezer's standard cut, a MusicBrainz first release without bonus discs) than the one already recorded. Pass
    ``authoritative=True`` only for a full MusicBrainz release with all media, which may replace the value outright
    (never below the album's count of tracks that have files).
    """
    n = _positive_int(count)
    if n is None:
        return
    if authoritative:
        n = max(n, _filed_track_count(db, album_id))
    db.set_library_album_total_tracks(album_id, n, authoritative=authoritative)

def _album_track_counts(db: Database, artist_id: str) -> tuple[dict[str, int], dict[str, int]]:
    """Per album of an artist: stored track rows, and rows that own at least one file."""
    with db._lock:
        rows = db.conn.execute(
            "SELECT t.album_id, COUNT(*), "
            "SUM(CASE WHEN EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) THEN 1 ELSE 0 END) "
            "FROM library_tracks t WHERE t.artist_id = ? GROUP BY t.album_id",
            (artist_id,),
        ).fetchall()
    return {r[0]: int(r[1]) for r in rows}, {r[0]: int(r[2] or 0) for r in rows}

def _queue_release_date_update(
    existing_alb: dict[str, Any], rg: dict[str, Any], upd_album: list[str], upd_params: list[Any]
) -> None:
    """Queues an update of an existing album's release date / year when MusicBrainz has an earlier (original) one."""
    rdate = _rg_release_date(rg)
    if rdate:
        merged_date = normalize_release_date(merge_release_date(existing_alb.get("release_date"), str(rdate)))
        if merged_date != existing_alb.get("release_date"):
            upd_album.append("release_date = ?")
            upd_params.append(merged_date)
    merged_year = merge_album_year(existing_alb.get("year"), rg.get("year"))
    if merged_year is not None and merged_year != existing_alb.get("year"):
        upd_album.append("year = ?")
        upd_params.append(merged_year)
    if _positive_int(rg.get("track_count")) is not None and not existing_alb.get("total_tracks"):
        upd_album.append("total_tracks = ?")
        upd_params.append(_positive_int(rg.get("track_count")))

def reconcile_artist_files(db: Database, artist_id: str) -> int:  # noqa: C901
    """Matches unlinked or unassigned library_files in artist folder to canonical library_tracks."""
    artist = db.get_library_artist(artist_id)
    if not artist:
        return 0

    reconciled_count = 0
    candidate_tracks = db.list_library_tracks(artist_id=artist_id, limit=5000)
    if not candidate_tracks:
        return 0

    artist_path_str = artist.get("path")
    if not artist_path_str:
        return 0

    artist_path = Path(artist_path_str)
    if not artist_path.is_dir():
        return 0

    # 1. Look for orphaned library_files (files where track_id doesn't exist)
    with db._lock:
        cur = db.conn.execute(
            """
            SELECT f.* FROM library_files f
            LEFT JOIN library_tracks t ON f.track_id = t.id
            WHERE t.id IS NULL AND f.file_path LIKE ?
            """,
            (f"{artist_path_str}%",),
        )
        orphaned_files = [dict(r) for r in cur.fetchall()]

    for f in orphaned_files:
        fpath = Path(f["file_path"])
        if not fpath.is_file():
            continue
        try:
            meta = inspect_audio_file(fpath)
            matched = reconcile_audio_file_to_track(meta, candidate_tracks)
            if matched:
                with db._lock:
                    forget_server_items_for_tracks_cur(db.conn.cursor(), [f.get("track_id"), matched["id"]])
                    db.conn.execute(
                        "UPDATE library_files SET track_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (matched["id"], f["id"]),
                    )
                    db.conn.commit()
                reconciled_count += 1
        except Exception as exc:
            logger.debug("reconcile_artist_files: Failed matching orphaned file %s: %s", fpath, exc)

    # 2. Check tracks that have no library_file, and look for matching audio files on disk
    tracks_without_files = [
        t for t in candidate_tracks if db.get_library_file_for_track(t["id"]) is None
    ]
    if not tracks_without_files:
        return reconciled_count

    try:
        for audio_ext in AUDIO_EXTENSIONS:
            for disk_file in artist_path.rglob(f"*{audio_ext}"):
                if is_excluded_entry(disk_file, artist_path, []) or not disk_file.is_file():
                    continue
                existing_f = db.get_library_file_by_path(str(disk_file))
                if existing_f and db.get_library_track(existing_f["track_id"]):
                    continue

                try:
                    meta = inspect_audio_file(disk_file)
                    matched = reconcile_audio_file_to_track(meta, tracks_without_files)
                    if matched:
                        rel_path = (
                            str(disk_file.relative_to(artist_path.parent))
                            if artist_path.parent != artist_path
                            else disk_file.name
                        )
                        file_id = str(existing_f["id"]) if existing_f else str(uuid.uuid4())
                        file_size = 0
                        try:
                            file_size = disk_file.stat().st_size
                        except OSError:
                            pass

                        db.upsert_library_file(
                            LibraryFile(
                                id=file_id,
                                track_id=matched["id"],
                                file_path=str(disk_file),
                                relative_path=rel_path,
                                codec=str(meta.get("codec") or disk_file.suffix.lstrip(".").upper() or "UNKNOWN"),
                                bitrate=meta.get("bitrate"),
                                sample_rate=meta.get("sample_rate"),
                                bits_per_sample=meta.get("bits_per_sample"),
                                quality_name=str(meta.get("quality_full") or "Unknown"),
                                size_bytes=file_size,
                                cutoff_met=True,
                            )
                        )
                        tracks_without_files = [t for t in tracks_without_files if t["id"] != matched["id"]]
                        reconciled_count += 1
                except Exception as exc:
                    logger.debug("reconcile_artist_files: Failed inspecting disk file %s: %s", disk_file, exc)
    except Exception as exc:
        logger.debug("reconcile_artist_files: Error traversing artist directory %s: %s", artist_path, exc)

    return reconciled_count


@dataclass
class _RefreshState:
    """Encapsulates cross-phase state during single artist metadata refresh."""

    artist_id: str
    db: Database
    enricher: MbidEnricherClient
    discovery_client: DiscoveryClient
    force: bool
    artist: dict[str, Any]
    artist_name: str
    metadata_profile: Optional[dict[str, Any]]
    foreign_artist_id: Optional[str]
    mbid: Optional[str]
    source_unavailable: bool = False
    discography_fetched: bool = False
    mb_discography_found: bool = False
    discography_complete: bool = False
    fresh_rg_ids: set[str] = field(default_factory=set)
    relinked_by_title_ids: set[str] = field(default_factory=set)


def _lookup_and_store_mbid(st: _RefreshState, *, check_breaker: bool) -> None:
    """Look up the artist MBID if available and persist it to the database."""
    try:
        mbid = st.enricher.lookup_artist_mbid(st.artist_name)
        if check_breaker and not st.enricher.source_available():
            st.source_unavailable = True
        if mbid:
            with st.db._lock:
                st.db.conn.execute(
                    "UPDATE library_artists SET mbid = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (mbid, st.artist_id),
                )
                st.db.conn.commit()
            st.artist["mbid"] = mbid
            st.mbid = mbid
    except Exception as exc:
        logger.warning("Error looking up artist MBID for %s: %s", st.artist_name, exc)


def _apply_mb_artist_details(st: _RefreshState) -> None:
    """Enrich artist details (country, genres, bio, canonical MBID) from MusicBrainz."""
    if not st.mbid:
        return
    mb_details = st.enricher.get_artist_details(st.mbid, force=st.force)
    if not st.enricher.source_available():
        st.source_unavailable = True
    if mb_details:
        new_artist_mbid = mb_details.get("id")
        if new_artist_mbid and str(new_artist_mbid).strip().lower() != str(st.mbid).strip().lower():
            st.mbid = str(new_artist_mbid).strip()
            st.artist["mbid"] = st.mbid
            with st.db._lock:
                st.db.conn.execute(
                    "UPDATE library_artists SET mbid = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (st.mbid, st.artist_id),
                )
                st.db.conn.commit()

        country = mb_details.get("country")
        genres_raw = mb_details.get("genres")
        genres_str = (
            ", ".join(genres_raw)
            if isinstance(genres_raw, (list, tuple))
            else (str(genres_raw) if genres_raw else None)
        )
        bio = mb_details.get("bio") or mb_details.get("disambiguation")

        art_updates: list[str] = []
        art_params: list[Any] = []
        if country and not st.artist.get("country"):
            art_updates.append("country = ?")
            art_params.append(country)
            st.artist["country"] = country

        if genres_str and genres_str != st.artist.get("genres"):
            art_updates.append("genres = ?")
            art_params.append(genres_str)
            st.artist["genres"] = genres_str

        if bio and not st.artist.get("bio"):
            art_updates.append("bio = ?")
            art_params.append(bio)
            st.artist["bio"] = bio

        for key in ("artist_type", "member_count", "begin_year", "end_year"):
            if key in mb_details:
                val = mb_details[key]
                art_updates.append(f"{key} = ?")
                art_params.append(val)
                st.artist[key] = val

        if art_updates:
            art_updates.append("updated_at = CURRENT_TIMESTAMP")
            sql = f"UPDATE library_artists SET {', '.join(art_updates)} WHERE id = ?"
            art_params.append(st.artist_id)
            with st.db._lock:
                st.db.conn.execute(sql, art_params)
                st.db.conn.commit()
        _store_cached_fame(st)


def _store_cached_fame(st: _RefreshState) -> None:
    """Stores the artist's fame score from cached signals only, so a refresh never waits on Wikidata."""
    try:
        found = fame(st.db, [str(st.mbid)], allow_network=False).get(str(st.mbid))
        if found is None:
            return
        with st.db._lock:
            st.db.conn.execute("UPDATE library_artists SET fame = ? WHERE id = ?", (fame_percent(found.score), st.artist_id))
            st.db.conn.commit()
    except (sqlite3.Error, requests.RequestException, ValueError, TypeError) as exc:
        logger.warning("Could not store the fame score for artist %s: %s", st.artist_id, safe_exc(exc))


def _update_album_from_release_group(
    db: Database, existing_alb: dict[str, Any], rg: dict[str, Any], rg_id: Optional[str]
) -> None:
    """Update existing library album with MusicBrainz release group attributes."""
    upd_album: list[str] = []
    upd_params: list[Any] = []
    rg_changed = bool(rg_id and existing_alb.get("mb_release_group_id") != rg_id)
    if rg_changed:
        upd_album.append("mb_release_group_id = ?")
        upd_params.append(rg_id)
    if _art_missing(existing_alb.get("cover_url")) and rg.get("cover_url"):
        upd_album.append("cover_url = ?")
        upd_params.append(rg["cover_url"])
    _queue_release_date_update(existing_alb, rg, upd_album, upd_params)
    norm_sec = normalize_secondary_types(rg.get("secondary_types"))
    if norm_sec is not None and norm_sec != existing_alb.get("secondary_types"):
        upd_album.append("secondary_types = ?")
        upd_params.append(json.dumps(norm_sec))
    if upd_album:
        upd_album.append("updated_at = CURRENT_TIMESTAMP")
        alb_sql = f"UPDATE library_albums SET {', '.join(upd_album)} WHERE id = ?"
        upd_params.append(existing_alb["id"])
        with db._lock:
            db.conn.execute(alb_sql, upd_params)
            db.conn.commit()
    if rg_changed:
        db.set_album_edition(str(existing_alb["id"]), "", pinned=False)


def _upsert_album_for_release_group(st: _RefreshState, rg: dict[str, Any]) -> tuple[Optional[str], bool]:
    """Find or create a library album for a MusicBrainz release group."""
    rg_id = rg.get("id")
    if rg_id:
        st.fresh_rg_ids.add(str(rg_id))
    title = rg.get("title") or "Unknown Album"
    album_type = rg.get("album_type", "album")

    monitor_opt = st.artist.get("monitor_option", "all")
    alb_monitored = album_monitored_for_option(
        monitor_opt,
        artist_monitored=bool(st.artist.get("monitored", True)),
        album_type=album_type,
        has_files=False,
        release_date=_rg_release_date(rg),
        year=rg.get("year"),
        artist_added_at=st.artist.get("created_at"),
        profile=st.metadata_profile,
        secondary_types=rg.get("secondary_types"),
    )

    existing_alb = None
    if rg_id:
        existing_alb = st.db.get_library_album_by_release_group_id(rg_id)
    if not existing_alb:
        existing_alb = st.db.get_library_album_by_title(st.artist_id, title, release_group_id=rg_id)
        if existing_alb and existing_alb.get("mb_release_group_id"):
            st.relinked_by_title_ids.add(str(existing_alb["mb_release_group_id"]))

    if existing_alb:
        album_id = existing_alb["id"]
        alb_monitored = bool(existing_alb["monitored"])
        _update_album_from_release_group(st.db, existing_alb, rg, rg_id)
    else:
        album_id = str(uuid.uuid4())
        artist_path = st.artist.get("path")
        alb_path = str(Path(artist_path) / title) if artist_path else None
        st.db.upsert_library_album(
            LibraryAlbum(
                id=album_id,
                artist_id=st.artist_id,
                title=title,
                clean_title=clean_library_name(title),
                mb_release_group_id=rg_id,
                album_type=album_type,
                release_date=_rg_release_date(rg),
                year=plausible_year(rg.get("year")),
                cover_url=rg.get("cover_url"),
                secondary_types=rg.get("secondary_types"),
                monitored=alb_monitored,
                path=alb_path,
                total_tracks=_positive_int(rg.get("track_count")),
            )
        )
    return album_id, alb_monitored


def _deezer_fallback_tracks(
    st: _RefreshState, rg: dict[str, Any], title: str, album_id: Optional[str] = None
) -> list[dict[str, Any]]:
    """Query Deezer discovery client as fallback for release group tracks."""
    if not st.discovery_client:
        return []
    tracks: list[dict[str, Any]] = []
    try:
        dz_results = st.discovery_client.search(f"{st.artist_name} {title}", item_type="album", limit=3)
        if isinstance(dz_results, list):
            for dz_item in dz_results:
                if clean_library_name(dz_item.get("title") or "") == clean_library_name(title):
                    dz_alb_details = st.discovery_client.get_album_details(dz_item["id"], force=st.force)
                    if dz_alb_details and dz_alb_details.get("tracks"):
                        tracks = [
                            {
                                "track_number": int(t.get("track_number") or 1),
                                "disc_number": int(t.get("disc_number") or 1),
                                "title": t.get("title") or "Unknown Track",
                                "duration_seconds": float(t["duration_seconds"])
                                if t.get("duration_seconds") is not None
                                else None,
                                "mb_recording_id": None,
                            }
                            for t in dz_alb_details["tracks"]
                        ]
                        if dz_alb_details.get("cover_url") and not rg.get("cover_url") and album_id:
                            mediacover_service.ensure_artwork("album_cover", album_id, dz_alb_details["cover_url"])
                        break
    except Exception as dz_err:
        logger.debug("Deezer track fallback failed for %s - %s: %s", st.artist_name, title, dz_err)
    return tracks


def _fetch_pinned_release_tracks(
    st: _RefreshState, rg_id: str, album_id: str, release_id: str
) -> Optional[list[dict[str, Any]]]:
    """Fetch tracklist for a pinned MusicBrainz release, or None if unavailable."""
    if st.source_unavailable:
        logger.info("Skipping hydration for pinned album %s: MusicBrainz unavailable", album_id)
        return None
    tracks = pinned_release_tracks(
        st.enricher,
        {"edition_pinned": True, "mb_release_group_id": rg_id, "mb_release_id": release_id},
        force=st.force,
    )
    if not st.enricher.source_available():
        st.source_unavailable = True
    if tracks:
        return tracks
    logger.info("Skipping hydration for pinned album %s: pinned release %s not found", album_id, str(release_id).strip())
    return None


def _list_all_album_tracks(db: Database, album_id: str) -> list[dict[str, Any]]:
    """Return every library track row for ``album_id`` by paginating in 500-row chunks."""
    rows: list[dict[str, Any]] = []
    offset = 0
    page_size = 500
    while True:
        page = db.list_library_tracks(album_id=album_id, limit=page_size, offset=offset)
        rows.extend(page)
        if len(page) < page_size:
            return rows
        offset += page_size


def _slot_rank(row: dict[str, Any], db: Optional[Database] = None) -> tuple[int, int]:
    """Rank a track row for slot deduplication: real title > fileless placeholder > filed placeholder."""
    if not is_placeholder_track_title(row.get("title")):
        return (2, 0)
    has_file = bool(row.get("has_file"))
    if not has_file and db is not None and row.get("id"):
        has_file = db.get_library_file_for_track(str(row["id"])) is not None
    return (0, 0) if has_file else (1, 0)


def _build_slot_map(
    rows: list[dict[str, Any]], db: Optional[Database] = None
) -> dict[tuple[int, int], dict[str, Any]]:
    """Map ``(disc_number, track_number)`` to an existing row, preferring real titles then fileless placeholders."""
    slot_map: dict[tuple[int, int], dict[str, Any]] = {}
    for row in rows:
        slot = (int(row.get("disc_number") or 1), int(row.get("track_number") or 1))
        existing = slot_map.get(slot)
        if existing is None or _slot_rank(row, db) > _slot_rank(existing, db):
            slot_map[slot] = row
    return slot_map


def _skip_placeholder_over_real(
    slot_map: dict[tuple[int, int], dict[str, Any]],
    disc_num: int,
    trk_num: int,
    trk_title: str,
) -> bool:
    """Return True when an incoming placeholder title would collide with an existing real row."""
    if not is_placeholder_track_title(trk_title):
        return False
    slot_row = slot_map.get((disc_num, trk_num))
    return slot_row is not None and not is_placeholder_track_title(slot_row.get("title"))


def _placeholder_slot(
    db: Database,
    slot_map: dict[tuple[int, int], dict[str, Any]],
    disc_num: int,
    trk_num: int,
    trk_title: str,
) -> Optional[dict[str, Any]]:
    """Return a fileless placeholder row at ``(disc_num, trk_num)`` to rename in place for a real title."""
    if is_placeholder_track_title(trk_title):
        return None
    slot_row = slot_map.get((disc_num, trk_num))
    if slot_row is None or not is_placeholder_track_title(slot_row.get("title")):
        return None
    if db.get_library_file_for_track(str(slot_row["id"])) is not None:
        return None
    return slot_row


def _drop_placeholder_rows(
    db: Database, album_id: str, fetched_slots: dict[tuple[int, int], str]
) -> None:
    """Remove leftover fileless placeholder rows when fetched tracks include at least one real title."""
    if not any(not is_placeholder_track_title(title) for title in fetched_slots.values()):
        return
    fetched_placeholder_slots = {
        slot for slot, title in fetched_slots.items() if is_placeholder_track_title(title)
    }
    active_track_ids = {
        str(d["track_id"]) for d in db.list_active_downloads() if d.get("track_id")
    }
    removed = 0
    for row in _list_all_album_tracks(db, album_id):
        if not is_placeholder_track_title(row.get("title")):
            continue
        slot = (int(row.get("disc_number") or 1), int(row.get("track_number") or 1))
        if slot in fetched_placeholder_slots:
            continue
        row_id = str(row["id"])
        if row_id in active_track_ids or db.get_library_file_for_track(row_id) is not None:
            continue
        if db.delete_library_track(row_id):
            removed += 1
    if removed > 0:
        logger.info("Removed %d placeholder song row(s) from album %s", removed, album_id)


def _upsert_rg_track(
    st: _RefreshState,
    album_id: str,
    monitor_opt: str,
    slot_map: dict[tuple[int, int], dict[str, Any]],
    trk: dict[str, Any],
    fetched_slots: dict[tuple[int, int], str],
) -> None:
    """Resolve and upsert a single MusicBrainz release-group track, reusing fileless placeholders."""
    trk_title = trk.get("title") or "Unknown Track"
    trk_num = int(trk.get("track_number") or 1)
    disc_num = int(trk.get("disc_number") or 1)
    fetched_slots[(disc_num, trk_num)] = trk_title
    if _skip_placeholder_over_real(slot_map, disc_num, trk_num, trk_title):
        return
    dur = trk.get("duration_seconds")
    mb_rec_id = trk.get("mb_recording_id")

    existing_trk = None
    if mb_rec_id:
        existing_trk = st.db.get_library_track_by_mb_recording_id(mb_rec_id, album_id=album_id)
    if not existing_trk:
        existing_trk = st.db.get_library_track_by_title(
            album_id, trk_title, track_number=trk_num, disc_number=disc_num
        )
    if not existing_trk:
        existing_trk = st.db.find_owned_title_twin(album_id, trk_title, dur, mb_rec_id)
        if existing_trk:
            # A filed track is never renumbered by the catalog.
            trk_num = int(existing_trk["track_number"] or trk_num)
            disc_num = int(existing_trk["disc_number"] or disc_num)
    if not existing_trk:
        existing_trk = _placeholder_slot(st.db, slot_map, disc_num, trk_num, trk_title)

    trk_id = existing_trk["id"] if existing_trk else str(uuid.uuid4())
    t_monitored = bool(existing_trk["monitored"]) if existing_trk else hydrated_track_monitored(monitor_opt)

    saved = st.db.upsert_library_track(
        LibraryTrack(
            id=trk_id,
            album_id=album_id,
            artist_id=st.artist_id,
            title=trk_title,
            clean_title=clean_library_name(trk_title),
            track_number=trk_num,
            disc_number=disc_num,
            duration_seconds=dur,
            monitored=t_monitored,
            mb_recording_id=mb_rec_id,
        )
    )
    slot_map[(disc_num, trk_num)] = saved
    store_track_credits(st.db, str(saved["id"]), trk)


def _hydrate_release_group_tracks(
    st: _RefreshState, rg: dict[str, Any], album_id: str, title: str
) -> None:
    """Hydrate canonical tracks for a monitored MusicBrainz release group."""
    rg_id = rg.get("id")
    if not rg_id:
        return
    album = st.db.get_library_album(album_id)
    pinned_release_id = (
        str(album.get("mb_release_id") or "").strip()
        if album and album.get("edition_pinned")
        else ""
    )
    if pinned_release_id:
        tracks = _fetch_pinned_release_tracks(st, rg_id, album_id, pinned_release_id)
        if not tracks:
            return
    else:
        tracks = None
        if not st.source_unavailable:
            tracks = st.enricher.get_release_group_tracks(rg_id, force=st.force)
            if not st.enricher.source_available():
                st.source_unavailable = True
        if not tracks and st.discovery_client:
            tracks = _deezer_fallback_tracks(st, rg, title, album_id=album_id)

    if tracks:
        _store_total_tracks(st.db, album_id, len(tracks), authoritative=bool(pinned_release_id))
        monitor_opt = st.artist.get("monitor_option", "all")
        with album_hydration_lock(album_id):
            slot_map = _build_slot_map(_list_all_album_tracks(st.db, album_id), db=st.db)
            fetched_slots: dict[tuple[int, int], str] = {}
            for trk in tracks:
                _upsert_rg_track(st, album_id, monitor_opt, slot_map, trk, fetched_slots)
            _drop_placeholder_rows(st.db, album_id, fetched_slots)
            st.db.merge_album_track_twins(album_id)


def _sync_mb_discography(st: _RefreshState) -> None:
    """Fetch MusicBrainz discography and upsert albums, cover art, and tracks."""
    if not st.mbid:
        return
    discography, discography_complete = st.enricher.get_artist_discography_result(st.mbid, force=st.force)
    st.discography_fetched = True
    st.discography_complete = discography_complete
    if not st.enricher.source_available():
        st.source_unavailable = True
    if discography and len(discography) > 0:
        st.mb_discography_found = True
        for rg in discography:
            album_id, alb_monitored = _upsert_album_for_release_group(st, rg)
            if not album_id:
                continue

            # Cache cover artwork via mediacover
            cov_url = rg.get("cover_url")
            if cov_url:
                try:
                    mediacover_service.ensure_artwork("album_cover", album_id, cov_url)
                except Exception as c_err:
                    logger.debug("Error caching cover for album %s: %s", album_id, c_err)

            rg_id = rg.get("id")
            title = rg.get("title") or "Unknown Album"
            if alb_monitored and rg_id:
                _hydrate_release_group_tracks(st, rg, album_id, title)


def _apply_release_group_redirects(st: _RefreshState) -> None:
    """Resolve release group redirects for candidate albums when discography is complete."""
    try:
        candidate_albums: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = st.db.list_library_albums(artist_id=st.artist_id, limit=500, offset=offset)
            candidate_albums.extend(page)
            if len(page) < 500:
                break
            offset += 500

        rg_lookup_count = 0
        for alb in candidate_albums:
            if rg_lookup_count >= 50:
                break
            old_rg_id = alb.get("mb_release_group_id")
            if not old_rg_id:
                continue
            str_old_rg = str(old_rg_id).strip()
            if str_old_rg in st.fresh_rg_ids or str_old_rg in st.relinked_by_title_ids:
                continue

            rg_lookup_count += 1
            new_rg_id = st.enricher.resolve_release_group(str_old_rg)
            if not st.enricher.source_available():
                st.source_unavailable = True
                break
            if new_rg_id:
                clean_new_rg = str(new_rg_id).strip()
                if clean_new_rg.lower() != str_old_rg.lower():
                    collision = False
                    for other_alb in candidate_albums:
                        if other_alb["id"] != alb["id"] and other_alb.get("mb_release_group_id"):
                            if str(other_alb["mb_release_group_id"]).strip().lower() == clean_new_rg.lower():
                                collision = True
                                break
                    if collision:
                        logger.info(
                            "Release group redirect %s -> %s for album %s skipped: target ID already on another album for artist %s",
                            str_old_rg,
                            clean_new_rg,
                            alb["id"],
                            st.artist_id,
                        )
                    else:
                        with st.db._lock:
                            st.db.conn.execute(
                                "UPDATE library_albums SET mb_release_group_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                (clean_new_rg, alb["id"]),
                            )
                            st.db.conn.commit()
                        alb["mb_release_group_id"] = clean_new_rg
            else:
                logger.info(
                    "Release group lookup for %s returned None; leaving album %s untouched",
                    str_old_rg,
                    alb["id"],
                )
    except Exception as rg_exc:
        logger.warning("Error during release group redirect check for artist %s: %s", st.artist_id, rg_exc)


def _link_mb_release_groups(st: _RefreshState) -> None:
    """Link MusicBrainz release groups to existing albums in the post-Deezer pass."""
    if not st.mbid:
        return
    discography, _ = st.enricher.get_artist_discography_result(
        st.mbid, force=st.force and not st.discography_fetched
    )
    if not st.enricher.source_available():
        st.source_unavailable = True
    if discography:
        for rg in discography:
            rg_id = rg.get("id")
            title = rg.get("title") or "Unknown Album"
            existing_alb = None
            if rg_id:
                existing_alb = st.db.get_library_album_by_release_group_id(rg_id)
            if not existing_alb:
                existing_alb = st.db.get_library_album_by_title(st.artist_id, title, release_group_id=rg_id)
            if existing_alb:
                _update_album_from_release_group(st.db, existing_alb, rg, rg_id)


def _resolve_deezer_artist(st: _RefreshState) -> None:
    """Resolve Deezer artist ID and artwork URLs via discovery search."""
    try:
        d_art = st.discovery_client.search_artist(st.artist_name)
        if not isinstance(d_art, dict):
            d_art = None
        if not d_art:
            search_results = st.discovery_client.search(st.artist_name, item_type="all", limit=5)
            if isinstance(search_results, list):
                for item in search_results:
                    if isinstance(item, dict):
                        item_art = (item.get("artist") or "").lower().strip()
                        if item.get("item_type") == "artist" or item_art == st.artist_name.lower():
                            item_id = item.get("id")
                            if item_id and isinstance(item_id, (str, int)):
                                d_art = {
                                    "id": str(item_id),
                                    "name": str(item.get("artist") or item.get("title") or ""),
                                    "image_url": str(item.get("cover_url")) if item.get("cover_url") else None,
                                }
                                break
        if isinstance(d_art, dict) and d_art.get("id") and isinstance(d_art["id"], (str, int)):
            st.foreign_artist_id = str(d_art["id"])
            st.artist["foreign_artist_id"] = st.foreign_artist_id
            art_upd = ["foreign_artist_id = ?"]
            art_params: list[Any] = [st.foreign_artist_id]
            if d_art.get("image_url") and _art_missing(st.artist.get("image_url")) and isinstance(d_art["image_url"], str):
                art_upd.append("image_url = ?")
                art_params.append(d_art["image_url"])
                st.artist["image_url"] = d_art["image_url"]
            if d_art.get("banner_url") and not st.artist.get("banner_url") and isinstance(d_art["banner_url"], str):
                art_upd.append("banner_url = ?")
                art_params.append(d_art["banner_url"])
                st.artist["banner_url"] = d_art["banner_url"]
            art_upd.append("updated_at = CURRENT_TIMESTAMP")
            art_params.append(st.artist_id)
            with st.db._lock:
                st.db.conn.execute(
                    f"UPDATE library_artists SET {', '.join(art_upd)} WHERE id = ?",
                    art_params,
                )
                st.db.conn.commit()
    except Exception as exc:
        logger.warning("Error resolving Deezer artist ID for '%s': %s", st.artist_name, exc)


def _fill_missing_artist_art(st: _RefreshState) -> None:
    """Fill missing artist image/banner from Deezer when MusicBrainz-linked artists have no picture."""
    if not st.artist_name or not _art_missing(st.artist.get("image_url")):
        return
    try:
        d_art = st.discovery_client.search_artist(st.artist_name)
        if not isinstance(d_art, dict):
            return
        if artist_name_key(d_art.get("name") or "") != artist_name_key(st.artist_name):
            return
        art_upd: list[str] = []
        art_params: list[Any] = []
        img = d_art.get("image_url")
        if img and isinstance(img, str) and _art_missing(st.artist.get("image_url")):
            art_upd.append("image_url = ?")
            art_params.append(img)
            st.artist["image_url"] = img
        banner = d_art.get("banner_url")
        if banner and isinstance(banner, str) and not st.artist.get("banner_url"):
            art_upd.append("banner_url = ?")
            art_params.append(banner)
            st.artist["banner_url"] = banner
        if not art_upd:
            return
        art_upd.append("updated_at = CURRENT_TIMESTAMP")
        art_params.append(st.artist_id)
        with st.db._lock:
            st.db.conn.execute(
                f"UPDATE library_artists SET {', '.join(art_upd)} WHERE id = ?",
                art_params,
            )
            st.db.conn.commit()
    except (requests.RequestException, ValueError, KeyError, sqlite3.Error) as exc:
        logger.warning("Error filling missing artist art for '%s': %s", st.artist_name, exc)


def _apply_deezer_artist_art(st: _RefreshState, artist_details: dict[str, Any]) -> None:
    """Update artist image and banner URLs from Deezer artist details if missing."""
    d_img = (
        artist_details.get("image_url")
        or artist_details.get("picture_xl")
        or artist_details.get("picture_big")
    )
    d_banner = (
        artist_details.get("banner_url")
        or artist_details.get("picture_xl")
    )
    art_upd = []
    art_params: list[Any] = []
    if d_img and _art_missing(st.artist.get("image_url")):
        art_upd.append("image_url = ?")
        art_params.append(d_img)
        st.artist["image_url"] = d_img
    if d_banner and not st.artist.get("banner_url"):
        art_upd.append("banner_url = ?")
        art_params.append(d_banner)
        st.artist["banner_url"] = d_banner
    if art_upd:
        art_upd.append("updated_at = CURRENT_TIMESTAMP")
        art_params.append(st.artist_id)
        with st.db._lock:
            st.db.conn.execute(
                f"UPDATE library_artists SET {', '.join(art_upd)} WHERE id = ?",
                art_params,
            )
            st.db.conn.commit()


def _apply_deezer_popularity(st: _RefreshState, artist_details: dict[str, Any]) -> None:
    """Update artist popularity from Deezer nb_fan if available and positive."""
    nb_fan = artist_details.get("nb_fan")
    if isinstance(nb_fan, int) and not isinstance(nb_fan, bool) and nb_fan > 0:
        st.artist["popularity"] = nb_fan
        with st.db._lock:
            st.db.conn.execute(
                "UPDATE library_artists SET popularity = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (nb_fan, st.artist_id),
            )
            st.db.conn.commit()


def _upsert_deezer_album(
    st: _RefreshState,
    section_name: str,
    album: dict[str, Any],
    seen_album_ids: set[Any],
) -> Optional[tuple[str, bool, Optional[dict[str, Any]]]]:
    """Find or create a library album for a Deezer release."""
    foreign_album_id = album.get("id")
    if foreign_album_id and foreign_album_id in seen_album_ids:
        return None
    if foreign_album_id:
        seen_album_ids.add(foreign_album_id)

    album_title = album.get("title") or "Unknown Album"
    existing_alb = None
    if foreign_album_id:
        existing_alb = st.db.get_library_album_by_foreign_id(foreign_album_id)
    if not existing_alb:
        existing_alb = st.db.get_library_album_by_title(st.artist_id, album_title, release_group_id=foreign_album_id)

    year_val: Optional[int] = None
    if album.get("year") is not None:
        try:
            year_val = int(album["year"])
        except (ValueError, TypeError):
            pass
    if year_val is None and album.get("release_date"):
        rdate = str(album["release_date"]).strip()
        if len(rdate) >= 4 and rdate[:4].isdigit():
            year_val = int(rdate[:4])

    album_type = album.get("record_type") or (
        "single" if section_name == "singles_eps" else ("compilation" if section_name == "compilations" else "album")
    )
    artist_path = st.artist.get("path")

    if existing_alb:
        album_id = existing_alb["id"]
        alb_monitored = bool(existing_alb["monitored"])
        alb_path = existing_alb.get("path") or (str(Path(artist_path) / album_title) if artist_path else None)
    else:
        album_id = str(uuid.uuid4())
        alb_monitored = album_monitored_for_option(
            st.artist.get("monitor_option", "all"),
            artist_monitored=bool(st.artist.get("monitored", True)),
            album_type=section_to_album_type(section_name),
            has_files=False,
            release_date=album.get("release_date"),
            year=year_val,
            artist_added_at=st.artist.get("created_at"),
            profile=st.metadata_profile,
        )
        alb_path = str(Path(artist_path) / album_title) if artist_path else None

    st.db.upsert_library_album(
        LibraryAlbum(
            id=album_id,
            artist_id=st.artist_id,
            title=album_title,
            clean_title=clean_library_name(album_title),
            foreign_album_id=foreign_album_id,
            release_date=merge_release_date(
                existing_alb.get("release_date") if existing_alb else None, album.get("release_date")
            ),
            year=merge_album_year(existing_alb.get("year") if existing_alb else None, year_val),
            album_type=album_type,
            monitored=alb_monitored,
            path=alb_path,
            cover_url=(existing_alb.get("cover_url") if existing_alb else None) or album.get("cover_url"),
            mb_release_group_id=existing_alb.get("mb_release_group_id") if existing_alb else None,
            mb_release_id=existing_alb.get("mb_release_id") if existing_alb else None,
            total_tracks=_positive_int(album.get("track_count")),
        )
    )
    return album_id, alb_monitored, existing_alb


def _hydrate_deezer_album_tracks(
    st: _RefreshState, foreign_album_id: Any, album_id: str
) -> None:
    """Hydrate canonical tracks for a monitored Deezer album."""
    album = st.db.get_library_album(album_id)
    if album and album.get("edition_pinned"):
        logger.debug("Skipping Deezer track hydration for pinned album %s", album_id)
        return
    album_details = None
    try:
        album_details = st.discovery_client.get_album_details(foreign_album_id, force=st.force)
    except Exception as exc:
        logger.warning(
            "Discovery client get_album_details failed during refresh for %s: %s",
            foreign_album_id,
            exc,
        )

    if album_details:
        _store_total_tracks(st.db, album_id, album_details.get("track_count"))
    if album_details and isinstance(album_details.get("tracks"), list):
        monitor_opt = st.artist.get("monitor_option", "all")
        with album_hydration_lock(album_id):
            slot_map = _build_slot_map(_list_all_album_tracks(st.db, album_id), db=st.db)
            fetched_slots: dict[tuple[int, int], str] = {}
            for trk in album_details["tracks"]:
                trk_title = trk.get("title") or "Unknown Track"
                trk_num = int(trk.get("track_number") or 1)
                disc_num = int(trk.get("disc_number") or 1)
                fetched_slots[(disc_num, trk_num)] = trk_title
                if _skip_placeholder_over_real(slot_map, disc_num, trk_num, trk_title):
                    continue
                foreign_track_id = trk.get("id")
                existing_trk = None
                if foreign_track_id:
                    existing_trk = st.db.get_library_track_by_foreign_id(
                        foreign_track_id, album_id=album_id
                    )
                if not existing_trk:
                    existing_trk = st.db.get_library_track_by_title(
                        album_id,
                        trk.get("title", ""),
                        track_number=trk.get("track_number"),
                        disc_number=trk.get("disc_number") or None,
                    )
                if not existing_trk:
                    existing_trk = _placeholder_slot(st.db, slot_map, disc_num, trk_num, trk_title)

                if existing_trk:
                    track_id = existing_trk["id"]
                    trk_monitored = bool(existing_trk["monitored"])
                else:
                    track_id = str(uuid.uuid4())
                    trk_monitored = hydrated_track_monitored(monitor_opt)

                dur = (
                    float(trk["duration_seconds"])
                    if trk.get("duration_seconds") is not None
                    else None
                )

                saved = st.db.upsert_library_track(
                    LibraryTrack(
                        id=track_id,
                        album_id=album_id,
                        artist_id=st.artist_id,
                        title=trk_title,
                        clean_title=clean_library_name(trk_title),
                        track_number=trk_num,
                        disc_number=disc_num,
                        duration_seconds=dur,
                        monitored=trk_monitored,
                        foreign_track_id=foreign_track_id,
                    )
                )
                slot_map[(disc_num, trk_num)] = saved
            _drop_placeholder_rows(st.db, album_id, fetched_slots)
            st.db.merge_album_track_twins(album_id)


def _sync_deezer_discography(st: _RefreshState) -> None:
    """Fetch Deezer discography and upsert albums, cover art, and tracks."""
    try:
        artist_details = st.discovery_client.get_artist_details(st.foreign_artist_id, force=st.force)
        if artist_details:
            _apply_deezer_artist_art(st, artist_details)
            _apply_deezer_popularity(st, artist_details)

            sections = [
                ("albums", artist_details.get("albums") or []),
                ("singles_eps", artist_details.get("singles_eps") or []),
                ("compilations", artist_details.get("compilations") or []),
            ]
            seen_album_ids: set[Any] = set()

            for section_name, album_list in sections:
                for album in album_list:
                    upsert_res = _upsert_deezer_album(st, section_name, album, seen_album_ids)
                    if not upsert_res:
                        continue
                    album_id, alb_monitored, existing_alb = upsert_res

                    # Cache album cover
                    cov = album.get("cover_url") or (existing_alb.get("cover_url") if existing_alb else None)
                    if cov:
                        try:
                            mediacover_service.ensure_artwork("album_cover", album_id, cov)
                        except Exception as exc:
                            logger.debug("Error caching cover for album %s: %s", album_id, exc)

                    foreign_album_id = album.get("id")
                    if alb_monitored and foreign_album_id:
                        _hydrate_deezer_album_tracks(st, foreign_album_id, album_id)
    except Exception as exc:
        logger.warning(
            "Discovery client get_artist_details failed for refresh of %s: %s",
            st.foreign_artist_id,
            exc,
        )


def _cache_artist_artwork(st: _RefreshState) -> None:
    """Ensure artist poster and banner artwork are cached via mediacover."""
    if st.artist.get("image_url"):
        try:
            mediacover_service.ensure_artwork("artist_poster", st.artist_id, st.artist["image_url"])
        except Exception as exc:
            logger.debug("Error caching artist %s for %s: %s", "poster", st.artist_id, exc)
    if st.artist.get("banner_url"):
        try:
            mediacover_service.ensure_artwork("artist_banner", st.artist_id, st.artist["banner_url"])
        except Exception as exc:
            logger.debug("Error caching artist %s for %s: %s", "banner", st.artist_id, exc)


def _refresh_result(
    st: _RefreshState,
    enricher_stats_before: dict[str, Any],
    discovery_stats_before: dict[str, Any],
) -> dict[str, Any]:
    """Compute stats deltas and return the refresh result dictionary."""
    enricher_stats_after = st.enricher.stats()
    discovery_stats_after = st.discovery_client.stats()

    net_reqs = enricher_stats_after.get("network_requests", 0) - enricher_stats_before.get("network_requests", 0)
    c_hits = enricher_stats_after.get("cache_hits", 0) - enricher_stats_before.get("cache_hits", 0)
    dz_reqs = discovery_stats_after.get("network_requests", 0) - discovery_stats_before.get("network_requests", 0)
    dz_hits = discovery_stats_after.get("cache_hits", 0) - discovery_stats_before.get("cache_hits", 0)

    if not st.foreign_artist_id and not st.mbid:
        res_dict: dict[str, Any] = {
            "success": False,
            "message": "Artist has no linked discovery foreign ID or MusicBrainz ID",
            "network_requests": net_reqs,
            "cache_hits": c_hits,
            "deezer_requests": dz_reqs,
            "deezer_cache_hits": dz_hits,
        }
        if st.source_unavailable:
            res_dict["source_unavailable"] = True
        return res_dict

    res_dict = {
        "success": True,
        "artist_id": st.artist_id,
        "refreshed_at": datetime.now().isoformat(),
        "network_requests": net_reqs,
        "cache_hits": c_hits,
        "deezer_requests": dz_reqs,
        "deezer_cache_hits": dz_hits,
    }
    if st.source_unavailable:
        res_dict["source_unavailable"] = True
    return res_dict


def refresh_single_artist(  # noqa: C901
    artist_id: str,
    db: Database,
    discovery_client: Optional[DiscoveryClient] = None,
    enricher: Optional[MbidEnricherClient] = None,
    force: bool = False,
) -> dict[str, Any]:
    """Refreshes artist metadata, canonical discography, full tracklist hydration, artwork, and file reconciliation."""
    if enricher is None:
        enricher = get_shared_enricher(db)
    if discovery_client is None:
        discovery_client = get_shared_discovery_client(db)

    enricher_stats_before = enricher.stats()
    discovery_stats_before = discovery_client.stats()

    artist = db.get_library_artist(artist_id)
    if artist is None:
        return {"success": False, "message": "Artist not found", "artist_id": artist_id}

    artist_name = str(artist.get("name") or "").strip()
    if is_system_folder_name(artist_name):
        logger.info("Skipping metadata refresh for artist %r (%s): name is an OS/NAS system or trash folder", artist_name, artist_id)
        return {"success": False, "message": "Artist is a system folder; skipped", "artist_id": artist_id}

    # Optional metadata profile: shapes only the monitored flag of albums created by this refresh.
    metadata_profile = db.get_metadata_profile(artist["metadata_profile_id"]) if artist.get("metadata_profile_id") else None
    st = _RefreshState(
        artist_id=artist_id,
        db=db,
        enricher=enricher,
        discovery_client=discovery_client,
        force=force,
        artist=artist,
        artist_name=artist_name,
        metadata_profile=metadata_profile,
        foreign_artist_id=artist.get("foreign_artist_id"),
        mbid=artist.get("mbid"),
        source_unavailable=not enricher.source_available(),
    )

    if str(st.mbid or "").lower() == VARIOUS_ARTISTS_MBID:
        logger.info("Skipping discography for Various Artists")
        if not st.source_unavailable:
            try:
                _apply_mb_artist_details(st)
            except Exception as exc:
                logger.warning("Error enriching artist %s via MusicBrainz: %s", st.artist_id, exc)
            else:
                st.db.finish_pending_profile_recompute(st.artist_id)
    else:
        # 1. Enrich with MusicBrainz metadata and discography
        if not st.source_unavailable and not st.mbid and not st.foreign_artist_id and st.artist_name:
            _lookup_and_store_mbid(st, check_breaker=False)

        if not st.source_unavailable and st.mbid:
            try:
                _apply_mb_artist_details(st)
                if not st.source_unavailable:
                    _sync_mb_discography(st)
                if st.discography_complete and not st.source_unavailable:
                    _apply_release_group_redirects(st)
            except Exception as exc:
                logger.warning("Error enriching artist %s via MusicBrainz: %s", st.artist_id, exc)
            else:
                st.db.finish_pending_profile_recompute(st.artist_id)

        # 2. Retrieve discography and artwork from Deezer only if MusicBrainz discography was not found
        if not st.mb_discography_found:
            if not st.foreign_artist_id and st.artist_name:
                _resolve_deezer_artist(st)

            if st.foreign_artist_id:
                _sync_deezer_discography(st)

            # 3. Post-Deezer MusicBrainz metadata enrichment (bio, country, genres, and album release groups)
            if not st.source_unavailable and not st.mbid and st.artist_name:
                _lookup_and_store_mbid(st, check_breaker=True)

            if not st.source_unavailable and st.mbid:
                try:
                    _apply_mb_artist_details(st)
                    if not st.source_unavailable:
                        _link_mb_release_groups(st)
                except Exception as exc:
                    logger.warning("Error enriching artist %s via MusicBrainz: %s", st.artist_id, exc)
                else:
                    st.db.finish_pending_profile_recompute(st.artist_id)

    if not st.source_unavailable:
        _fill_missing_artist_art(st)

    # Cache artist poster & banner
    _cache_artist_artwork(st)
    art_pipeline.schedule_precache(db, artist_id)

    # Reconcile files
    try:
        reconcile_artist_files(db, artist_id)
    except Exception as r_err:
        logger.warning("Error running file reconciliation for artist %s: %s", artist_id, r_err)

    return _refresh_result(st, enricher_stats_before, discovery_stats_before)
