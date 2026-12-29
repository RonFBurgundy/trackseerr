"""Hand a user's favourite-artist picks to their media servers as real ratings (opt-in, admin-enabled per server).

Honest signals only: Plex and Navidrome get a star rating set on the user's own account, Jellyfin gets a favourite.
Nothing here writes plays or scrobbles, nothing touches another user's account, and nothing flows back into picks.
Removing a pick does NOT clear its rating on the server; the user can change it there.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

import requests
from plexapi.exceptions import PlexApiException

from trackseerr import open_in_links
from trackseerr.config import MEDIA_SERVER_JELLYFIN, MEDIA_SERVER_PLEX, MEDIA_SERVER_SUBSONIC, Config
from trackseerr.media_servers import registry
from trackseerr.media_servers.base import MediaServerError
from trackseerr.redaction import safe_exc
from trackseerr.secret_box import unseal
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

_ERRORS = (PlexApiException, requests.RequestException, MediaServerError, sqlite3.Error)

STATUS_SENT = "sent"
STATUS_NOT_ON_SERVER = "not_on_server"
STATUS_NO_ACCOUNT = "no_account"
STATUS_FAILED = "failed"


class _NoAccount(Exception):
    """The user has no way to act on this server (no linked user / no saved login)."""


def _rate_plex(db: Any, rec: registry.ServerRecord, adapter: Any, user_id: str, item_id: str, rating: int) -> None:
    link = db.get_server_user_link(user_id, rec.id)
    username = str((link or {}).get("server_username") or "").strip()
    if not username:
        raise _NoAccount
    client = registry.client_for((rec, adapter))
    handle = client.get_user_server(username)
    try:
        rating_key = int(item_id)
    except ValueError as exc:
        raise MediaServerError("Saved Plex artist id is not a rating key", safe_detail="Saved Plex id is invalid") from exc
    handle.fetchItem(rating_key).rate(rating * 2.0)


def _rate_subsonic(
    db: Any, config: Config, rec: registry.ServerRecord, adapter: Any, user_id: str, item_id: str, rating: int
) -> None:
    account = db.get_server_account(user_id, rec.id)
    if not account:
        raise _NoAccount
    password = unseal(account["secret_sealed"], data_dir=config.state_dir)
    if not password:
        raise _NoAccount
    user_adapter = adapter.with_login(account["username"], password)
    try:
        user_adapter.set_rating(item_id, rating)
    finally:
        user_adapter.close()


def _favourite_jellyfin(db: Any, rec: registry.ServerRecord, adapter: Any, user_id: str, item_id: str) -> None:
    link = db.get_server_user_link(user_id, rec.id)
    server_user_id = str((link or {}).get("server_user_id") or "").strip()
    if not server_user_id:
        raise _NoAccount
    adapter.set_favorite(server_user_id, item_id)


def _act(
    db: Any, config: Config, rec: registry.ServerRecord, adapter: Any, user_id: str, item_id: str, rating: int
) -> None:
    if rec.kind == MEDIA_SERVER_PLEX:
        _rate_plex(db, rec, adapter, user_id, item_id, rating)
    elif rec.kind == MEDIA_SERVER_SUBSONIC:
        _rate_subsonic(db, config, rec, adapter, user_id, item_id, rating)
    elif rec.kind == MEDIA_SERVER_JELLYFIN:
        _favourite_jellyfin(db, rec, adapter, user_id, item_id)
    else:
        raise MediaServerError(f"Ratings are not supported on {rec.kind}", safe_detail="Ratings are not supported here")


def _send_one(
    db: Any, config: Config, rec: registry.ServerRecord, adapter: Any, user_id: str, pick: dict[str, Any]
) -> str:
    """Send one pick to one server; records the outcome and returns its status."""
    clean = clean_library_name(pick["name"])
    rating = int(pick["rating"])
    item_id = ""
    status, detail = STATUS_SENT, ""
    try:
        artist_id = db.find_library_artist_id_by_clean_name(clean)
        server_key = open_in_links._server_key(rec, adapter) if artist_id else None
        if artist_id and server_key:
            item_id = open_in_links._item_id(db, rec, adapter, server_key, "artist", artist_id)
        if not item_id:
            status = STATUS_NOT_ON_SERVER
        else:
            last = db.get_favorite_rating_sent(user_id, rec.id, clean)
            if last and last["status"] == STATUS_SENT and last["item_id"] == item_id and last["rating"] == rating:
                return STATUS_SENT  # already handed over; nothing to do
            _act(db, config, rec, adapter, user_id, item_id, rating)
    except _NoAccount:
        status = STATUS_NO_ACCOUNT
    except _ERRORS as exc:
        status, detail = STATUS_FAILED, safe_exc(exc)[:200]
        logger.warning("Handing favourite '%s' to '%s' failed for user %s: %s", pick["name"], rec.name, user_id, detail)
    db.record_favorite_rating_sent(
        user_id, rec.id, clean, item_id=item_id, rating=rating, status=status, detail=detail
    )
    return status


def _send_picks(db: Any, config: Config, user_id: str, picks: list[dict[str, Any]]) -> dict[str, Any]:
    """Send ``picks`` to every enabled ratings server; ``{"servers": {server_id: {status: count}}, "names": {id: name}}``."""
    result: dict[str, Any] = {"servers": {}, "names": {}}
    for rec, adapter in registry.media_servers(registry.ROLE_RATINGS, config):
        counts: dict[str, int] = {}
        for pick in picks:
            try:
                status = _send_one(db, config, rec, adapter, user_id, pick)
            except sqlite3.Error as exc:  # recording the outcome failed; keep going with the other servers
                logger.warning("Could not record favourite rating status for user %s on '%s': %s", user_id, rec.name, safe_exc(exc))
                status = STATUS_FAILED
            counts[status] = counts.get(status, 0) + 1
        result["servers"][rec.id] = counts
        result["names"][rec.id] = rec.name
    return result


def send_favorite_ratings(db: Any, config: Config, user_id: str) -> dict[str, Any]:
    """Send the user's picks to every enabled server with the ratings role; safe to run twice.

    Does nothing unless the user opted in. Returns ``{"servers": {server_id: {status: count}}}``. Removing a pick does
    not un-rate it on the server.
    """
    if not db.share_favorite_ratings(user_id):
        return {"servers": {}}
    picks = db.list_favorite_artists(user_id)
    if not picks:
        return {"servers": {}}
    result = _send_picks(db, config, user_id, picks)
    result.pop("names", None)
    return result


def send_favorite_rating(db: Any, config: Config, user_id: str, name: str) -> dict[str, Any]:
    """Send just one pick (matched by clean name) to every ratings server; nothing unless the user opted in."""
    if not db.share_favorite_ratings(user_id):
        return {"servers": {}, "names": {}}
    clean = clean_library_name(name)
    picks = [p for p in db.list_favorite_artists(user_id) if clean_library_name(p["name"]) == clean]
    if not picks:
        return {"servers": {}, "names": {}}
    return _send_picks(db, config, user_id, picks)


def servers_that_will_rate(db: Any, config: Config, user_id: str, name: str) -> list[str]:
    """Display names of ratings servers a pick would go to: the user shares ratings and the artist is in the library."""
    if not db.share_favorite_ratings(user_id):
        return []
    if not db.find_library_artist_id_by_clean_name(clean_library_name(name)):
        return []
    return [s["name"] for s in rating_servers(config)]


def rating_servers(config: Config) -> list[dict[str, Any]]:
    """Enabled servers with the ratings role: ``[{server_id, name, kind, stars}]`` (Jellyfin has favourites, no stars)."""
    return [
        {"server_id": rec.id, "name": rec.name, "kind": rec.kind, "stars": rec.kind != MEDIA_SERVER_JELLYFIN}
        for rec, _adapter in registry.media_servers(registry.ROLE_RATINGS, config)
    ]
