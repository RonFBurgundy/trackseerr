"""Interactive Manual Search & Release Browser API routes for TrackSeerr Phase 4."""

import logging
import sqlite3
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import uuid

import requests

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from trackseerr.api.response_models import ApiModel

from trackseerr.acquisition_coordinator import (
    _to_quality_profile,
    _extract_info_hash,
    _record_slskd_dispatch_attempt,
    NoClientAvailable,
    candidate_rank,
    album_duration_for_track,
    pick_release_duration,
    resolve_duration,
    SearchContext,
    acquisition_coordinator,
    supports_partial_download,
)
from trackseerr import delay_gate
from trackseerr.api.dependencies import actor_id, get_db, require_admin, require_core_tier
from trackseerr.api.schemas.acquisition import (
    BlocklistEntry,
    BlocklistRemovedResponse,
    GrabResponse,
    PendingDeletedResponse,
    PendingGrabResponse,
    SearchResponse,
)
from trackseerr.item_history import TRIGGER_MANUAL, TRIGGER_SYSTEM, TRIGGER_UPGRADE, GrabTrigger, _iso
from trackseerr.library_manager import MODE_NATIVE, ModeChanged, work_guard
from trackseerr.redaction import redact_text, safe_exc
from trackseerr.clients.acquisition import get_acquisition_driver
from trackseerr.clients.acquisition.base import AcquisitionUnavailableError, PeerUnavailableError
from trackseerr.seed_rules import apply_seed_rules_at_grab
from trackseerr.models import (
    AcquisitionSearchResult,
    ActiveDownload,
    DownloadStatus,
    QualityProfile,
    RequestStatus,
)
from trackseerr.decision_engine import candidate_context, evaluate_prepared, prepare_profile
from trackseerr.quality import evaluate_release, parse_release_title
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

router = APIRouter()


def _strip_api_key(url: Optional[str]) -> Optional[str]:
    """Remove every query parameter whose name lowercased is apikey or api_key."""
    if not url:
        return url
    parts = urlsplit(url)
    if not parts.query:
        return url
    q_pairs = parse_qsl(parts.query, keep_blank_values=True)
    filtered = [(k, v) for k, v in q_pairs if k.lower() not in ("apikey", "api_key")]
    if len(filtered) == len(q_pairs):
        return url
    new_query = urlencode(filtered)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def _restore_api_key(url: Optional[str], indexer: Optional[dict[str, Any]]) -> Optional[str]:
    """Re-add indexer apikey to url if url matches indexer host and has no apikey parameter."""
    if not url or not indexer:
        return url
    api_key = indexer.get("api_key") if isinstance(indexer, dict) else getattr(indexer, "api_key", None)
    if not api_key:
        return url
    host_url = indexer.get("host_url") if isinstance(indexer, dict) else getattr(indexer, "host_url", None)
    if not host_url:
        return url
    parts = urlsplit(url)
    idx_parts = urlsplit(host_url)
    if not parts.netloc or not idx_parts.netloc:
        return url
    if parts.scheme.lower() != idx_parts.scheme.lower() or parts.netloc.lower() != idx_parts.netloc.lower():
        return url
    q_pairs = parse_qsl(parts.query, keep_blank_values=True)
    if any(k.lower() in ("apikey", "api_key") for k, _ in q_pairs):
        return url
    q_pairs.append(("apikey", str(api_key)))
    new_query = urlencode(q_pairs)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


class InteractiveReleaseItem(BaseModel):
    """Candidate release item enriched with quality evaluation, scoring, and source metadata."""

    id: str
    title: str
    indexer_name: str
    indexer_priority: Optional[int] = None
    protocol: str  # "torrent", "usenet", "p2p"
    size_bytes: int
    seeders: Optional[int] = None
    publish_date: Optional[str] = None
    download_url: Optional[str] = None
    magnet_url: Optional[str] = None
    parsed_quality: str
    source: Optional[str] = None
    tags: list[str] = []
    is_acceptable: bool
    score: int
    meets_cutoff: bool
    rejection_reasons: list[str] = []
    format_score: int = 0
    breakdown: Optional[dict[str, Any]] = None
    extra: dict[str, Any] = {}
    blocklist: Optional[dict[str, Any]] = None
    in_queue: bool = False
    pending_until: Optional[str] = None


