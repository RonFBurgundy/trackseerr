"""Catalog seeding for approved music requests in native library mode."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

import requests

from trackseerr.clients.discovery import DiscoveryClient, DiscoveryUpstreamError
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.library_manager import (
    MODE_NATIVE,
    get_library_mode,
    native_is_configured,
)
from trackseerr.lidarr_release import norm_title, titles_match
from trackseerr.media_match import split_artist_credits
from trackseerr.mb_metadata_store import (
    get_shared_discovery_client,
    get_shared_enricher,
)
from trackseerr.models import LibraryAlbum, LibraryTrack
from trackseerr.search_terms import strip_featuring, title_core
from trackseerr.storage import Database, clean_library_name
from trackseerr.track_matching import (
    _title_qualifiers,
    find_owned_equivalent,
    find_owned_for_item,
    same_song_title,
)

logger = logging.getLogger(__name__)

DISCOVERY_ERRORS = (
    requests.RequestException,
    DiscoveryUpstreamError,
    KeyError,
    ValueError,
    TypeError,
)


def _resolve_foreign_artist(
    req: dict[str, Any],
    discovery_client: DiscoveryClient,
) -> tuple[str | None, str | None]:
    """Resolves foreign artist ID and canonical name using discovery client details or search."""
    foreign_id = req.get("foreign_id")
    artist_name = req.get("artist")

    if foreign_id:
        if foreign_id.startswith(("deezer:artist:", "itunes:artist:")):
            return foreign_id, artist_name

        item_type = req.get("item_type") or "track"
        if ":album:" in foreign_id or item_type == "album":
            details = discovery_client.get_album_details(foreign_id)
            if details:
                f_art_id = details.get("artist_id") or details.get("artist_discovery_id")
                name = details.get("artist") or artist_name
                if f_art_id:
                    return f_art_id, name

        if ":track:" in foreign_id or item_type == "track":
            details = discovery_client.get_track_details(foreign_id)
            if details:
                f_art_id = details.get("artist_discovery_id") or details.get("artist_id")
                name = details.get("artist") or artist_name
                if f_art_id:
                    return f_art_id, name

    if artist_name:
        art_info = discovery_client.search_artist(artist_name)
        if art_info and art_info.get("id"):
            return art_info["id"], art_info.get("name") or artist_name

    return None, None


def _ensure_artist(
    db: Database,
    req: dict[str, Any],
    discovery_client: DiscoveryClient,
    enricher: MbidEnricherClient,
) -> str | None:
    """Finds or ingests the library artist and ensures it is monitored without child cascade."""
    artist_name = req.get("artist")
    if artist_name:
        existing = db.get_library_artist_by_name(artist_name)
        if existing:
            artist_id = str(existing["id"])
            if not existing.get("monitored"):
                db.set_artist_monitored(artist_id, True, cascade_children=False)
            return artist_id

    foreign_artist_id, canonical_name = _resolve_foreign_artist(req, discovery_client)
    if not foreign_artist_id:
        return None

    resolved_name = canonical_name or artist_name or ""
    from trackseerr.artist_ingest import ingest_artist_native

    ingest_res = ingest_artist_native(
        db,
        discovery_client,
        enricher,
        foreign_artist_id=foreign_artist_id,
        artist_name=resolved_name,
        monitored=True,
        monitor_option="none",
    )
    artist_id = str(ingest_res["id"])
    if not ingest_res.get("monitored"):
        db.set_artist_monitored(artist_id, True, cascade_children=False)
    return artist_id


def _hydrate_album_tracks(
    db: Database,
    discovery_client: DiscoveryClient,
    artist_id: str,
    album_id: str,
    foreign_album_id: str | None,
    fill_missing: bool = False,
    album_details: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Hydrates an album's tracks from discovery metadata if not yet present in catalog."""
    existing_tracks = db.list_library_tracks(album_id=album_id)
    if existing_tracks:
        if not fill_missing:
            return existing_tracks
        album = db.get_library_album(album_id)
        if album and album.get("edition_pinned"):
            return existing_tracks
    if album_details is None:
        if not foreign_album_id:
            return []
        try:
            album_details = discovery_client.get_album_details(foreign_album_id)
        except DISCOVERY_ERRORS as exc:
            logger.warning("Failed to fetch album details for %s: %s", foreign_album_id, exc)
            return []

    if not album_details or not isinstance(album_details.get("tracks"), list):
        return []

    tracks_out = []
    for trk in album_details["tracks"]:
        f_trk_id = trk.get("id")
        existing_trk = None
        if f_trk_id:
            existing_trk = db.get_library_track_by_foreign_id(f_trk_id, album_id=album_id)
        if not existing_trk:
            existing_trk = db.get_library_track_by_title(
                album_id,
                trk.get("title", ""),
                track_number=trk.get("track_number"),
                disc_number=trk.get("disc_number") or None,
            )
        track_id = existing_trk["id"] if existing_trk else str(uuid.uuid4())
        trk_title = trk.get("title") or "Unknown Track"
        trk_num = int(trk.get("track_number") or 1)
        disc_num = int(trk.get("disc_number") or 1)
        dur = float(trk["duration_seconds"]) if trk.get("duration_seconds") is not None else None

        saved = db.upsert_library_track(
            LibraryTrack(
                id=track_id,
                album_id=album_id,
                artist_id=artist_id,
                title=trk_title,
                clean_title=clean_library_name(trk_title),
                track_number=trk_num,
                disc_number=disc_num,
                duration_seconds=dur,
                monitored=False,
                foreign_track_id=f_trk_id,
            )
        )
        tracks_out.append(saved)
    return db.list_library_tracks(album_id=album_id) if fill_missing else tracks_out


