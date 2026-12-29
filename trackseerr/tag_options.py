"""Tag-writing option constants and pure value helpers."""

from __future__ import annotations

import functools
import logging
import re
from pathlib import Path
from typing import Any

from trackseerr.text_fold import genre_key

TAG_DATE_SOURCES = ("original", "edition")
ID3_VERSIONS = ("2.4", "2.3")
TAG_GENRE_MODES = ("off", "primary", "top3")
TAG_FEATURED_ARTIST_MODES = ("same_as_files", "in_artist", "in_title", "primary_only")

TAG_OPTION_DEFAULTS: dict[str, Any] = {
    "tag_date_source": "original",
    "id3_version": "2.4",
    "tag_genre": "off",
    "tag_sort_names": False,
    "tag_featured_artists": "same_as_files",
}

logger = logging.getLogger(__name__)

_MB_GENRES_PATH = Path(__file__).resolve().parent / "data" / "mb_genres.txt"

_LEADING_ARTICLES = ("the", "a", "an")
_WORD_START_RE = re.compile(r"(^|[\s-])([^\s-])")


def id3_version_number(value: Any) -> int:
    """Return numeric ID3v2 minor version (3 for '2.3', 4 for anything else)."""
    return 3 if value == "2.3" else 4


def sort_name(value: str | None) -> str | None:
    """Return English leading-article sort form ('Smiths, The'), or None if no sort tag is needed."""
    if not value:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    parts = stripped.split(None, 1)
    if len(parts) < 2:
        return None
    article, rest = parts[0], parts[1].strip()
    if article.lower() in _LEADING_ARTICLES and rest:
        return f"{rest}, {article}"
    return None


@functools.lru_cache(maxsize=1)
def known_genres() -> frozenset[str]:
    """Official MusicBrainz genre names (lowercase); empty when the list cannot be read."""
    try:
        text = _MB_GENRES_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not load MusicBrainz genre list %s: %s", _MB_GENRES_PATH, exc)
        return frozenset()
    return frozenset(line.strip().lower() for line in text.splitlines() if line.strip())


@functools.lru_cache(maxsize=1)
def _genre_lookup() -> dict[str, str]:
    """Map ``genre_key(official)`` to the official lowercase genre name."""
    return {genre_key(name): name for name in known_genres()}


def clean_genres(raw: str | list[str] | None, limit: int | None = None) -> list[str]:
    """Keep only official MusicBrainz genre names from comma-separated text or a list.

    Names come back official, in input order, without repeats, up to ``limit``. Places and other junk are dropped;
    when the genre list cannot be loaded the result is empty rather than passing junk through.
    """
    if not raw:
        return []
    items = raw.split(",") if isinstance(raw, str) else [str(x) for x in raw]
    lookup = _genre_lookup()
    out: list[str] = []
    for item in items:
        official = lookup.get(genre_key(item))
        if official and official not in out:
            out.append(official)
            if limit is not None and len(out) >= limit:
                break
    return out


def _cap_genre(genre: str) -> str:
    """Uppercase only the first character of each space- or hyphen-separated word."""
    return _WORD_START_RE.sub(lambda m: m.group(1) + m.group(2).upper(), genre)


def pick_genres(genres: str | None, mode: str) -> list[str] | None:
    """Select and format genres from a comma-separated string according to mode ('off', 'primary', 'top3')."""
    if mode == "off":
        return None
    if not genres:
        return []
    limit = 1 if mode == "primary" else 3
    seen: set[str] = set()
    picked: list[str] = []
    allowed = known_genres()
    for raw in genres.split(","):
        cleaned = raw.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if allowed and key not in allowed:
            continue
        if key in seen:
            continue
        seen.add(key)
        picked.append(_cap_genre(cleaned))
        if len(picked) >= limit:
            break
    return picked