class InteractiveSearchQuery(BaseModel):
    """Payload for manual multi-indexer search."""

    artist: str
    title: Optional[str] = None
    album: Optional[str] = None
    item_type: str = "track"
    quality_profile_id: Optional[str] = None
    album_id: Optional[str] = None
    track_id: Optional[str] = None


class ManualGrabPayload(BaseModel):
    """Payload to force-grab a specific release candidate to a download client."""

    release: InteractiveReleaseItem
    client_id: Optional[str] = None
    artist: str
    title: str
    album: Optional[str] = None
    item_type: str = "track"
    request_id: Optional[str] = None
    album_id: Optional[str] = None
    track_id: Optional[str] = None


def _artist_profile_id_for(db: Database, query: InteractiveSearchQuery) -> Optional[str]:
    """The quality profile id of the artist owning the queried album/track, if any (missing rows fall through)."""
    artist_id: Optional[str] = None
    try:
        if query.album_id:
            album = db.get_library_album(query.album_id)
            artist_id = album.get("artist_id") if album else None
        if not artist_id and query.track_id:
            track = db.get_library_track(query.track_id)
            if track:
                artist_id = track.get("artist_id")
                if not artist_id and track.get("album_id"):
                    album = db.get_library_album(track["album_id"])
                    artist_id = album.get("artist_id") if album else None
        artist = db.get_library_artist(str(artist_id)) if artist_id else None
    except sqlite3.Error as e:
        logger.warning("Could not resolve the artist profile for manual search: %s", redact_text(str(e)))
        return None
    return str(artist["quality_profile_id"]) if artist and artist.get("quality_profile_id") else None


def _resolve_search_profile(db: Database, query: InteractiveSearchQuery) -> dict[str, Any]:
    """Explicit ``quality_profile_id`` -> the item's artist profile -> the default profile (400 if none resolves)."""
    for profile_id in (query.quality_profile_id, _artist_profile_id_for(db, query)):
        if not profile_id:
            continue
        try:
            found = db.get_quality_profile(profile_id)
        except sqlite3.Error as e:
            logger.warning(
                "Error retrieving quality profile '%s': %s; falling back", profile_id, redact_text(str(e))
            )
            continue
        if found:
            return found
    try:
        default = db.get_default_quality_profile()
    except Exception as e:
        logger.error("Failed to retrieve default quality profile: %s", redact_text(str(e)))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No valid quality profile configured: {redact_text(str(e))}",
        )
    if not default:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No valid quality profile configured")
    return default


def _blocklist_reason(entry: dict[str, Any]) -> str:
    """``Blocklisted: <reason> (<YYYY-MM-DD>)`` with missing parts omitted."""
    text = "Blocklisted"
    if entry.get("reason"):
        text += f": {entry['reason']}"
    if entry.get("created_at"):
        text += f" ({str(entry['created_at'])[:10]})"
    return text


def _release_flags(db: Database, r: AcquisitionSearchResult) -> tuple[bool, Optional[str]]:
    """(already in the download queue, delay-profile hold ``release_at`` or None) for a candidate."""
    try:
        if r.extra and "file_indices" in r.extra:
            info_hash = _extract_info_hash(r)
            if info_hash:
                target_indices = set(r.extra["file_indices"])
                unfinished = db.list_unfinished_downloads_by_hash(info_hash)
                in_queue = any(
                    any(
                        isinstance(f, dict) and f.get("file_index") in target_indices
                        for f in (row.get("selected_files") or [])
                    )
                    for row in unfinished
                )
            else:
                in_queue = db.find_active_download_by_release(r.title, None) is not None
        else:
            in_queue = db.find_active_download_by_release(r.title, _extract_info_hash(r)) is not None
        pending = db.find_pending_release(r.title)
    except sqlite3.Error as e:
        logger.warning("Could not look up queue/pending state for '%s': %s", r.title, redact_text(str(e)))
        return False, None
    return in_queue, (str(pending["release_at"]) if pending and pending.get("release_at") else None)


def _last_search(db: Database, query: "InteractiveSearchQuery") -> Optional[dict[str, str]]:
    """The newest ``searched`` item event for the track, else the album."""
    try:
        for entity, entity_id in (("track", query.track_id), ("album", query.album_id)):
            if not entity_id:
                continue
            row = db.latest_item_event(entity, entity_id, "searched")  # type: ignore[arg-type]
            if row:
                return {"at": _iso(row.get("created_at")) or "", "message": str(row.get("message") or "Searched for a release")}
    except sqlite3.Error as e:
        logger.warning("Could not read the last search event: %s", redact_text(str(e)))
    return None


