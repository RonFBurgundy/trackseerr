"""MusicBrainz and library catalog helpers for manual import target selection."""

from collections import defaultdict
import logging
from typing import Any, Optional
import uuid

import requests

from trackseerr import (
    album_editions as _album_editions,
    album_track_hydration,
    compilation_filing,
    held_song_catalog,
    lidarr_release,
    match_suggestions,
)
from trackseerr.models import LibraryArtist

logger = logging.getLogger(__name__)

_MB_EXCEPTIONS = (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OSError)


def candidate_tracks(
    db: Any, tracks: list[dict[str, Any]], *, include_mb_fields: bool = False
) -> list[dict[str, Any]]:
    """Tracks in the manual-import picker shape, with artist/album names and whether a library file exists."""
    artist_names: dict[str, str] = {}
    album_titles: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for t in tracks:
        art_id = t.get("artist_id")
        if art_id and art_id not in artist_names:
            art = db.get_library_artist(art_id)
            artist_names[art_id] = art["name"] if art else "Unknown Artist"
        alb_id = t.get("album_id")
        if alb_id and alb_id not in album_titles:
            alb = db.get_library_album(alb_id)
            album_titles[alb_id] = alb["title"] if alb else "Unknown Album"
        row: dict[str, Any] = {
            "id": t["id"],
            "title": t.get("title"),
            "track_number": t.get("track_number"),
            "disc_number": t.get("disc_number"),
            "album_id": alb_id,
            "album_title": album_titles.get(alb_id) if alb_id else None,
            "artist_id": art_id,
            "artist_name": artist_names.get(art_id) if art_id else None,
            "has_file": db.get_library_file_for_track(t["id"]) is not None,
        }
        if include_mb_fields:
            row["in_library"] = True
            row["mb_recording_id"] = t.get("mb_recording_id") or None
        out.append(row)
    return out


def _library_album_hit(album: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "library_album",
        "album_id": album["id"],
        "title": album.get("title"),
        "artist_name": album.get("artist_name"),
        "year": album.get("year"),
        "release_group_id": album.get("mb_release_group_id"),
    }


def _pick_recording_release_group(hit: dict[str, Any]) -> Optional[dict[str, Any]]:
    groups = hit.get("release_groups") or []
    if not groups:
        return None
    for rg in groups:
        if not rg.get("is_various"):
            return rg
    return groups[0]


def _mb_song_hit(hit: dict[str, Any], rg: dict[str, Any]) -> dict[str, Any]:
    length_ms = hit.get("length_ms")
    length_seconds = float(length_ms) / 1000.0 if length_ms is not None else None
    artist_ids = hit.get("artist_ids") or []
    return {
        "kind": "mb_song",
        "recording_id": hit["id"],
        "title": hit.get("title"),
        "artist_name": hit.get("artist_credit"),
        "artist_mbid": artist_ids[0] if artist_ids else None,
        "length_seconds": length_seconds,
        "release_group_id": rg["id"],
        "album_title": rg.get("title"),
        "primary_type": rg.get("primary_type"),
        "secondary_types": list(rg.get("secondary_types") or []),
        "is_various": bool(rg.get("is_various")),
    }


def _mb_album_hit(rg: dict[str, Any]) -> dict[str, Any]:
    first_date = rg.get("first_release_date")
    year = int(str(first_date)[:4]) if first_date and str(first_date)[:4].isdigit() else None
    artist_ids = rg.get("artist_ids") or []
    return {
        "kind": "mb_album",
        "release_group_id": rg["id"],
        "title": rg.get("title"),
        "artist_name": rg.get("artist_credit"),
        "artist_mbid": artist_ids[0] if artist_ids else None,
        "year": year,
        "primary_type": rg.get("primary_type"),
        "secondary_types": list(rg.get("secondary_types") or []),
        "first_release_date": first_date,
        "is_various": bool(rg.get("is_various")),
    }


def _search_mb_songs(enricher: Any, artist: str, query: str) -> tuple[list[dict[str, Any]], bool]:
    try:
        rec_hits = enricher.search_recordings(artist, query, limit=10)
    except _MB_EXCEPTIONS as exc:
        logger.warning("MusicBrainz recording search failed for %r / %r: %s", artist, query, exc)
        return [], True
    if rec_hits is None:
        return [], True
    hits: list[dict[str, Any]] = []
    for hit in rec_hits:
        rg = _pick_recording_release_group(hit)
        if rg is not None:
            hits.append(_mb_song_hit(hit, rg))
    return hits, False


