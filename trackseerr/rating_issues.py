"""Scheduled Plex and Subsonic sweep that turns low song and album star ratings into media issues."""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import requests
from plexapi.exceptions import NotFound, PlexApiException

from trackseerr import path_mapping
from trackseerr.clients.plex import PlexCloudCallsBlocked, music_sections
from trackseerr.config import Config
from trackseerr.media_servers import registry
from trackseerr.media_servers.base import MediaServerError, MediaServerNotFound
from trackseerr.redaction import safe_exc
from trackseerr.scrobbling import PLEX_ADMIN_USERNAME_KEY
from trackseerr.secret_box import unseal
from trackseerr.storage import Database
from trackseerr.task_manager import TRIGGER_SCHEDULED, record_task_run, wait_for_next_cycle

logger = logging.getLogger(__name__)

_PAGE_SIZE = 500
ALBUM_PREFIX = "album:"  # marks album entries in media_rating_flags.item_id
_NO_ACCOUNT_ERRORS = (NotFound, PlexCloudCallsBlocked)


@dataclass
class RatedTrack:
    """A server track or album with a star rating at or below the configured threshold."""

    item_id: str
    stars: float
    title: str
    artist: str
    album: str
    path: str
    is_album: bool = False
    paths: tuple[str, ...] = ()  # every track path of an album; empty for songs


def _first_part_path(track: Any) -> str:
    """Return the first media part's file path for a Plex track, or '' if absent."""
    for media in getattr(track, "media", None) or []:
        for part in getattr(media, "parts", None) or []:
            file_path = str(getattr(part, "file", "") or "")
            if file_path:
                return file_path
    return ""


def _is_low_rating(raw_rating: Any, max_stars: int) -> bool:
    """Return True when ``raw_rating`` is a numeric Plex rating within ``(0, max_stars * 2]``."""
    if raw_rating is None:
        return False
    try:
        rating_val = float(raw_rating)
    except (TypeError, ValueError):
        return False
    return 0 < rating_val <= max_stars * 2


def _parse_rated_track(track: Any, max_stars: int) -> Optional[RatedTrack]:
    """Validate a Plex track's userRating in Python and build a RatedTrack, or None."""
    raw_rating = getattr(track, "userRating", None)
    if not _is_low_rating(raw_rating, max_stars):
        return None
    item_id = str(getattr(track, "ratingKey", "") or "")
    if not item_id:
        return None
    return RatedTrack(
        item_id=item_id,
        stars=float(raw_rating) / 2.0,
        title=str(getattr(track, "title", "") or ""),
        artist=str(getattr(track, "originalTitle", None) or getattr(track, "grandparentTitle", None) or ""),
        album=str(getattr(track, "parentTitle", None) or ""),
        path=_first_part_path(track),
    )


def _album_track_paths(album: Any) -> tuple[str, ...]:
    """Return the file path of every track on a Plex album; read errors propagate to abort the sweep."""
    return tuple(path for track in album.tracks() if (path := _first_part_path(track)))


def _parse_rated_album(album: Any, max_stars: int) -> Optional[RatedTrack]:
    """Validate a Plex album's userRating in Python and build an album RatedTrack, or None."""
    raw_rating = getattr(album, "userRating", None)
    if not _is_low_rating(raw_rating, max_stars):
        return None
    rating_key = str(getattr(album, "ratingKey", "") or "")
    if not rating_key:
        return None
    title = str(getattr(album, "title", "") or "")
    paths = _album_track_paths(album)
    return RatedTrack(
        item_id=ALBUM_PREFIX + rating_key,
        stars=float(raw_rating) / 2.0,
        title=title,
        artist=str(getattr(album, "parentTitle", None) or ""),
        album=title,
        path=paths[0] if paths else "",
        is_album=True,
        paths=paths,
    )


def _target_music_sections(server_handle: Any, music_section: str) -> list[Any]:
    """Return music sections to scan: case-insensitive match (or first) when ``music_section`` is set."""
    sections = music_sections(server_handle, music_section or None)
    pref = (music_section or "").strip().casefold()
    if not pref or not sections:
        return sections
    matched = [s for s in sections if str(getattr(s, "title", "") or "").strip().casefold() == pref]
    return matched if matched else [sections[0]]