def _manual_search_fallbacks(
    artist: str,
    title: Optional[str],
    album: Optional[str],
    db: Database,
    candidates: list[AcquisitionSearchResult],
    indexer_errors: list[dict[str, str]],
    context: SearchContext,
) -> list[AcquisitionSearchResult]:
    """Runs fallback manual searches (album-only search and Soulseek banned-word workaround) and dedupes."""
    combined = list(candidates)

    # If clean_title and clean_album are both set and clean_album.casefold() != clean_title.casefold():
    # run a second acquisition_coordinator.search_all_indexers with title=None, album=clean_album
    if title and album and album.casefold() != title.casefold():
        try:
            album_results = acquisition_coordinator.search_all_indexers(
                artist=artist,
                title=None,
                album=album,
                db=db,
                include_blocklisted=True,
                errors=indexer_errors,
                context=context,
            )
            combined.extend(album_results)
        except Exception as e:
            logger.error(
                "Failed searching indexers for '%s' (album '%s'): %s",
                artist,
                album,
                redact_text(str(e)),
            )

    # If no candidate so far has protocol == "slskd": append _banned_term_tier results
    if not any(r.protocol == "slskd" for r in combined):
        try:
            banned_results = acquisition_coordinator._banned_term_tier(
                artist,
                title,
                album,
                db,
                context,
                start_rung=2,
                include_blocklisted=True,
            )
            combined.extend(banned_results)
        except Exception as e:
            logger.error(
                "Failed Soulseek banned-term search for '%s' ('%s' / '%s'): %s",
                artist,
                title,
                album,
                redact_text(str(e)),
            )

    # De-duplicate the combined list by download_id (keep first occurrence)
    seen: set[str] = set()
    deduped: list[AcquisitionSearchResult] = []
    for r in combined:
        if r.download_id not in seen:
            seen.add(r.download_id)
            deduped.append(r)
    return deduped


def _build_release_item(
    r: AcquisitionSearchResult,
    eval_res: Any,
    parsed: Any,
    in_queue: bool = False,
    pending_until: Optional[str] = None,
) -> InteractiveReleaseItem:
    """Shapes one evaluated candidate: blocklisted releases are rejected with the blocklist reason and date,
    releases already downloading are rejected as such, and delay-profile holds carry ``pending_until``."""
    proto = str(r.protocol or "torrent").lower()
    if proto in ("slskd", "soulseek"):
        proto = "p2p"
    extra_data = dict(r.extra or {})
    for k, v in list(extra_data.items()):
        if isinstance(v, str) and v.startswith("http"):
            extra_data[k] = _strip_api_key(v)
    indexer_name = extra_data.get("indexer_name") or r.source or ("slskd" if proto == "p2p" else "Indexer")
    pub_date = extra_data.get("publish_date") or extra_data.get("pub_date") or extra_data.get("pubDate")
    reasons = list(eval_res.rejection_reasons)
    acceptable = eval_res.is_acceptable
    if extra_data.get("blocklisted"):
        acceptable = False
        reasons = [_blocklist_reason(extra_data.get("blocklist") or {}), *reasons]
    if pending_until:
        reasons = [f"Held by delay profile until {pending_until}", *reasons]
    if in_queue:
        acceptable = False
        reasons = ["Already downloading", *reasons]
    return InteractiveReleaseItem(
        id=str(r.download_id or f"rel-{uuid.uuid4().hex[:12]}"),
        title=r.title,
        indexer_name=indexer_name,
        indexer_priority=extra_data.get("indexer_priority") if isinstance(extra_data.get("indexer_priority"), int) else None,
        protocol=proto,
        size_bytes=int(r.size_bytes or 0),
        seeders=r.seeders,
        publish_date=str(pub_date) if pub_date is not None else None,
        download_url=_strip_api_key(r.download_url),
        magnet_url=r.magnet_url,
        parsed_quality=eval_res.parsed_quality,
        source=parsed.source or r.source,
        tags=list(parsed.tags),
        is_acceptable=acceptable,
        score=eval_res.score,
        meets_cutoff=eval_res.meets_cutoff,
        rejection_reasons=reasons,
        format_score=eval_res.format_score,
        breakdown=eval_res.breakdown.to_dict() if eval_res.breakdown else None,
        extra=extra_data,
        blocklist=extra_data.get("blocklist") if extra_data.get("blocklisted") else None,
        in_queue=in_queue,
        pending_until=pending_until,
    )


