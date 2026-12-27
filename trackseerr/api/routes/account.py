"""Account self-service for any signed-in user: profile, quotas, password and MFA.

On the gateway these routes are forwarded to core as the signed-in user (see
``tier_middleware``); they only ever execute on core or all-in-one.
"""

import anyio
import hashlib
import logging
import os
import secrets
import sqlite3
import threading
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import httpx
import requests

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from trackseerr import favorite_ratings, geocode, local_auth, spotify_history
from trackseerr.api.dependencies import get_config, get_current_user, get_current_user_or_api_key, get_db, get_discovery_client
from trackseerr.api.schemas.account import (
    CalendarFeedCreated,
    CalendarFeedStatus,
    AccountResponse,
    ArtistSuggestion,
    ChangePasswordResponse,
    ConcertLocationResponse,
    ConcertLocationUpdate,
    FavoriteArtistsResponse,
    FavoriteArtistsUpdate,
    FavoriteRatingStatus,
    DiscoverEventCreate,
    DiscoverEventResponse,
    GemEventCreate,
    GemEventResponse,
    MfaSetupResponse,
    PlaceSearchResponse,
    RecoveryCodesResponse,
    SpotifyHistoryJob,
    SpotifyHistoryJobCreate,
    SpotifyHistoryProgress,
    SpotifyPlaysBatch,
    SpotifyPlaysResult,
    StatusResponse,
    TasteFeedbackCreate,
    TasteGenresUpdate,
    TasteFeedbackResponse,
    TasteSettings,
)
from trackseerr.api.sessions import start_session
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.config import Config
from trackseerr.discovery_feedback_store import FEEDBACK_KINDS, suggested_genres
from trackseerr.similar_artists import SimilarArtist, resolve_discovery_artist, similar_artists
from trackseerr.local_login import (
    DETAIL_INVALID_CODE,
    DETAIL_THROTTLED,
    check_rate,
    serialized_attempt,
    throttle_key,
)
from trackseerr.favorite_artist_store import MAX_FAVORITE_ARTISTS
from trackseerr.storage_common import clean_library_name
from trackseerr.read_only import is_read_only
from trackseerr.request_submission import is_auto_approved, quota_snapshot
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

router = APIRouter()

PENDING_TTL_SECONDS = 10 * 60
PENDING_MAX_ATTEMPTS = 5
ACCOUNT_FAILURE_LIMIT = 5

_NON_ACCOUNT_IDS = frozenset({"feed_token_user", "gateway_service"})

_pending_lock = threading.Lock()
# user_id -> (secret_b32, expires_at_monotonic, failed_attempts). Held in memory only; never persisted.
_pending_totp: dict[str, tuple[str, float, int]] = {}


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., max_length=256)
    new_password: str = Field(..., max_length=1024)


class CodeRequest(BaseModel):
    code: str = Field(..., max_length=16)


class PasswordRequest(BaseModel):
    password: str = Field(..., max_length=256)


class PasswordAndCodeRequest(BaseModel):
    password: str = Field(..., max_length=256)
    code: str = Field(..., max_length=16)


def account_user(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if current_user.get("via_api_key") or str(current_user.get("id")) in _NON_ACCOUNT_IDS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account endpoints require a user session")
    return current_user


def account_user_or_acting_key(
    current_user: dict[str, Any] = Depends(get_current_user_or_api_key),
) -> dict[str, Any]:
    """A session user, or an API-key caller that named a real account with ``X-Api-User``.

    The bare key (acting as the oldest admin) is refused: these routes touch one person's own data.
    """
    if str(current_user.get("id")) in _NON_ACCOUNT_IDS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account endpoints require a user session")
    if current_user.get("via_api_key") and not current_user.get("api_key_acting_user"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Name the account with X-Api-User")
    return current_user


def _require_local(db: Database, user: dict[str, Any]) -> None:
    if db.get_auth_state(user["id"])["auth_type"] != "local":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This action is only available for local accounts",
        )


def _throttle_check(db: Database, user: dict[str, Any]) -> str:
    key = throttle_key("acct", user["id"])
    if check_rate(db, key, ACCOUNT_FAILURE_LIMIT):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=DETAIL_THROTTLED,
            headers={"Retry-After": "900"},
        )
    return key


