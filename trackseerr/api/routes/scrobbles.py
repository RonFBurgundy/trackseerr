"""Per-user scrobbling API: Plex webhook, Last.fm connect flow, ListenBrainz and admin management."""

import hmac
import json
import logging
import os
import re
from email import policy
from email.parser import BytesParser
from typing import Any, Optional
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from trackseerr.api.dependencies import (
    get_config,
    get_current_user,
    get_db,
    require_admin,
)
from trackseerr.api.routes.account import account_user_or_acting_key
from trackseerr.api.schemas.scrobbles import (
    AuthUrl,
    LastfmComplete,
    Listen,
    ScrobbleConfig,
    ServerConfig,
    WebhookStatus,
    WebhookUrl,
)
from trackseerr.clients.scrobbler import (
    LastFmError,
    ListenBrainzClient,
    ListenBrainzError,
)
from trackseerr import listenbrainz_auth, local_auth
from trackseerr.config import Config
from trackseerr.internal_auth import HEADER_SIGNATURE
from trackseerr.models import UserListen, UserScrobbleConfig
from trackseerr.redaction import safe_exc
from trackseerr.scrobbling import (
    build_lastfm_client,
    forward_listen,
    get_cached_admin_username,
    get_lastfm_credentials,
    resolve_plex_user,
    send_now_playing,
)
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

router = APIRouter()

NOT_CONFIGURED_DETAIL = "Last.fm is not configured by the server admin"
MAX_WEBHOOK_BYTES = 2 * 1024 * 1024


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _base_url(request: Request, db: Database, config: Config) -> str:
    general = db.get_general_settings()
    base = (general.get("application_url") or config.application_url or "").strip().rstrip("/")
    if base:
        return base
    role = (config.role or os.getenv("ROLE", "all-in-one")).lower().strip()
    if role == "core":
        # On core, request.base_url is the LAN address; Last.fm must call back through the public gateway.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="APPLICATION_URL must be set to the public gateway URL",
        )
    return str(request.base_url).rstrip("/")


def _request_base_url(request: Request) -> str:
    """The URL this request reached (the admin's LAN URL to core), never APPLICATION_URL.

    Plex must reach the webhook on the LAN, not through the internet-facing hostname.
    """
    return str(request.base_url).rstrip("/")


def _origin_of(raw: Optional[str]) -> Optional[str]:
    """``scheme://host[:port]`` (lower-cased) of a bare origin; None for anything with a path, userinfo or odd scheme."""
    if not raw:
        return None
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc or "@" in parts.netloc:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    return f"{parts.scheme}://{parts.netloc}".lower()


def _host_port(origin: str) -> str:
    return urlsplit(origin).netloc


def _callback_base_url(request: Request, db: Database, config: Config, browser_origin: Optional[str]) -> str:
    """The origin Last.fm should call back on: the one the user is browsing, so the session cookie and stored
    token travel with them.

    ``browser_origin`` (sent by the SPA as ``window.location.origin``) is honoured only when its host:port equals
    the one this request reached (``Host``, or ``X-Forwarded-Host`` from a TRUSTED_PROXIES peer) or the configured Application URL. On a
    core, a request that did not come through the gateway (no signature) may use the LAN ``Host`` it reached,
    ignoring ``X-Forwarded-*``; gateway-signed requests get the Application URL only. Anything else falls back to
    :func:`_base_url`, so an arbitrary origin can never be injected.
    """
    claimed = _origin_of(browser_origin)
    if claimed:
        general = db.get_general_settings()
        app_origin = _origin_of(str(general.get("application_url") or config.application_url or ""))
        allowed: set[str] = {_host_port(app_origin)} if app_origin else set()
        role = (config.role or os.getenv("ROLE", "all-in-one")).lower().strip()
        if role != "core":
            trusted = local_auth.parse_trusted_proxies(config.trusted_proxies or os.getenv("TRUSTED_PROXIES"))
            seen = local_auth.resolve_request_origin(
                request.url.scheme,
                request.headers.get("host"),
                request.client.host if request.client else None,
                request.headers.get("x-forwarded-proto"),
                request.headers.get("x-forwarded-host"),
                trusted,
            )
            if seen:
                allowed.add(_host_port(seen))
        elif request.headers.get(HEADER_SIGNATURE) is None:
            allowed.add(_host_port(_request_base_url(request)))
        if _host_port(claimed) in allowed:
            return claimed
        logger.warning("Last.fm auth-url: ignoring a browser origin that does not match this server")
    return _base_url(request, db, config)