def _search_low_rated(server_handle: Any, music_section: str, max_stars: int, libtype: str) -> Iterator[Any]:
    """Page through ``libtype`` items in Plex music sections that may be rated at or below ``max_stars``."""
    # Plex's >>= and <<= filter operators are strict (< / >), so widen the query and re-check in Python.
    filters = {"userRating>>=": 0, "userRating<<=": max_stars * 2 + 1}
    for section in _target_music_sections(server_handle, music_section):
        start = 0
        while True:
            items = list(
                section.search(
                    libtype=libtype,
                    filters=filters,
                    container_start=start,
                    container_size=_PAGE_SIZE,
                )
            )
            yield from items
            if len(items) < _PAGE_SIZE:
                break
            start += len(items)


def read_low_ratings(server_handle: Any, music_section: str, max_stars: int) -> list[RatedTrack]:
    """Read tracks from Plex music sections rated at or below ``max_stars`` (1-5)."""
    found = _search_low_rated(server_handle, music_section, max_stars, "track")
    return [parsed for item in found if (parsed := _parse_rated_track(item, max_stars)) is not None]


def read_low_album_ratings(server_handle: Any, music_section: str, max_stars: int) -> list[RatedTrack]:
    """Read albums from Plex music sections rated at or below ``max_stars`` (1-5)."""
    found = _search_low_rated(server_handle, music_section, max_stars, "album")
    return [parsed for item in found if (parsed := _parse_rated_album(item, max_stars)) is not None]


def read_subsonic_low_ratings(user_adapter: Any, max_stars: int) -> list[RatedTrack]:
    """Read songs the signed-in Subsonic account rated at or below ``max_stars`` (1-5)."""
    return [
        RatedTrack(
            item_id=str(song["id"]),
            stars=float(song["userRating"]),
            title=str(song.get("title") or ""),
            artist=str(song.get("artist") or ""),
            album=str(song.get("album") or ""),
            path=str(song.get("path") or ""),
        )
        for song in user_adapter.iter_rated_songs(max_stars)
        if song.get("id")
    ]


def _subsonic_album_paths(user_adapter: Any, album_id: str) -> tuple[str, ...]:
    """Return every song path of a Subsonic album; empty when the album or its paths are gone."""
    full = user_adapter.get_album(album_id)
    return tuple(str(song["path"]) for song in (full or {}).get("song") or [] if song.get("path"))


def _subsonic_rated_album(user_adapter: Any, album: dict[str, Any]) -> RatedTrack:
    """Build an album RatedTrack from a rated Subsonic album."""
    title = str(album.get("name") or "")
    paths = _subsonic_album_paths(user_adapter, str(album["id"]))
    return RatedTrack(
        item_id=ALBUM_PREFIX + str(album["id"]),
        stars=float(album["userRating"]),
        title=title,
        artist=str(album.get("artist") or ""),
        album=title,
        path=paths[0] if paths else "",
        is_album=True,
        paths=paths,
    )


def read_subsonic_low_album_ratings(user_adapter: Any, max_stars: int) -> list[RatedTrack]:
    """Read albums the signed-in Subsonic account rated at or below ``max_stars`` (1-5)."""
    return [
        _subsonic_rated_album(user_adapter, album)
        for album in user_adapter.iter_rated_albums(max_stars)
        if album.get("id")
    ]


def _plex_reads(handle: Any, record: registry.ServerRecord) -> list[RatedTrack]:
    """Read low Plex ratings, albums first so song ratings can attach to a new album issue."""
    args = (handle, record.music_section, record.rating_issue_max_stars)
    albums = read_low_album_ratings(*args) if record.rating_issue_albums else []
    return albums + read_low_ratings(*args)