def _fail(db: Database, key: str) -> None:
    db.record_login_attempt(key, max_rows=ACCOUNT_FAILURE_LIMIT)


def _verify_password_and_code(db: Database, user: dict[str, Any], password: str, code: str) -> None:
    """Re-authenticates for a sensitive MFA action. Failures are throttled per account (atomically)."""
    with serialized_attempt("acct:" + str(user["id"])):
        key = _throttle_check(db, user)
        cred = db.get_local_credentials(user["id"])
        if cred is None or not cred["totp_secret"]:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="MFA is not enabled")
        if not local_auth.verify_password(password, cred["password_hash"]):
            _fail(db, key)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")
        counter = local_auth.verify_totp(cred["totp_secret"], code, cred["totp_last_counter"])
        if counter is None or not db.advance_totp_counter(user["id"], counter):
            _fail(db, key)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=DETAIL_INVALID_CODE)
        db.clear_login_attempts(key)


def _verify_password_only(db: Database, user: dict[str, Any], password: str) -> None:
    """Re-authenticates with the password alone. A wrong one counts toward the account lockout."""
    with serialized_attempt("acct:" + str(user["id"])):
        key = _throttle_check(db, user)
        cred = db.get_local_credentials(user["id"])
        if cred is None or not cred["password_hash"] or not local_auth.verify_password(password, cred["password_hash"]):
            _fail(db, key)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid password")
        db.clear_login_attempts(key)


def _effective_quotas(db: Database, user: dict[str, Any]) -> dict[str, Any]:
    """Limits, window and usage. Delegates to the same counting function that enforces the quotas."""
    return quota_snapshot(db, user)


def _auto_approve(user: dict[str, Any], config: Config) -> dict[str, bool]:
    """Which request types skip admin approval for this user (same rule the submission path applies).

    Bit 4 approves tracks, bit 8 albums and bit 64 discographies. Admins and the global
    ``AUTO_APPROVE_REQUESTS`` setting approve every type.
    """
    return {
        "tracks": is_auto_approved(user, config, "track"),
        "albums": is_auto_approved(user, config, "album"),
        "discographies": is_auto_approved(user, config, "discography"),
    }


def _plays_payload(db: Database, user_id: str) -> dict[str, bool]:
    """Whether TrackSeerr is recording this user's plays, and whether they have ListenBrainz to fall back on."""
    from trackseerr import listenbrainz_user_stats, taste_profile

    recorded, linked = taste_profile.plays_status(db, user_id)
    return {
        "plays_recorded": recorded,
        "media_account_linked": linked,
        "listenbrainz_connected": bool(listenbrainz_user_stats.lb_username(db, user_id)),
    }


