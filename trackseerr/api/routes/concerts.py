"""Concert routes: shows near the user, shows by artist, saved shows, single-show .ics."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from trackseerr import concert_store
from trackseerr.api.dependencies import (
    HEADER_SIGNATURE,
    actor_id,
    get_client_ip,
    get_config,
    get_db,
    require_core_tier,
    require_service_principal,
    require_user,
    tier_of,
)
from trackseerr.api.routes.account import account_user_or_acting_key
from trackseerr.concert_store import safe_http_url
from trackseerr.api.routes.calendar import escape_ical_text, fold_ical_line
from trackseerr.api.schemas.concerts import ConcertShow, ConcertShowList, SavedShowResponse
from trackseerr.config import Config
from trackseerr.show_taste import annotate_shows
from trackseerr.local_login import DETAIL_THROTTLED, check_rate, throttle_key
from trackseerr.storage import Database
from trackseerr.storage_common import clean_library_name

router = APIRouter(dependencies=[Depends(require_user), Depends(require_core_tier)])
# Anonymous: authorised by the secret token in the path (see feed_ics). Never add require_user here.
public_router = APIRouter()

FEED_LIMIT = 30
FEED_WINDOW_DAYS = 7
FEED_NAME = "TrackSeerr shows"

_SHOW_HOURS = 3
_NON_ACCOUNT_IDS = frozenset({"api_key_user", "feed_token_user", "gateway_service"})


def _require_account_id(user: dict[str, Any]) -> str:
    uid = actor_id(user)
    if uid is None or uid in _NON_ACCOUNT_IDS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="A real user account is required")
    return uid


def _is_admin(user: Optional[dict[str, Any]]) -> bool:
    """True only for a direct admin session; forwarded (gateway-signed) calls and missing users are never admin."""
    return bool(user and user.get("is_admin") and not user.get("forwarded"))


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _shape(event: dict[str, Any], user: dict[str, Any], saved_ids: set[str]) -> dict[str, Any]:
    """Public show dict: artist ids only for admins, saved flag set, never any coordinates."""
    admin = _is_admin(user)
    artists = []
    for a in event.get("artists") or []:
        entry = {"artist_name": a["artist_name"], "role": a["role"]}
        if admin:
            entry["artist_id"] = a.get("artist_id")
        artists.append(entry)
    return {
        "id": event["id"],
        "name": event["name"],
        "local_date": event["local_date"],
        "starts_at": event.get("starts_at"),
        "venue_name": event.get("venue_name"),
        "city": event.get("city"),
        "region": event.get("region"),
        "country_code": event.get("country_code"),
        "distance_km": event.get("distance_km"),
        "ticket_url": safe_http_url(event.get("ticket_url")),
        "image_url": safe_http_url(event.get("image_url")),
        "provider": event["provider"],
        "artists": artists,
        "saved": event["id"] in saved_ids,
        "reason": event.get("reason"),
        "support_acts": list(event.get("support_acts") or []),
    }


def _saved_ids(db: Database, user: dict[str, Any]) -> set[str]:
    return {e["id"] for e in db.list_saved_concert_shows(str(user["id"]))}


def _last_refresh_finished(db: Database) -> Optional[str]:
    """When Concert Refresh last finished successfully, or None if it never has."""
    for row in db.list_task_runs("concert_refresh", "1970-01-01", limit=50):
        if row.get("status") == "success" and row.get("finished_at"):
            return str(row["finished_at"])
    return None


@router.get("/near-me", response_model=ConcertShowList)
def shows_near_me(
    days: int = Query(90, ge=1, le=365),
    limit: int = Query(60, ge=1, le=200),
    sort: Literal["date", "for_you"] = Query("date"),
    db: Database = Depends(get_db),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> ConcertShowList:
    """Upcoming shows by library artists within the caller's saved radius; ``sort=for_you`` ranks by taste."""
    loc = db.get_concert_location(str(user["id"]))
    if not loc:
        return ConcertShowList(items=[], location_set=False, location_label=None)
    today = datetime.now(timezone.utc).date()
    events = db.list_concert_events_near(
        float(loc["latitude"]),
        float(loc["longitude"]),
        float(loc["radius_km"]),
        from_date=today.isoformat(),
        to_date=(today + timedelta(days=days)).isoformat(),
        limit=limit,
    )
    saved = _saved_ids(db, user)
    events = annotate_shows(db, str(user["id"]), events)
    if sort == "for_you":
        events = sorted(events, key=lambda e: (-float(e.get("taste_score") or 0.0), e.get("local_date") or "", e.get("starts_at") or ""))
    return ConcertShowList(
        items=[_shape(e, user, saved) for e in events],
        location_set=True,
        location_label=loc.get("label"),
        radius_km=int(loc["radius_km"]),
        last_checked_at=_last_refresh_finished(db),
    )