def _subsonic_reads(user_adapter: Any, record: registry.ServerRecord) -> list[RatedTrack]:
    """Read low Subsonic ratings, albums first so song ratings can attach to a new album issue."""
    max_stars = record.rating_issue_max_stars
    albums = read_subsonic_low_album_ratings(user_adapter, max_stars) if record.rating_issue_albums else []
    return albums + read_subsonic_low_ratings(user_adapter, max_stars)


def match_library_track(db: Database, record: registry.ServerRecord, path: str) -> Optional[str]:
    """Map a server file path to a local library track_id, or None if unmatched."""
    if not path:
        return None
    pm = record.path_mapping
    mapping: Optional[tuple[str, str]] = None
    if pm and ("server_prefix" in pm or "local_prefix" in pm):
        mapping = (str(pm.get("server_prefix") or ""), str(pm.get("local_prefix") or ""))
    if record.kind == "subsonic" and not path.startswith("/"):
        root = str(db.get_media_management_settings().get("root_folder_path") or "/music")
        mapped = path_mapping.apply_mapping(path, None, relative=True, music_root=root)
    else:
        mapped = path_mapping.apply_mapping(path, mapping, relative=False, music_root="")
    row = db.get_library_file_by_path(mapped)
    if row is None and mapped != path:
        row = db.get_library_file_by_path(path)
    return str(row["track_id"]) if row and row.get("track_id") else None


def _resolve_plex_username(
    db: Database, user: dict[str, Any], record: registry.ServerRecord
) -> Optional[str]:
    """Return the Plex username for ``user`` on ``record``, or None if disabled or unlinked."""
    if user.get("disabled"):
        return None
    link = db.get_server_user_link(user["id"], record.id)
    linked = str((link or {}).get("server_username") or "").strip()
    if linked:
        return linked
    if record.is_login:
        return str(user.get("username") or "").strip() or None
    return None


def _latest_swept_owner_index(
    db: Database,
    server_id: str,
    resolved: list[tuple[dict[str, Any], str, Any]],
    owner_indices: list[int],
) -> Optional[int]:
    """Return the owner candidate index with the most recent ``media_rating_sweeps`` row, or None."""
    swept: list[tuple[str, int]] = []
    for idx in owner_indices:
        sweep = db.get_rating_sweep(server_id, resolved[idx][0]["id"])
        if sweep is not None:
            swept.append((str(sweep.get("last_swept_at") or ""), idx))
    if not swept:
        return None
    return max(swept, key=lambda item: (item[0], -item[1]))[1]


def _pick_owner_index(
    db: Database,
    server_id: str,
    resolved: list[tuple[dict[str, Any], str, Any]],
    owner_indices: list[int],
    admin_username: Optional[str],
) -> int:
    """Choose the single winning user index for the Plex owner handle."""
    swept_idx = _latest_swept_owner_index(db, server_id, resolved, owner_indices)
    if swept_idx is not None:
        return swept_idx
    if admin_username:
        admin_cf = admin_username.casefold()
        for idx in owner_indices:
            user, plex_username, _ = resolved[idx]
            if plex_username.casefold() == admin_cf or str(user.get("username") or "").casefold() == admin_cf:
                return idx
    for idx in owner_indices:
        if resolved[idx][0].get("is_admin"):
            return idx
    return owner_indices[0]


def _dedupe_owner_handles(
    db: Database,
    server_id: str,
    resolved: list[tuple[dict[str, Any], str, Any]],
    owner_server: Any,
    admin_username: Optional[str],
) -> tuple[list[tuple[dict[str, Any], Any]], set[str]]:
    """Keep at most one TrackSeerr user holding ``owner_server``, returning kept handles and owner-alias ids."""
    if owner_server is None:
        return [(user, handle) for user, _, handle in resolved], set()
    owner_indices = [i for i, (_, _, handle) in enumerate(resolved) if handle is owner_server]
    owner_alias_ids = {str(resolved[i][0]["id"]) for i in owner_indices}
    if len(owner_indices) <= 1:
        return [(user, handle) for user, _, handle in resolved], owner_alias_ids
    winner_idx = _pick_owner_index(db, server_id, resolved, owner_indices, admin_username)
    winner_name = resolved[winner_idx][0]["username"]
    dropped = {i for i in owner_indices if i != winner_idx}
    for idx in sorted(dropped):
        logger.info(
            "rating issues: skipping user %s (owner handle already assigned to %s)",
            resolved[idx][0]["username"],
            winner_name,
        )
    kept = [(user, handle) for i, (user, _, handle) in enumerate(resolved) if i not in dropped]
    return kept, owner_alias_ids


