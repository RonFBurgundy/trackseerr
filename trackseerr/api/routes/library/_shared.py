"""Shared helpers and internal utilities for library routes."""

import sqlite3
import logging
import os
from pathlib import Path
from collections.abc import Iterator, Sequence
from typing import Any, Callable, Literal, Optional

from fastapi import Depends, HTTPException, Query, status
from fastapi.responses import FileResponse, RedirectResponse, Response


from trackseerr import library_paging as paging
from trackseerr.library_filters import LibraryFacetFilter
from trackseerr import art_thumbs
from trackseerr import lidarr_library
from trackseerr import tag_options
from trackseerr.download_roots import allowed_roots_for_all_clients
from trackseerr.item_history import emit
from trackseerr.recycle_bin import _client_roots, _library_root, dispose_for_settings
from trackseerr.redaction import redact_text
from trackseerr.api.dependencies import (
    get_db,
    require_admin,
)
from trackseerr.api.routes.activity import (
    SORT_DIR_PATTERN,
    lidarr_numeric_id,
    require_lidarr,
    validate_sort_key,
)
from trackseerr.clients.lidarr import (
    LidarrApiError,
    LidarrBadArtwork,
    LidarrClient,
    LidarrNotFound,
    MediaCover,
    _exc_text,
)
from trackseerr.library_manager import MODE_LIDARR, ModeChanged, get_library_mode, work_guard
from trackseerr.mediacover import mediacover_service
from trackseerr.storage import Database
from trackseerr.track_matching import match_owned_equivalent


logger = logging.getLogger(__name__)


def _approved_media_bases(db: Optional[Database], purpose: str) -> list[Path]:
    """Configured roots (resolved) a path may live under for ``purpose``; empty when nothing is configured.

    ``library``: the library root. ``import``: library + download-client roots + legacy staging folder.
    ``internal``: ``import`` plus the app's own config dirs, only for callers that touch app-internal files.
    """
    if purpose not in _MEDIA_PATH_PURPOSES:
        raise ValueError(f"Unknown media path purpose: {purpose!r}")
    bases: list[Path] = []
    if db is None:
        return bases
    try:
        mm = db.get_media_management_settings()
        if mm.get("root_folder_path"):
            bases.append(Path(mm["root_folder_path"]).resolve())
        if purpose in ("import", "internal"):
            staging = str(mm.get("staging_folder_path") or "").strip()
            if staging:
                bases.append(Path(staging).resolve())
            roots = allowed_roots_for_all_clients(db, mm)
            bases.extend(roots.roots)
            if purpose == "internal":
                bases.extend(roots.config_dirs)
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.warning("Could not query media management settings for path validation: %s", exc)
    return bases

_MEDIA_PATH_PURPOSES = ("library", "import", "internal")

def validate_media_path(path_str: str, db: Optional[Database] = None, purpose: str = "library") -> Path:
    """Validates a path against traversal and symlink escapes, and that it sits under a configured root.

    There are no hardcoded bases (``/data``, ``/tmp``, cwd and the config dir are not implicitly approved): only the
    configured library root (and, for ``purpose="import"``, download-client roots and the legacy staging folder) count.
    The path is ``resolve()``d (following symlinks) before the containment check.
    """
    if not path_str or not isinstance(path_str, str):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path must be a non-empty string",
        )

    parts = path_str.replace("\\", "/").split("/")
    if ".." in parts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Path traversal attempt detected",
        )

    resolved = Path(path_str).resolve()
    approved_bases = _approved_media_bases(db, purpose)

    is_approved = any(resolved == base or resolved.is_relative_to(base) for base in approved_bases)
    if not is_approved:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: path '{path_str}' is outside approved media mounts",
        )

    return resolved

_SORT_DIR = SORT_DIR_PATTERN

NATIVE_ONLY_DETAIL = "Not available while Lidarr manages the library"

def _is_lidarr(db: Database) -> bool:
    return get_library_mode(db) == MODE_LIDARR

def native_only(
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> None:
    """Route dependency: 409 while Lidarr manages the library (after the admin check, so non-admins still get 403)."""
    if _is_lidarr(db):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NATIVE_ONLY_DETAIL)

def _lidarr_fetch(fn: Callable[[], Any], what: str) -> Any:
    try:
        return fn()
    except LidarrNotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found")
    except LidarrApiError as exc:
        logger.warning("Lidarr request failed: %s", redact_text(_exc_text(exc)))
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=redact_text(_exc_text(exc)))

def _lidarr_mutation(db: Database, fn: Callable[[], Any], what: str) -> Any:
    """A Lidarr mutation under ``work_guard(lidarr)``; the manager flipping mid-flight is a 409."""
    try:
        with work_guard(db, MODE_LIDARR):
            return _lidarr_fetch(fn, what)
    except ModeChanged:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The library manager changed while this was running; reload and try again.",
        )

_PLACEHOLDER = "/placeholder.svg"