def _resolve_artist_id(db: Database, name: Optional[str], artist_id: Optional[str], user: dict[str, Any]) -> Optional[str]:
    """Admins may pass an artist id; otherwise a single clean_name match, else None."""
    if artist_id and _is_admin(user):
        return str(artist_id)
    key = clean_library_name(name or "")
    if not key:
        return None
    return db.find_library_artist_id_by_clean_name(key)


@router.get("/artist", response_model=ConcertShowList)
def shows_for_artist(
    name: Optional[str] = Query(None, max_length=200),
    artist_id: Optional[str] = Query(None),
    db: Database = Depends(get_db),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> ConcertShowList:
    """Upcoming shows for one library artist, with distance from the caller when they have a location."""
    if not name and not artist_id:
        raise HTTPException(status_code=400, detail="name or artist_id is required")
    loc = db.get_concert_location(str(user["id"]))
    resolved = _resolve_artist_id(db, name, artist_id, user)
    events = db.list_concert_events_for_artist(resolved, _today()) if resolved else []
    if loc:
        for e in events:
            if e.get("latitude") is not None and e.get("longitude") is not None:
                e["distance_km"] = round(
                    concert_store._haversine_km(
                        float(loc["latitude"]), float(loc["longitude"]), float(e["latitude"]), float(e["longitude"])
                    ),
                    1,
                )
        events.sort(key=lambda e: (e["local_date"], e["distance_km"] is None, e["distance_km"] or 0.0))
    saved = _saved_ids(db, user)
    return ConcertShowList(
        items=[_shape(e, user, saved) for e in events],
        location_set=bool(loc),
        location_label=loc.get("label") if loc else None,
    )


@router.get("/saved", response_model=ConcertShowList)
def saved_shows(db: Database = Depends(get_db), user: dict[str, Any] = Depends(account_user_or_acting_key)) -> ConcertShowList:
    """The caller's saved upcoming shows."""
    events = db.list_saved_concert_shows(str(user["id"]), from_date=_today())
    loc = db.get_concert_location(str(user["id"]))
    return ConcertShowList(
        items=[_shape(e, user, {e["id"] for e in events}) for e in events],
        location_set=bool(loc),
        location_label=loc.get("label") if loc else None,
    )


@router.put("/saved/{event_id}", response_model=SavedShowResponse)
def save_show(
    event_id: str, db: Database = Depends(get_db), user: dict[str, Any] = Depends(account_user_or_acting_key)
) -> SavedShowResponse:
    """Save a show to the caller's list."""
    uid = _require_account_id(user)
    if not db.save_concert_show(uid, event_id):
        raise HTTPException(status_code=404, detail="Show not found")
    return SavedShowResponse(event_id=event_id, saved=True)


@router.delete("/saved/{event_id}", response_model=SavedShowResponse)
def unsave_show(
    event_id: str, db: Database = Depends(get_db), user: dict[str, Any] = Depends(account_user_or_acting_key)
) -> SavedShowResponse:
    """Remove a show from the caller's list (idempotent)."""
    uid = _require_account_id(user)
    db.unsave_concert_show(uid, event_id)
    return SavedShowResponse(event_id=event_id, saved=False)


def _parse_utc(value: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _vevent_lines(event: dict[str, Any], stamp: str) -> list[str]:
    """The BEGIN:VEVENT..END:VEVENT lines for one show."""
    artists = event.get("artists") or []
    headliner = artists[0]["artist_name"] if artists else event["name"]
    venue = event.get("venue_name") or ""
    summary = f"{headliner} at {venue}" if venue else headliner
    location = ", ".join(p for p in (venue, event.get("city"), event.get("region")) if p)
    lines = ["BEGIN:VEVENT", f"UID:{event['id']}@trackseerr", f"DTSTAMP:{stamp}"]
    start = _parse_utc(event["starts_at"]) if event.get("starts_at") else None
    if start:
        lines.append(f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}")
        lines.append(f"DTEND:{(start + timedelta(hours=_SHOW_HOURS)).strftime('%Y%m%dT%H%M%SZ')}")
    else:
        day = date.fromisoformat(event["local_date"])
        lines.append(f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}")
        lines.append(f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}")
    lines.append(f"SUMMARY:{escape_ical_text(summary)}")
    if location:
        lines.append(f"LOCATION:{escape_ical_text(location)}")
    ticket_url = safe_http_url(event.get("ticket_url"))
    if ticket_url:
        lines.append(f"URL:{ticket_url}")
    if artists:
        lines.append(f"DESCRIPTION:{escape_ical_text(', '.join(a['artist_name'] for a in artists))}")
    lines.append("END:VEVENT")
    return lines


def _calendar_doc(events: list[dict[str, Any]], name: Optional[str] = None) -> str:
    """A VCALENDAR wrapping one VEVENT per show: CRLF endings, folded lines."""
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//TrackSeerr//Concerts//EN", "CALSCALE:GREGORIAN"]
    if name:
        lines.append(f"X-WR-CALNAME:{escape_ical_text(name)}")
    for event in events:
        lines += _vevent_lines(event, now)
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold_ical_line(line) for line in lines) + "\r\n"


@router.get("/{event_id}/calendar.ics")
def show_calendar_ics(event_id: str, db: Database = Depends(get_db)) -> Response:
    """Download one show as an .ics file."""
    event = db.get_concert_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Show not found")
    slug = re.sub(r"[^a-z0-9]+", "-", event["name"].lower()).strip("-")[:80].strip("-") or "show"
    return Response(
        content=_calendar_doc([event]),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{slug}.ics"'},
    )


def _feed_guard(request: Request, db: Database, config: Config) -> None:
    """Direct callers are limited to 30 feed fetches per IP per 15 minutes (same shape as the invite guard).

    A call relayed by the gateway is authenticated as the service principal and was already
    limited per end-user IP at the gateway (core only sees the gateway's address).
    """
    if tier_of(config) == "gateway":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    if request.headers.get(HEADER_SIGNATURE) is not None:
        require_service_principal(request, db, config)
        return
    key = throttle_key("concert-feed", get_client_ip(request, config))
    db.record_login_attempt(key, max_rows=FEED_LIMIT + 1)
    if check_rate(db, key, FEED_LIMIT + 1):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=DETAIL_THROTTLED,
            headers={"Retry-After": "900"},
        )


def feed_token_hash(token: str) -> str:
    """sha256 hex of a raw feed token; only this is ever stored or compared."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@public_router.get("/feed/{token}.ics")
def feed_ics(
    token: str,
    request: Request,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> Response:
    """A user's saved shows as a subscribable calendar. The token is the credential; every failure is the same 404."""
    _feed_guard(request, db, config)
    user_id = db.get_user_id_for_feed_token_hash(feed_token_hash(token))
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    state = db.get_auth_state(user_id)
    if not state["exists"] or state["disabled"] or state["tombstoned"]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    since = (datetime.now(timezone.utc).date() - timedelta(days=FEED_WINDOW_DAYS)).isoformat()
    events = db.list_saved_concert_shows(user_id, from_date=since)
    return Response(
        content=_calendar_doc(events, FEED_NAME),
        media_type="text/calendar; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )
