"""MusicBrainz and library catalog helpers for manual import target selection."""

import logging
from typing import Any, Optional

import requests

from trackseerr import (
    artist_ingest,
    compilation_filing,
    held_song_catalog,
    lidarr_release,
    match_suggestions,
)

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

    if artist_clean:
        song_hits, songs_down = _search_mb_songs(enricher, artist_clean, query)
        mb_unavailable = mb_unavailable or songs_down
        hits.extend(song_hits)

    rg_hits, albums_down = _search_mb_albums(enricher, artist_clean or None, query)
    mb_unavailable = mb_unavailable or albums_down
    for rg in rg_hits:
        existing = db.get_library_album_by_release_group_id(rg["id"])
        if existing is not None:
            alb_id = str(existing["id"])
            if alb_id not in seen_album_ids:
                seen_album_ids.add(alb_id)
                enriched = _enrich_album_list(db, [existing])[0]
                hits.append(_library_album_hit(enriched))
        else:
            hits.append(_mb_album_hit(rg))

    return {"hits": hits[:40], "musicbrainz_unavailable": mb_unavailable}


def _edition_formats(release: dict[str, Any]) -> list[str]:
    return sorted({
        str(m["format"]).strip()
        for m in (release.get("media") or [])
        if isinstance(m, dict) and m.get("format") and str(m["format"]).strip()
    })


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
    editions = [
        {
            "release_id": rel["id"],
            "title": rel.get("title"),
            "date": rel.get("date"),
            "country": rel.get("country"),
            "status": rel.get("status"),
            "track_count": rel.get("track_count"),
            "formats": _edition_formats(rel),
        }
        for rel in releases
        if rel.get("id")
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
    enricher: Any,
    discovery_client: Any,
    artist_mbid: Optional[str],
    artist_name: str,
) -> dict[str, Any]:
    artist = db.get_library_artist_by_mbid(artist_mbid) if artist_mbid else None
    if artist is None:
        artist = db.get_library_artist_by_name(artist_name)
    if artist is not None:
        return artist
    return artist_ingest.ingest_artist_native(
        db,
        discovery_client,
        enricher,
        foreign_artist_id=artist_mbid or "",
        artist_name=artist_name,
        monitored=False,
        monitor_option="none",
    )


def ensure_track(
    db: Any,
    enricher: Any,
    discovery_client: Any,
    *,
    release_group: dict[str, Any],
    release_id: str,
    recording_id: str,
    artist_mbid: Optional[str],
    artist_name: str,
) -> dict[str, Any]:
    """Ensure the artist, release-group album, and edition track exist in the library."""
    artist = _resolve_or_ingest_artist(db, enricher, discovery_client, artist_mbid, artist_name)
    album_id = compilation_filing.ensure_release_group_album(db, enricher, str(artist["id"]), release_group)
    album = db.get_library_album(album_id)

    existing = db.get_library_track_by_mb_recording_id(recording_id, album_id=album_id)
    if existing is not None:
        return {"album_id": album_id, "track": candidate_tracks(db, [existing], include_mb_fields=True)[0]}

    release = _find_release(enricher, str(release_group["id"]), release_id)
    if release is None:
        raise ValueError("That song isn't on this release")
    rel_tracks = match_suggestions._release_tracks(release)
    chosen_track = next((t for t in rel_tracks if t.get("mb_recording_id") == recording_id), None)
    if chosen_track is None:
        raise ValueError("That song isn't on this release")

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
        disc_number=int(chosen_track.get("disc_number") or 1),
        track_number=int(chosen_track.get("track_number") or 1),
    )
    logger.info(
        "Ensured manual-import track %r on album %r (recording %s)",
        created.get("title"),
        album.get("title") if album else album_id,
        recording_id,
    )
    return {"album_id": album_id, "track": candidate_tracks(db, [created], include_mb_fields=True)[0]}