def _image_headers(cache_control: str, etag: Optional[str] = None) -> dict[str, str]:
    """Headers for every artwork response: never sniffed, never scriptable even if navigated to directly."""
    headers = {
        "Cache-Control": cache_control,
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if etag:
        headers["ETag"] = etag
    return headers

def _placeholder() -> RedirectResponse:
    return RedirectResponse(url=_PLACEHOLDER, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

def _lidarr_image(  # noqa: C901
    kind_list: str,
    kind_cover: str,
    raw_id: str,
    what: str,
    types: tuple[str, ...],
    client: Optional[LidarrClient],
    if_none_match: Optional[str] = None,
    size: Optional[int] = None,
    version: Optional[str] = None,
) -> Response:
    """Serves one Lidarr media cover through the core; the API key never leaves the server.

    ``size`` (250 or 500) selects Lidarr's pre-rendered thumbnail variant, falling back to the original when Lidarr has
    none. Fetched covers are kept on disk, so a repeat view (or another browser) never reaches Lidarr; a matching
    ``If-None-Match`` is a body-less 304. Only raster types pass (JPEG/PNG/WebP/GIF); anything else becomes the
    placeholder. Upstream concurrency is bounded and a saturated proxy answers 503 + Retry-After.
    """
    numeric = lidarr_numeric_id(raw_id, what)
    lidarr = require_lidarr(client)
    base = _lidarr_fetch(lambda: lidarr_library.cover_file(kind_list, lidarr, numeric, types), what)
    if base is None:
        return _placeholder()
    name = lidarr_library.sized_cover_name(base, size)
    identity = lidarr_library._identity(lidarr)
    # Immutable only when the request's ``v`` is the token the stored body was fetched for.
    def cache_for(stored_version: Optional[str]) -> str:
        return _art_cache_control(version, stored_version)

    known = lidarr_library.known_cover_etag(identity, kind_cover, numeric, name)
    if known and lidarr_library.etag_matches(if_none_match, known):
        known_version = lidarr_library.known_cover_version(identity, kind_cover, numeric, name)
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=_image_headers(cache_for(known_version), known))
    cached = lidarr_library.read_cached_cover(identity, kind_cover, numeric, name)
    if cached is not None and cached.fresh:
        lidarr_library.remember_cover_etag(identity, kind_cover, numeric, name, cached.etag, cached.version)
        headers = _image_headers(cache_for(cached.version), cached.etag)
        if lidarr_library.etag_matches(if_none_match, cached.etag):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
        return Response(content=cached.body, media_type=cached.content_type, headers=headers)

    def fetch_one(filename: str) -> Optional[MediaCover]:
        try:
            return lidarr.fetch_mediacover(
                kind_cover, numeric, filename, lidarr_library.MAX_COVER_BYTES, lidarr_library.COVER_DEADLINE_SECONDS
            )
        except LidarrNotFound:
            return None
        except LidarrBadArtwork as exc:
            logger.warning(
                "Lidarr %s %s artwork refused: %s", kind_cover, numeric, redact_text(_exc_text(exc))
            )
            return None

    def fetch() -> Optional[MediaCover]:
        got = fetch_one(name)
        if got is None and name != base:
            got = fetch_one(base)  # Lidarr has not rendered that size: serve the original under the sized key
        return got

    upstream_failed = False
    try:
        with lidarr_library.cover_slot():
            try:
                fetched = _lidarr_fetch(fetch, what)
            except HTTPException:
                if cached is None:
                    raise
                logger.warning("Lidarr unreachable for %s %s artwork; serving the expired cached copy", kind_cover, numeric)
                fetched, upstream_failed = None, True
    except lidarr_library.CoverBusy:
        logger.warning("Lidarr artwork proxy saturated; answering 503 for %s %s", kind_cover, numeric)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Artwork proxy is busy; retry shortly",
            headers={"Retry-After": "2"},
        )
    if fetched is None:
        if cached is not None and upstream_failed:
            return Response(content=cached.body, media_type=cached.content_type, headers=_image_headers(_COVER_CACHE, cached.etag))
        return _placeholder()
    etag = lidarr_library.cover_etag(identity, kind_cover, numeric, name, fetched.validator)
    lidarr_library.remember_cover_etag(identity, kind_cover, numeric, name, etag, version)
    lidarr_library.write_cached_cover(
        identity, kind_cover, numeric, name, fetched.body, fetched.content_type, etag, version
    )
    headers = _image_headers(cache_for(version), etag)
    if lidarr_library.etag_matches(if_none_match, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=fetched.body, media_type=fetched.content_type, headers=headers)

# Art sits behind require_admin, so it must be ``private``; a day of freshness plus a cheap ETag revalidation (304)
# means replaced art shows up within a day. Only URLs carrying a ``?v=`` version token (below) are ``immutable``.
_COVER_CACHE = "private, max-age=86400"

_NATIVE_ART_CACHE = _COVER_CACHE

# A request whose ``?v=`` token equals the version of the exact file being served names one revision of the art, so it
# can be cached for a year with no revalidation, as Lidarr does for ``?lastWrite=``. A token that does not match (stale,
# forged, or for another file) never earns it.
_IMMUTABLE_ART_CACHE = "private, max-age=31536000, immutable"

def _art_cache_control(requested: Optional[str], current: Optional[str]) -> str:
    """Immutable only when the request's ``v`` equals the version ``current`` of the file actually served."""
    return _IMMUTABLE_ART_CACHE if requested and current and requested == current else _NATIVE_ART_CACHE