def user_server_handles(
    db: Database, plex_client: Any, record: registry.ServerRecord
) -> tuple[list[tuple[dict[str, Any], Any]], set[str], int]:
    """Resolve a Plex server handle for each eligible TrackSeerr user on ``record``."""
    admin_username = (
        plex_client._get_admin_username()
        or (db.get_scrobble_state(PLEX_ADMIN_USERNAME_KEY) if record.is_login else None)
        or None
    )
    seen_plex_names: set[str] = set()
    resolved: list[tuple[dict[str, Any], str, Any]] = []
    errors = 0
    for user in db.list_users():
        plex_username = _resolve_plex_username(db, user, record)
        if not plex_username:
            continue
        key = plex_username.casefold()
        if key in seen_plex_names:
            logger.info(
                "rating issues: skipping user %s (duplicate Plex account %s)",
                user["username"],
                plex_username,
            )
            continue
        seen_plex_names.add(key)
        try:
            handle = plex_client.get_user_server(plex_username, admin_username)
        except _NO_ACCOUNT_ERRORS as exc:
            logger.info("rating issues: skipping user %s: %s", user["username"], safe_exc(exc))
            continue
        except (PlexApiException, requests.RequestException) as exc:
            errors += 1
            logger.warning("rating issues: failed resolving user %s: %s", user["username"], safe_exc(exc))
            continue
        resolved.append((user, plex_username, handle))
    owner_server = getattr(plex_client, "server", None)
    handles, owner_alias_ids = _dedupe_owner_handles(
        db, record.id, resolved, owner_server, admin_username
    )
    return handles, owner_alias_ids, errors


def _format_stars(stars: float) -> str:
    """Format a 0.5-5.0 star rating as '1 star', '2 stars', or '1.5 stars'."""
    text = f"{stars:.1f}".rstrip("0").rstrip(".")
    return f"{text} star" if text == "1" else f"{text} stars"


def _find_open_issue_id(
    db: Database, record: registry.ServerRecord, item_id: str, track_id: Optional[str]
) -> Optional[str]:
    """Return an existing open/in-progress low-rating issue id for a track or unmatched server item."""
    if track_id:
        existing = db.find_open_rating_issue_for_track(track_id)
        return str(existing["id"]) if existing is not None else None
    return db.find_open_rating_issue_for_item(record.id, item_id)


def _local_album_id(db: Database, track_id: Optional[str]) -> Optional[str]:
    """Return the library album id owning ``track_id``, or None."""
    owner = db.library_track_owner_ids(track_id) if track_id else None
    return owner[0] if owner else None


def _album_local_id(db: Database, record: registry.ServerRecord, rt: RatedTrack) -> Optional[str]:
    """Return the library album id for a rated server album via the first track path that matches, or None."""
    for path in rt.paths or (rt.path,):
        track_id = match_library_track(db, record, path)
        if track_id:
            return _local_album_id(db, track_id)
    return None


def _existing_issue_for(
    db: Database,
    record: registry.ServerRecord,
    rt: RatedTrack,
    track_id: Optional[str],
    album_id: Optional[str],
) -> tuple[Optional[str], bool]:
    """Return ``(open issue id or None, whether it is an album-level issue matched by library album)``."""
    if not rt.is_album:
        issue_id = _find_open_issue_id(db, record, rt.item_id, track_id)
        if issue_id is not None:
            return issue_id, False
        album_id = _local_album_id(db, track_id)
    if album_id:
        existing = db.find_open_rating_issue_for_album(album_id)
        return (str(existing["id"]) if existing is not None else None), True
    if rt.is_album:
        return db.find_open_rating_issue_for_item(record.id, rt.item_id), True
    return None, False