@router.get("", response_model=AccountResponse, response_model_exclude_unset=True)
def get_account(
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    stored = db.get_user(current_user["id"])
    if stored is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    state = db.get_auth_state(stored["id"])
    is_local = state["auth_type"] == "local"
    return {
        "id": stored["id"],
        "username": stored["username"],
        "auth_type": state["auth_type"] or "plex",
        "mfa_enabled": state["mfa_enabled"],
        "mfa_required": is_local and bool(db.get_account_settings()["require_mfa_local"]),
        "recovery_codes_remaining": db.count_recovery_codes(stored["id"]) if state["mfa_enabled"] else 0,
        "quotas": _effective_quotas(db, current_user),
        "auto_approve": _auto_approve(current_user, config),
        **_plays_payload(db, stored["id"]),
    }


@router.get("/location", response_model=ConcertLocationResponse, response_model_exclude_unset=True)
def get_location(
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    return {"location": db.get_concert_location(current_user["id"])}


@router.put("/location", response_model=ConcertLocationResponse, response_model_exclude_unset=True)
def put_location(
    body: ConcertLocationUpdate,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    try:
        saved = db.set_concert_location(
            current_user["id"], body.label, body.latitude, body.longitude, body.country_code, body.radius_km
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"location": saved}


@router.delete("/location", response_model=ConcertLocationResponse, response_model_exclude_unset=True)
def delete_location(
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    db.clear_concert_location(current_user["id"])
    return {"location": None}


@router.get("/calendar-feed", response_model=CalendarFeedStatus)
def get_calendar_feed(
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user),
) -> CalendarFeedStatus:
    """Whether the caller has a private calendar feed link (the link itself is never shown again)."""
    return CalendarFeedStatus(enabled=db.has_calendar_feed(current_user["id"]))


@router.post("/calendar-feed", response_model=CalendarFeedCreated)
def create_calendar_feed(
    response: Response,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user),
) -> CalendarFeedCreated:
    """Create or rotate the caller's calendar feed link. The raw token appears only in this response."""
    token = secrets.token_urlsafe(32)
    db.set_calendar_feed_token_hash(current_user["id"], hashlib.sha256(token.encode("utf-8")).hexdigest())
    response.headers["Cache-Control"] = "no-store"
    return CalendarFeedCreated(enabled=True, path=f"/api/concerts/feed/{token}.ics")


@router.delete("/calendar-feed", response_model=CalendarFeedStatus)
def delete_calendar_feed(
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user),
) -> CalendarFeedStatus:
    """Turn the caller's calendar feed link off."""
    db.clear_calendar_feed(current_user["id"])
    return CalendarFeedStatus(enabled=False)


@router.get("/location/search", response_model=PlaceSearchResponse, response_model_exclude_unset=True)
def search_location(
    q: str = Query(..., max_length=100),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    try:
        results = geocode.search_places(q)
    except geocode.GeocodeError as exc:
        logger.warning("City search failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="City search is unavailable right now"
        ) from exc
    return {"results": results}


@router.post("/password", response_model=ChangePasswordResponse, response_model_exclude_unset=True)
def change_password(
    body: ChangePasswordRequest,
    request: Request,
    response: Response,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user),
) -> dict[str, Any]:
    """Changes a local account's password and signs out every other session."""
    _require_local(db, current_user)
    with serialized_attempt("acct:" + str(current_user["id"])):
        key = _throttle_check(db, current_user)
        cred = db.get_local_credentials(current_user["id"])
        if cred is None or not local_auth.verify_password(body.current_password, cred["password_hash"]):
            _fail(db, key)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")
    problem = local_auth.validate_password(body.new_password, current_user["username"])
    if problem:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=problem)
    if body.new_password == body.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must differ from the current password",
        )
    revoked_us = db.set_password(current_user["id"], local_auth.hash_password(body.new_password))
    db.clear_login_attempts(key)
    if current_user.get("forwarded"):
        # The gateway owns the browser session: it re-issues it from this marker (and strips it).
        return {"status": "success", "reissue_session": True, "session_floor_us": revoked_us}
    fresh = db.get_user(current_user["id"])
    if fresh is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    start_session(db, config, request, response, fresh, floor_us=revoked_us)
    return {"status": "success"}


def _pending_get(user_id: str) -> Optional[tuple[str, int]]:
    with _pending_lock:
        entry = _pending_totp.get(user_id)
        if entry is None:
            return None
        secret, expires, attempts = entry
        if expires < time.monotonic():
            del _pending_totp[user_id]
            return None
        return secret, attempts


@router.post("/mfa/setup", response_model=MfaSetupResponse, response_model_exclude_unset=True)
def mfa_setup(
    body: PasswordRequest,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user),
) -> dict[str, Any]:
    """Starts TOTP enrollment after re-authenticating with the password. The secret stays pending (in memory, 10 min) until a code confirms it."""
    _require_local(db, current_user)
    if db.get_auth_state(current_user["id"])["mfa_enabled"]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="MFA is already enabled")
    _verify_password_only(db, current_user, body.password)
    secret = local_auth.generate_totp_secret()
    with _pending_lock:
        now = time.monotonic()
        for uid in [u for u, (_s, exp, _a) in _pending_totp.items() if exp < now]:
            del _pending_totp[uid]
        _pending_totp[current_user["id"]] = (secret, now + PENDING_TTL_SECONDS, 0)
    return {"secret": secret, "otpauth_uri": local_auth.otpauth_uri(secret, current_user["username"])}