def _versioned_art_url(kind: str, item_id: Any, version: Optional[str], fallback: Optional[str]) -> Optional[str]:
    """The art URL for a native record: the local proxy URL with ``?v=<version>`` once the art is local, else the
    record's existing value (a remote URL or an unversioned proxy URL)."""
    if not version:
        return fallback
    leaf = "image" if kind == "artist" else "cover"
    return f"/api/library/{kind}s/{item_id}/{leaf}?v={version}"

def artist_tile_image_url(artist: dict[str, Any]) -> str:
    """Returns the tile/detail image URL for a native artist: versioned local URL when cached, else the proxy route."""
    artist_id = artist["id"]
    fallback = f"/api/library/artists/{artist_id}/image"
    return _versioned_art_url("artist", artist_id, artist.get("art_version"), fallback) or fallback


def album_cover_url(album_id: Any, version: Optional[str], cover_url: Optional[str]) -> Optional[str]:
    """Returns the cover URL for a native album: versioned local URL when cached, proxy route when a remote URL exists, else None."""
    fallback = f"/api/library/albums/{album_id}/cover" if cover_url else None
    return _versioned_art_url("album", album_id, version, fallback)


def _art_media_type(path: Path) -> str:
    return "image/png" if path.suffix.lower() == ".png" else "image/jpeg"

def _serve_file_or_304(
    path: Path, media_type: str, cache: str, etag: Optional[str], if_none_match: Optional[str]
) -> Response:
    """Returns 304 when ``if_none_match`` matches ``etag``, otherwise serves ``path`` with cache + ETag headers."""
    if etag and lidarr_library.etag_matches(if_none_match, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=_image_headers(cache, etag))
    return FileResponse(str(path), media_type=media_type, headers=_image_headers(cache, etag))


def _native_art(
    src: Path, media_type: str, size: Optional[int], if_none_match: Optional[str], version: Optional[str] = None
) -> Response:
    """Serves native artwork. ``size`` 64/250/500 returns a cached JPEG derivative (generated once, off the event loop
    because the routes are sync), with a strong ETag and a body-less 304 on a match; cold 64px requests never block on
    resize and fall back to 250px or the original while scheduling background pre-generation."""
    cache = _art_cache_control(version, art_thumbs.art_version(src))
    wanted = art_thumbs.normalize_size(size)
    thumbs_dir = mediacover_service.base_dir / "mediacover" / "thumbs"
    if wanted == 64:
        existing_64 = art_thumbs.existing_thumb(src, 64, thumbs_dir)
        if existing_64:
            return _serve_file_or_304(existing_64[0], "image/jpeg", cache, existing_64[1], if_none_match)
        art_thumbs.schedule_pregenerate(src, thumbs_dir)
        existing_250 = art_thumbs.existing_thumb(src, 250, thumbs_dir)
        if existing_250:
            return _serve_file_or_304(
                existing_250[0], "image/jpeg", _NATIVE_ART_CACHE, existing_250[1], if_none_match
            )
        return _serve_file_or_304(src, media_type, _NATIVE_ART_CACHE, art_thumbs.original_etag(src), if_none_match)
    if wanted:
        key = art_thumbs.thumb_key(src, wanted)
        if key and lidarr_library.etag_matches(if_none_match, key[1]):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=_image_headers(cache, key[1]))
        made = art_thumbs.ensure_thumb(src, wanted, thumbs_dir, prune=False)
        if made:
            return FileResponse(str(made[0]), media_type="image/jpeg", headers=_image_headers(cache, made[1]))
    return _serve_file_or_304(src, media_type, cache, art_thumbs.original_etag(src), if_none_match)

def _library_sort_key(kind: str, sort_key: Optional[str]) -> str:
    return validate_sort_key(sort_key, paging.sort_keys(kind), paging.default_sort_key(kind))

def _library_filters(kind: str, artist_id: Optional[str], album_id: Optional[str]) -> dict[str, Optional[str]]:
    filters: dict[str, Optional[str]] = {}
    if kind in ("albums", "tracks"):
        filters["artist_id"] = artist_id
    if kind == "tracks":
        filters["album_id"] = album_id
    return filters

def _paged(
    kind: str,
    page: int,
    page_size: int,
    sort_key: Optional[str],
    sort_dir: str,
    q: Optional[str],
    monitored_only: bool,
    artist_id: Optional[str],
    album_id: Optional[str],
    db: Database,
    enrich: Callable[[Database, list[dict[str, Any]]], list[dict[str, Any]]],
    facets: Optional[LibraryFacetFilter] = None,
    has_file: Optional[bool] = None,
    status: Optional[str] = None,
) -> dict[str, Any]:
    key = _library_sort_key(kind, sort_key)
    try:
        rows, total = paging.page_library(
            db,
            kind,
            page,
            page_size,
            key,
            sort_dir,
            q,
            monitored_only,
            _library_filters(kind, artist_id, album_id),
            facets=facets,
            has_file=has_file,
            status=status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "mode": "native",
        "page": page,
        "page_size": page_size,
        "total": total,
        "sort_key": key,
        "sort_dir": sort_dir,
        "records": enrich(db, rows) if rows else [],
    }

