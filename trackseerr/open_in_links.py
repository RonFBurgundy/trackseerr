"""Open-in links ("Open in Plex", "Open in Jellyfin", "Open in Navidrome") for library songs, albums and artists.

Trackseerr has no player; it links out. The ids come from ``server_item_ids`` (filled by playlist sync). A missing id
is looked up on demand for that one item (one lookup per server per call) and saved, so the next call makes no server
request. A server that cannot be asked, or does not have the item, is simply left out of the answer.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Optional
from urllib.parse import quote, urlsplit

import requests
from plexapi.exceptions import PlexApiException

from trackseerr.config import MEDIA_SERVER_JELLYFIN, MEDIA_SERVER_PLEX, MEDIA_SERVER_SUBSONIC, Config
from trackseerr.media_servers import registry
from trackseerr.media_servers.base import MediaServerError
from trackseerr.playlist_identity import hit_from_track
from trackseerr.redaction import safe_exc

logger = logging.getLogger(__name__)

_LOOKUP_ERRORS = (MediaServerError, PlexApiException, requests.RequestException, sqlite3.Error)
PLEX_WEB = "https://app.plex.tv/desktop/#!/server"


def _base_url(rec: registry.ServerRecord) -> str:
    """The address people open: ``link_url`` or the server URL, without a trailing slash or embedded credentials."""
    raw = (rec.link_url or rec.url or "").strip().rstrip("/")
    parts = urlsplit(raw)
    host = parts.hostname or ""
    if not host or parts.scheme not in ("http", "https"):
        return ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port else host
    return f"{parts.scheme}://{netloc}{parts.path.rstrip('/')}"


def _build_url(rec: registry.ServerRecord, server_key: str, entity: str, item_id: str, navidrome: bool) -> str:
    """The browser address of one remembered item, or "" when this server cannot be linked."""
    if rec.kind == MEDIA_SERVER_PLEX:
        machine_id = server_key.split(":", 1)[1]
        return f"{PLEX_WEB}/{quote(machine_id, safe='')}/details?key=%2Flibrary%2Fmetadata%2F{quote(item_id, safe='')}"
    base = _base_url(rec)
    if not base:
        return ""
    if rec.kind == MEDIA_SERVER_JELLYFIN:
        return f"{base}/web/#/details?id={quote(item_id, safe='')}"
    if rec.kind == MEDIA_SERVER_SUBSONIC and navidrome:
        page = "artist" if entity == "artist" else "album"
        return f"{base}/app/#/{page}/{quote(item_id, safe='')}/show"
    return ""


def _resolve_track(db: Any, rec: registry.ServerRecord, adapter: Any, track_id: str) -> None:
    """Ask this one server for the library track's song so its ids get saved (no-op without a filed track)."""
    track = db.get_library_track(track_id)
    hit = hit_from_track(db, track, via="open_in") if track else None
    if hit is None:
        return
    if rec.kind == MEDIA_SERVER_PLEX:
        registry.client_for((rec, adapter))._plex_item_for_file(hit, db)
    else:
        adapter._song_for_hit(hit, db)


def _saved_id(db: Any, server_key: str, entity: str, library_id: str) -> str:
    found = db.get_server_item_ids(server_key, entity, [library_id])
    return found.get(str(library_id), ("", ""))[0]


def _item_id(db: Any, rec: registry.ServerRecord, adapter: Any, server_key: str, entity: str, library_id: str) -> str:
    """The server's id for the item: saved, else looked up once through one owned filed track and saved."""
    saved = _saved_id(db, server_key, entity, library_id)
    if saved:
        return saved
    track_id = library_id if entity == "track" else db.library_file_track_for(entity, library_id)
    if not track_id:
        return ""
    _resolve_track(db, rec, adapter, track_id)
    return _saved_id(db, server_key, entity, library_id)


def _server_key(rec: registry.ServerRecord, adapter: Any) -> Optional[str]:
    if rec.kind == MEDIA_SERVER_PLEX:
        return registry.client_for((rec, adapter)).server_key
    return adapter.server_key


def _link_for_server(
    db: Any, rec: registry.ServerRecord, adapter: Any, entity: str, library_id: str
) -> Optional[dict[str, str]]:
    navidrome = False
    if rec.kind == MEDIA_SERVER_SUBSONIC:
        navidrome = adapter.is_navidrome()
        if not navidrome:
            return None
    server_key = _server_key(rec, adapter)
    if server_key is None:
        return None
    target_entity, target_id = entity, library_id
    # Navidrome and Plex Web have no page for a single song (Plex shows "Missing details"): open its album.
    # Jellyfin has item pages for songs, so it keeps song-level links.
    if (navidrome or rec.kind == MEDIA_SERVER_PLEX) and entity == "track":
        owners = db.library_track_owner_ids(library_id)
        if owners is None:
            return None
        target_entity, target_id = "album", owners[0]
    item_id = _item_id(db, rec, adapter, server_key, target_entity, target_id)
    if not item_id:
        return None
    url = _build_url(rec, server_key, target_entity, item_id, navidrome)
    if not url:
        return None
    return {"server_id": rec.id, "server_name": rec.name, "kind": rec.kind, "url": url}


def server_links(db: Any, config: Config, entity: str, library_id: str) -> list[dict[str, str]]:
    """Links to the item on every enabled media server that has it: ``[{server_id, server_name, kind, url}]``."""
    links: list[dict[str, str]] = []
    for rec in registry.records(config):
        if not rec.enabled:
            continue
        adapter = registry.build_adapter(rec)
        if adapter is None:
            continue
        try:
            link = _link_for_server(db, rec, adapter, entity, str(library_id))
        except _LOOKUP_ERRORS as exc:
            logger.warning("Open-in link for %s on '%s' failed: %s", entity, rec.name, safe_exc(exc))
            continue
        if link is not None:
            links.append(link)
    return links