@router.post("/search", response_model=SearchResponse, response_model_exclude_unset=True, summary="Interactive multi-indexer search with quality evaluation")
def search_releases(
    query: InteractiveSearchQuery,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Queries all configured Torznab, Newznab, and slskd indexers.

    Parses each candidate release and evaluates it against the active or requested
    Quality Profile, returning ranked and scored results with acceptance flags.
    """
    clean_artist = query.artist.strip()
    clean_title = query.title.strip() if query.title else None
    clean_album = query.album.strip() if query.album else None

    # 1. Retrieve Quality Profile (explicit id -> the item's artist profile -> default)
    profile: QualityProfile = _to_quality_profile(_resolve_search_profile(db, query))

    # 2. Query all enabled indexers and slskd clients
    indexer_errors: list[dict[str, str]] = []
    context = SearchContext(trigger_kind=TRIGGER_MANUAL, track_id=query.track_id, album_id=query.album_id)
    try:
        candidates = acquisition_coordinator.search_all_indexers(
            artist=clean_artist,
            title=clean_title,
            album=clean_album,
            db=db,
            include_blocklisted=True,
            errors=indexer_errors,
            context=context,
        )
    except Exception as e:
        logger.error(
            "Failed searching indexers for '%s' ('%s' / '%s'): %s",
            clean_artist,
            clean_title,
            clean_album,
            redact_text(str(e)),
        )
        candidates = []

    candidates = _manual_search_fallbacks(
        artist=clean_artist,
        title=clean_title,
        album=clean_album,
        db=db,
        candidates=candidates,
        indexer_errors=indexer_errors,
        context=context,
    )

    # 3. Parse and evaluate each candidate release
    prepared = prepare_profile(profile)
    duration = resolve_duration(db, query.album_id, query.track_id, query.item_type)
    album_duration = (
        album_duration_for_track(db, query.album_id, query.track_id)
        if query.item_type == "track"
        else None
    )
    artist_tags = delay_gate.artist_tags(db, clean_artist)
    delay_profile = delay_gate.resolve_delay_profile(db, clean_artist, tags=artist_tags)
    preferred_protocol = delay_profile.get("preferred_protocol")
    results: list[InteractiveReleaseItem] = []
    ranks: dict[int, tuple[Any, ...]] = {}
    for r in candidates:
        try:
            parsed = parse_release_title(r.title)
            eval_res = evaluate_prepared(
                parsed,
                prepared,
                r.size_bytes if r.size_bytes > 0 else None,
                duration=pick_release_duration(r.title, clean_title, duration, album_duration)
                if query.item_type == "track"
                else duration,
                artist_tags=artist_tags,
                **candidate_context(r),
            )

            in_queue, pending_until = _release_flags(db, r)
            release_item = _build_release_item(r, eval_res, parsed, in_queue, pending_until)
            results.append(release_item)
            ranks[id(release_item)] = candidate_rank(r, eval_res, preferred_protocol)
        except Exception as e:
            logger.warning("Error evaluating release '%s': %s", r.title, e)

    # 4. Sort: acceptable releases first, then the engine's full rank_key (quality tier > format score > kbps distance
    # > protocol preference of the applicable delay profile > seeders).
    results.sort(key=lambda item: (item.is_acceptable, ranks[id(item)]), reverse=True)

    return {
        "query": query.model_dump(),
        "profile_name": profile.name,
        "results": [item.model_dump() for item in results],
        "count": len(results),
        "indexer_errors": indexer_errors,
        "last_search": _last_search(db, query),
    }


@router.post(
    "/grab",
    response_model=GrabResponse,
    response_model_exclude_unset=True,
    summary="Force-enqueue a chosen candidate release to a download client",
    dependencies=[Depends(require_core_tier)],
)
def grab_release(
    payload: ManualGrabPayload,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Native-mode only (409 while Lidarr manages the library); the grab runs under the library-manager guard."""
    try:
        with work_guard(db, MODE_NATIVE):
            return _grab_release(payload, db, _admin)
    except ModeChanged as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Library manager is set to Lidarr; native grabs are disabled.",
        ) from exc


