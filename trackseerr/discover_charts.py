"""Global ListenBrainz 'this week' chart rows for the Discover feed, cached and warmed in the background."""

import logging
import threading
import time
from typing import Any, Optional

import requests

from trackseerr import for_me, listenbrainz_auth
from trackseerr.artist_photos import artist_photo
from trackseerr.similar_artists import artist_picture
from trackseerr.clients.discovery import DiscoveryUpstreamError
from trackseerr.clients.import_lists.base import ImportListError, get_json
from trackseerr.clients.import_lists.listenbrainz import API_URL
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 6 * 3600
SITEWIDE_COUNT = 100
_CAA_BASE_URL = "https://coverartarchive.org/release"

ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("lb_recordings", "Top songs on ListenBrainz", "tracks", "recordings"),
    ("lb_release_groups", "Top albums on ListenBrainz", "albums", "release_groups"),
    ("lb_artists", "Top artists on ListenBrainz", "artists", "artists"),
)

_KIND_ENDPOINTS: dict[str, tuple[str, str]] = {
    "recordings": ("recordings", "recordings"),
    "release_groups": ("release-groups", "release_groups"),
    "artists": ("artists", "artists"),
}

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_building = False


def _discovery_db(discovery: Any) -> Any:
    return getattr(getattr(discovery, "_store", None), "db", None)


def fetch_sitewide(kind: str, db: Any = None) -> list[dict[str, Any]]:
    """Fetch ListenBrainz sitewide weekly stats for ``recordings``, ``release_groups``, or ``artists``."""
    endpoint = _KIND_ENDPOINTS.get(kind)
    if endpoint is None:
        raise ValueError(f"Unsupported ListenBrainz sitewide kind: {kind!r}")
    if listenbrainz_auth.cooling_down():
        return []
    path_segment, payload_key = endpoint
    url = f"{API_URL}/stats/sitewide/{path_segment}"
    headers = listenbrainz_auth.service_headers(db) if db is not None else {}
    try:
        data = get_json(url, params={"range": "week", "count": SITEWIDE_COUNT}, headers=headers)
    except ImportListError as exc:
        listenbrainz_auth.note_failure(exc.status)
        logger.warning("ListenBrainz sitewide %s fetch failed: %s", kind, exc)
        return []
    if not isinstance(data, dict):
        return []
    payload = data.get("payload")
    if not isinstance(payload, dict):
        return []
    items = payload.get(payload_key)
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _resolve_recording(discovery: Any, entry: dict[str, Any], row_key: str) -> Optional[dict[str, Any]]:
    artist = str(entry.get("artist_name") or "").strip()
    title = str(entry.get("track_name") or "").strip()
    if not artist or not title:
        return None
    album = str(entry.get("release_name") or "").strip() or None
    item = for_me.resolve_track_item(discovery, artist, title, album, "listenbrainz", row_key)
    if not item.get("cover_url"):
        caa_release_mbid = str(entry.get("caa_release_mbid") or "").strip()
        if caa_release_mbid:
            item = {**item, "cover_url": f"{_CAA_BASE_URL}/{caa_release_mbid}/front-250"}
    return item


def _resolve_release_group(discovery: Any, entry: dict[str, Any]) -> Optional[dict[str, Any]]:
    artist = str(entry.get("artist_name") or "").strip()
    title = str(entry.get("release_group_name") or "").strip()
    if not artist or not title:
        return None
    mbid = str(entry.get("release_group_mbid") or "").strip()
    caa_release_mbid = str(entry.get("caa_release_mbid") or "").strip()
    item_id = (
        f"listenbrainz:rg:{mbid}"
        if mbid
        else f"listenbrainz:rg:{clean_library_name(artist)}:{clean_library_name(title)}"
    )
    card: dict[str, Any] = {
        "id": item_id,
        "item_type": "album",
        "title": title,
        "artist": artist,
    }
    if caa_release_mbid:
        card["cover_url"] = f"{_CAA_BASE_URL}/{caa_release_mbid}/front-250"
    matched = for_me.resolve_album_discovery(discovery, artist, title)
    if matched is not None:
        discovery_id = str(matched["id"])
        card["album_discovery_id"] = discovery_id
        card["id"] = discovery_id
        cover_url = matched.get("cover_url")
        if isinstance(cover_url, str) and cover_url.strip():
            card["cover_url"] = cover_url.strip()
    return card


