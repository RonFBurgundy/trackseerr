"""Resolve the effective monitoring state of missing_tracks rows."""

from __future__ import annotations

from typing import Any, Literal

from trackseerr.library_manager import MODE_LIDARR, get_library_mode
from trackseerr.lidarr_release import titles_match
from trackseerr.storage import Database, clean_library_name
from trackseerr.track_alias_store import track_alias_key
from trackseerr.track_matching import _title_qualifiers

MonitorState = Literal["monitored", "grabbed", "requested", "not_monitored"]


def _row_key(row: dict[str, Any]) -> tuple[str, str]:
    return (
        str(row.get("artist") or "").strip().casefold(),
        str(row.get("title") or "").strip().casefold(),
    )


def _matches_monitored_catalog(track_title: str, candidate_titles: list[str]) -> bool:
    if not track_title or not candidate_titles:
        return False
    track_qualifiers = _title_qualifiers(track_title)
    return any(
        titles_match(track_title, row_title) and track_qualifiers == _title_qualifiers(row_title)
        for row_title in candidate_titles
    )


def _resolve_row_state(
    row: dict[str, Any],
    *,
    is_lidarr: bool,
    monitored_linked: set[tuple[str, str]],
    open_requests: set[tuple[str, str]],
    monitored_by_artist: dict[str, list[str]],
) -> MonitorState:
    lidarr_status = str(row.get("lidarr_status") or "").strip().lower()
    if lidarr_status == "grabbed":
        return "grabbed"
    if is_lidarr and lidarr_status == "monitored":
        return "monitored"

    key = _row_key(row)
    if not is_lidarr:
        if key in monitored_linked:
            return "monitored"
        artist_clean = clean_library_name(str(row.get("artist") or ""))
        if _matches_monitored_catalog(str(row.get("title") or ""), monitored_by_artist.get(artist_clean, [])):
            return "monitored"

    if key in open_requests:
        return "requested"
    return "not_monitored"


def _effective_rows(db: Database, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    targets: dict[str, tuple[str, str]] = {}
    for alias in db.list_track_aliases():
        if alias.get("kind") != "alias" or alias.get("status") not in ("pending", "approved"):
            continue
        t_artist = str(alias.get("target_artist") or "").strip()
        t_title = str(alias.get("target_title") or "").strip()
        if t_artist and t_title:
            targets[str(alias["source_key"])] = (t_artist, t_title)

    if not targets:
        return rows

    effective: list[dict[str, Any]] = []
    for row in rows:
        key = track_alias_key(str(row.get("artist") or ""), str(row.get("title") or ""))
        if key in targets:
            t_artist, t_title = targets[key]
            effective.append({**row, "artist": t_artist, "title": t_title})
        else:
            effective.append(row)
    return effective


def annotate_monitor_state(db: Database, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate each missing_tracks row with its effective ``monitor_state`` in batches."""
    if not rows:
        return rows

    effective_rows = _effective_rows(db, rows)
    is_lidarr = get_library_mode(db) == MODE_LIDARR
    monitored_linked, open_requests = db.get_request_monitor_lookup()

    monitored_by_artist: dict[str, list[str]] = {}
    if not is_lidarr:
        artist_names = {
            clean_library_name(str(row.get("artist") or ""))
            for row in effective_rows
            if str(row.get("lidarr_status") or "").strip().lower() != "grabbed"
            and _row_key(row) not in monitored_linked
        }
        monitored_by_artist = db.get_monitored_track_titles_by_artists(artist_names)

    for row, eff_row in zip(rows, effective_rows):
        row["monitor_state"] = _resolve_row_state(
            eff_row,
            is_lidarr=is_lidarr,
            monitored_linked=monitored_linked,
            open_requests=open_requests,
            monitored_by_artist=monitored_by_artist,
        )
    return rows
