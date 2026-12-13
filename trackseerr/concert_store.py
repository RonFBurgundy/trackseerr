"""Concert store mixin for TrackSeerr database.

Provides persistence and queries for user concert locations, concert events,
artist links, saved shows, and calendar feed tokens.
"""

from __future__ import annotations

import hmac
import json
import logging
import math
from typing import Any
from urllib.parse import urlsplit

from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

_EARTH_RADIUS_KM = 6371.0
_KM_PER_LAT_DEG = 111.0
_MIN_RADIUS_KM = 5
_MAX_RADIUS_KM = 500

_LOCATION_COLS = "label, latitude, longitude, country_code, radius_km, updated_at"
PROVIDER_PRIORITY = {"ticketmaster": 0, "seatgeek": 1, "edmtrain": 2, "showpass": 3, "musicbrainz": 4}

_EVENT_COLS = (
    "id, provider, provider_event_id, name, starts_at, local_date, "
    "venue_name, city, region, country_code, latitude, longitude, "
    "ticket_url, image_url, performers_json, fetched_at"
)


def safe_http_url(url: Any) -> str | None:
    """Return an http(s) URL with CR/LF/NUL stripped, or None if invalid or unsafe."""
    if not isinstance(url, str):
        return None
    cleaned = url.replace("\r", "").replace("\n", "").replace("\x00", "").strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    return cleaned


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def dedupe_event_dicts(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse the same show (first artist + date + venue) listed more than once; order is kept."""
    best: dict[tuple[str, str, str], int] = {}
    out: list[dict[str, Any]] = []
    for ev in events:
        artists = ev.get("artists") or []
        if not artists:
            out.append(ev)
            continue
        key = (str(artists[0].get("artist_id")), str(ev.get("local_date")), clean_library_name(str(ev.get("venue_name") or "")))
        idx = best.get(key)
        if idx is None:
            best[key] = len(out)
            out.append(ev)
        elif _event_rank(ev) < _event_rank(out[idx]):
            out[idx] = ev
    return out


def _event_rank(ev: dict[str, Any]) -> tuple[int, int, int]:
    return (
        0 if ev.get("saved_at") else 1,
        PROVIDER_PRIORITY.get(str(ev.get("provider")), 99),
        0 if ev.get("ticket_url") else 1,
    )


def _decode_performers(raw: str | None) -> list[Any]:
    """Decode performers_json into a list, logging and falling back on invalid JSON."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (json.JSONDecodeError, TypeError) as exc:
        logger.warning("Invalid performers_json in concert_events: %s", exc)
        return []


def _bbox_clauses(latitude: float, longitude: float, radius_km: float) -> tuple[list[str], list[Any]]:
    """Build SQL bounding-box WHERE clauses and params for (latitude, longitude, radius_km)."""
    lat_delta = float(radius_km) / _KM_PER_LAT_DEG
    min_lat = max(-90.0, float(latitude) - lat_delta)
    max_lat = min(90.0, float(latitude) + lat_delta)
    clauses = ["ce.latitude IS NOT NULL", "ce.longitude IS NOT NULL", "ce.latitude BETWEEN ? AND ?"]
    params: list[Any] = [min_lat, max_lat]

    cos_lat = abs(math.cos(math.radians(float(latitude))))
    if cos_lat >= 1e-6:
        lon_delta = float(radius_km) / (_KM_PER_LAT_DEG * cos_lat)
        if lon_delta < 180.0:
            min_lon = float(longitude) - lon_delta
            max_lon = float(longitude) + lon_delta
            if min_lon >= -180.0 and max_lon <= 180.0:
                clauses.append("ce.longitude BETWEEN ? AND ?")
                params.extend([min_lon, max_lon])
            elif min_lon < -180.0:
                clauses.append("(ce.longitude >= ? OR ce.longitude <= ?)")
                params.extend([min_lon + 360.0, max_lon])
            else:
                clauses.append("(ce.longitude >= ? OR ce.longitude <= ?)")
                params.extend([min_lon, max_lon - 360.0])
    return clauses, params


class ConcertStoreMixin:
    """Mixin for Database providing concert discovery and saved-shows persistence."""

    def _fetch_event_artists_map(self, event_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Batch-fetch linked library artists for a list of event IDs."""
        if not event_ids:
            return {}
        placeholders = ",".join("?" for _ in event_ids)
        rows = self.conn.execute(
            f"SELECT cea.event_id, cea.artist_id, la.name AS artist_name, cea.role "
            f"FROM concert_event_artists cea "
            f"JOIN library_artists la ON la.id = cea.artist_id "
            f"WHERE cea.event_id IN ({placeholders}) "
            f"ORDER BY CASE cea.role WHEN 'headliner' THEN 0 ELSE 1 END, la.name",
            event_ids,
        ).fetchall()
        mapping: dict[str, list[dict[str, Any]]] = {eid: [] for eid in event_ids}
        for r in rows:
            mapping[r["event_id"]].append(
                {
                    "artist_id": r["artist_id"],
                    "artist_name": r["artist_name"],
                    "role": r["role"],
                }
            )
        return mapping

    def _build_event_dict(
        self,
        row: Any,
        artists: list[dict[str, Any]],
        distance_km: float | None = None,
    ) -> dict[str, Any]:
        """Convert a concert_events row into the standard API/store event dict."""
        item = dict(row)
        raw_performers = item.pop("performers_json", "[]")
        item["performers"] = _decode_performers(raw_performers)
        item["distance_km"] = distance_km
        item["artists"] = artists
        return item

    def get_concert_event(self, event_id: str) -> dict[str, Any] | None:
        """Return one concert event (with linked library artists) in the standard event dict shape, or None."""
        with self._lock:
            row = self.conn.execute(
                f"SELECT {_EVENT_COLS} FROM concert_events WHERE id = ?", (str(event_id),)
            ).fetchone()
            if row is None:
                return None
            artists = self._fetch_event_artists_map([row["id"]]).get(row["id"], [])
            return self._build_event_dict(row, artists)

    def find_library_artist_id_by_clean_name(self, clean: str) -> str | None:
        """Return the library artist id for a clean name when exactly one artist matches, else None."""
        with self._lock:
            rows = self.conn.execute("SELECT id FROM library_artists WHERE clean_name = ?", (str(clean),)).fetchall()
        return str(rows[0]["id"]) if len(rows) == 1 else None

    def get_concert_location(self, user_id: str) -> dict[str, Any] | None:
        """Return the saved concert location for a user, or None."""
        with self._lock:
            row = self.conn.execute(
                f"SELECT {_LOCATION_COLS} FROM user_concert_locations WHERE user_id = ?",
                (str(user_id),),
            ).fetchone()
            return dict(row) if row else None

    def set_concert_location(
        self,
        user_id: str,
        label: str,
        latitude: float,
        longitude: float,
        country_code: str | None,
        radius_km: int,
    ) -> dict[str, Any]:
        """Upsert a user's concert search location with coordinate validation and radius clamping."""
        lat = float(latitude)
        lon = float(longitude)
        if math.isnan(lat) or math.isinf(lat) or not (-90.0 <= lat <= 90.0):
            raise ValueError(f"latitude must be between -90 and 90, got {latitude!r}")
        if math.isnan(lon) or math.isinf(lon) or not (-180.0 <= lon <= 180.0):
            raise ValueError(f"longitude must be between -180 and 180, got {longitude!r}")

        clamped_radius = max(_MIN_RADIUS_KM, min(_MAX_RADIUS_KM, int(radius_km)))
        cc_clean = country_code.strip() if country_code and country_code.strip() else None

        with self._lock:
            self.conn.execute(
                "INSERT INTO user_concert_locations "
                "(user_id, label, latitude, longitude, country_code, radius_km, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "label = excluded.label, "
                "latitude = excluded.latitude, "
                "longitude = excluded.longitude, "
                "country_code = excluded.country_code, "
                "radius_km = excluded.radius_km, "
                "updated_at = CURRENT_TIMESTAMP",
                (str(user_id), str(label), lat, lon, cc_clean, clamped_radius),
            )
            self.conn.commit()
            row = self.conn.execute(
                f"SELECT {_LOCATION_COLS} FROM user_concert_locations WHERE user_id = ?",
                (str(user_id),),
            ).fetchone()
            return dict(row)

    def clear_concert_location(self, user_id: str) -> None:
        """Delete a user's saved concert location."""
        with self._lock:
            self.conn.execute("DELETE FROM user_concert_locations WHERE user_id = ?", (str(user_id),))
            self.conn.commit()

    def list_concert_locations(self) -> list[dict[str, Any]]:
        """List all users' concert locations (including user_id) for background refresh."""
        with self._lock:
            rows = self.conn.execute(
                f"SELECT user_id, {_LOCATION_COLS} FROM user_concert_locations ORDER BY user_id"
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_concert_events(self, events: list[dict[str, Any]]) -> int:
        """Insert or update concert_events by id and refresh fetched_at. Returns rows written."""
        if not events:
            return 0
        written = 0
        with self._lock:
            for event in events:
                provider = str(event["provider"])
                provider_event_id = str(event["provider_event_id"])
                event_id = str(event.get("id") or f"{provider}:{provider_event_id}")
                performers_json = json.dumps(event.get("performers") or [])
                self.conn.execute(
                    "INSERT INTO concert_events "
                    "(id, provider, provider_event_id, name, starts_at, local_date, "
                    "venue_name, city, region, country_code, latitude, longitude, "
                    "ticket_url, image_url, performers_json, fetched_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
                    "ON CONFLICT(id) DO UPDATE SET "
                    "provider = excluded.provider, "
                    "provider_event_id = excluded.provider_event_id, "
                    "name = excluded.name, "
                    "starts_at = excluded.starts_at, "
                    "local_date = excluded.local_date, "
                    "venue_name = excluded.venue_name, "
                    "city = excluded.city, "
                    "region = excluded.region, "
                    "country_code = excluded.country_code, "
                    "latitude = excluded.latitude, "
                    "longitude = excluded.longitude, "
                    "ticket_url = excluded.ticket_url, "
                    "image_url = excluded.image_url, "
                    "performers_json = excluded.performers_json, "
                    "fetched_at = CURRENT_TIMESTAMP",
                    (
                        event_id,
                        provider,
                        provider_event_id,
                        str(event["name"]),
                        event.get("starts_at"),
                        str(event["local_date"]),
                        event.get("venue_name"),
                        event.get("city"),
                        event.get("region"),
                        event.get("country_code"),
                        event.get("latitude"),
                        event.get("longitude"),
                        event.get("ticket_url"),
                        event.get("image_url"),
                        performers_json,
                    ),
                )
                written += 1
            self.conn.commit()
        return written

    def set_concert_event_artists(self, event_id: str, links: list[tuple[str, str, str]]) -> None:
        """Replace linked library artists for an event with (artist_id, performer_name, role) tuples."""
        with self._lock:
            self.conn.execute("DELETE FROM concert_event_artists WHERE event_id = ?", (str(event_id),))
            if links:
                self.conn.executemany(
                    "INSERT INTO concert_event_artists (event_id, artist_id, performer_name, role) "
                    "VALUES (?, ?, ?, ?)",
                    [(str(event_id), str(aid), str(pname), str(role)) for aid, pname, role in links],
                )
            self.conn.commit()

    def list_concert_events_near(
        self,
        latitude: float,
        longitude: float,
        radius_km: float,
        from_date: str,
        to_date: str | None = None,
        artist_ids: list[str] | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """List upcoming concert events within radius_km that match at least one linked library artist."""
        if artist_ids is not None and len(artist_ids) == 0:
            return []

        clauses, params = _bbox_clauses(latitude, longitude, radius_km)
        clauses.append("ce.local_date >= ?")
        params.append(str(from_date))
        if to_date is not None:
            clauses.append("ce.local_date <= ?")
            params.append(str(to_date))

        if artist_ids is not None:
            placeholders = ",".join("?" for _ in artist_ids)
            clauses.append(
                f"EXISTS (SELECT 1 FROM concert_event_artists cea "
                f"WHERE cea.event_id = ce.id AND cea.artist_id IN ({placeholders}))"
            )
            params.extend(str(aid) for aid in artist_ids)
        else:
            clauses.append("EXISTS (SELECT 1 FROM concert_event_artists cea WHERE cea.event_id = ce.id)")

        where_sql = " AND ".join(clauses)
        ce_cols = ", ".join(f"ce.{c.strip()}" for c in _EVENT_COLS.split(","))

        with self._lock:
            rows = self.conn.execute(
                f"SELECT {ce_cols} FROM concert_events ce "
                f"WHERE {where_sql} "
                f"ORDER BY ce.local_date ASC, ce.starts_at ASC",
                params,
            ).fetchall()

            matched: list[tuple[Any, float]] = []
            for r in rows:
                dist = _haversine_km(float(latitude), float(longitude), float(r["latitude"]), float(r["longitude"]))
                if dist <= float(radius_km):
                    matched.append((r, round(dist, 1)))
                    if len(matched) >= int(limit):
                        break

            artists_map = self._fetch_event_artists_map([r["id"] for r, _ in matched])

        return dedupe_event_dicts(
            [self._build_event_dict(r, artists_map.get(r["id"], []), distance_km=dist) for r, dist in matched]
        )

    def list_concert_events_for_artist(self, artist_id: str, from_date: str) -> list[dict[str, Any]]:
        """List upcoming concert events linked to a specific library artist."""
        ce_cols = ", ".join(f"ce.{c.strip()}" for c in _EVENT_COLS.split(","))
        with self._lock:
            rows = self.conn.execute(
                f"SELECT {ce_cols} FROM concert_events ce "
                f"JOIN concert_event_artists cea ON cea.event_id = ce.id "
                f"WHERE cea.artist_id = ? AND ce.local_date >= ? "
                f"ORDER BY ce.local_date ASC, ce.starts_at ASC",
                (str(artist_id), str(from_date)),
            ).fetchall()
            artists_map = self._fetch_event_artists_map([r["id"] for r in rows])

        return dedupe_event_dicts([self._build_event_dict(r, artists_map.get(r["id"], []), distance_km=None) for r in rows])

    def save_concert_show(self, user_id: str, event_id: str) -> bool:
        """Save a concert show for a user. Returns False if the event does not exist."""
        with self._lock:
            exists = self.conn.execute(
                "SELECT 1 FROM concert_events WHERE id = ?",
                (str(event_id),),
            ).fetchone()
            if not exists:
                return False
            self.conn.execute(
                "INSERT OR IGNORE INTO user_saved_shows (user_id, event_id) VALUES (?, ?)",
                (str(user_id), str(event_id)),
            )
            self.conn.commit()
            return True

    def unsave_concert_show(self, user_id: str, event_id: str) -> None:
        """Remove a saved concert show for a user."""
        with self._lock:
            self.conn.execute(
                "DELETE FROM user_saved_shows WHERE user_id = ? AND event_id = ?",
                (str(user_id), str(event_id)),
            )
            self.conn.commit()

    def list_saved_concert_shows(self, user_id: str, from_date: str | None = None) -> list[dict[str, Any]]:
        """List concert shows saved by a user, optionally filtered by from_date."""
        ce_cols = ", ".join(f"ce.{c.strip()}" for c in _EVENT_COLS.split(","))
        clauses = ["uss.user_id = ?"]
        params: list[Any] = [str(user_id)]
        if from_date is not None:
            clauses.append("ce.local_date >= ?")
            params.append(str(from_date))

        with self._lock:
            rows = self.conn.execute(
                f"SELECT {ce_cols}, uss.saved_at FROM concert_events ce "
                f"JOIN user_saved_shows uss ON uss.event_id = ce.id "
                f"WHERE {' AND '.join(clauses)} "
                f"ORDER BY ce.local_date ASC, ce.starts_at ASC",
                params,
            ).fetchall()
            artists_map = self._fetch_event_artists_map([r["id"] for r in rows])

        results: list[dict[str, Any]] = []
        for r in rows:
            item = self._build_event_dict(r, artists_map.get(r["id"], []), distance_km=None)
            item["saved_at"] = r["saved_at"]
            results.append(item)
        return dedupe_event_dicts(results)

    def prune_past_concert_events(self, before_date: str) -> int:
        """Delete concert events with local_date < before_date (cascades to links and saved shows)."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM concert_events WHERE local_date < ?",
                (str(before_date),),
            )
            self.conn.commit()
            return cur.rowcount

    def delete_provider_events_except(self, provider: str, keep_ids: set[str], from_date: str) -> int:
        """Delete a provider's events on/after from_date whose id is not in keep_ids."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT id FROM concert_events WHERE provider = ? AND local_date >= ? "
                "AND id NOT IN (SELECT event_id FROM user_saved_shows)",
                (provider, str(from_date)),
            ).fetchall()
            doomed = [str(r["id"]) for r in rows if str(r["id"]) not in keep_ids]
            for i in range(0, len(doomed), 500):
                chunk = doomed[i : i + 500]
                self.conn.execute(
                    f"DELETE FROM concert_events WHERE id IN ({','.join('?' for _ in chunk)})", chunk
                )
            self.conn.commit()
            return len(doomed)

    def prune_stale_provider_events(self, provider: str, older_than_iso: str) -> int:
        """Delete a provider's events fetched before ``older_than_iso`` (UTC 'YYYY-MM-DD HH:MM:SS')."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM concert_events WHERE provider = ? AND fetched_at < ?",
                (provider, str(older_than_iso)),
            )
            self.conn.commit()
            return cur.rowcount

    def set_calendar_feed_token_hash(self, user_id: str, token_hash: str) -> None:
        """Set or replace a user's hashed calendar feed token."""
        with self._lock:
            self.conn.execute(
                "INSERT INTO user_calendar_feeds (user_id, token_hash, created_at) "
                "VALUES (?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "token_hash = excluded.token_hash, "
                "created_at = CURRENT_TIMESTAMP",
                (str(user_id), str(token_hash)),
            )
            self.conn.commit()

    def get_user_id_for_feed_token_hash(self, token_hash: str) -> str | None:
        """Look up user_id by hashed calendar feed token, or None if not found."""
        candidate = str(token_hash)
        with self._lock:
            row = self.conn.execute(
                "SELECT user_id, token_hash FROM user_calendar_feeds WHERE token_hash = ?",
                (candidate,),
            ).fetchone()
        if row is None or not hmac.compare_digest(str(row[1]).encode("utf-8"), candidate.encode("utf-8")):
            return None
        return str(row[0])

    def has_calendar_feed(self, user_id: str) -> bool:
        """True when the user currently has a calendar feed token."""
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM user_calendar_feeds WHERE user_id = ?", (str(user_id),)
            ).fetchone()
            return row is not None

    def clear_calendar_feed(self, user_id: str) -> None:
        """Delete a user's calendar feed token."""
        with self._lock:
            self.conn.execute("DELETE FROM user_calendar_feeds WHERE user_id = ?", (str(user_id),))
            self.conn.commit()