def _index(
    kind: str,
    sort_key: Optional[str],
    sort_dir: str,
    q: Optional[str],
    monitored_only: bool,
    artist_id: Optional[str],
    album_id: Optional[str],
    db: Database,
    facets: Optional[LibraryFacetFilter] = None,
    has_file: Optional[bool] = None,
    status: Optional[str] = None,
) -> dict[str, Any]:
    key = _library_sort_key(kind, sort_key)
    try:
        total, groups = paging.index_library(
            db,
            kind,
            key,
            sort_dir,
            q,
            monitored_only,
            _library_filters(kind, artist_id, album_id),
            facets=facets,
            has_file=has_file,
            status=status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"sort_key": key, "sort_dir": sort_dir, "total": total, "groups": groups}


def _lite(
    kind: str,
    sort_key: Optional[str],
    sort_dir: str,
    q: Optional[str],
    monitored_only: bool,
    artist_id: Optional[str],
    album_id: Optional[str],
    db: Database,
    facets: Optional[LibraryFacetFilter] = None,
    has_file: Optional[bool] = None,
    status: Optional[str] = None,
) -> dict[str, Any]:
    key = _library_sort_key(kind, sort_key)
    try:
        total, rows, capped = paging.lite_library(
            db,
            kind,
            key,
            sort_dir,
            q,
            monitored_only,
            _library_filters(kind, artist_id, album_id),
            facets=facets,
            has_file=has_file,
            status=status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"total": total, "capped": capped, "rows": rows}

def facet_query(
    genre: list[str] = Query(default=[]),
    exclude_genre: list[str] = Query(default=[]),
    country: list[str] = Query(default=[]),
    year_from: Optional[int] = Query(default=None, ge=1000, le=3000),
    year_to: Optional[int] = Query(default=None, ge=1000, le=3000),
    album_type: list[str] = Query(default=[]),
    artist_type: list[str] = Query(default=[]),
    members_min: Optional[int] = Query(default=None, ge=1, le=500),
    members_max: Optional[int] = Query(default=None, ge=1, le=500),
    formed_from: Optional[int] = Query(default=None),
    formed_to: Optional[int] = Query(default=None),
    popularity_min: Optional[int] = Query(default=None, ge=0),
    popularity_max: Optional[int] = Query(default=None, ge=0),
    tag: list[int] = Query(default=[]),
    physical_format: list[str] = Query(default=[]),
    source: list[str] = Query(default=[]),
) -> LibraryFacetFilter:
    repeatable_fields = (
        ("genre", genre),
        ("exclude_genre", exclude_genre),
        ("country", country),
        ("album_type", album_type),
        ("artist_type", artist_type),
        ("tag", tag),
        ("physical_format", physical_format),
        ("source", source),
    )
    for name, items in repeatable_fields:
        if len(items) > 20:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"At most 20 {name} parameters allowed",
            )
    try:
        return LibraryFacetFilter(
            genres=tuple(genre),
            exclude_genres=tuple(exclude_genre),
            countries=tuple(country),
            year_from=year_from,
            year_to=year_to,
            album_types=tuple(album_type),
            artist_types=tuple(artist_type),
            members_min=members_min,
            members_max=members_max,
            formed_from=formed_from,
            formed_to=formed_to,
            popularity_min=popularity_min,
            popularity_max=popularity_max,
            tag_ids=tuple(tag),
            physical_formats=tuple(physical_format),
            sources=tuple(source),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )

def _lidarr_paged(
    db: Database,
    kind: str,
    page: int,
    page_size: int,
    sort_key: Optional[str],
    sort_dir: str,
    q: Optional[str],
    monitored_only: bool,
    artist_id: Optional[str],
    client: Optional[LidarrClient],
) -> dict[str, Any]:
    key = _library_sort_key(kind, sort_key)
    lidarr = require_lidarr(client)
    records, total = _lidarr_fetch(
        lambda: lidarr_library.list_page(kind, lidarr, page, page_size, key, sort_dir, q, monitored_only, artist_id),
        "Library",
    )
    if kind == "artists":
        records = _with_discovery_ids(db, records)
    return {
        "mode": "lidarr",
        "page": page,
        "page_size": page_size,
        "total": total,
        "sort_key": key,
        "sort_dir": sort_dir,
        "records": records,
    }

def _lidarr_index(
    kind: str,
    sort_key: Optional[str],
    sort_dir: str,
    q: Optional[str],
    monitored_only: bool,
    artist_id: Optional[str],
    client: Optional[LidarrClient],
) -> dict[str, Any]:
    key = _library_sort_key(kind, sort_key)
    lidarr = require_lidarr(client)
    total, groups = _lidarr_fetch(
        lambda: lidarr_library.list_index(kind, lidarr, key, sort_dir, q, monitored_only, artist_id), "Library"
    )
    return {"mode": "lidarr", "sort_key": key, "sort_dir": sort_dir, "total": total, "groups": groups}