def _also_rated_text(
    record: registry.ServerRecord, user: dict[str, Any], rt: RatedTrack, on_album_issue: bool
) -> str:
    """Build the system comment for a rating that attaches to an already open issue."""
    if rt.is_album:
        subject = "the album "
    else:
        subject = f'"{rt.title}" ' if on_album_issue else ""
    return f"Also rated {subject}{_format_stars(rt.stars)} by {user['username']} in {record.name}."


def _create_rating_issue(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    rt: RatedTrack,
    track_id: Optional[str],
    album_id: Optional[str],
) -> str:
    """Create the ``low_rating`` issue for a rated track or album and return its id."""
    if rt.is_album:
        prefix, matched, item_type = "Album rated", album_id, "album" if album_id else None
    else:
        album_id = _local_album_id(db, track_id)
        prefix, matched, item_type = "Rated", track_id, "track" if track_id else None
    details = f"{prefix} {_format_stars(rt.stars)} in {record.name}." + (
        f" Server file: {rt.path}" if not matched and rt.path else ""
    )
    issue_id = uuid.uuid4().hex
    db.create_issue(
        {
            "id": issue_id,
            "user_id": user["id"],
            "media_title": rt.title,
            "artist": rt.artist,
            "issue_type": "low_rating",
            "problem_details": details,
            "album_id": album_id,
            "track_id": track_id,
            "item_type": item_type,
        }
    )
    return issue_id


def flag_rating(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    rt: RatedTrack,
    *,
    create_issue: bool,
    alias_user_ids: Optional[Iterable[str]] = None,
) -> Optional[str]:
    """Record a low rating flag and optionally create or attach to a media issue.

    Returns the issue id created or attached to, or None.
    """
    if db.get_rating_flag(record.id, user["id"], rt.item_id) is not None:
        db.upsert_rating_flag(record.id, user["id"], rt.item_id, rt.stars, None, None)
        return None

    track_id = None if rt.is_album else match_library_track(db, record, rt.path)
    lookup_uids = set(alias_user_ids) if alias_user_ids is not None else {str(user["id"])}
    cleared_flag = db.find_cleared_rating_flag(record.id, rt.item_id, lookup_uids)
    if cleared_flag is not None:
        db.upsert_rating_flag(
            record.id,
            user["id"],
            rt.item_id,
            rt.stars,
            track_id,
            str(cleared_flag["issue_id"]),
            clear_requested=1,
        )
        return None

    if not create_issue:
        db.upsert_rating_flag(record.id, user["id"], rt.item_id, rt.stars, track_id, None)
        return None

    album_id = _album_local_id(db, record, rt) if rt.is_album else None
    issue_id, on_album_issue = _existing_issue_for(db, record, rt, track_id, album_id)
    if issue_id is not None:
        db.add_issue_comment(
            issue_id,
            None,
            _also_rated_text(record, user, rt, on_album_issue),
            is_admin=False,
            is_system=True,
            staff=True,
        )
    else:
        issue_id = _create_rating_issue(db, record, user, rt, track_id, album_id)
    db.upsert_rating_flag(record.id, user["id"], rt.item_id, rt.stars, track_id, issue_id)
    return issue_id


def clear_fixed_ratings(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    handle: Any,
) -> set[str]:
    """Clear Plex star ratings for resolved low-rating issues on ``record`` for ``user``.

    Returns item_ids handled (cleared, found not-low, or NotFound); flags are deleted in ``sweep_user``.
    """
    if not record.rating_issue_clear_on_fix:
        db.cancel_rating_clears(record.id, user["id"])
        return set()
    handled: set[str] = set()
    for flag in db.list_rating_clears(record.id, user["id"]):
        item_id = str(flag["item_id"])
        try:
            item = handle.fetchItem(int(item_id.removeprefix(ALBUM_PREFIX)))
            if _is_low_rating(getattr(item, "userRating", None), record.rating_issue_max_stars):
                item.rate(None)
        except NotFound:
            handled.add(item_id)
        except (PlexApiException, requests.RequestException, ValueError) as exc:
            logger.warning(
                "rating issues: failed to clear rating for %s on %s: %s",
                user["username"],
                record.name,
                safe_exc(exc),
            )
        else:
            handled.add(item_id)
    return handled


