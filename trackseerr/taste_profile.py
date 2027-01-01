"""A per-user taste profile: weighted artists and genres from listens, favorites, saved shows and feedback."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import math
import sqlite3
from typing import Any, Optional

from trackseerr import listenbrainz_user_stats
from trackseerr.artist_genres import artist_genres, memo_artist_genres
from trackseerr.discovery_feedback import FeedbackView, load_feedback
from trackseerr.storage_common import clean_library_name
from trackseerr.text_fold import genre_key

logger = logging.getLogger(__name__)

_LISTEN_WINDOWS: tuple[tuple[int, float], ...] = ((30, 3.0), (90, 2.0), (365, 1.0))
_LISTEN_LIMIT = 50
_FAVORITE_FACTOR = 1.5
_SAVED_SHOW_BONUS = 2.0
_MORE_LIKE_THIS_BONUS = 4.0
_GENRE_ARTISTS = 30
_GENRE_POSITION_FACTORS: tuple[float, ...] = (1.0, 0.6, 0.3)
_LIKED_GENRE_FRACTION = 0.25


@dataclass(frozen=True)
class TasteProfile:
    artists: tuple[tuple[str, float], ...]  # (display name, weight) best first
    genres: tuple[tuple[str, float], ...]  # (official genre, weight) best first; hidden genres excluded
    source: str = "personal"  # "library" when nothing personal was known and the shared library stood in


class _Weights:
    """Artist weights keyed by clean name, keeping the first display name seen."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}
        self.weights: dict[str, float] = {}
        self.from_library = False

    def add(self, name: str, weight: float) -> None:
        clean = clean_library_name(name)
        if not clean or not name.strip():
            return
        self.names.setdefault(clean, name.strip())
        self.weights[clean] = self.weights.get(clean, 0.0) + weight

    def merge_max(self, other: "_Weights") -> None:
        """Takes the larger weight per artist, so two views of the same listening are not counted twice."""
        for clean, weight in other.weights.items():
            self.names.setdefault(clean, other.names[clean])
            self.weights[clean] = max(self.weights.get(clean, 0.0), weight)

    def remove(self, clean: str) -> None:
        self.weights.pop(clean, None)
        self.names.pop(clean, None)

    def ranked(self) -> list[tuple[str, float]]:
        order = sorted(self.weights.items(), key=lambda kv: (-kv[1], kv[0]))
        return [(self.names[clean], weight) for clean, weight in order]


def _add_listens(
    db: Any, user_id: str, now: datetime, acc: _Weights, windows: tuple[tuple[int, float], ...] = _LISTEN_WINDOWS
) -> None:
    until = now.isoformat()
    for days, factor in windows:
        since = (now - timedelta(days=days)).isoformat()
        try:
            rows = db.top_artists(user_id, since, limit=_LISTEN_LIMIT, until_iso=until)
        except sqlite3.Error as exc:
            logger.warning("Taste profile could not read listens for user %s: %s", user_id, exc)
            return
        for row in rows:
            acc.add(str(row.get("artist") or ""), math.log1p(int(row.get("plays") or 0)) * factor)


def _add_listenbrainz(
    db: Any, user_id: str, acc: _Weights, windows: tuple[tuple[int, float], ...], fetch_remote: bool
) -> None:
    """The user's own ListenBrainz listening, weighted like local listens; the larger of the two wins per artist."""
    lb = _Weights()
    for days, factor in windows:
        try:
            rows = listenbrainz_user_stats.user_artist_stats(
                db, user_id, listenbrainz_user_stats.range_for_days(days), fetch=fetch_remote
            )
        except sqlite3.Error as exc:
            logger.warning("Taste profile could not read ListenBrainz stats for user %s: %s", user_id, exc)
            return
        for row in rows:
            lb.add(str(row.get("name") or ""), math.log1p(int(row.get("count") or 0)) * factor)
    acc.merge_max(lb)


def _history_imported(db: Any, user_id: str) -> bool:
    """True when the user's ListenBrainz plays are all in the play log, so its stats would count them twice."""
    try:
        return db.listenbrainz_history_complete(user_id)
    except sqlite3.Error as exc:
        logger.warning("Taste profile could not read the ListenBrainz import state for user %s: %s", user_id, exc)
        return False


def _add_favorites(db: Any, user_id: str, acc: _Weights) -> dict[str, float]:
    """Adds the picks and returns each one's weight by clean name (so More like this on a pick counts once)."""
    try:
        favorites = db.list_favorite_artists(user_id)
    except sqlite3.Error as exc:
        logger.warning("Taste profile could not read favorites for user %s: %s", user_id, exc)
        return {}
    weights: dict[str, float] = {}
    for fav in favorites:
        name = str(fav.get("name") or "")
        weight = float(fav.get("rating") or 0) * _FAVORITE_FACTOR
        acc.add(name, weight)
        weights[clean_library_name(name)] = weight
    return weights


def _performer_name(performer: Any) -> str:
    if isinstance(performer, dict):
        return str(performer.get("name") or "")
    return str(performer or "")


def _add_saved_shows(db: Any, user_id: str, now: datetime, acc: _Weights) -> None:
    try:
        shows = db.list_saved_concert_shows(user_id, from_date=now.date().isoformat())
    except sqlite3.Error as exc:
        logger.warning("Taste profile could not read saved shows for user %s: %s", user_id, exc)
        return
    for show in shows:
        names = {_performer_name(p) for p in show.get("performers") or []}
        names.update(str(a.get("artist_name") or "") for a in show.get("artists") or [])
        seen: set[str] = set()
        for name in sorted(n for n in names if n.strip()):
            clean = clean_library_name(name)
            if clean and clean not in seen:
                seen.add(clean)
                acc.add(name, _SAVED_SHOW_BONUS)