def _is_primary_studio_release(album: dict[str, Any]) -> bool:
    """Returns True when an album is a primary studio album, EP, or single (not live/remix)."""
    album_type = (album.get("album_type") or "album").lower()
    if album_type not in ("album", "ep", "single"):
        return False
    secondary = {str(s).lower() for s in (album.get("secondary_types") or [])}
    return "live" not in secondary and "remix" not in secondary


def _find_album(
    db: Database,
    artist_id: str,
    album_title: str | None,
    foreign_id: str | None = None,
) -> dict[str, Any] | None:
    """Resolves a catalog album by foreign ID, exact title, or edition-stripped title match."""
    foreign_hit: dict[str, Any] | None = None
    if foreign_id and (":album:" in foreign_id or not (":track:" in foreign_id or ":artist:" in foreign_id)):
        own_foreign_hit = db.get_library_album_by_foreign_id(foreign_id, artist_id=artist_id)
        if own_foreign_hit:
            return own_foreign_hit
        if not artist_id:
            foreign_hit = db.get_library_album_by_foreign_id(foreign_id)

    if album_title:
        album = db.get_library_album_by_title(artist_id, album_title)
        if album:
            return album

        core = title_core(album_title)
        if core and core != album_title:
            album = db.get_library_album_by_title(artist_id, core)
            if album:
                return album

        req_base = _base_title_key(album_title)
        albums = db.list_library_albums(artist_id=artist_id, limit=1000)
        matches = [
            alb
            for alb in albums
            if (req_base and _base_title_key(alb.get("title") or "") == req_base)
            or titles_match(alb.get("title") or "", album_title)
        ]
        if matches:
            if len(matches) == 1:
                return matches[0]

            studio_matches = [alb for alb in matches if _is_primary_studio_release(alb)]
            candidates = studio_matches or matches
            candidates.sort(
                key=lambda alb: (
                    alb.get("year") is None,
                    alb.get("year") or 9999,
                    alb.get("release_date") or "9999",
                )
            )
            return candidates[0]

    return foreign_hit


def _upsert_unmonitored_album(
    db: Database,
    artist_id: str,
    album_title: str,
    foreign_album_id: str | None,
    *,
    release_date: str | None = None,
    year: int | None = None,
    cover_url: str | None = None,
    album_type: str = "album",
    total_tracks: int | None = None,
) -> dict[str, Any]:
    """Creates an unmonitored catalog album record without altering any existing monitoring flag."""
    return db.upsert_library_album(
        LibraryAlbum(
            id=str(uuid.uuid4()),
            artist_id=artist_id,
            title=album_title,
            clean_title=clean_library_name(album_title),
            foreign_album_id=foreign_album_id,
            release_date=release_date,
            year=year,
            album_type=album_type,
            cover_url=cover_url,
            total_tracks=total_tracks,
            monitored=False,
        ),
        preserve_monitoring=True,
    )