def _record_manual_peer_unavailable(
    db: Database,
    username: str,
    protocol: Optional[str],
    client: Optional[dict[str, Any]],
) -> None:
    """Records a configured-ladder strike and failed dispatch attempt for an offline Soulseek peer."""
    from trackseerr.acquisition_worker import _slskd_strike_policy

    client_cfg = client
    if client_cfg is None:
        try:
            client_cfg = acquisition_coordinator.find_client_for_protocol(protocol or "slskd", db)
        except sqlite3.Error as cfg_err:
            logger.warning("Could not read slskd client config for strike policy: %s", cfg_err)
            client_cfg = None
    policy = _slskd_strike_policy(client_cfg)
    try:
        db.record_slskd_user_strike(
            username,
            "Peer offline",
            cooldowns_minutes=policy["cooldowns_minutes"],
            window_days=policy["window_days"],
        )
    except sqlite3.Error as db_err:
        logger.warning("Could not record slskd peer offline for %s: %s", username, db_err)
    try:
        db.record_slskd_attempt(username)
    except sqlite3.Error as stat_err:
        logger.warning("Could not record slskd attempt for %s: %s", username, stat_err)


def _dispatch_manual_grab(
    search_result: AcquisitionSearchResult,
    client: Optional[dict[str, Any]],
    db: Database,
    title: str,
) -> tuple[dict[str, Any], Any, str]:
    """Validates and dispatches manual grab to client driver."""
    if search_result.extra and search_result.extra.get("file_indices") and client is not None:
        if not supports_partial_download(client):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This download client can't download part of a torrent",
            )
    try:
        if client is not None:
            client_driver = get_acquisition_driver(client)
            download_hash = client_driver.download(search_result)
            return client, client_driver, download_hash
        client_res, download_hash = acquisition_coordinator.dispatch_with_failover(
            db, search_result, get_acquisition_driver
        )
        return client_res, get_acquisition_driver(client_res), download_hash
    except PeerUnavailableError as e:
        if e.username:
            _record_manual_peer_unavailable(db, e.username, search_result.protocol, client)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Soulseek user {e.username or 'unknown'} is offline right now — pick another result",
        )
    except AcquisitionUnavailableError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except NoClientAvailable:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No download client configured or available for protocol",
        )
    except ValueError as e:
        logger.error("Validation error dispatching download for '%s': %s", title, redact_text(str(e)))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Download dispatch failed: {redact_text(str(e))}")
    except Exception as e:
        logger.error("Failed dispatching download for '%s': %s", title, redact_text(str(e)))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Download client error: {redact_text(str(e))}")


_WHOLE_TORRENT_CLIENT_WARNING = (
    "This download client can't download single files, so the whole torrent will download. "
    "Only the song is imported."
)
_WHOLE_TORRENT_MATCH_WARNING = (
    "Couldn't find the song's file in this torrent, so the whole torrent will download. "
    "Only the song is imported."
)


def _maybe_select_track_file(
    db: Database,
    search_result: AcquisitionSearchResult,
    payload: ManualGrabPayload,
    client: Optional[dict[str, Any]],
) -> Optional[str]:
    """Narrow a single-track torrent manual grab to the matching file when possible."""
    if payload.item_type != "track" or search_result.protocol != "torrent":
        return None
    if search_result.extra and search_result.extra.get("file_indices"):
        return None
    if client is not None and not supports_partial_download(client):
        return _WHOLE_TORRENT_CLIENT_WARNING
    try:
        acquisition_coordinator._choose_track_file(
            db,
            search_result,
            payload.item_type,
            payload.artist,
            payload.request_id,
            payload.track_id,
        )
    except (requests.RequestException, ValueError, sqlite3.Error) as exc:
        logger.warning(
            "Track file selection failed for '%s'; falling back to whole torrent: %s",
            payload.release.title,
            safe_exc(exc),
        )
        return _WHOLE_TORRENT_MATCH_WARNING
    extra = search_result.extra if isinstance(search_result.extra, dict) else {}
    if extra.get("file_indices"):
        return None
    if extra.get("track_file_selection") in ("no_match", "ambiguous", "unavailable"):
        return _WHOLE_TORRENT_MATCH_WARNING
    return None