def _search_mb_albums(enricher: Any, artist: Optional[str], query: str) -> tuple[list[dict[str, Any]], bool]:
    try:
        rg_hits = enricher.search_release_groups(artist or None, query, limit=15)
        if rg_hits is None:
            return [], True
        if artist and rg_hits == []:
            rg_hits = enricher.search_release_groups(None, query, limit=15)
            if rg_hits is None:
                return [], True
    except _MB_EXCEPTIONS as exc:
        logger.warning("MusicBrainz release-group search failed for %r / %r: %s", artist, query, exc)
        return [], True
    return rg_hits, False


def _enrich_album_list(db: Any, albums: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from trackseerr.api.routes.library._shared import _enrich_albums

    return _enrich_albums(db, albums)


def search_targets(db: Any, enricher: Any, query: str, artist: Optional[str]) -> dict[str, Any]:
    """Search library albums and MusicBrainz songs/albums for manual import targeting."""
    lib_albums = db.list_library_albums(query=query, limit=20)
    enriched_lib = _enrich_album_list(db, lib_albums) if lib_albums else []
    hits: list[dict[str, Any]] = [_library_album_hit(a) for a in enriched_lib]
    seen_album_ids: set[str] = {str(a["id"]) for a in enriched_lib}

    artist_clean = (artist or "").strip()
    mb_unavailable = False
    rg_cache: dict[str, Optional[dict[str, Any]]] = {}

    def _lib_album_for_rg(rg_id: str) -> Optional[dict[str, Any]]:
        if rg_id not in rg_cache:
            rg_cache[rg_id] = db.get_library_album_by_release_group_id(rg_id)
        return rg_cache[rg_id]

    if artist_clean:
        song_hits, songs_down = _search_mb_songs(enricher, artist_clean, query)
        mb_unavailable = mb_unavailable or songs_down
        for sh in song_hits:
            existing = _lib_album_for_rg(str(sh["release_group_id"]))
            if existing is not None:
                sh["album_id"] = str(existing["id"])
        hits.extend(song_hits)

    rg_hits, albums_down = _search_mb_albums(enricher, artist_clean or None, query)
    mb_unavailable = mb_unavailable or albums_down
    for rg in rg_hits:
        existing = _lib_album_for_rg(str(rg["id"]))
        if existing is not None:
            alb_id = str(existing["id"])
            if alb_id not in seen_album_ids:
                seen_album_ids.add(alb_id)
                enriched = _enrich_album_list(db, [existing])[0]
                hits.append(_library_album_hit(enriched))
        else:
            hits.append(_mb_album_hit(rg))

    return {"hits": hits[:40], "musicbrainz_unavailable": mb_unavailable}


def _edition_sort_key(edition: dict[str, Any], current_release_id: Optional[str]) -> tuple[int, int, int, str, str]:
    is_not_current = 0 if (current_release_id and edition["release_id"] == current_release_id) else 1
    is_not_official = 0 if (edition.get("status") or "").casefold() == "official" else 1
    date = edition.get("date") or ""
    missing_date = 0 if date else 1
    return (is_not_current, is_not_official, missing_date, date, edition["release_id"])


def album_editions(db: Any, enricher: Any, release_group_id: str, album_id: Optional[str]) -> dict[str, Any]:
    """List MusicBrainz editions for a release group, ordered current-first, then Official by date."""
    current_release_id: Optional[str] = None
    if album_id:
        album = db.get_library_album(album_id)
        if album:
            current_release_id = album.get("mb_release_id") or None

    releases = enricher.get_release_group_releases(release_group_id) or []
    groups: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for rel in releases:
        if not rel.get("id"):
            continue
        sig = _album_editions._tracklist_signature(rel)
        key: Any = sig if sig else ("empty", str(rel["id"]))
        groups[key].append({k: v for k, v in _album_editions.edition_row(rel).items() if k != "disc_track_counts"})

    editions = [
        min(group, key=lambda ed: _edition_sort_key(ed, current_release_id))
        for group in groups.values()
    ]
    editions.sort(key=lambda ed: _edition_sort_key(ed, current_release_id))
    return {"current_release_id": current_release_id, "editions": editions}


def _find_release(enricher: Any, release_group_id: str, release_id: str) -> Optional[dict[str, Any]]:
    for rel in enricher.get_release_group_releases(release_group_id) or []:
        if rel.get("id") == release_id:
            return rel
    return None


def _match_release_tracks_to_library(
    rel_tracks: list[dict[str, Any]], lib_candidates: list[dict[str, Any]]
) -> tuple[dict[int, dict[str, Any]], set[str]]:
    matched_by_idx: dict[int, dict[str, Any]] = {}
    used_lib_ids: set[str] = set()

    for idx, rt in enumerate(rel_tracks):
        rec_id = rt.get("mb_recording_id")
        if not rec_id:
            continue
        for lc in lib_candidates:
            if lc["id"] not in used_lib_ids and lc.get("mb_recording_id") == rec_id:
                matched_by_idx[idx] = lc
                used_lib_ids.add(lc["id"])
                break

    for idx, rt in enumerate(rel_tracks):
        if idx in matched_by_idx:
            continue
        rt_disc = int(rt.get("disc_number") or 1)
        rt_title = rt.get("title") or ""
        for lc in lib_candidates:
            if lc["id"] in used_lib_ids:
                continue
            if int(lc.get("disc_number") or 1) == rt_disc and lidarr_release.titles_match(rt_title, lc.get("title") or ""):
                matched_by_idx[idx] = lc
                used_lib_ids.add(lc["id"])
                break

    return matched_by_idx, used_lib_ids


def edition_tracks(
    db: Any, enricher: Any, release_group_id: str, release_id: str, album_id: Optional[str]
) -> list[dict[str, Any]]:
    """Return an edition's tracklist merged with any existing library album tracks."""
    release = _find_release(enricher, release_group_id, release_id)
    if release is None:
        return []

    rel_tracks = match_suggestions._release_tracks(release)
    album = db.get_library_album(album_id) if album_id else None
    artist = db.get_library_artist(album["artist_id"]) if album and album.get("artist_id") else None
    lib_candidates = (
        candidate_tracks(db, db.list_library_tracks(album_id=album_id, limit=1000), include_mb_fields=True)
        if album_id
        else []
    )

    matched_by_idx, used_lib_ids = _match_release_tracks_to_library(rel_tracks, lib_candidates)

    album_title = album.get("title") if album else release.get("title")
    artist_id = album.get("artist_id") if album else None
    artist_name = artist.get("name") if artist else None

    out: list[dict[str, Any]] = []
    for idx, rt in enumerate(rel_tracks):
        if idx in matched_by_idx:
            out.append(matched_by_idx[idx])
        else:
            rec_id = rt.get("mb_recording_id")
            out.append({
                "id": f"mb:{release_id}:{rec_id or idx}",
                "title": rt.get("title"),
                "track_number": rt.get("track_number"),
                "disc_number": rt.get("disc_number"),
                "album_id": album_id,
                "album_title": album_title,
                "artist_id": artist_id,
                "artist_name": artist_name,
                "has_file": False,
                "in_library": False,
                "mb_recording_id": rec_id,
                "release_id": release_id,
            })

    for lc in lib_candidates:
        if lc["id"] not in used_lib_ids:
            out.append(lc)

    return out


def _resolve_or_ingest_artist(
    db: Any,
    artist_mbid: Optional[str],
    artist_name: str,
) -> dict[str, Any]:
    clean_mbid = str(artist_mbid or "").strip()
    clean_name = str(artist_name or "").strip() or "Unknown Artist"
    if clean_mbid:
        resolved = compilation_filing._artist_for_mbid(db, clean_mbid, clean_name)
        if resolved is not None:
            return resolved
    existing = db.get_library_artist_by_name(clean_name)
    if existing is not None:
        return dict(existing)
    created = db.upsert_library_artist(
        LibraryArtist(
            id=str(uuid.uuid4()),
            name=clean_name,
            mbid=None,
            monitored=False,
            monitor_option="none",
        )
    )
    return dict(created)


def _ensure_target_album(
    db: Any,
    enricher: Any,
    release_group: dict[str, Any],
    artist_mbid: Optional[str],
    artist_name: str,
) -> tuple[str, dict[str, Any]]:
    rg_id = str(release_group["id"])
    existing_album = db.get_library_album_by_release_group_id(rg_id)
    is_various = bool(release_group.get("is_various"))
    if existing_album is not None:
        album_id = str(existing_album["id"])
        if is_various:
            return album_id, {"id": str(existing_album["artist_id"]), "name": artist_name, "mbid": artist_mbid}
        album_artist = db.get_library_artist(str(existing_album["artist_id"]))
        if album_artist is not None:
            return album_id, dict(album_artist)
        return album_id, _resolve_or_ingest_artist(db, artist_mbid, artist_name)
    if is_various:
        va_id = compilation_filing.various_artists_id(db)
        album_id = compilation_filing.ensure_release_group_album(db, enricher, va_id, release_group)
        return album_id, {"id": va_id, "name": artist_name, "mbid": artist_mbid}
    artist = _resolve_or_ingest_artist(db, artist_mbid, artist_name)
    album_id = compilation_filing.ensure_release_group_album(db, enricher, str(artist["id"]), release_group)
    return album_id, artist


def _find_matching_album_track(
    db: Any,
    album_id: str,
    disc_number: int,
    title: str,
    recording_id: str,
) -> Optional[dict[str, Any]]:
    for track in db.list_library_tracks(album_id=album_id, limit=1000):
        if int(track.get("disc_number") or 1) != disc_number:
            continue
        if not lidarr_release.titles_match(title, str(track.get("title") or "")):
            continue
        existing_rec = str(track.get("mb_recording_id") or "").strip()
        if not existing_rec:
            db.set_track_mb_recording_id(str(track["id"]), recording_id)
            return db.get_library_track(str(track["id"])) or track
        if existing_rec == recording_id:
            return track
    return None


def _ensure_track_response(
    db: Any,
    album_id: str,
    track: dict[str, Any],
    *,
    is_various: bool,
    artist_name: str,
    artist_mbid: Optional[str],
) -> dict[str, Any]:
    if is_various:
        compilation_filing.ensure_primary_credit(db, str(track["id"]), artist_name, artist_mbid)
    return {"album_id": album_id, "track": candidate_tracks(db, [track], include_mb_fields=True)[0]}


def ensure_track(
    db: Any,
    enricher: Any,
    *,
    release_group: dict[str, Any],
    release_id: str,
    recording_id: str,
    artist_mbid: Optional[str],
    artist_name: str,
) -> dict[str, Any]:
    """Ensure the artist, release-group album, and edition track exist in the library."""
    album_id, artist = _ensure_target_album(db, enricher, release_group, artist_mbid, artist_name)
    is_various = bool(release_group.get("is_various"))

    with album_track_hydration.album_hydration_lock(album_id):
        album = db.get_library_album(album_id)
        existing = db.get_library_track_by_mb_recording_id(recording_id, album_id=album_id)
        if existing is not None:
            return _ensure_track_response(
                db, album_id, existing, is_various=is_various, artist_name=artist_name, artist_mbid=artist_mbid
            )

        release = _find_release(enricher, str(release_group["id"]), release_id)
        if release is None:
            raise ValueError("That song isn't on this release")
        rel_tracks = match_suggestions._release_tracks(release)
        chosen_track = next((t for t in rel_tracks if t.get("mb_recording_id") == recording_id), None)
        if chosen_track is None:
            raise ValueError("That song isn't on this release")

        chosen_disc = int(chosen_track.get("disc_number") or 1)
        matched = _find_matching_album_track(db, album_id, chosen_disc, str(chosen_track["title"]), recording_id)
        if matched is not None:
            return _ensure_track_response(
                db, album_id, matched, is_various=is_various, artist_name=artist_name, artist_mbid=artist_mbid
            )

        dur = chosen_track.get("duration_seconds")
        length_ms = int(round(float(dur) * 1000)) if dur is not None else None
        chosen = {"title": chosen_track["title"], "length_ms": length_ms}
        created = held_song_catalog._create_album_track(
            db,
            album,
            artist,
            chosen,
            recording_id,
            dur,
            "manual-import",
            title=chosen_track["title"],
            disc_number=chosen_disc,
            track_number=int(chosen_track.get("track_number") or 1),
            monitored=False,
        )
        logger.info(
            "Ensured manual-import track %r on album %r (recording %s)",
            created.get("title"),
            album.get("title") if album else album_id,
            recording_id,
        )
        return _ensure_track_response(
            db, album_id, created, is_various=is_various, artist_name=artist_name, artist_mbid=artist_mbid
        )