def _resolve_track_on_album(
    db: Database,
    discovery_client: DiscoveryClient,
    artist_id: str,
    album: dict[str, Any],
    req_title: str,
    *,
    foreign_track_id: str | None = None,
    fallback_album_id: str | None = None,
    alternate_title: str | None = None,
    strict_version: bool = False,
) -> dict[str, Any] | None:
    """Hydrates an album's tracks and matches the requested track by foreign ID or title."""
    album_id = str(album["id"])
    _hydrate_album_tracks(
        db,
        discovery_client,
        artist_id,
        album_id,
        album.get("foreign_album_id") or fallback_album_id,
    )
    if foreign_track_id:
        trk = db.get_library_track_by_foreign_id(foreign_track_id, album_id=album_id)
        if trk:
            return trk

    if req_title:
        trk = db.get_library_track_by_title(album_id, req_title)
        if trk:
            return trk

    if alternate_title and alternate_title != req_title:
        trk = db.get_library_track_by_title(album_id, alternate_title)
        if trk:
            return trk

    album_tracks = db.list_library_tracks(album_id=album_id)
    if req_title:
        trk = _match_album_track(album_tracks, req_title, strict_version=strict_version)
        if trk:
            return trk

    if alternate_title and alternate_title != req_title:
        return _match_album_track(album_tracks, alternate_title, strict_version=strict_version)

    return None