def _grab_release(payload: ManualGrabPayload, db: Database, admin: dict[str, Any]) -> dict[str, Any]:
    """Force-enqueues a manually selected candidate release to the target download client.

    Creates an active download tracking record in the activity queue and transitions
    associated requests to 'processing'.
    """
    # 1. An explicit client targets exactly that client (no failover); otherwise the best client for the protocol
    client: Optional[dict[str, Any]] = None
    if payload.client_id:
        try:
            client = db.get_download_client(payload.client_id)
        except Exception as e:
            logger.warning("Failed to fetch download client '%s': %s", payload.client_id, e)

    indexer: Optional[dict[str, Any]] = None
    extra = payload.release.extra or {}
    if extra.get("indexer_id"):
        try:
            indexer = db.get_indexer(str(extra["indexer_id"]))
        except sqlite3.Error as exc:
            logger.warning("Failed to fetch indexer '%s': %s", extra["indexer_id"], safe_exc(exc))
            indexer = None

    download_url = _restore_api_key(payload.release.download_url, indexer)

    # 2. Reconstruct canonical AcquisitionSearchResult
    search_result = AcquisitionSearchResult(
        download_id=payload.release.id,
        title=payload.release.title,
        artist=payload.artist,
        album=payload.album,
        item_type=payload.item_type,
        size_bytes=payload.release.size_bytes,
        format=None,
        quality_str=payload.release.parsed_quality,
        seeders=payload.release.seeders,
        download_url=download_url,
        magnet_url=payload.release.magnet_url,
        source=payload.release.source or payload.release.indexer_name,
        extra=payload.release.extra or {},
        protocol=payload.release.protocol,
    )

    # 2b. Narrow single-track torrent grabs to the matching file
    warning = _maybe_select_track_file(db, search_result, payload, client)

    # 3. Dispatch download to client driver
    client, client_driver, download_hash = _dispatch_manual_grab(
        search_result, client, db, payload.release.title
    )
    _record_slskd_dispatch_attempt(db, search_result, client, download_hash)

    # 4. Insert active download record
    download_id = f"dl-{uuid.uuid4().hex[:12]}"
    selected_files_list = None
    if search_result.extra and search_result.extra.get("file_indices"):
        indices = search_result.extra.get("file_indices") or []
        paths = search_result.extra.get("file_paths") or []
        selected_files_list = [
            {"file_index": idx, "path": path}
            for idx, path in zip(indices, paths)
        ]

    active_dl = ActiveDownload(
        id=download_id,
        request_id=payload.request_id,
        client_id=str(client["id"]),
        download_hash=download_hash,
        title=payload.release.title,
        artist=payload.artist,
        item_type=payload.item_type,
        status=DownloadStatus.QUEUED.value,
        progress=0.0,
        size_bytes=payload.release.size_bytes,
        source_path=None,
        target_path=None,
        track_id=payload.track_id,
        album_id=payload.album_id,
        selected_files=selected_files_list,
    )
    try:
        db.create_active_download(active_dl)
        apply_seed_rules_at_grab(
            db, client_driver, download_id, download_hash, payload.release.title,
            payload.release.protocol, search_result.extra,
        )
        db.record_download_grab(
            download_id,
            indexer=payload.release.indexer_name,
            quality=payload.release.parsed_quality,
            protocol=payload.release.protocol,
            trigger=GrabTrigger(
                TRIGGER_MANUAL,
                ref=payload.request_id,
                label="Interactive search",
                actor_user_id=actor_id(admin),
            ),
        )
    except Exception as e:
        logger.error("Failed to record active download '%s': %s", download_id, e)

    # 5. Transition linked music request if present
    if payload.request_id:
        try:
            db.update_request_status(payload.request_id, RequestStatus.PROCESSING)
        except Exception as e:
            logger.warning(
                "Failed to update request '%s' to processing: %s",
                payload.request_id,
                redact_text(str(e)),
            )

    # A manual grab bypasses delay profiles and supersedes anything parked for the same item (by request, album or
    # track id, or by name when the parked row has no ids).
    try:
        db.clear_pending_for_item(payload.request_id, payload.album_id, payload.track_id)
        if payload.album_id and not payload.track_id:
            db.clear_track_pending_for_album(payload.album_id)
        parked = db.get_pending_release_by_key(
            delay_gate.item_key(None, None, None, payload.artist, payload.title, payload.album)
        )
        if parked:
            db.delete_pending_release(parked["id"])
    except sqlite3.Error as e:
        logger.warning("Failed to clear pending release for '%s': %s", payload.title, type(e).__name__)

    client_name = client.get("name", "download client")
    logger.info(
        "Admin manual grab succeeded: '%s' via %s (download_id=%s)",
        payload.release.title,
        client_name,
        download_id,
    )

    result: dict[str, Any] = {
        "success": True,
        "download_id": download_id,
        "client": client_name,
        "message": f"Successfully enqueued '{payload.release.title}'",
    }
    if warning is not None:
        result["warning"] = warning
    return result