def _subsonic_current_rating(user_adapter: Any, item_id: str) -> tuple[str, Optional[float]]:
    """Return ``(server id, current rating)`` for a flagged song or album; the rating is None if it is gone."""
    if item_id.startswith(ALBUM_PREFIX):
        raw_id = item_id.removeprefix(ALBUM_PREFIX)
        album = user_adapter.get_album(raw_id)
        return raw_id, None if album is None else album.get("userRating") or 0
    song = user_adapter._get_song(item_id)
    return item_id, None if song is None else song.raw.get("userRating") or 0


def clear_subsonic_ratings(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    user_adapter: Any,
) -> set[str]:
    """Clear Subsonic star ratings for resolved low-rating issues on ``record`` for ``user``.

    Returns item_ids handled (cleared, found not-low, or gone), like :func:`clear_fixed_ratings`.
    """
    if not record.rating_issue_clear_on_fix:
        db.cancel_rating_clears(record.id, user["id"])
        return set()
    handled: set[str] = set()
    for flag in db.list_rating_clears(record.id, user["id"]):
        item_id = str(flag["item_id"])
        try:
            # Re-read first: a newer, higher rating must not be wiped.
            raw_id, rating = _subsonic_current_rating(user_adapter, item_id)
            if rating is not None and 0 < rating <= record.rating_issue_max_stars:
                user_adapter.set_rating(raw_id, 0)
        except MediaServerNotFound:
            handled.add(item_id)
        except MediaServerError as exc:
            logger.warning(
                "rating issues: failed to clear rating for %s on %s: %s",
                user["username"],
                record.name,
                safe_exc(exc),
            )
        else:
            handled.add(item_id)
    return handled


def _inherit_owner_sweep(
    db: Database, server_id: str, target_user_id: str, orphan_user_ids: set[str]
) -> None:
    """Carry over seeded sweep state from an orphaned owner user if ``target_user_id`` has none."""
    if db.get_rating_sweep(server_id, target_user_id) is not None:
        return
    sweeps = [
        sweep
        for uid in orphan_user_ids
        if (sweep := db.get_rating_sweep(server_id, uid)) is not None
    ]
    if not sweeps:
        return
    latest = max(sweeps, key=lambda s: str(s.get("last_swept_at") or ""))
    db.copy_rating_sweep(
        server_id,
        target_user_id,
        str(latest["seeded_at"]),
        str(latest["last_swept_at"]),
    )


def _adopt_owner_flags(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    owner_alias_ids: Optional[set[str]] = None,
) -> int:
    """Move orphaned owner flags on ``record`` to ``user`` and return the number adopted."""
    target_uid = str(user["id"])
    adopt_uids = set(owner_alias_ids or ()) - {target_uid}
    if not adopt_uids:
        return 0
    orphans = [
        flag
        for flag in db.list_rating_flags_for_server(record.id)
        if str(flag["user_id"]) in adopt_uids
    ]
    if not orphans:
        return 0
    from_uids: set[str] = set()
    for flag in orphans:
        from_uid = str(flag["user_id"])
        from_uids.add(from_uid)
        db.reassign_rating_flag(record.id, from_uid, target_uid, str(flag["item_id"]))
    _inherit_owner_sweep(db, record.id, target_uid, from_uids)
    logger.info(
        "rating issues: adopted %d orphaned owner flag(s) on %s for %s from user(s) %s",
        len(orphans),
        record.name,
        user["username"],
        ", ".join(sorted(from_uids)),
    )
    return len(orphans)


def sweep_user(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    handle: Any,
    now_iso: str,
    *,
    is_owner: bool = False,
    owner_alias_ids: Optional[set[str]] = None,
) -> dict[str, int]:
    """Sweep low star ratings for one user on one Plex server."""
    if is_owner:
        _adopt_owner_flags(db, record, user, owner_alias_ids)
    alias_uids = (set(owner_alias_ids or ()) | {str(user["id"])}) if is_owner else {str(user["id"])}
    return _sweep_with(
        db,
        record,
        user,
        now_iso,
        read=lambda: _plex_reads(handle, record),
        clear=lambda: clear_fixed_ratings(db, record, user, handle),
        alias_uids=alias_uids,
    )


