"""Explain and rank concert shows for one user: why it fits, support acts, and a taste score."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Optional

from trackseerr.artist_genres import artist_genres
from trackseerr.discovery_feedback import load_feedback
from trackseerr.storage_common import clean_library_name
from trackseerr.taste_profile import TasteProfile, build_taste_profile
from trackseerr.text_fold import genre_key

logger = logging.getLogger(__name__)

_TOP_ARTISTS = 15
_TOP_GENRES = 5
_EVENT_GENRES = 3
_MAX_SUPPORT = 4
_GENRE_OVERLAP_FACTOR = 0.5


class _Context:
    """Per-call lookups: profile weights, favorites, and memoized genre reads."""

    def __init__(self, db: Any, user_id: str) -> None:
        self.db = db
        view = load_feedback(db, user_id)
        self.hidden = view.hidden_artists
        profile: TasteProfile = build_taste_profile(db, user_id, view, library_genres_only=True)
        self.artist_weight = {clean_library_name(n): w for n, w in profile.artists}
        self.top_artists = {clean_library_name(n) for n, _ in profile.artists[:_TOP_ARTISTS]}
        self.genre_weight = {genre_key(g): (g, w) for g, w in profile.genres}
        self.top_genres = {genre_key(g) for g, _ in profile.genres[:_TOP_GENRES]}
        self.favorites = {
            clean_library_name(str(f.get("name") or ""))
            for f in db.list_favorite_artists(user_id)
            if int(f.get("rating") or 0) > 0
        }
        self._genres: dict[str, list[str]] = {}
        self._in_library: dict[str, bool] = {}

    def in_library(self, clean: str) -> bool:
        if clean not in self._in_library:
            self._in_library[clean] = bool(self.db.find_library_artist_id_by_clean_name(clean))
        return self._in_library[clean]

    def genres(self, name: str) -> list[str]:
        clean = clean_library_name(name)
        if clean not in self._genres:
            self._genres[clean] = artist_genres(self.db, name, library_only=True)[:_EVENT_GENRES]
        return self._genres[clean]


def _performer_name(performer: Any) -> tuple[str, str]:
    if isinstance(performer, dict):
        return str(performer.get("name") or ""), str(performer.get("role") or "").lower()
    return str(performer or ""), ""


def _headliners(event: dict[str, Any]) -> list[str]:
    names = [str(a.get("artist_name") or "") for a in event.get("artists") or [] if a.get("role") == "headliner"]
    return [n for n in names if n.strip()]


def _support_acts(ctx: _Context, event: dict[str, Any], headliners: list[str]) -> list[str]:
    skip = {clean_library_name(h) for h in headliners}
    candidates: list[str] = []
    for performer in event.get("performers") or []:
        name, role = _performer_name(performer)
        if role != "headliner":
            candidates.append(name)
    for a in event.get("artists") or []:
        if a.get("role") != "headliner":
            candidates.append(str(a.get("artist_name") or ""))
    out: list[str] = []
    seen: set[str] = set()
    for name in candidates:
        clean = clean_library_name(name)
        if not clean or not name.strip() or clean in skip or clean in seen:
            continue
        seen.add(clean)
        if ctx.in_library(clean):
            continue
        out.append(name.strip())
        if len(out) >= _MAX_SUPPORT:
            break
    return out


def _genre_match(ctx: _Context, headliners: list[str]) -> tuple[Optional[str], float]:
    """First matching genre (display name) and the summed profile weight of every overlap."""
    first: Optional[str] = None
    total = 0.0
    seen: set[str] = set()
    for name in headliners:
        for genre in ctx.genres(name):
            key = genre_key(genre)
            if key in ctx.genre_weight and key not in seen:
                seen.add(key)
                total += ctx.genre_weight[key][1]
                if first is None and key in ctx.top_genres:
                    first = ctx.genre_weight[key][0]
    return first, total


def _reason(ctx: _Context, headliners: list[str], genre: Optional[str], support: list[str]) -> Optional[str]:
    for name in headliners:
        if clean_library_name(name) in ctx.top_artists:
            return f"You play {name} a lot"
    if any(clean_library_name(n) in ctx.favorites for n in headliners):
        return "One of your favourites"
    if genre:
        return f"{genre} · one of your genres"
    if support:
        return f"With {support[0]}"
    return None


def _annotate_one(ctx: _Context, event: dict[str, Any]) -> Optional[dict[str, Any]]:
    headliners = _headliners(event)
    if any(clean_library_name(h) in ctx.hidden for h in headliners):
        return None
    support = _support_acts(ctx, event, headliners)
    genre, overlap = _genre_match(ctx, headliners)
    weight = max((ctx.artist_weight.get(clean_library_name(h), 0.0) for h in headliners), default=0.0)
    out = dict(event)
    out["support_acts"] = support
    out["reason"] = _reason(ctx, headliners, genre, support)
    out["taste_score"] = round(weight + _GENRE_OVERLAP_FACTOR * overlap, 3)
    return out


def annotate_shows(db: Any, user_id: str, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copies of ``events`` with ``support_acts``, ``reason`` and ``taste_score``; hidden-artist shows are dropped."""
    try:
        ctx = _Context(db, str(user_id))
        annotated = (_annotate_one(ctx, e) for e in events)
        return [e for e in annotated if e is not None]
    except sqlite3.Error as exc:
        logger.warning("Could not annotate shows for user %s: %s", user_id, exc)
        return events