def _create_missing_album(
    db: Database,
    artist_id: str,
    req: dict[str, Any],
    discovery_client: DiscoveryClient,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolves or creates an unmonitored catalog album from discovery details or request metadata."""
    raw_foreign_id = req.get("foreign_id")
    album_foreign_id = (
        raw_foreign_id
        if raw_foreign_id and ":track:" not in raw_foreign_id and ":artist:" not in raw_foreign_id
        else None
    )
    details: dict[str, Any] | None = None
    if album_foreign_id:
        try:
            details = discovery_client.get_album_details(album_foreign_id)
        except DISCOVERY_ERRORS as exc:
            logger.warning("Failed to fetch album details for %s: %s", album_foreign_id, exc)

    album_title = ((details.get("title") if details else None) or req.get("title") or req.get("album") or "").strip()
    if not album_title:
        return None, None

    existing = _find_album(db, artist_id, album_title)
    if existing:
        return existing, details

    release_date = (details.get("release_date") if details else None) or req.get("release_date")
    year_val: int | None = None
    if release_date and len(str(release_date)) >= 4 and str(release_date)[:4].isdigit():
        year_val = int(str(release_date)[:4])
    cover_url = (details.get("cover_url") if details else None) or req.get("cover_url")
    album_type = str(
        ((details.get("record_type") or details.get("album_type")) if details else None) or "album"
    ).lower()
    tracks = details.get("tracks") if details else None
    total_tracks = (
        len(tracks)
        if isinstance(tracks, list) and tracks
        else (details.get("track_count") if details else None)
    )
    album = _upsert_unmonitored_album(
        db,
        artist_id,
        album_title,
        album_foreign_id,
        release_date=release_date,
        year=year_val,
        cover_url=cover_url,
        album_type=album_type,
        total_tracks=int(total_tracks) if total_tracks else None,
    )
    return album, details


def _seed_album_request(
    db: Database,
    req: dict[str, Any],
    artist_id: str,
    discovery_client: DiscoveryClient,
) -> tuple[str, str | None, str | None]:
    """Seeds an album request, monitoring the album and all its tracks."""
    album_details: dict[str, Any] | None = None
    album = _find_album(
        db,
        artist_id,
        req.get("title") or req.get("album"),
        foreign_id=req.get("foreign_id"),
    )

    if not album:
        album, album_details = _create_missing_album(db, artist_id, req, discovery_client)
    if not album:
        return "unmatched", None, None

    album_id = str(album["id"])
    raw_req_fid = req.get("foreign_id")
    fallback_fid = (
        raw_req_fid
        if raw_req_fid and ":track:" not in raw_req_fid and ":artist:" not in raw_req_fid
        else None
    )
    _hydrate_album_tracks(
        db,
        discovery_client,
        artist_id,
        album_id,
        album.get("foreign_album_id") or fallback_fid,
        album_details=album_details,
    )
    db.set_album_monitored(album_id, True, cascade_tracks=True)
    return "seeded", None, album_id


def _find_track_via_foreign_details(
    db: Database,
    artist_id: str,
    foreign_id: str,
    req_title: str,
    discovery_client: DiscoveryClient,
) -> dict[str, Any] | None:
    """Attempts to resolve a track by fetching foreign details, hydrating its album, and finding the track."""
    try:
        details = discovery_client.get_track_details(foreign_id)
        if not details:
            return None
        album_ref = details.get("album_discovery_id")
        album_title = details.get("album")
        trk_alb = _find_album(db, artist_id, album_title, foreign_id=album_ref)
        if not trk_alb and album_ref and album_title:
            trk_alb = _upsert_unmonitored_album(db, artist_id, album_title, album_ref)
        if trk_alb:
            return _resolve_track_on_album(
                db,
                discovery_client,
                artist_id,
                trk_alb,
                req_title,
                foreign_track_id=foreign_id,
                fallback_album_id=album_ref,
            )
    except DISCOVERY_ERRORS as exc:
        logger.debug("Failed track details resolution for %s: %s", foreign_id, exc)
    return None


def _base_title_key(title: str) -> str:
    """Normalized title with featuring credits and version/bracket qualifiers stripped."""
    return norm_title(title_core(title))


def _match_album_track(
    tracks: list[dict[str, Any]],
    req_title: str,
    *,
    strict_version: bool = False,
) -> dict[str, Any] | None:
    """Finds an unambiguous album track matching ``req_title`` despite feat./edit/mix differences."""
    if not tracks or not req_title:
        return None

    stripped_req = strip_featuring(req_title)
    candidates = [
        t
        for t in tracks
        if same_song_title(t.get("title"), req_title)
        or titles_match(strip_featuring(t.get("title") or ""), stripped_req)
    ]

    if not candidates:
        req_base = _base_title_key(req_title)
        if not req_base:
            return None
        candidates = [t for t in tracks if _base_title_key(t.get("title") or "") == req_base]

    if not candidates:
        return None

    req_quals = _title_qualifiers(req_title)
    if strict_version or req_quals:
        candidates = [t for t in candidates if _title_qualifiers(t.get("title") or "") == req_quals]
        return candidates[0] if len(candidates) == 1 else None

    if len(candidates) == 1:
        return candidates[0]

    exact_quals = [t for t in candidates if _title_qualifiers(t.get("title") or "") == req_quals]
    if len(exact_quals) == 1:
        return exact_quals[0]
    return None


def _item_matches_artist(
    item: dict[str, Any],
    artist_name: str,
    artist_foreign_id: str | None,
) -> bool:
    """Checks whether a discovery search item belongs to the target artist."""
    item_artist_id = item.get("artist_discovery_id") or item.get("artist_id")
    if artist_foreign_id and item_artist_id and str(item_artist_id) == str(artist_foreign_id):
        return True
    item_artist = (item.get("artist") or "").strip()
    if not item_artist:
        return False
    if (
        clean_library_name(item_artist) == clean_library_name(artist_name)
        or norm_title(item_artist) == norm_title(artist_name)
    ):
        return True
    target_clean = clean_library_name(artist_name)
    target_norm = norm_title(artist_name)
    return any(
        clean_library_name(credit) == target_clean or norm_title(credit) == target_norm
        for credit in split_artist_credits(item_artist)
    )


def _item_matches_title(item_title: str, req_title: str) -> bool:
    """Checks whether a discovery search item title matches the requested track title."""
    if not item_title:
        return False
    if _title_qualifiers(item_title) != _title_qualifiers(req_title):
        return False
    if same_song_title(item_title, req_title):
        return True
    if titles_match(strip_featuring(item_title), strip_featuring(req_title)):
        return True
    req_base = _base_title_key(req_title)
    return bool(req_base and _base_title_key(item_title) == req_base)


def _discovery_track_matches(
    db: Database,
    discovery_client: DiscoveryClient,
    artist_name: str,
    req_title: str,
    artist_id: str,
) -> list[dict[str, Any]]:
    """Searches Discovery with raw and core track titles, returning matching items."""
    query_titles = [req_title]
    core_title = title_core(req_title).strip()
    if core_title and core_title.casefold() != req_title.casefold():
        query_titles.append(core_title)

    artist_row = db.get_library_artist(artist_id)
    artist_foreign_id = artist_row.get("foreign_artist_id") if artist_row else None

    for query_title in query_titles:
        try:
            results = discovery_client.search(f"{artist_name} {query_title}", item_type="track", limit=10)
        except DISCOVERY_ERRORS as exc:
            logger.warning("Discovery track search failed for %s - %s: %s", artist_name, query_title, exc)
            return []

        if not isinstance(results, list) or not results:
            continue

        matches = [
            item
            for item in results
            if _item_matches_artist(item, artist_name, artist_foreign_id)
            and _item_matches_title((item.get("title") or "").strip(), req_title)
        ]
        if matches:
            return matches

    return []


def _resolve_on_found_edition(
    db: Database,
    discovery_client: DiscoveryClient,
    artist_id: str,
    alb: dict[str, Any],
    candidate: dict[str, Any],
    req_title: str,
) -> dict[str, Any] | None:
    """Resolves a candidate track onto its own album edition or fills a thin same-edition album."""
    alb_foreign_id = candidate.get("album_discovery_id")
    if not alb_foreign_id or alb_foreign_id == alb.get("foreign_album_id"):
        return None

    cand_album = candidate.get("album") or ""
    if clean_library_name(alb.get("title") or "") == clean_library_name(cand_album):
        _hydrate_album_tracks(
            db,
            discovery_client,
            artist_id,
            str(alb["id"]),
            alb_foreign_id,
            fill_missing=True,
        )
        return _resolve_track_on_album(
            db,
            discovery_client,
            artist_id,
            alb,
            req_title,
            foreign_track_id=candidate.get("id"),
            fallback_album_id=alb_foreign_id,
            alternate_title=candidate.get("title"),
            strict_version=True,
        )

    edition = _find_album(db, artist_id, cand_album, foreign_id=alb_foreign_id)
    if edition and str(edition["id"]) == str(alb["id"]):
        edition = None
    if not edition and cand_album:
        edition = _upsert_unmonitored_album(db, artist_id, cand_album, alb_foreign_id)
    if not edition:
        return None
    if edition.get("foreign_album_id") != alb_foreign_id:
        _hydrate_album_tracks(
            db,
            discovery_client,
            artist_id,
            str(edition["id"]),
            alb_foreign_id,
            fill_missing=True,
        )
    return _resolve_track_on_album(
        db,
        discovery_client,
        artist_id,
        edition,
        req_title,
        foreign_track_id=candidate.get("id"),
        fallback_album_id=alb_foreign_id,
        alternate_title=candidate.get("title"),
        strict_version=True,
    )


def _find_track_via_discovery_search(
    db: Database,
    req: dict[str, Any],
    artist_id: str,
    discovery_client: DiscoveryClient,
) -> dict[str, Any] | None:
    """Searches Discovery for a track when album metadata is absent and resolves it into the catalog."""
    artist_name = (req.get("artist") or "").strip()
    req_title = (req.get("title") or "").strip()
    if not artist_name or not req_title:
        return None

    matches = _discovery_track_matches(db, discovery_client, artist_name, req_title, artist_id)
    if not matches:
        return None

    req_quals = _title_qualifiers(req_title)

    def _candidate_rank(item: dict[str, Any]) -> tuple[int, int, int]:
        item_id = str(item.get("id") or "")
        alb_id = str(item.get("album_discovery_id") or "")
        is_deezer = 0 if (item_id.startswith("deezer:track:") or alb_id.startswith("deezer:album:")) else 1
        item_title = item.get("title") or ""
        exact_quals = 0 if _title_qualifiers(item_title) == req_quals else 1
        exact_title = 0 if norm_title(item_title) == norm_title(req_title) else 1
        return (is_deezer, exact_quals, exact_title)

    for candidate in sorted(matches, key=_candidate_rank):
        alb_foreign_id = candidate.get("album_discovery_id")
        alb_title = candidate.get("album")
        alb = None
        if alb_foreign_id or alb_title:
            alb = _find_album(db, artist_id, alb_title, foreign_id=alb_foreign_id)
            if not alb and alb_foreign_id and alb_title:
                alb = _upsert_unmonitored_album(db, artist_id, alb_title, alb_foreign_id)
        if alb:
            trk = _resolve_track_on_album(
                db,
                discovery_client,
                artist_id,
                alb,
                req_title,
                foreign_track_id=candidate.get("id"),
                fallback_album_id=alb_foreign_id,
                alternate_title=candidate.get("title"),
                strict_version=True,
            )
            if trk:
                return trk
            trk = _resolve_on_found_edition(db, discovery_client, artist_id, alb, candidate, req_title)
            if trk:
                return trk
        if candidate.get("id"):
            trk = _find_track_via_foreign_details(
                db, artist_id, str(candidate["id"]), req_title, discovery_client
            )
            if trk:
                return trk
    return None


def _find_track_by_title_or_search(
    db: Database,
    req: dict[str, Any],
    artist_id: str,
    req_title: str,
    discovery_client: DiscoveryClient,
    *,
    allow_discovery_search: bool,
) -> dict[str, Any] | None:
    """Resolves a track owned by ``artist_id`` via clean title, single-album match, or discovery search."""
    candidates = db.find_library_tracks_by_clean_title(req_title, artist_id=artist_id)
    if not candidates:
        stripped = clean_library_name(strip_featuring(req_title))
        if stripped:
            candidates = db.find_library_tracks_by_clean_title(stripped, artist_id=artist_id)
    if candidates:
        return candidates[0]

    single_alb = _find_album(db, artist_id, req_title)
    if single_alb:
        trk = _resolve_track_on_album(db, discovery_client, artist_id, single_alb, req_title)
        if trk:
            return trk

    if allow_discovery_search:
        return _find_track_via_discovery_search(db, req, artist_id, discovery_client)

    return None


def _find_track(
    db: Database,
    req: dict[str, Any],
    artist_id: str,
    discovery_client: DiscoveryClient,
    *,
    allow_discovery_search: bool = True,
) -> dict[str, Any] | None:
    """Resolves track in native library catalog by album/title, foreign ID, or discovery search."""
    album_name = req.get("album")
    foreign_id = req.get("foreign_id")
    alb_foreign_id = foreign_id if foreign_id and ":album:" in foreign_id else None
    req_title = req.get("title") or ""

    if album_name or alb_foreign_id:
        alb = _find_album(db, artist_id, album_name, foreign_id=alb_foreign_id)
        if alb:
            trk = _resolve_track_on_album(db, discovery_client, artist_id, alb, req_title)
            if trk:
                return trk

    foreign_track_hit: dict[str, Any] | None = None
    if foreign_id and ":album:" not in foreign_id and ":artist:" not in foreign_id:
        own_trk = db.get_library_track_by_foreign_id(foreign_id, artist_id=artist_id)
        if own_trk:
            return own_trk
        if not artist_id:
            foreign_track_hit = db.get_library_track_by_foreign_id(foreign_id)
        details_trk = _find_track_via_foreign_details(db, artist_id, foreign_id, req_title, discovery_client)
        if details_trk and (not artist_id or str(details_trk.get("artist_id") or "") == str(artist_id)):
            return details_trk

    if req_title:
        own_by_title = _find_track_by_title_or_search(
            db,
            req,
            artist_id,
            req_title,
            discovery_client,
            allow_discovery_search=allow_discovery_search,
        )
        if own_by_title:
            return own_by_title

    return foreign_track_hit


def _seed_track_request(
    db: Database,
    req: dict[str, Any],
    artist_id: str,
    discovery_client: DiscoveryClient,
) -> tuple[str, str | None, str | None]:
    """Seeds a track request, monitoring the track and its album without track cascade."""
    trk = _find_track(
        db,
        req,
        artist_id,
        discovery_client,
        allow_discovery_search=False,
    )
    if not trk:
        req_title = (req.get("title") or "").strip()
        if req_title:
            owned = find_owned_for_item(
                db,
                {"artist": req.get("artist")},
                req_title,
                None,
                artist_id=artist_id,
            )
            if owned:
                owned_id = str(owned["id"])
                owned_album_id = str(owned["album_id"]) if owned.get("album_id") else None
                return "seeded", owned_id, owned_album_id
            trk = _find_track_via_discovery_search(db, req, artist_id, discovery_client)
    if not trk:
        return "unmatched", None, None

    track_id = str(trk["id"])
    album_id = str(trk["album_id"]) if trk.get("album_id") else None

    if db.get_library_file_for_track(track_id) is None:
        owned = find_owned_equivalent(
            db,
            artist_id,
            req.get("title", ""),
            trk.get("duration_seconds"),
            exclude_track_id=track_id,
        )
        if owned:
            owned_id = str(owned["id"])
            owned_album_id = str(owned["album_id"]) if owned.get("album_id") else None
            return "seeded", owned_id, owned_album_id

    db.set_track_monitored(track_id, True)
    if album_id:
        db.set_album_monitored(album_id, True, cascade_tracks=False)

    return "seeded", track_id, album_id


def seed_request_catalog(
    db: Database,
    req: dict[str, Any],
    *,
    discovery_client: DiscoveryClient,
    enricher: MbidEnricherClient,
) -> str:
    """Seeds an approved request into the native catalog, monitoring only what was requested."""
    req_id = req.get("id")
    if not req_id:
        return "skipped"

    if get_library_mode(db) != MODE_NATIVE or not native_is_configured(db):
        db.set_request_catalog(req_id, status="skipped")
        logger.info(
            "Request %s (%s - %s) catalog seeding skipped: native mode not active",
            req_id,
            req.get("artist"),
            req.get("title"),
        )
        return "skipped"

    try:
        artist_id = _ensure_artist(db, req, discovery_client, enricher)
        if not artist_id:
            db.set_request_catalog(req_id, status="no_artist")
            logger.info(
                "Request %s (%s - %s) catalog seeding result: no_artist",
                req_id,
                req.get("artist"),
                req.get("title"),
            )
            return "no_artist"

        item_type = req.get("item_type") or "track"
        if item_type == "album":
            status, track_id, album_id = _seed_album_request(db, req, artist_id, discovery_client)
        else:
            status, track_id, album_id = _seed_track_request(db, req, artist_id, discovery_client)

        db.set_request_catalog(req_id, status=status, track_id=track_id, album_id=album_id)
        logger.info(
            "Request %s (%s - %s) catalog seeding result: %s (track=%s, album=%s)",
            req_id,
            req.get("artist"),
            req.get("title"),
            status,
            track_id,
            album_id,
        )
        return status
    except DISCOVERY_ERRORS:
        logger.exception(
            "Error seeding catalog for request %s (%s - %s)",
            req_id,
            req.get("artist"),
            req.get("title"),
        )
        db.set_request_catalog(req_id, status="error")
        return "error"


def seed_pending_request_catalog(
    db: Database,
    *,
    limit: int = 50,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, int]:
    """Sweeps unseeded approved requests and seeds them into the native catalog."""
    discovery_client = get_shared_discovery_client(db)
    enricher = get_shared_enricher(db)
    counts: dict[str, int] = {}

    pending = db.list_requests_needing_catalog(limit=limit)
    for req in pending:
        if should_stop and should_stop():
            break
        status = seed_request_catalog(
            db,
            req,
            discovery_client=discovery_client,
            enricher=enricher,
        )
        counts[status] = counts.get(status, 0) + 1

    return counts