def _keep_ids(
    db: Database, record: registry.ServerRecord, user: dict[str, Any], rated_ids: set[str]
) -> set[str]:
    """Return item ids whose flags survive this sweep; unread album flags are kept while albums are off."""
    if record.rating_issue_albums:
        return rated_ids
    uid = str(user["id"])
    return rated_ids | {
        item_id
        for flag in db.list_rating_flags_for_server(record.id)
        if str(flag["user_id"]) == uid and (item_id := str(flag["item_id"])).startswith(ALBUM_PREFIX)
    }


def _sweep_with(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    now_iso: str,
    *,
    read: Callable[[], list[RatedTrack]],
    clear: Callable[[], set[str]],
    alias_uids: set[str],
) -> dict[str, int]:
    """Clear fixed ratings, read the low ones and reconcile flags and issues for one user."""
    handled_clears = clear()
    seen = db.get_rating_sweep(record.id, user["id"])
    create = seen is not None or record.rating_issue_existing
    rated = read()
    rated_ids = {rt.item_id for rt in rated}

    cleared = 0
    for item_id in handled_clears:
        if item_id in rated_ids:
            logger.warning(
                "rating issues: cleared rating for item %s (%s on %s) still appears low; keeping flag",
                item_id,
                user["username"],
                record.name,
            )
        else:
            db.delete_rating_flag(record.id, user["id"], item_id)
            cleared += 1

    issues = 0
    for rt in rated:
        if rt.item_id in handled_clears:
            continue
        if flag_rating(db, record, user, rt, create_issue=create, alias_user_ids=alias_uids) is not None:
            issues += 1
    db.delete_rating_flags_except(record.id, user["id"], _keep_ids(db, record, user, rated_ids))
    db.mark_rating_sweep(record.id, user["id"], now_iso)
    return {"rated": len(rated), "issues": issues, "cleared": cleared}


def _empty_totals() -> dict[str, int]:
    return {"users": 0, "rated": 0, "issues": 0, "cleared": 0, "errors": 0}


def _add_counts(totals: dict[str, int], counts: dict[str, int]) -> None:
    for key, value in counts.items():
        totals[key] += value


def _subsonic_login(
    db: Database, config: Config, rec: registry.ServerRecord, user: dict[str, Any]
) -> Optional[tuple[str, str]]:
    """Return ``user``'s own saved ``(username, password)`` for ``rec``, or None."""
    if user.get("disabled"):
        return None
    account = db.get_server_account(user["id"], rec.id)
    password = unseal(account["secret_sealed"], data_dir=config.state_dir) if account else None
    if not account or not password:
        logger.debug("rating issues: no saved login for %s on %s", user["username"], rec.name)
        return None
    return str(account["username"]), password


def sweep_subsonic_server(
    db: Database, config: Config, rec: registry.ServerRecord, adapter: Any, now_iso: str
) -> dict[str, int]:
    """Sweep low star ratings on one Subsonic server, signed in as each user with a saved login."""
    totals = _empty_totals()
    for user in db.list_users():
        login = _subsonic_login(db, config, rec, user)
        if login is None:
            continue
        totals["users"] += 1
        try:
            user_adapter = adapter.with_login(*login)
            try:
                res = _sweep_with(
                    db,
                    rec,
                    user,
                    now_iso,
                    read=lambda: _subsonic_reads(user_adapter, rec),
                    clear=lambda: clear_subsonic_ratings(db, rec, user, user_adapter),
                    alias_uids={str(user["id"])},
                )
            finally:
                user_adapter.close()
        except (MediaServerError, sqlite3.Error) as exc:
            totals["errors"] += 1
            logger.warning("rating issues: %s on %s failed: %s", user["username"], rec.name, safe_exc(exc))
        else:
            _add_counts(totals, res)
    return totals