@router.post("/mfa/confirm", response_model=RecoveryCodesResponse, response_model_exclude_unset=True)
def mfa_confirm(
    body: CodeRequest,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user),
) -> dict[str, Any]:
    """Confirms enrollment with a code from the authenticator and returns the recovery codes once."""
    _require_local(db, current_user)
    uid = current_user["id"]
    if db.get_auth_state(uid)["mfa_enabled"]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="MFA is already enabled")
    pending = _pending_get(uid)
    if pending is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No pending MFA setup. Start setup again.",
        )
    secret, attempts = pending
    counter = local_auth.verify_totp(secret, body.code, None)
    if counter is None:
        with _pending_lock:
            if attempts + 1 >= PENDING_MAX_ATTEMPTS:
                _pending_totp.pop(uid, None)
            elif uid in _pending_totp:
                _pending_totp[uid] = (secret, _pending_totp[uid][1], attempts + 1)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=DETAIL_INVALID_CODE)
    codes = local_auth.generate_recovery_codes()
    db.enable_totp(uid, secret, counter, [local_auth.hash_recovery_code(c) for c in codes])
    with _pending_lock:
        _pending_totp.pop(uid, None)
    return {"recovery_codes": codes}


@router.post("/mfa/disable", response_model=StatusResponse, response_model_exclude_unset=True)
def mfa_disable(
    body: PasswordAndCodeRequest,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user),
) -> dict[str, Any]:
    _require_local(db, current_user)
    if db.get_account_settings()["require_mfa_local"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="MFA is required by the administrator and cannot be disabled",
        )
    _verify_password_and_code(db, current_user, body.password, body.code)
    db.clear_mfa(current_user["id"])
    return {"status": "success"}


@router.post("/mfa/recovery-codes", response_model=RecoveryCodesResponse, response_model_exclude_unset=True)
def mfa_regenerate_recovery_codes(
    body: PasswordAndCodeRequest,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user),
) -> dict[str, Any]:
    """Replaces all recovery codes (old ones stop working) and returns the new ones once."""
    _require_local(db, current_user)
    _verify_password_and_code(db, current_user, body.password, body.code)
    codes = local_auth.generate_recovery_codes()
    db.replace_recovery_codes(current_user["id"], [local_auth.hash_recovery_code(c) for c in codes])
    return {"recovery_codes": codes}


def _favorites_payload(db: Database, user_id: str, config: Optional[Config] = None) -> dict[str, Any]:
    return {
        "artists": db.list_favorite_artists(user_id),
        "onboarding_done": db.onboarding_done_at(user_id) is not None,
        "share_ratings": db.share_favorite_ratings(user_id),
        "rating_servers": favorite_ratings.rating_servers(config) if config is not None else [],
    }


def _send_ratings(db: Database, config: Config, user_id: str) -> None:
    try:
        favorite_ratings.send_favorite_ratings(db, config, user_id)
    except sqlite3.Error as exc:
        logger.warning("Handing favourite artists to media servers failed for %s: %s", user_id, exc)


def _send_one_rating(db: Database, config: Config, user_id: str, name: str) -> None:
    try:
        favorite_ratings.send_favorite_rating(db, config, user_id, name)
    except sqlite3.Error as exc:
        logger.warning("Handing favourite artist '%s' to media servers failed for %s: %s", name, user_id, exc)


_REBUILD_LOCK = threading.Lock()
_REBUILD_RUNNING: set[str] = set()
_REBUILD_AGAIN: set[str] = set()


