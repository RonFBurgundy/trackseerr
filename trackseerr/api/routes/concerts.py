"""Concert routes: shows near the user, shows by artist, saved shows, single-show .ics."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from trackseerr import concert_store
from trackseerr.api.dependencies import get_db, require_core_tier, require_user
from trackseerr.api.routes.calendar import escape_ical_text, fold_ical_line
from trackseerr.api.schemas.concerts import ConcertShow, ConcertShowList, SavedShowResponse
from trackseerr.storage import Database
from trackseerr.storage_common import clean_library_name

router = APIRouter(dependencies=[Depends(require_user), Depends(require_core_tier)])

_SHOW_HOURS = 3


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
        "ticket_url": event.get("ticket_url"),
        "image_url": event.get("image_url"),
        "provider": event["provider"],
        "artists": artists,
        "saved": event["id"] in saved_ids,
    }


def _saved_ids(db: Database, user: dict[str, Any]) -> set[str]:
    return {e["id"] for e in db.list_saved_concert_shows(str(user["id"]))}


def _get_event(db: Database, event_id: str) -> Optional[dict[str, Any]]:
    """Fetch one event with its linked artists, or None."""
    with db._lock:
        row = db.conn.execute(
            f"SELECT {concert_store._EVENT_COLS} FROM concert_events WHERE id = ?", (str(event_id),)
        ).fetchone()
        if row is None:
            return None
        artists = db._fetch_event_artists_map([row["id"]]).get(row["id"], [])
    return db._build_event_dict(row, artists)


@router.get("/near-me", response_model=ConcertShowList)
def shows_near_me(
    days: int = Query(90, ge=1, le=365),
    limit: int = Query(60, ge=1, le=200),
    db: Database = Depends(get_db),
    user: dict[str, Any] = Depends(require_user),
) -> ConcertShowList:
    """Upcoming shows by library artists within the caller's saved radius."""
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
    return ConcertShowList(
        items=[_shape(e, user, saved) for e in events], location_set=True, location_label=loc.get("label")
    )


def _resolve_artist_id(db: Database, name: Optional[str], artist_id: Optional[str], user: dict[str, Any]) -> Optional[str]:
    """Admins may pass an artist id; otherwise a single clean_name match, else None."""
    if artist_id and _is_admin(user):
        return str(artist_id)
    key = clean_library_name(name or "")
    if not key:
        return None
    with db._lock:
        rows = db.conn.execute("SELECT id FROM library_artists WHERE clean_name = ?", (key,)).fetchall()
    return str(rows[0]["id"]) if len(rows) == 1 else None


@router.get("/artist", response_model=ConcertShowList)
def shows_for_artist(
    name: Optional[str] = Query(None),
    artist_id: Optional[str] = Query(None),
    db: Database = Depends(get_db),
    user: dict[str, Any] = Depends(require_user),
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
def saved_shows(db: Database = Depends(get_db), user: dict[str, Any] = Depends(require_user)) -> ConcertShowList:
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
    event_id: str, db: Database = Depends(get_db), user: dict[str, Any] = Depends(require_user)
) -> SavedShowResponse:
    """Save a show to the caller's list."""
    if not db.save_concert_show(str(user["id"]), event_id):
        raise HTTPException(status_code=404, detail="Show not found")
    return SavedShowResponse(event_id=event_id, saved=True)


@router.delete("/saved/{event_id}", response_model=SavedShowResponse)
def unsave_show(
    event_id: str, db: Database = Depends(get_db), user: dict[str, Any] = Depends(require_user)
) -> SavedShowResponse:
    """Remove a show from the caller's list (idempotent)."""
    db.unsave_concert_show(str(user["id"]), event_id)
    return SavedShowResponse(event_id=event_id, saved=False)


def _parse_utc(value: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _build_show_ics(event: dict[str, Any]) -> str:
    """One-VEVENT VCALENDAR for a show."""
    artists = event.get("artists") or []
    headliner = artists[0]["artist_name"] if artists else event["name"]
    venue = event.get("venue_name") or ""
    summary = f"{headliner} at {venue}" if venue else headliner
    location = ", ".join(p for p in (venue, event.get("city"), event.get("region")) if p)
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Trackseerr//Concerts//EN", "CALSCALE:GREGORIAN"]
    lines += ["BEGIN:VEVENT", f"UID:{event['id']}@trackseerr", f"DTSTAMP:{now}"]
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
    if event.get("ticket_url"):
        lines.append(f"URL:{event['ticket_url']}")
    if artists:
        lines.append(f"DESCRIPTION:{escape_ical_text(', '.join(a['artist_name'] for a in artists))}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(fold_ical_line(line) for line in lines) + "\r\n"


@router.get("/{event_id}/calendar.ics")
def show_calendar_ics(event_id: str, db: Database = Depends(get_db)) -> Response:
    """Download one show as an .ics file."""
    event = _get_event(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Show not found")
    slug = re.sub(r"[^a-z0-9]+", "-", event["name"].lower()).strip("-") or "show"
    return Response(
        content=_build_show_ics(event),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{slug}.ics"'},
    )