def _sweep_plex_server(
    db: Database, rec: registry.ServerRecord, adapter: Any, now_iso: str
) -> dict[str, int]:
    """Sweep low star ratings for every linked user on one Plex server."""
    totals = _empty_totals()
    client = adapter.plex_extras()
    if client is None:
        return totals
    try:
        handles, owner_alias_ids, handle_errors = user_server_handles(db, client, rec)
    except (PlexApiException, requests.RequestException, sqlite3.Error) as exc:
        totals["errors"] += 1
        logger.warning("rating issues: resolving users on %s failed: %s", rec.name, safe_exc(exc))
        return totals
    totals["errors"] += handle_errors
    owner_server = getattr(client, "server", None)
    for user, handle in handles:
        totals["users"] += 1
        is_owner = owner_server is not None and handle is owner_server
        try:
            res = sweep_user(
                db,
                rec,
                user,
                handle,
                now_iso,
                is_owner=is_owner,
                owner_alias_ids=owner_alias_ids if is_owner else None,
            )
        except (PlexApiException, requests.RequestException, sqlite3.Error) as exc:
            totals["errors"] += 1
            logger.warning("rating issues: %s on %s failed: %s", user["username"], rec.name, safe_exc(exc))
        else:
            _add_counts(totals, res)
    return totals


def run_rating_issue_sweep(db: Database, config: Config) -> dict[str, int]:
    """Sweep all enabled Plex and Subsonic servers with ROLE_RATING_ISSUES across all users."""
    now_iso = datetime.now(timezone.utc).isoformat()
    totals = {"servers": 0, **_empty_totals()}

    for rec, adapter in registry.media_servers(registry.ROLE_RATING_ISSUES, config):
        if rec.kind == "subsonic":
            totals["servers"] += 1
            _add_counts(totals, sweep_subsonic_server(db, config, rec, adapter, now_iso))
        elif rec.kind == "plex":
            totals["servers"] += 1
            _add_counts(totals, _sweep_plex_server(db, rec, adapter, now_iso))
        else:
            logger.debug("rating issues: skipping unsupported server %s (%s)", rec.name, rec.kind)

    return totals


class RatingIssueWorker:
    """Background worker for periodic low-rating issue sweeps."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._is_running = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(
        self,
        db: Any,
        config: Any,
        initial_delay: float = 60.0,
        interval_seconds: float = 3600.0,
        interval_fn: Optional[Callable[[], float]] = None,
    ) -> bool:
        with self._lock:
            if self._is_running:
                return False
            self._stop_event.clear()
            self._is_running = True

        cycle_interval = interval_fn or (lambda: float(interval_seconds))

        def _loop() -> None:
            if not self._stop_event.wait(initial_delay):
                while not self._stop_event.is_set():
                    try:
                        self.run_once(db, config)
                    except Exception as exc:
                        logger.exception("RatingIssueWorker: unexpected error: %s", safe_exc(exc))
                    if wait_for_next_cycle(self._stop_event, cycle_interval):
                        break
            with self._lock:
                self._is_running = False

        self._thread = threading.Thread(target=_loop, daemon=True, name="RatingIssueWorkerThread")
        self._thread.start()
        return True

    def run_once(self, db: Any, config: Any) -> bool:
        """Run one scheduled rating issue sweep under record_task_run."""
        try:
            with record_task_run(db, "rating_issue_sweep", TRIGGER_SCHEDULED) as run:
                result = run_rating_issue_sweep(db, config)
                s = result["servers"]
                u = result["users"]
                r = result["rated"]
                i = result["issues"]
                c = result["cleared"]
                run.message = f"servers={s}, users={u}, low ratings={r}, issues={i}, cleared={c}"
                if result["errors"] and not (r or i or c):
                    run.failed = f"{result['errors']} user sweep(s) failed"
            return True
        except (PlexApiException, requests.RequestException, sqlite3.Error) as exc:
            logger.error("RatingIssueWorker: sweep failed: %s", safe_exc(exc))
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


rating_issue_worker = RatingIssueWorker()