def _lidarr_album_tracks(album_id: Optional[str], client: Optional[LidarrClient]) -> list[lidarr_library.Row]:
    """Tracks of one album from Lidarr; Lidarr has no global track list, so ``album_id`` is required (else 409)."""
    if not album_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=NATIVE_ONLY_DETAIL)
    numeric = lidarr_numeric_id(album_id, "Album")
    lidarr = require_lidarr(client)
    return _lidarr_fetch(lambda: lidarr_library.album_track_rows(lidarr, numeric), "Album")

def _lidarr_tracks_paged(
    page: int,
    page_size: int,
    sort_key: Optional[str],
    sort_dir: str,
    q: Optional[str],
    monitored_only: bool,
    album_id: Optional[str],
    client: Optional[LidarrClient],
) -> dict[str, Any]:
    key = _library_sort_key("tracks", sort_key)
    rows = lidarr_library.filter_rows(_lidarr_album_tracks(album_id, client), q, monitored_only)
    return {
        "mode": "lidarr",
        "page": page,
        "page_size": page_size,
        "total": len(rows),
        "sort_key": key,
        "sort_dir": sort_dir,
        "records": lidarr_library.page_rows("tracks", rows, page, page_size, key, sort_dir),
    }

def _lidarr_tracks_index(
    sort_key: Optional[str], sort_dir: str, album_id: Optional[str], client: Optional[LidarrClient]
) -> dict[str, Any]:
    """No scrubber groups for tracks in Lidarr mode (an album's tracks are a short list)."""
    key = _library_sort_key("tracks", sort_key)
    total = len(_lidarr_album_tracks(album_id, client)) if album_id else 0
    return {"mode": "lidarr", "sort_key": key, "sort_dir": sort_dir, "total": total, "groups": []}