def _library_fallback(db: Any, acc: _Weights) -> None:
    from trackseerr.for_me import _similar_library_seeds  # local import: for_me imports this module

    try:
        seeds = _similar_library_seeds(db)
    except sqlite3.Error as exc:
        logger.warning("Taste profile could not read library artists: %s", exc)
        return
    for name in seeds:
        acc.add(name, 1.0)


def _artist_weights(
    db: Any,
    user_id: str,
    view: FeedbackView,
    now: datetime,
    windows: tuple[tuple[int, float], ...] = _LISTEN_WINDOWS,
    fetch_remote: bool = False,
    listens_only: bool = False,
) -> _Weights:
    acc = _Weights()
    _add_listens(db, user_id, now, acc, windows)
    if not listens_only:
        if not _history_imported(db, user_id):
            _add_listenbrainz(db, user_id, acc, windows, fetch_remote)
        fav_weights = _add_favorites(db, user_id, acc)
        _add_saved_shows(db, user_id, now, acc)
        for name in view.more_artists:
            # More like this also makes a favourite; keep the larger of the two weights rather than adding both.
            acc.add(name, max(0.0, _MORE_LIKE_THIS_BONUS - fav_weights.get(clean_library_name(name), 0.0)))
        if not acc.weights:
            _library_fallback(db, acc)
            acc.from_library = bool(acc.weights)
    for clean in view.hidden_artists:
        acc.remove(clean)
    return acc


def _liked_genres(db: Any, user_id: str) -> list[tuple[str, str]]:
    try:
        data = db.list_discovery_feedback(user_id)
    except sqlite3.Error as exc:
        logger.warning("Taste profile could not read liked genres for user %s: %s", user_id, exc)
        return []
    return [(str(r["key"]), str(r["name"])) for r in data.get("like_genre", [])]


def _genre_weights(
    db: Any,
    artists: list[tuple[str, float]],
    liked: list[tuple[str, str]],
    hidden: frozenset[str],
    library_only: bool = False,
    genre_memo: Optional[dict[str, list[str]]] = None,
) -> list[tuple[str, float]]:
    totals: dict[str, float] = {}
    names: dict[str, str] = {}
    for name, weight in artists[:_GENRE_ARTISTS]:
        found = memo_artist_genres(genre_memo, db, name, library_only=library_only, lookup=artist_genres)
        genres = found[: len(_GENRE_POSITION_FACTORS)]
        for genre, factor in zip(genres, _GENRE_POSITION_FACTORS):
            key = genre_key(genre)
            if not key:
                continue
            names.setdefault(key, genre)
            totals[key] = totals.get(key, 0.0) + weight * factor
    top = max(totals.values(), default=0.0)
    for key, display in liked:
        names.setdefault(key, display)
        totals[key] = totals.get(key, 0.0) + top * _LIKED_GENRE_FRACTION
    ranked = sorted(((k, w) for k, w in totals.items() if k not in hidden), key=lambda kv: (-kv[1], kv[0]))
    return [(names[k], round(w, 3)) for k, w in ranked]


def build_taste_profile(
    db: Any,
    user_id: str,
    view: Optional[FeedbackView] = None,
    now: Optional[datetime] = None,
    windows: Optional[tuple[tuple[int, float], ...]] = None,
    library_genres_only: bool = False,
    fetch_remote: bool = False,
    listens_only: bool = False,
    genre_memo: Optional[dict[str, list[str]]] = None,
) -> TasteProfile:
    """Weighted artists and genres for ``user_id``; hidden artists and genres are left out.

    ``windows`` overrides the listen windows (days, factor); None keeps the Discover default.
    ``library_genres_only`` reads genres from the library only (no MusicBrainz calls).
    ``fetch_remote`` lets the profile request the user's ListenBrainz stats; without it only cached stats count.
    ``listens_only`` restricts weights to recorded local listens (no undated favorites, shows, ListenBrainz or fallback),
    for historical point-in-time snapshots.
    """
    user_id = str(user_id)
    view = view if view is not None else load_feedback(db, user_id)
    now = now or datetime.now(timezone.utc)
    weights = _artist_weights(
        db, user_id, view, now, windows or _LISTEN_WINDOWS, fetch_remote, listens_only=listens_only
    )
    artists = weights.ranked()
    liked = [] if listens_only else _liked_genres(db, user_id)
    genres = _genre_weights(db, artists, liked, view.hidden_genres, library_genres_only, genre_memo)
    return TasteProfile(
        artists=tuple((n, round(w, 3)) for n, w in artists),
        genres=tuple(genres),
        source="library" if weights.from_library else "personal",
    )


def profile_source(db: Any, user_id: str) -> str:
    """``"library"`` when this user's taste profile would come from the shared library, else ``"personal"`` (cache only)."""
    user_id = str(user_id)
    view = load_feedback(db, user_id)
    return "library" if _artist_weights(db, user_id, view, datetime.now(timezone.utc)).from_library else "personal"


_PLAYS_WINDOW_DAYS = 90


def plays_status(db: Any, user_id: str, now: Optional[datetime] = None) -> tuple[bool, bool]:
    """``(plays_recorded, media_account_linked)``: any listen in the last 90 days, and any media server link."""
    user_id = str(user_id)
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=_PLAYS_WINDOW_DAYS)).isoformat()
    try:
        recorded = bool(db.top_artists(user_id, since, limit=1))
        linked = bool(db.list_server_user_links(user_id=user_id))
    except sqlite3.Error as exc:
        logger.warning("Could not tell whether plays are recorded for user %s: %s", user_id, exc)
        return True, True  # unknown: show no notice rather than a wrong one
    return recorded, linked
