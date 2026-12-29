"""Apply a user's discovery feedback ("not for me", hidden genres, "more like this") to Discover rows and mixes.

Feedback is per user and never touches ``exclusions.py`` or creates a request.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from typing import Any, Optional

from trackseerr.artist_genres import artist_genres, genres_hit, memo_artist_genres
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FeedbackView:
    hidden_artists: frozenset[str] = frozenset()  # clean names
    hidden_genres: frozenset[str] = frozenset()  # genre keys
    more_artists: tuple[str, ...] = ()  # display names, newest first

    def __bool__(self) -> bool:
        return bool(self.hidden_artists or self.hidden_genres or self.more_artists)


def load_feedback(db: Any, user_id: str) -> FeedbackView:
    """The user's feedback as a lookup view; an empty view when it cannot be read."""
    try:
        data = db.list_discovery_feedback(str(user_id))
    except sqlite3.Error as exc:
        logger.warning("Could not load discovery feedback for user %s: %s", user_id, exc)
        return FeedbackView()
    return FeedbackView(
        hidden_artists=frozenset(r["key"] for r in data.get("hide_artist", [])),
        hidden_genres=frozenset(r["key"] for r in data.get("hide_genre", [])),
        more_artists=tuple(r["name"] for r in data.get("more_artist", [])),
    )


def item_mbid(item: dict[str, Any]) -> Optional[str]:
    mbid = str(item.get("mbid") or "").strip()
    if mbid:
        return mbid
    discovery_id = str(item.get("discovery_id") or item.get("id") or "")
    if discovery_id.startswith("musicbrainz:artist:"):
        return discovery_id.removeprefix("musicbrainz:artist:").strip() or None
    return None


def _keep_item(
    db: Any,
    view: FeedbackView,
    item: dict[str, Any],
    genre_cache: dict[str, bool],
    library_only: bool,
    genre_memo: Optional[dict[str, list[str]]],
) -> bool:
    clean = clean_library_name(str(item.get("artist") or ""))
    if not clean:
        return True
    if clean in view.hidden_artists:
        return False
    if not view.hidden_genres:
        return True
    if clean not in genre_cache:
        genres = memo_artist_genres(
            genre_memo, db, str(item.get("artist")), item_mbid(item), library_only=library_only, lookup=artist_genres
        )
        genre_cache[clean] = genres_hit(genres, set(view.hidden_genres))
    return not genre_cache[clean]


def filter_rows(
    db: Any,
    view: FeedbackView,
    rows: list[dict[str, Any]],
    *,
    library_only: bool = False,
    genre_memo: Optional[dict[str, list[str]]] = None,
) -> list[dict[str, Any]]:
    """Drop hidden artists and hidden-genre artists from every row; rows left empty are removed.

    ``library_only`` keeps genre checks off the network (request paths); ``genre_memo`` shares lookups per build.
    """
    if not view.hidden_artists and not view.hidden_genres:
        return rows
    genre_cache: dict[str, bool] = {}
    out: list[dict[str, Any]] = []
    for row in rows:
        items = [
            it for it in row.get("items") or [] if _keep_item(db, view, it, genre_cache, library_only, genre_memo)
        ]
        if items:
            out.append({**row, "items": items})
    return out