def _with_discovery_ids(db: Database, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Adds ``discovery_id`` (None when unlinked) from the cached ``artist_links`` table; never touches the network."""
    ids = [str(r["id"]) for r in records if r.get("id") is not None]
    try:
        linked = db.get_discovery_ids_for_library_artists(ids)
    except sqlite3.Error as exc:
        logger.warning("Could not read cached artist links: %s", exc)
        linked = {}
    return [{**r, "discovery_id": linked.get(str(r.get("id")))} for r in records]

def _chunked(items: Sequence[Any], chunk_size: int = 500) -> Iterator[Sequence[Any]]:
    """Yields successive chunks of at most chunk_size elements from items."""
    for i in range(0, len(items), chunk_size):
        yield items[i : i + chunk_size]

def _artist_track_counts(db: Database, artist_ids: list[str]) -> dict[str, tuple[int, int, int]]:
    """Per artist: Lidarr-style track count (monitored albums or with a file), total track count, track file count."""
    if not artist_ids:
        return {}
    results: dict[str, tuple[int, int, int]] = {}
    with db.reader() as conn:
        for chunk in _chunked(artist_ids, 500):
            placeholders = ",".join("?" for _ in chunk)
            query = (
                "SELECT t.artist_id, "
                "SUM(CASE WHEN al.monitored = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) "
                "THEN 1 ELSE 0 END), "
                "COUNT(*), "
                "SUM(CASE WHEN EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) THEN 1 ELSE 0 END) "
                "FROM library_tracks t LEFT JOIN library_albums al ON al.id = t.album_id "
                f"WHERE t.artist_id IN ({placeholders}) GROUP BY t.artist_id"
            )
            rows = conn.execute(query, list(chunk)).fetchall()
            for r in rows:
                results[r[0]] = (int(r[1] or 0), int(r[2] or 0), int(r[3] or 0))
    return results


_CUTOFF_COLUMNS: dict[str, str] = {
    "album_id": "t.album_id",
    "artist_id": "t.artist_id",
}


def _cutoff_unmet_counts(
    db: Database, column: Literal["album_id", "artist_id"], ids: list[str]
) -> dict[str, int]:
    """Per-id count of distinct tracks whose library_files row has cutoff_met = 0."""
    col_expr = _CUTOFF_COLUMNS.get(column)
    if col_expr is None:
        raise ValueError(f"Unsupported cutoff count column: {column!r}")
    if not ids:
        return {}
    results: dict[str, int] = {}
    with db.reader() as conn:
        for chunk in _chunked(ids, 500):
            placeholders = ",".join("?" for _ in chunk)
            query = (
                f"SELECT {col_expr}, COUNT(DISTINCT t.id) "
                "FROM library_tracks t "
                "JOIN library_files f ON f.track_id = t.id "
                f"WHERE f.cutoff_met = 0 AND {col_expr} IN ({placeholders}) "
                f"GROUP BY {col_expr}"
            )
            for row in conn.execute(query, list(chunk)).fetchall():
                if row[0] is not None:
                    results[str(row[0])] = int(row[1] or 0)
    return results


def _collecting_missing_counts(
    db: Database, column: Literal["album_id", "artist_id"], ids: list[str]
) -> dict[str, int]:
    """Per-id count of missing monitored tracks on "Getting it myself" albums."""
    return _missing_monitored_counts(db, column, ids, collecting_only=True)


def _missing_monitored_counts(
    db: Database, column: Literal["album_id", "artist_id"], ids: list[str], *, collecting_only: bool = False
) -> dict[str, int]:
    """Per-id count of monitored tracks on monitored albums without a file.

    With ``collecting_only`` only albums marked "Getting it myself" are counted.
    """
    col_expr = _CUTOFF_COLUMNS.get(column)
    if col_expr is None:
        raise ValueError(f"Unsupported missing count column: {column!r}")
    if not ids:
        return {}
    results: dict[str, int] = {}
    collecting_sql = "AND y.collecting_since IS NOT NULL " if collecting_only else ""
    with db.reader() as conn:
        for chunk in _chunked(ids, 500):
            placeholders = ",".join("?" for _ in chunk)
            query = (
                f"SELECT {col_expr}, COUNT(*) "
                "FROM library_tracks t "
                "JOIN library_albums y ON y.id = t.album_id "
                f"WHERE y.monitored = 1 AND t.monitored = 1 AND +t.has_file = 0 {collecting_sql}"
                f"AND {col_expr} IN ({placeholders}) "
                f"GROUP BY {col_expr}"
            )
            for row in conn.execute(query, list(chunk)).fetchall():
                if row[0] is not None:
                    results[str(row[0])] = int(row[1] or 0)
    return results

def _enrich_artists(db: Database, artists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attaches album/track counts and a resolved image URL to library artists."""
    if not artists:
        return []
    artist_ids = [a["id"] for a in artists if a.get("id") is not None]
    album_counts: dict[Any, int] = {}
    owned_album_counts: dict[Any, int] = {}
    if artist_ids:
        with db.reader() as conn:
            for chunk in _chunked(artist_ids, 500):
                placeholders = ",".join("?" for _ in chunk)
                album_cur = conn.execute(
                    f"SELECT artist_id, COUNT(*) FROM library_albums WHERE artist_id IN ({placeholders}) GROUP BY artist_id",
                    list(chunk),
                )
                album_counts.update(dict(album_cur.fetchall()))
                owned_cur = conn.execute(
                    "SELECT t.artist_id, COUNT(DISTINCT t.album_id) FROM library_tracks t "
                    f"WHERE t.has_file = 1 AND t.artist_id IN ({placeholders}) GROUP BY t.artist_id",
                    list(chunk),
                )
                owned_album_counts.update(dict(owned_cur.fetchall()))
    track_counts = _artist_track_counts(db, artist_ids)
    str_artist_ids = [str(aid) for aid in artist_ids]
    cutoff_counts = _cutoff_unmet_counts(db, "artist_id", str_artist_ids)
    missing_counts = _missing_monitored_counts(db, "artist_id", str_artist_ids)
    collecting_counts = _collecting_missing_counts(db, "artist_id", str_artist_ids)
    tag_ids = db.get_artist_tags_map(artist_ids)

    results: list[dict[str, Any]] = []
    for artist in artists:
        a_dict = dict(artist)
        a_dict["tags"] = tag_ids.get(str(artist["id"]), [])
        a_dict["album_count"] = album_counts.get(artist["id"], 0)
        a_dict["owned_album_count"] = owned_album_counts.get(artist["id"], 0)
        tc, ttc, tfc = track_counts.get(artist["id"], (0, 0, 0))
        a_dict["track_count"] = tc
        a_dict["total_track_count"] = ttc
        a_dict["track_file_count"] = tfc
        a_dict["cutoff_unmet_track_count"] = cutoff_counts.get(str(artist["id"]), 0)
        a_dict["missing_track_count"] = missing_counts.get(str(artist["id"]), 0)
        a_dict["collecting_missing_track_count"] = collecting_counts.get(str(artist["id"]), 0)
        a_dict["image_url"] = artist_tile_image_url(a_dict)
        results.append(a_dict)
    return _with_discovery_ids(db, results)

def _unlink_library_file(db: Database, file_row: dict[str, Any]) -> Optional[str]:
    """Disposes of a library file's bytes on an admin's request through the recycle bin (or a permanent delete when that setting is on).

    A file outside the library root or inside a download client's folder is kept; a failure is logged, and a
    recycle/delete lands in item history. Returns None when the bytes are gone (or were already missing), else the
    reason they were kept.
    """
    path = Path(file_row["file_path"])
    try:
        if not os.path.lexists(path):
            return None
        mm = db.get_media_management_settings()
        library_root = _library_root(mm)
        if library_root is None:
            logger.warning("No library root folder is configured; %s was left on disk", path)
            return "No library root folder is configured"
        result = dispose_for_settings(mm, library_root, path, _client_roots(db, mm))
    except OSError as exc:
        logger.warning("Failed to delete file %s from disk: %s", path, exc)
        return "Could not remove the file. See the log for details."
    if result.status == "kept":
        logger.warning("Kept %s on disk: %s", path, result.reason)
        return str(result.reason or "Kept on disk")
    if result.status == "missing":
        return None
    if result.status not in ("recycled", "deleted"):
        return str(result.reason or "Kept on disk")
    if not file_row.get("track_id"):
        return None
    message = f"Moved {path.name} to the recycle bin" if result.status == "recycled" else f"Deleted {path.name} from disk"
    emit(
        db, "file_deleted", track_id=str(file_row["track_id"]), message=message,
        details={
            "path": str(path), "quality": file_row.get("quality_name"), "codec": file_row.get("codec"),
            "recycled_to": str(result.dest) if result.dest else None,
        },
    )
    return None

def _attach_album_at_home(db: Database, albums: list[dict[str, Any]]) -> None:
    """Adds physical_formats, file_sources and file_source_stores to each album dict, using two batched queries."""
    ids = [str(a["id"]) for a in albums if a.get("id") is not None]
    physical = db.get_album_physical(ids)
    sources = db.get_album_file_sources(ids)
    for a in albums:
        key = str(a.get("id"))
        a["physical_formats"] = physical.get(key, [])
        a["file_sources"], a["file_source_stores"] = sources.get(key, ([], []))


def _enrich_albums(db: Database, albums: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attaches the artist name and track count to library albums."""
    if not albums:
        return []
    album_ids = [a["id"] for a in albums if a.get("id") is not None]
    distinct_artist_ids = [aid for aid in {a.get("artist_id") for a in albums} if aid]

    track_counts: dict[Any, int] = {}
    track_file_counts: dict[Any, int] = {}
    artist_names: dict[Any, str] = {}

    with db.reader() as conn:
        if album_ids:
            for chunk in _chunked(album_ids, 500):
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"SELECT album_id, COUNT(*), COALESCE(SUM(CASE WHEN has_file = 1 THEN 1 ELSE 0 END), 0) "
                    f"FROM library_tracks WHERE album_id IN ({placeholders}) GROUP BY album_id",
                    list(chunk),
                )
                for r in cur.fetchall():
                    track_counts[r[0]] = r[1]
                    track_file_counts[r[0]] = r[2] or 0

        if distinct_artist_ids:
            for chunk in _chunked(distinct_artist_ids, 500):
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"SELECT id, name FROM library_artists WHERE id IN ({placeholders})",
                    list(chunk),
                )
                for r in cur.fetchall():
                    val = r[1] if r[1] is not None else "Unknown Artist"
                    artist_names[r[0]] = val
                    artist_names[str(r[0])] = val

    str_album_ids = [str(aid) for aid in album_ids]
    cutoff_counts = _cutoff_unmet_counts(db, "album_id", str_album_ids)
    missing_counts = _missing_monitored_counts(db, "album_id", str_album_ids)
    collecting_counts = _collecting_missing_counts(db, "album_id", str_album_ids)

    results: list[dict[str, Any]] = []
    for album in albums:
        a_dict = dict(album)
        art_id = album.get("artist_id")
        if art_id:
            a_dict["artist_name"] = artist_names.get(art_id, artist_names.get(str(art_id), "Unknown Artist"))
        else:
            a_dict["artist_name"] = "Unknown Artist"
        a_dict["track_count"] = track_counts.get(album["id"], 0)
        a_dict["track_file_count"] = track_file_counts.get(album["id"], 0)
        a_dict["cutoff_unmet_track_count"] = cutoff_counts.get(str(album["id"]), 0)
        a_dict["missing_track_count"] = missing_counts.get(str(album["id"]), 0)
        a_dict["collecting_missing_track_count"] = collecting_counts.get(str(album["id"]), 0)
        a_dict["cover_url"] = album_cover_url(album["id"], a_dict.get("art_version"), a_dict.get("cover_url"))
        results.append(a_dict)
    _attach_album_at_home(db, results)
    return results

def _batch_load_track_enrichment(
    db: Database, tracks: list[dict[str, Any]]
) -> tuple[
    dict[Any, str],
    dict[Any, str],
    dict[str, tuple[Optional[str], Optional[str]]],
    dict[Any, dict[str, Any]],
    set[str],
    dict[str, Optional[str]],
    dict[str, Optional[str]],
]:
    """Batch-loads artist names, album titles/meta, library files and collecting album ids for a page of tracks."""
    distinct_artist_ids = [aid for aid in {t.get("artist_id") for t in tracks} if aid]
    distinct_album_ids = [aid for aid in {t.get("album_id") for t in tracks} if aid]
    track_ids = list(dict.fromkeys(t["id"] for t in tracks if t.get("id") is not None))

    artist_cache: dict[Any, str] = {}
    album_cache: dict[Any, str] = {}
    album_meta: dict[str, tuple[Optional[str], Optional[str]]] = {}
    files_by_track: dict[Any, dict[str, Any]] = {}
    collecting_albums: set[str] = set()
    album_covers: dict[str, Optional[str]] = {}
    artist_genre: dict[str, Optional[str]] = {}

    with db.reader() as conn:
        if distinct_artist_ids:
            for chunk in _chunked(distinct_artist_ids, 500):
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"SELECT id, name, genres FROM library_artists WHERE id IN ({placeholders})",
                    list(chunk),
                )
                for r in cur.fetchall():
                    val = r[1] if r[1] is not None else "Unknown Artist"
                    artist_cache[r[0]] = val
                    artist_cache[str(r[0])] = val
                    cleaned = tag_options.clean_genres(r[2], limit=1)
                    artist_genre[str(r[0])] = cleaned[0] if cleaned else None

        if distinct_album_ids:
            for chunk in _chunked(distinct_album_ids, 500):
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"SELECT id, title, collecting_since, release_date, year, genres, cover_url, art_version "
                    f"FROM library_albums WHERE id IN ({placeholders})",
                    list(chunk),
                )
                for r in cur.fetchall():
                    val = r[1] if r[1] is not None else "Unknown Album"
                    album_cache[r[0]] = val
                    album_cache[str(r[0])] = val
                    if r[2]:
                        collecting_albums.add(str(r[0]))
                    rd = str(r[3] or "")
                    yr = rd[:4] if len(rd) >= 4 and rd[:4].isdigit() else (str(r[4]) if r[4] else None)
                    cleaned = tag_options.clean_genres(r[5], limit=1)
                    album_meta[str(r[0])] = (yr, cleaned[0] if cleaned else None)
                    album_covers[str(r[0])] = album_cover_url(r[0], r[7], r[6])

        if track_ids:
            for chunk in _chunked(track_ids, 500):
                placeholders = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    f"SELECT * FROM library_files WHERE track_id IN ({placeholders}) ORDER BY track_id, rowid",
                    list(chunk),
                )
                for row in cur.fetchall():
                    tid = row["track_id"]
                    str_tid = str(tid)
                    if str_tid not in files_by_track and tid not in files_by_track:
                        mapped = db._map_library_file(row)
                        files_by_track[str_tid] = mapped
                        files_by_track[tid] = mapped

    return artist_cache, album_cache, album_meta, files_by_track, collecting_albums, album_covers, artist_genre


def _enrich_tracks(db: Database, tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attaches artist name, album title, year, genre and the linked library file to library tracks."""
    if not tracks:
        return []

    (
        artist_cache,
        album_cache,
        album_meta,
        files_by_track,
        collecting_albums,
        album_covers,
        artist_genre,
    ) = _batch_load_track_enrichment(db, tracks)
    filed_tracks_cache: dict[str, list[dict[str, Any]]] = {}

    for t in tracks:
        art_id = t.get("artist_id")
        if art_id:
            t["artist_name"] = artist_cache.get(art_id, artist_cache.get(str(art_id), "Unknown Artist"))
        else:
            t["artist_name"] = "Unknown Artist"

        alb_id = t.get("album_id")
        if alb_id:
            t["album_title"] = album_cache.get(alb_id, album_cache.get(str(alb_id), "Unknown Album"))
            t["year"], t["genre"] = album_meta.get(str(alb_id), (None, None))
            t["album_cover_url"] = album_covers.get(str(alb_id))
        else:
            t["album_title"] = "Unknown Album"
            t["year"] = None
            t["genre"] = None
            t["album_cover_url"] = None
        if not t["genre"] and art_id:
            t["genre"] = artist_genre.get(str(art_id))
        t["album_collecting"] = str(alb_id) in collecting_albums if alb_id else False

        tid = t.get("id")
        t["file"] = files_by_track.get(tid, files_by_track.get(str(tid))) if tid is not None else None

        if t["file"] is None and art_id:
            art_id_str = str(art_id)
            if art_id_str not in filed_tracks_cache:
                filed_tracks_cache[art_id_str] = db.list_filed_tracks_for_artist(art_id_str)
            equiv = match_owned_equivalent(
                candidates=filed_tracks_cache[art_id_str],
                title=t.get("title") or "",
                duration_seconds=t.get("duration_seconds"),
                exclude_track_id=t["id"],
            )
            if equiv:
                eq_alb_id = equiv.get("album_id")
                eq_alb_title: Optional[str] = None
                if eq_alb_id:
                    if eq_alb_id not in album_cache and str(eq_alb_id) not in album_cache:
                        alb = db.get_library_album(eq_alb_id)
                        title = alb["title"] if alb else "Unknown Album"
                        album_cache[eq_alb_id] = title
                        album_cache[str(eq_alb_id)] = title
                    eq_alb_title = album_cache.get(eq_alb_id, album_cache.get(str(eq_alb_id)))
                t["owned_elsewhere"] = {
                    "track_id": equiv["id"],
                    "album_id": eq_alb_id,
                    "album_title": eq_alb_title,
                }
    return tracks

def _album_total_discs(db: Database, album_id: str, *extra: Any) -> int:
    """Disc count of an album: the highest disc number in the catalog (or in ``extra`` hints), minimum 1.

    Needed so disc 1 of a multi-disc release is routed to the multi-disc naming format too.
    """
    discs: list[int] = []
    for value in extra:
        try:
            discs.append(int(value))
        except (TypeError, ValueError):
            pass
    for trk in db.list_library_tracks(album_id=album_id, limit=1000):
        try:
            discs.append(int(trk.get("disc_number") or 1))
        except (TypeError, ValueError):
            pass
    return max([1, *discs])


def _album_owned_discs(db: Database, album_id: str, *extra: Any) -> int:
    """Highest disc number among the album's tracks that have a file, plus any extra hints, minimum 1.

    Folder layout follows owned discs rather than catalog releases so single-disc rips of
    multi-disc releases do not create redundant Disc 01 folders, while releases spanning multiple
    owned discs retain Disc NN folders.
    """
    discs: list[int] = [db.max_owned_disc(album_id)]
    for value in extra:
        try:
            if value is not None:
                discs.append(int(value))
        except (TypeError, ValueError):
            pass
    return max([1, *discs])