def _resolve_artist(discovery: Any, entry: dict[str, Any]) -> Optional[dict[str, Any]]:
    name = str(entry.get("artist_name") or "").strip()
    if not name:
        return None
    mbid = str(entry.get("artist_mbid") or "").strip()
    if mbid:
        db = _discovery_db(discovery)
        picture = (
            artist_photo(db, mbid, allow_network=False) or artist_picture(db, discovery, name, mbid)
            if db is not None
            else None
        )
        return for_me._artist_card(f"musicbrainz:artist:{mbid}", name, picture)
    try:
        found = discovery.search_artist(name)
    except (requests.RequestException, ValueError, DiscoveryUpstreamError) as exc:
        logger.warning("ListenBrainz artist Deezer search failed for '%s': %s", name, exc)
        return None
    if not isinstance(found, dict) or not found.get("id"):
        return None
    picture = found.get("picture") or found.get("cover_url") or found.get("image_url") or found.get("image")
    return for_me._artist_card(str(found["id"]), found.get("name") or name, picture)


def _build_row_items(discovery: Any, row_key: str, lb_kind: str) -> list[dict[str, Any]]:
    raw = fetch_sitewide(lb_kind, db=_discovery_db(discovery))
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    artist_counts: dict[str, int] = {}
    cap_per_artist = lb_kind in ("recordings", "release_groups")
    for entry in raw:
        if lb_kind == "recordings":
            card = _resolve_recording(discovery, entry, row_key)
        elif lb_kind == "release_groups":
            card = _resolve_release_group(discovery, entry)
        else:
            card = _resolve_artist(discovery, entry)
        if card is None:
            continue
        item_id = str(card.get("id") or "")
        if item_id and item_id in seen_ids:
            continue
        if cap_per_artist:
            artist_key = clean_library_name(str(card.get("artist") or ""))
            if artist_key and artist_counts.get(artist_key, 0) >= 2:
                continue
            if artist_key:
                artist_counts[artist_key] = artist_counts.get(artist_key, 0) + 1
        if item_id:
            seen_ids.add(item_id)
        items.append(card)
    return items


def _build_all(discovery: Any) -> None:
    built_at = time.monotonic()
    new_entries: dict[str, tuple[float, dict[str, Any]]] = {}
    for key, title, kind, lb_kind in ROWS:
        items = _build_row_items(discovery, key, lb_kind)
        if items:
            new_entries[key] = (
                built_at,
                {"key": key, "title": title, "kind": kind, "items": items},
            )
    if new_entries:
        with _lock:
            _cache.update(new_entries)


def _run_build(discovery: Any) -> None:
    global _building
    try:
        _build_all(discovery)
    except Exception as exc:  # noqa: BLE001 — background daemon must never raise out
        logger.warning("ListenBrainz discover charts build failed: %s", exc)
    finally:
        with _lock:
            _building = False


def _start_build_thread(discovery: Any) -> None:
    global _building
    thread = threading.Thread(
        target=_run_build,
        args=(discovery,),
        name="lb-discover-charts",
        daemon=True,
    )
    try:
        thread.start()
    except RuntimeError as exc:
        logger.warning("Failed to start ListenBrainz discover charts thread: %s", exc)
        with _lock:
            _building = False


def get_rows(discovery: Any) -> tuple[list[dict[str, Any]], bool]:
    """Return cached ListenBrainz rows and whether a background refresh is warming them."""
    global _building
    now = time.monotonic()
    start_thread = False
    with _lock:
        rows: list[dict[str, Any]] = []
        needs_build = False
        for key, _, _, _ in ROWS:
            entry = _cache.get(key)
            if entry is None:
                needs_build = True
                continue
            built_at, row = entry
            if now - built_at >= CACHE_TTL_SECONDS:
                needs_build = True
            if row.get("items"):
                rows.append(row)
        if needs_build and not _building:
            _building = True
            start_thread = True
        warming = needs_build or _building
    if start_thread:
        _start_build_thread(discovery)
    return rows, warming


def get_row(discovery: Any, key: str) -> Optional[dict[str, Any]]:
    """Return a single cached ListenBrainz row by key, or ``None`` if not yet cached."""
    del discovery
    with _lock:
        entry = _cache.get(key)
        return entry[1] if entry is not None else None