def _safe_forward_url(raw: Optional[str]) -> Optional[str]:
    """Only same-origin relative paths survive; anything else is dropped."""
    if not raw:
        return None
    value = raw.strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return None
    if any(ord(ch) < 32 for ch in value):
        return None
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return None
    return value


def _with_query(url: str, **extra: str) -> str:
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query.extend(extra.items())
    return urlunsplit(("", "", parts.path or "/", urlencode(query), parts.fragment))


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


def _public_config(
    row: dict[str, Any], username: Optional[str], import_state: Optional[dict[str, Any]]
) -> dict[str, Any]:
    return UserScrobbleConfig.from_row(row, username=username, import_state=import_state).to_dict()


def _config_for_user(db: Database, user_id: str, username: Optional[str]) -> dict[str, Any]:
    row = db.get_scrobble_config(user_id) or {"user_id": user_id, "scrobbling_enabled": True}
    return _public_config(row, username, db.get_listenbrainz_history_state(user_id))


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "•" * len(key)
    return f"{key[:4]}{'•' * 8}{key[-4:]}"


def _is_admin(user: dict[str, Any]) -> bool:
    return bool(user.get("is_admin"))


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class ScrobbleConfigUpdate(BaseModel):
    scrobbling_enabled: Optional[bool] = None
    listenbrainz_import_enabled: Optional[bool] = None
    listenbrainz_token: Optional[str] = None
    unlink_lastfm: bool = False


class AdminScrobbleConfigUpdate(ScrobbleConfigUpdate):
    lastfm_username: Optional[str] = None
    lastfm_session_key: Optional[str] = None


class ServerConfigUpdate(BaseModel):
    lastfm_api_key: Optional[str] = None
    lastfm_api_secret: Optional[str] = None
    plex_history_poll_minutes: Optional[int] = Field(default=None, ge=0, le=1440)


def _apply_config_update(
    db: Database, user_id: str, body: ScrobbleConfigUpdate, admin: bool
) -> None:
    fields: dict[str, Any] = {}
    sent = body.model_fields_set
    if body.scrobbling_enabled is not None:
        fields["scrobbling_enabled"] = body.scrobbling_enabled
    if body.listenbrainz_import_enabled is not None:
        fields["listenbrainz_import_enabled"] = body.listenbrainz_import_enabled
    if body.unlink_lastfm:
        fields["lastfm_username"] = None
        fields["lastfm_session_key"] = None
    if "listenbrainz_token" in sent:
        token = (body.listenbrainz_token or "").strip()
        if not token:
            fields["listenbrainz_token"] = None
            fields["listenbrainz_username"] = None
        else:
            try:
                lb_user = ListenBrainzClient().validate_token(token)
            except ListenBrainzError as exc:
                logger.warning("ListenBrainz token validation failed: %s", exc)
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY, detail="Could not reach ListenBrainz"
                ) from exc
            if not lb_user:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid ListenBrainz token"
                )
            fields["listenbrainz_token"] = token
            fields["listenbrainz_username"] = lb_user
    if admin and isinstance(body, AdminScrobbleConfigUpdate):
        if "lastfm_username" in sent:
            fields["lastfm_username"] = (body.lastfm_username or "").strip() or None
        if "lastfm_session_key" in sent:
            fields["lastfm_session_key"] = (body.lastfm_session_key or "").strip() or None
    previous = db.get_scrobble_config(user_id) or {}
    db.upsert_scrobble_config(user_id, **fields)
    if "listenbrainz_username" in fields and fields["listenbrainz_username"] != previous.get("listenbrainz_username"):
        # another account (or none): its history has to be backfilled from the start
        db.delete_listenbrainz_history_state(user_id)
    if "listenbrainz_token" in fields or "listenbrainz_username" in fields:
        listenbrainz_auth.reset()


# ---------------------------------------------------------------------------
# Plex webhook
# ---------------------------------------------------------------------------