def _apply_feedback_to_snapshot(db: Database, user: dict[str, Any]) -> None:
    """Filter the stored snapshot by the user's current feedback now, so a tap shows before the rebuild ends."""
    from trackseerr import for_me
    from trackseerr.discovery_feedback import filter_rows, load_feedback

    user_id = str(user["id"])
    try:
        with for_me._user_lock(user_id):
            snap = for_me.load_snapshot(db, user_id)
            if not snap or not snap.get("rows"):
                return
            rows = filter_rows(db, load_feedback(db, user_id), list(snap["rows"]), library_only=True)
            for_me.save_snapshot(
                db, user_id, rows, now=for_me._parse_iso_dt(snap.get("built_at")), meta=snap.get("meta") or {}
            )
    except (requests.RequestException, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        logger.warning("Could not apply feedback to the For Me snapshot for %s: %s", user_id, exc)


def _rebuild_for_me(db: Database, config: Config, discovery: DiscoveryClient, user: dict[str, Any]) -> None:
    """Rebuild For Me after a taste change; taps while one is running collapse into one more run."""
    from trackseerr import for_me, taste_map

    user_id = str(user["id"])
    _apply_feedback_to_snapshot(db, user)
    with _REBUILD_LOCK:
        if user_id in _REBUILD_RUNNING:
            _REBUILD_AGAIN.add(user_id)
            return
        _REBUILD_RUNNING.add(user_id)
    try:
        while True:
            try:
                for_me.get_or_build(db, config, discovery, user, force=True)
            except (
                requests.RequestException,
                httpx.HTTPError,
                ImportListError,
                OSError,
                sqlite3.Error,
                ValueError,
                KeyError,
                TypeError,
            ) as exc:
                logger.warning("For Me rebuild after taste change failed for %s: %s", user_id, exc)
            with _REBUILD_LOCK:
                if user_id not in _REBUILD_AGAIN:
                    break
                _REBUILD_AGAIN.discard(user_id)
        try:
            taste_map.warm_taste_map(db, discovery, user_id, "365d", config)
        except (
            requests.RequestException,
            httpx.HTTPError,
            ImportListError,
            OSError,
            sqlite3.Error,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            logger.warning("Taste map warm-up after taste change failed for %s: %s", user_id, exc)
    finally:
        with _REBUILD_LOCK:
            _REBUILD_RUNNING.discard(user_id)
            _REBUILD_AGAIN.discard(user_id)


@router.get("/favorite-artists", response_model=FavoriteArtistsResponse, response_model_exclude_unset=True)
def get_favorite_artists(
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    return _favorites_payload(db, current_user["id"], config)


@router.get(
    "/favorite-artists/ratings", response_model=list[FavoriteRatingStatus], response_model_exclude_unset=True
)
def get_favorite_artist_ratings(
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> list[dict[str, Any]]:
    """What happened to each of the signed-in user's picks on each server (only their own rows)."""
    return db.list_favorite_rating_status(current_user["id"])


@router.put("/favorite-artists", response_model=FavoriteArtistsResponse, response_model_exclude_unset=True)
def put_favorite_artists(
    body: FavoriteArtistsUpdate,
    background_tasks: BackgroundTasks,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    before = {clean_library_name(a["name"]) for a in db.list_favorite_artists(current_user["id"])}
    try:
        kept = db.replace_favorite_artists(current_user["id"], [a.model_dump() for a in body.artists])
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    # Dropping a favourite also drops its "more like this", so the two stay one system.
    for gone in before - {clean_library_name(a["name"]) for a in kept}:
        db.remove_discovery_feedback(current_user["id"], "more_artist", gone)
    if body.share_ratings is not None:
        db.set_share_favorite_ratings(current_user["id"], body.share_ratings)
    background_tasks.add_task(_rebuild_for_me, db, config, discovery, current_user)
    if db.share_favorite_ratings(current_user["id"]):  # also re-sends after the picks change; idempotent
        background_tasks.add_task(_send_ratings, db, config, current_user["id"])
    return _favorites_payload(db, current_user["id"], config)


def _taste_payload(db: Database, user_id: str) -> dict[str, Any]:
    fb = db.list_discovery_feedback(user_id)
    return {
        "liked_genres": [r["name"] for r in fb["like_genre"]],
        "hidden_genres": [r["name"] for r in fb["hide_genre"]],
        "more_artists": [{"key": r["key"], "name": r["name"]} for r in fb["more_artist"]],
        "hidden_artists": [{"key": r["key"], "name": r["name"]} for r in fb["hide_artist"]],
        "suggested_genres": suggested_genres(db, user_id),
    }


@router.get("/taste", response_model=TasteSettings)
def get_taste(
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    return _taste_payload(db, current_user["id"])


@router.put("/taste/genres", response_model=TasteSettings)
def put_taste_genres(
    body: TasteGenresUpdate,
    background_tasks: BackgroundTasks,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Replaces the user's liked and hidden genres (hidden wins when a genre is in both)."""
    db.replace_genre_prefs(current_user["id"], body.liked, body.hidden)
    background_tasks.add_task(_rebuild_for_me, db, config, discovery, current_user)
    return _taste_payload(db, current_user["id"])


def _feedback_effect(
    db: Database, config: Config, user_id: str, kind: str, name: str, favourite_added: bool, favourites_full: bool = False
) -> dict[str, Any]:
    """The instant-feedback numbers for one tap, from cached similar artists only (never the network)."""
    similar = 0
    if kind in ("more_artist", "hide_artist"):
        try:
            similar = len(similar_artists(db, None, name, limit=_SUGGEST_RELATED_FETCH * 2, config=config, cache_only=True))
        except (sqlite3.Error, requests.RequestException, httpx.HTTPError) as exc:
            logger.warning("Could not count similar artists for feedback on '%s': %s", name, exc)
    rated: list[str] = []
    if kind == "more_artist":
        try:
            rated = favorite_ratings.servers_that_will_rate(db, config, user_id, name)
        except sqlite3.Error as exc:
            logger.warning("Could not list rating servers for feedback on '%s': %s", name, exc)
    return {
        "lifted": similar if kind == "more_artist" else 0,
        "hidden": similar if kind == "hide_artist" else 0,
        "favourite_added": favourite_added,
        "favourites_full": favourites_full,
        "rating_sent_to": rated,
    }


@router.post("/taste/feedback", response_model=TasteFeedbackResponse)
def post_taste_feedback(
    body: TasteFeedbackCreate,
    background_tasks: BackgroundTasks,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    user_id = current_user["id"]
    if not db.add_discovery_feedback(user_id, body.kind, body.name):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Not a known genre or artist name")
    favourite_added = False
    favourites_full = False
    if body.kind == "more_artist":  # one system: More like this is also a favourite (and a media-server rating)
        favourite_added = db.add_favorite_artist(user_id, body.name)
        if not favourite_added:
            picks = db.list_favorite_artists(user_id)
            clean = clean_library_name(body.name)
            favourites_full = len(picks) >= MAX_FAVORITE_ARTISTS and not any(
                clean_library_name(p["name"]) == clean for p in picks
            )
        if db.share_favorite_ratings(user_id):
            background_tasks.add_task(_send_one_rating, db, config, user_id, body.name)
    elif body.kind == "hide_artist":
        db.remove_favorite_artist(user_id, body.name)  # a rating already on the server is never cleared
    background_tasks.add_task(_rebuild_for_me, db, config, discovery, current_user)
    effect = _feedback_effect(db, config, user_id, body.kind, body.name, favourite_added, favourites_full)
    return {**_taste_payload(db, user_id), "effect": effect}


@router.post("/discovery/gem-events", response_model=GemEventResponse)
def post_gem_event(
    body: GemEventCreate,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Records one Hidden gems view or tap; ``shown`` is deduplicated to one per artist per 24 hours."""
    key = clean_library_name(body.artist)
    if body.event == "shown":
        db.add_gem_shown(current_user["id"], key)
    else:
        db.add_gem_event(current_user["id"], key, body.event)
    return {"ok": True}


@router.post("/discovery/events", response_model=DiscoverEventResponse)
def post_discover_event(
    body: DiscoverEventCreate,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Records one view or tap on an artist card in any Discover row; ``shown`` is deduplicated to one per artist per 24 hours.

    The Hidden gems row (``row == "gems"``) is also written to the gem event log so gems keep learning.
    """
    key = clean_library_name(body.artist)
    if body.event == "shown":
        db.add_discover_shown(current_user["id"], body.row, key)
        if body.row == "gems":
            db.add_gem_shown(current_user["id"], key)
    else:
        db.add_discover_event(current_user["id"], body.row, key, body.event)
        if body.row == "gems":
            db.add_gem_event(current_user["id"], key, body.event)
    return {"ok": True}


@router.delete("/taste/feedback/{kind}/{key}", response_model=TasteSettings)
def delete_taste_feedback(
    kind: str,
    key: str,
    background_tasks: BackgroundTasks,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    if kind not in FEEDBACK_KINDS or not db.remove_discovery_feedback(current_user["id"], kind, key):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such feedback")
    background_tasks.add_task(_rebuild_for_me, db, config, discovery, current_user)
    return _taste_payload(db, current_user["id"])


@router.post("/onboarding/skip", response_model=FavoriteArtistsResponse, response_model_exclude_unset=True)
def skip_onboarding(
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    db.mark_onboarding_done(current_user["id"])
    return _favorites_payload(db, current_user["id"], config)


_SUGGEST_SEED_CAP = 5
_SUGGEST_RELATED_FETCH = 12
_SUGGEST_RESULT_CAP = 24
_SUGGEST_TRENDING_CAP = 10


def _suggestion(name: str, deezer_id: Any, image_url: Any) -> dict[str, str]:
    return {"name": name, "deezer_id": str(deezer_id or ""), "image_url": str(image_url or "")}


def _search_suggestions(discovery: DiscoveryClient, q: str) -> list[dict[str, str]]:
    found = discovery.search_artists(q, 12)
    if not found:
        return []
    return [_suggestion(a["name"], a.get("id"), a.get("image_url")) for a in found if a.get("name")]


def _related_for_seed(
    db: Database, discovery: DiscoveryClient, name: str, deezer_id: str, config: Optional[Config] = None
) -> list[SimilarArtist]:
    return similar_artists(db, discovery, name, limit=_SUGGEST_RELATED_FETCH, config=config)


def _suggestion_for_similar(discovery: DiscoveryClient, art: SimilarArtist) -> dict[str, str]:
    """Suggestion row for a similar artist; resolves a discovery id when the provider gave no Deezer id."""
    if art.deezer_id:
        return _suggestion(art.name, art.deezer_id, art.picture)
    resolved = resolve_discovery_artist(discovery, art.name)
    if not resolved:
        return _suggestion(art.name, "", "")
    raw_id = str(resolved.get("id") or "")
    deezer_id = raw_id.rsplit(":", 1)[-1] if raw_id.startswith("deezer:artist:") else ""
    return _suggestion(art.name, deezer_id, resolved.get("picture") or art.picture)


def _related_suggestions(
    db: Database, discovery: DiscoveryClient, seeds: list[dict[str, str]], config: Optional[Config] = None
) -> list[dict[str, str]]:
    picked = {clean_library_name(s["name"]) for s in seeds}
    lists = [
        _related_for_seed(db, discovery, s["name"], s.get("deezer_id", ""), config) for s in seeds[:_SUGGEST_SEED_CAP]
    ]
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for rank in range(max((len(rel) for rel in lists), default=0)):
        for rel in lists:
            if rank >= len(rel):
                continue
            art = rel[rank]
            clean = clean_library_name(art.name)
            if not clean or clean in picked or clean in seen:
                continue
            seen.add(clean)
            out.append(_suggestion_for_similar(discovery, art))
            if len(out) >= _SUGGEST_RESULT_CAP:
                return out
    return out


def _trending_suggestions(discovery: DiscoveryClient) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for art in discovery.get_chart_artists(_SUGGEST_TRENDING_CAP) or []:
        name = str(art.get("name") or "")
        clean = clean_library_name(name)
        if not clean or clean in seen:
            continue
        seen.add(clean)
        out.append(_suggestion(name, art.get("id"), art.get("picture")))
    return out


@router.get("/favorite-artists/suggestions", response_model=list[ArtistSuggestion])
def favorite_artist_suggestions(
    q: str = Query("", max_length=200),
    seed: list[str] = Query(default=[], max_length=10),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> list[dict[str, str]]:
    """Deezer artist search for ``q``; with no ``q``, artists related to the user's picks (or the ``seed`` names).

    With no ``q``, no ``seed`` and no saved picks, falls back to trending Deezer chart artists.
    """
    try:
        if q.strip():
            return _search_suggestions(discovery, q)
        if seed:
            seeds = [{"name": s.strip(), "deezer_id": ""} for s in seed if s.strip()]
        else:
            seeds = [{"name": a["name"], "deezer_id": a["deezer_id"]} for a in db.list_favorite_artists(current_user["id"])]
        if not seeds:
            return _trending_suggestions(discovery)
        return _related_suggestions(db, discovery, seeds, config)
    except (requests.RequestException, ValueError, KeyError) as exc:
        logger.warning("Favourite artist suggestions failed: %s", exc)
        return []


@router.post(
    "/spotify-history",
    summary="Import Spotify or YouTube Music Takeout listening history",
    response_model=SpotifyHistoryJob,
    response_model_exclude_unset=True,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_spotify_history(
    request: Request,
    send_to_listenbrainz: bool = Query(False),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, str]:
    """Body = the raw bytes of one Spotify history ``.json`` file, a YouTube Music Takeout ``watch-history.json``, or a ZIP of either.

    Starts a background import of the plays as this user's listens and returns the job id to poll. With
    ``send_to_listenbrainz`` the plays are also added to the user's own ListenBrainz account (needs their token).
    """
    if is_read_only() or getattr(config, "read_only", False):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This is a read-only preview. Changes are turned off.")
    user_id = str(current_user["id"])
    limit = spotify_history.MAX_ZIP_BYTES
    too_big = HTTPException(
        status_code=413,
        detail=f"The file is larger than {limit // (1024 * 1024)} MB.",
    )
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise too_big
    job_id = spotify_history.start_job(user_id)
    if job_id is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An import is already running for your account.")
    tmp_path: Optional[Path] = None
    started = False
    try:
        os.makedirs(config.data_dir, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="spotify-history-", suffix=".upload", dir=config.data_dir)
        tmp_path = Path(name)
        total = 0
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                total += len(chunk)
                if total > limit:
                    raise too_big
                await anyio.to_thread.run_sync(out.write, chunk)
        if total == 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The upload was empty.")
        threading.Thread(
            target=spotify_history.run_import,
            args=(db, job_id, user_id, tmp_path, bool(send_to_listenbrainz)),
            name=f"spotify-history-{job_id[:8]}",
            daemon=True,
        ).start()
        started = True
    except OSError as exc:
        logger.error("Could not store the Spotify history upload for %s: %s", user_id, exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="The upload could not be saved.") from exc
    finally:
        if not started:
            spotify_history.abandon_job(job_id)
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError as unlink_exc:
                    logger.warning("Could not remove Spotify history temp file: %s", unlink_exc)
    return {"job_id": job_id}


def _refuse_read_only(config: Config) -> None:
    if is_read_only() or getattr(config, "read_only", False):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This is a read-only preview. Changes are turned off.")


@router.post(
    "/spotify-history/jobs",
    response_model=SpotifyHistoryJob,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_spotify_history_job(
    body: SpotifyHistoryJobCreate,
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, str]:
    """Start an import whose plays the browser parsed itself and sends in small batches."""
    _refuse_read_only(config)
    try:
        job_id = spotify_history.start_job(
            str(current_user["id"]),
            batch=True,
            send_to_listenbrainz=body.send_to_listenbrainz,
            total_plays=body.total_plays,
            service=body.service,
        )
    except spotify_history.BatchJobError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    if job_id is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An import is already running for your account.")
    return {"job_id": job_id}


@router.post("/spotify-history/jobs/{job_id}/plays", response_model=SpotifyPlaysResult)
def add_spotify_history_plays(
    job_id: str,
    body: SpotifyPlaysBatch,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, int]:
    """One batch of device-parsed plays (at most 5,000); bad rows are counted as rejected, not stored."""
    _refuse_read_only(config)
    try:
        return spotify_history.add_batch(db, job_id, str(current_user["id"]), body.plays, body.batch_no)
    except spotify_history.BatchJobError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    except sqlite3.Error as exc:
        logger.error("Could not store a Spotify history batch for %s: %s", current_user["id"], exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="The plays could not be saved.") from exc


@router.post("/spotify-history/jobs/{job_id}/finish", response_model=SpotifyHistoryProgress, response_model_exclude_unset=True)
def finish_spotify_history_job(
    job_id: str,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Close a batch import: refresh Discover and the taste map, then push to ListenBrainz when asked."""
    _refuse_read_only(config)
    try:
        return spotify_history.finish_batch(db, job_id, str(current_user["id"]))
    except spotify_history.BatchJobError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.post("/spotify-history/jobs/{job_id}/abort", response_model=SpotifyHistoryProgress, response_model_exclude_unset=True)
def abort_spotify_history_job(
    job_id: str,
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Cancel one of the caller's own open batch imports so a failed upload does not block the next one."""
    _refuse_read_only(config)
    try:
        return spotify_history.abort_job(job_id, str(current_user["id"]))
    except spotify_history.BatchJobError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("/spotify-history/{job_id}", response_model=SpotifyHistoryProgress, response_model_exclude_unset=True)
def get_spotify_history_job(
    job_id: str,
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Progress of one of the caller's own Spotify history imports."""
    progress = spotify_history.get_job(job_id, str(current_user["id"]))
    if progress is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import not found")
    return progress