class PendingReleaseResponse(ApiModel):
    id: int
    title: str
    album_id: Optional[str] = None
    artist_name: str
    protocol: str
    quality: Optional[str] = None
    format_score: int = 0
    added_at: str
    release_at: str
    reason: str


def _pending_view(row: dict[str, Any]) -> dict[str, Any]:
    return {k: row.get(k) for k in PendingReleaseResponse.model_fields}


@router.get(
    "/pending",
    response_model=list[PendingReleaseResponse],
    summary="List releases held by a delay profile",
    dependencies=[Depends(require_core_tier)],
)
def list_pending(
    db: Database = Depends(get_db), _admin: dict[str, Any] = Depends(require_admin)
) -> list[dict[str, Any]]:
    return [_pending_view(r) for r in db.list_pending_releases()]


@router.delete(
    "/pending/{pending_id}", response_model=PendingDeletedResponse, response_model_exclude_unset=True, summary="Drop a pending release", dependencies=[Depends(require_core_tier)]
)
def drop_pending(
    pending_id: int, db: Database = Depends(get_db), _admin: dict[str, Any] = Depends(require_admin)
) -> dict[str, Any]:
    if not db.delete_pending_release(pending_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pending release not found")
    return {"status": "deleted", "id": pending_id}


@router.post(
    "/pending/{pending_id}/grab",
    response_model=PendingGrabResponse,
    response_model_exclude_unset=True,
    summary="Grab a pending release now, skipping its delay",
    dependencies=[Depends(require_core_tier)],
)
def grab_pending_now(
    pending_id: int, db: Database = Depends(get_db), admin: dict[str, Any] = Depends(require_admin)
) -> dict[str, Any]:
    from trackseerr.pending_worker import grab_pending  # local: pending_worker imports the coordinator

    row = db.get_pending_release(pending_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pending release not found")
    try:
        payload_data = row.get("payload") or {}
        stored_trigger = GrabTrigger.from_dict(payload_data.get("trigger"))
        if stored_trigger is not None:
            trigger = GrabTrigger(
                kind=stored_trigger.kind,
                ref=stored_trigger.ref,
                label=stored_trigger.label,
                actor_user_id=stored_trigger.actor_user_id or actor_id(admin),
            )
        else:
            kind = TRIGGER_UPGRADE if payload_data.get("upgrade_floor") is not None else TRIGGER_SYSTEM
            trigger = GrabTrigger(
                kind=kind,
                label=str(admin.get("username") or "") or None,
                actor_user_id=actor_id(admin),
            )
        result = grab_pending(db, row, count_failure=False, trigger_override=trigger, delay_override=True)
    except ModeChanged as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Library manager is set to Lidarr; native grabs are disabled.",
        ) from exc
    except sqlite3.Error as exc:
        logger.error("Grabbing pending release %s failed: %s", pending_id, exc)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Could not record the download") from exc
    if result.get("claimed_elsewhere"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Pending release was already grabbed or removed")
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=redact_text(str(result.get("message") or "Grab failed")),
        )
    return {"success": True, "id": pending_id, "download_id": result.get("download_id"), "release": result.get("release")}


@router.get("/blocklist", response_model=list[BlocklistEntry], response_model_exclude_unset=True, summary="List blocklisted releases")
def list_blocklist(
    limit: int = 100,
    offset: int = 0,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> list[dict[str, Any]]:
    """Returns list of blocklisted downloads/releases (admin required)."""
    return db.list_blocklist(limit=limit, offset=offset)


@router.delete("/blocklist/{blocklist_id}", response_model=BlocklistRemovedResponse, response_model_exclude_unset=True, summary="Remove entry from blocklist")
def remove_from_blocklist(
    blocklist_id: str,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Removes an item from the download blocklist by ID (admin required)."""
    success = db.remove_from_blocklist(blocklist_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Blocklist item '{blocklist_id}' not found",
        )
    return {"success": True, "message": f"Blocklist item '{blocklist_id}' removed"}