def _extract_webhook_payload(content_type: str, body: bytes) -> dict[str, Any]:
    """Parse a Plex webhook body (multipart/form-data with a ``payload`` part, or JSON) with the stdlib."""
    ctype = content_type.lower()
    raw_json: Optional[bytes] = None
    if ctype.startswith("multipart/"):
        message = BytesParser(policy=policy.HTTP).parsebytes(
            b"Content-Type: " + content_type.encode("latin-1", "replace") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
        )
        if message.is_multipart():
            for part in message.iter_parts():
                if part.get_param("name", header="content-disposition") == "payload":
                    raw_json = part.get_payload(decode=True)
                    break
        if raw_json is None:
            raise ValueError("multipart body has no 'payload' part")
    else:
        raw_json = body
    try:
        payload = json.loads(raw_json.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"payload is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    return payload


def _plex_client_for(rec: Any) -> Optional[Any]:
    """Return the PlexClient for ``rec`` from cache or by building its adapter, or None."""
    from trackseerr.media_servers import registry

    adapter = registry.cached_adapter(rec)
    if adapter is None:
        adapter = registry.build_adapter(rec)
    plex_extras = getattr(adapter, "plex_extras", None) if adapter is not None else None
    return plex_extras() if callable(plex_extras) else None


def _match_plex_webhook_record(
    plex_records: list[Any], payload: dict[str, Any]
) -> Optional[Any]:
    """Match ``payload['Server']['uuid']`` to a configured Plex adapter's record."""
    server_info = payload.get("Server") if isinstance(payload.get("Server"), dict) else {}
    server_uuid = str(server_info.get("uuid") or "").strip()
    if not server_uuid:
        return None
    for rec in plex_records:
        client = _plex_client_for(rec)
        if client is not None and client.machine_identifier == server_uuid:
            return rec
    return None


def _fetch_plex_track_path(config: Config, matched_rec: Any, rating_key: Any) -> str:
    """Best-effort lookup of a Plex track's first media part file path."""
    del config
    if rating_key in (None, ""):
        return ""
    import requests
    from plexapi.exceptions import PlexApiException

    client = _plex_client_for(matched_rec)
    if client is None:
        return ""
    try:
        item = client.server.fetchItem(int(rating_key))
        media = getattr(item, "media", None) or []
        parts = (getattr(media[0], "parts", None) or []) if media else []
        return str(getattr(parts[0], "file", "") or "") if parts else ""
    except (PlexApiException, requests.RequestException, ValueError) as exc:
        logger.debug("Failed to fetch Plex item path: %s", safe_exc(exc))
        return ""


def _parse_webhook_rating(payload: dict[str, Any]) -> Optional[float]:
    """Parse Plex webhook ``rating`` as a float (0.0 when cleared/missing), or None if invalid."""
    raw = payload.get("rating")
    if raw is None:
        return 0.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _resolve_rate_user(
    db: Database,
    matched_rec: Any,
    plex_records: list[Any],
    installed: bool,
    account: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Resolve the TrackSeerr user for a Plex ``media.rate`` webhook."""
    title = str(account.get("title") or "").strip()
    if title:
        title_cf = title.casefold()
        for link in db.list_server_user_links(server_id=matched_rec.id):
            if str(link.get("server_username") or "").strip().casefold() == title_cf:
                linked_user = db.get_user(str(link["user_id"]))
                if linked_user is not None and not linked_user.get("disabled"):
                    return linked_user
    owner_is_admin = _resolve_owner_is_admin(matched_rec, plex_records, installed)
    return resolve_plex_user(
        db,
        account.get("id"),
        account.get("title"),
        admin_username=get_cached_admin_username(db) if owner_is_admin else None,
        owner_is_admin=owner_is_admin,
    )


def _handle_plex_rate(
    db: Database,
    config: Config,
    matched_rec: Any,
    plex_records: list[Any],
    installed: bool,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Handle a Plex ``media.rate`` webhook event for low-rating issue reporting."""
    from trackseerr.media_servers import registry
    from trackseerr.rating_issues import RatedTrack, flag_rating

    meta = payload.get("Metadata") if isinstance(payload.get("Metadata"), dict) else {}
    if (
        matched_rec is None
        or matched_rec.kind != "plex"
        or registry.ROLE_RATING_ISSUES not in matched_rec.roles
        or meta.get("type") != "track"
    ):
        return {"status": "ignored"}

    rating_key = str(meta.get("ratingKey") or "").strip()
    rating = _parse_webhook_rating(payload)
    if not rating_key or rating is None:
        return {"status": "ignored"}

    account = payload.get("Account") if isinstance(payload.get("Account"), dict) else {}
    user = _resolve_rate_user(db, matched_rec, plex_records, installed, account)
    if user is None:
        return {"status": "ignored"}

    if not (0 < rating <= matched_rec.rating_issue_max_stars * 2):
        flag = db.get_rating_flag(matched_rec.id, user["id"], rating_key)
        if flag is not None and not flag.get("clear_requested"):
            db.delete_rating_flag(matched_rec.id, user["id"], rating_key)
        return {"status": "ignored"}

    path = _fetch_plex_track_path(config, matched_rec, rating_key)
    rt = RatedTrack(
        item_id=rating_key,
        stars=rating / 2,
        title=str(meta.get("title") or ""),
        artist=str(meta.get("originalTitle") or meta.get("grandparentTitle") or ""),
        album=str(meta.get("parentTitle") or ""),
        path=path,
    )
    issue_id = flag_rating(db, matched_rec, user, rt, create_issue=True)
    if issue_id is None:
        return {"status": "known"}
    return {"status": "flagged", "issue_id": issue_id}


async def _read_webhook_body(request: Request) -> bytes:
    """Read and size-cap the incoming Plex webhook request body."""
    too_large = HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Payload too large")
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > MAX_WEBHOOK_BYTES:
                raise too_large
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid Content-Length") from exc
    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > MAX_WEBHOOK_BYTES:
            raise too_large
        chunks.append(chunk)
    return b"".join(chunks)


def _has_webhook_role(rec: Any) -> bool:
    """Return True if the server record accepts Plex webhook events."""
    from trackseerr.media_servers import registry

    return registry.ROLE_SCROBBLES in rec.roles or registry.ROLE_RATING_ISSUES in rec.roles


def _resolve_owner_is_admin(
    matched_rec: Any,
    plex_records: list[Any],
    installed: bool,
) -> bool:
    """Determines whether account id 1 on a Plex webhook maps to the Trackseerr admin."""
    if matched_rec is not None:
        return matched_rec.is_login
    if installed:
        from trackseerr.media_servers import registry

        scrobble_plex = [r for r in plex_records if registry.ROLE_SCROBBLES in r.roles]
        return len(scrobble_plex) == 1 and scrobble_plex[0].is_login
    return True


@router.post("/plex", response_model=WebhookStatus, response_model_exclude_unset=True, summary="Plex webhook receiver (token auth only)")
async def plex_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    token: str = Query(default=""),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> dict[str, str]:
    expected = db.get_plex_webhook_secret()
    if not token or not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook token")

    from trackseerr.media_servers import registry

    installed = registry.is_installed()
    plex_records = (
        [rec for rec in registry.records(config) if rec.enabled and rec.kind == "plex"]
        if installed
        else []
    )
    if installed and not any(_has_webhook_role(rec) for rec in plex_records):
        return {"status": "ignored"}

    body = await _read_webhook_body(request)
    try:
        payload = _extract_webhook_payload(request.headers.get("content-type", ""), body)
    except ValueError as exc:
        logger.warning("Rejected malformed Plex webhook: %s", exc)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed webhook payload") from exc

    matched_rec = (
        await run_in_threadpool(_match_plex_webhook_record, plex_records, payload)
        if installed
        else None
    )
    if payload.get("event") == "media.rate":
        return await run_in_threadpool(
            _handle_plex_rate, db, config, matched_rec, plex_records, installed, payload
        )
    if matched_rec is not None and registry.ROLE_SCROBBLES not in matched_rec.roles:
        return {"status": "ignored"}

    event = payload.get("event")
    meta = payload.get("Metadata") if isinstance(payload.get("Metadata"), dict) else {}
    if event not in ("media.scrobble", "media.play", "media.resume") or meta.get("type") != "track":
        return {"status": "ignored"}

    artist = meta.get("originalTitle") or meta.get("grandparentTitle")
    title = meta.get("title")
    if not artist or not title:
        return {"status": "ignored"}

    account = payload.get("Account") if isinstance(payload.get("Account"), dict) else {}
    owner_is_admin = _resolve_owner_is_admin(matched_rec, plex_records, installed)
    user = resolve_plex_user(
        db,
        account.get("id"),
        account.get("title"),
        admin_username=get_cached_admin_username(db) if owner_is_admin else None,
        owner_is_admin=owner_is_admin,
    )
    if user is None:
        return {"status": "ignored"}

    album = meta.get("parentTitle")
    duration = meta.get("duration")
    if event in ("media.play", "media.resume"):
        background_tasks.add_task(
            send_now_playing, db, user["id"], str(artist), str(title), album, duration, config
        )
        return {"status": "ok"}

    listen_id = db.insert_listen(
        user["id"],
        artist=str(artist),
        title=str(title),
        album=album,
        rating_key=str(meta["ratingKey"]) if meta.get("ratingKey") not in (None, "") else None,
        duration_ms=duration if isinstance(duration, int) else None,
        source="plex_webhook",
    )
    if listen_id is None:
        return {"status": "ignored"}
    background_tasks.add_task(forward_listen, db, listen_id, config)
    return {"status": "ok"}


@router.get("/webhook-url", response_model=WebhookUrl, response_model_exclude_unset=True, summary="Plex webhook URL including its token (admin)")
def get_webhook_url(
    request: Request,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, str]:
    secret = db.get_plex_webhook_secret()
    return {"url": f"{_request_base_url(request)}/api/scrobbles/plex?token={quote(secret)}"}


@router.post("/webhook-secret/rotate", response_model=WebhookUrl, response_model_exclude_unset=True, summary="Regenerate the Plex webhook secret (admin)")
def rotate_webhook_secret(
    request: Request,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, str]:
    secret = db.rotate_plex_webhook_secret()
    logger.info("Plex webhook secret rotated by %s", admin.get("username"))
    return {"url": f"{_request_base_url(request)}/api/scrobbles/plex?token={quote(secret)}"}


# ---------------------------------------------------------------------------
# Last.fm connect flow
# ---------------------------------------------------------------------------


@router.get("/lastfm/auth-url", response_model=AuthUrl, response_model_exclude_unset=True, summary="Begin the Last.fm connect flow")
def lastfm_auth_url(
    request: Request,
    forward_url: Optional[str] = Query(default=None),
    origin: Optional[str] = Query(default=None, description="The origin the browser is using (window.location.origin)"),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, str]:
    client = build_lastfm_client(db, config)
    if client is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED_DETAIL)
    base_url = _callback_base_url(request, db, config, origin)
    state = db.create_lastfm_auth_state(current_user["id"], _safe_forward_url(forward_url))
    callback = f"{base_url}/api/scrobbles/lastfm/callback?state={quote(state)}"
    return {"url": client.build_auth_url(callback)}


_STATE_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_LASTFM_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


@router.get("/lastfm/callback", summary="Last.fm redirect target", include_in_schema=False)
def lastfm_callback(
    state: str = Query(default=""),
    token: str = Query(default=""),
) -> RedirectResponse:
    """Hand the Last.fm return trip to the SPA; this route links nothing.

    Linking an account from an unauthenticated top-level GET would let an attacker feed a victim a link built from
    the attacker's own state and bind the victim's Last.fm session to the attacker's account. So the callback only
    checks the shape and bounces to the SPA, which completes the flow with ``POST /lastfm/complete`` under the
    browser's own session (the state must belong to that session's user).
    """
    # Last.fm appends its own "?token=" to the callback; tolerate a malformed join into the state value.
    for marker in ("?token=", "&token="):
        if marker in state:
            state, _, embedded = state.partition(marker)
            token = token or embedded
            break
    state = state.strip()
    token = token.strip()
    if not _STATE_RE.match(state) or not _LASTFM_TOKEN_RE.match(token):
        logger.warning("Last.fm callback rejected: malformed state or token")
        return _redirect("/?scrobble_error=state")
    return _redirect("/?" + urlencode({"lastfm_state": state, "lastfm_token": token}))


class LastfmCompleteRequest(BaseModel):
    state: str = Field(..., min_length=1, max_length=256)
    token: str = Field(..., min_length=1, max_length=256)


def _complete_error(code: int, reason: str, message: str) -> HTTPException:
    return HTTPException(status_code=code, detail={"reason": reason, "message": message})


@router.post(
    "/lastfm/complete",
    response_model=LastfmComplete,
    response_model_exclude_unset=True,
    summary="Finish the Last.fm connect flow for the signed-in user",
    responses={400: {"description": "Unknown, reused or expired state"}, 403: {"description": "State belongs to another user"}},
)
def lastfm_complete(
    body: LastfmCompleteRequest,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    state = body.state.strip()
    consumed, reason = db.take_lastfm_auth_state(state)  # single use: consumed even when the checks below fail
    if consumed is None:
        logger.warning("Last.fm complete rejected: %s state", reason)
        if reason == "expired":
            raise _complete_error(400, "state_expired", "The Last.fm connection took longer than 10 minutes.")
        raise _complete_error(400, "state", "This Last.fm connection link is unknown or was already used.")
    if str(consumed["user_id"]) != str(current_user["id"]):
        logger.warning("Last.fm complete rejected: state was issued to a different user")
        raise _complete_error(403, "state_user", "This Last.fm connection was started by a different account.")
    client = build_lastfm_client(db, config)
    if client is None:
        raise _complete_error(503, "lastfm", NOT_CONFIGURED_DETAIL)
    try:
        username, session_key = client.exchange_token_for_session(body.token.strip())
    except LastFmError as exc:
        logger.warning("Last.fm session exchange failed for user %s: %s", current_user["id"], exc)
        raise _complete_error(502, "lastfm", "Last.fm rejected the connection.") from exc
    db.upsert_scrobble_config(current_user["id"], lastfm_username=username, lastfm_session_key=session_key)
    return {"connected": True, "username": username}


# ---------------------------------------------------------------------------
# Config, users, listens
# ---------------------------------------------------------------------------


@router.get("/config", response_model=ScrobbleConfig, response_model_exclude_unset=True, summary="Own scrobble configuration (masked)")
def get_my_config(
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    return _config_for_user(db, current_user["id"], current_user.get("username"))


@router.put("/config", response_model=ScrobbleConfig, response_model_exclude_unset=True, summary="Update own scrobble configuration")
def update_my_config(
    body: ScrobbleConfigUpdate,
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    _apply_config_update(db, current_user["id"], body, admin=False)
    return _config_for_user(db, current_user["id"], current_user.get("username"))


@router.get("/users", response_model=list[ScrobbleConfig], response_model_exclude_unset=True, summary="Scrobble configuration for every user (admin)")
def list_user_configs(
    db: Database = Depends(get_db),
    admin: dict[str, Any] = Depends(require_admin),
) -> list[dict[str, Any]]:
    states = db.list_listenbrainz_history_states()
    return [
        _public_config(row, row.get("username"), states.get(str(row["user_id"])))
        for row in db.list_scrobble_configs()
    ]


@router.put("/users/{user_id}/config", response_model=ScrobbleConfig, response_model_exclude_unset=True, summary="Update any user's scrobble configuration (admin)")
def update_user_config(
    user_id: str,
    body: AdminScrobbleConfigUpdate,
    db: Database = Depends(get_db),
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    target = db.get_user(user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    _apply_config_update(db, target["id"], body, admin=True)
    return _config_for_user(db, target["id"], target.get("username"))


@router.get("/listens", response_model=list[Listen], response_model_exclude_unset=True, summary="Recent listens")
def list_my_listens(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user_id: Optional[str] = Query(default=None),
    db: Database = Depends(get_db),
    current_user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> list[dict[str, Any]]:
    target_id = current_user["id"]
    if user_id and str(user_id) != str(current_user["id"]):
        if not _is_admin(current_user):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator access required")
        target_id = user_id
    return [UserListen.from_row(r).to_dict() for r in db.list_listens(target_id, limit, offset)]


# ---------------------------------------------------------------------------
# Server config
# ---------------------------------------------------------------------------


@router.get("/server-config", response_model=ServerConfig, response_model_exclude_unset=True, summary="Server-level scrobbling settings (admin)")
def get_server_config(
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    key, secret, from_env = get_lastfm_credentials(db, config)
    return {
        "lastfm_configured": bool(key and secret),
        "lastfm_api_key_masked": _mask_key(key),
        "lastfm_from_env": from_env,
        "plex_history_poll_minutes": db.get_plex_history_poll_minutes(),
    }


@router.put("/server-config", response_model=ServerConfig, response_model_exclude_unset=True, summary="Update server-level scrobbling settings (admin)")
def update_server_config(
    body: ServerConfigUpdate,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    _, _, from_env = get_lastfm_credentials(db, config)
    wants_credentials = bool((body.lastfm_api_key or "").strip() or (body.lastfm_api_secret or "").strip())
    if from_env and wants_credentials:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Last.fm credentials are set via LASTFM_API_KEY / LASTFM_API_SECRET and cannot be changed here",
        )
    if wants_credentials:
        db.set_lastfm_settings(
            api_key=(body.lastfm_api_key or "").strip() or None,
            api_secret=(body.lastfm_api_secret or "").strip() or None,
        )
    if body.plex_history_poll_minutes is not None:
        db.set_plex_history_poll_minutes(body.plex_history_poll_minutes)
    return get_server_config(db=db, config=config, admin=admin)
