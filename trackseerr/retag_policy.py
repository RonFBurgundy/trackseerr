"""Decides whether a file's tag differences are safe to write without asking (pure, no database or network)."""

from __future__ import annotations

from typing import Any

from trackseerr.library import primary_artist
from trackseerr.lidarr_release import titles_match
from trackseerr.track_credits import strip_trailing_feat

VERDICT_NONE = "none"
VERDICT_SAFE = "safe"
VERDICT_EDITION = "edition"
VERDICT_REVIEW = "review"
VERDICT_UNCONFIRMED = "unconfirmed"

_ALWAYS_SAFE = frozenset({"originaldate", "genre", "artistsort", "albumartistsort", "albumsort", "id3_version"})
_EMPTY_OR_EDITION = frozenset({"tracknumber", "totaltracks", "discnumber", "totaldiscs"})
_EMPTY_OR_EDITION_IDS = frozenset({"musicbrainz_trackid", "musicbrainz_albumid", "musicbrainz_releasegroupid"})
_EMPTY_OR_REVIEW_IDS = frozenset({"musicbrainz_artistid", "musicbrainz_albumartistid"})

_SAME_RELEASE_SAFE = frozenset({"tracknumber", "totaltracks", "discnumber", "totaldiscs", "musicbrainz_trackid", "date"})

_SAFE = "safe"
_EDITION = "edition"
_REVIEW = "review"


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _title_safe(current: str, proposed: str) -> bool:
    return (
        titles_match(current, proposed)
        or titles_match(current, strip_trailing_feat(proposed))
        or titles_match(strip_trailing_feat(current), proposed)
    )


def _year(value: str) -> str:
    return value[:4] if len(value) >= 4 and value[:4].isdigit() else ""


def _field_class(field: str, current: str, proposed: str, same_release: bool = False) -> str:
    """Classifies one differing field as safe, edition (wrong edition suspected) or review.

    ``same_release`` means the file already carries the linked release id, so numbering, track-id and date
    differences are stale tags rather than another edition.
    """
    if field in _ALWAYS_SAFE:
        return _SAFE
    if same_release and field in _SAME_RELEASE_SAFE:
        return _SAFE
    if field == "artist":
        if not current or primary_artist(proposed).casefold() == primary_artist(current).casefold():
            return _SAFE
        return _REVIEW
    if field == "albumartist":
        return _SAFE if not current or current.casefold() == proposed.casefold() else _REVIEW
    if field in ("title", "album"):
        return _SAFE if not current or _title_safe(current, proposed) else _REVIEW
    if field == "date":
        if not current:
            return _SAFE
        year = _year(current)
        return _SAFE if year and year == _year(proposed) else _EDITION
    if field in _EMPTY_OR_EDITION or field in _EMPTY_OR_EDITION_IDS:
        return _SAFE if not current else _EDITION
    if field in _EMPTY_OR_REVIEW_IDS:
        return _SAFE if not current else _REVIEW
    return _REVIEW


def classify_retag(
    diffs: list[dict[str, Any]], *, confirmed: bool, same_release: bool = False
) -> tuple[str, list[str]]:
    """Returns ``(verdict, reason_fields)`` for a file's tag diffs.

    ``edition`` wins over ``review``; both beat ``safe``. All-safe diffs are ``safe`` only when the song is
    ``confirmed``, otherwise ``unconfirmed``. ``reason_fields`` lists the fields behind an edition/review verdict.
    """
    if not diffs:
        return VERDICT_NONE, []
    edition: list[str] = []
    review: list[str] = []
    for diff in diffs:
        field = str(diff.get("field") or "")
        cls = _field_class(field, _text(diff.get("current")), _text(diff.get("proposed")), same_release)
        if cls == _EDITION:
            edition.append(field)
        elif cls == _REVIEW:
            review.append(field)
    if edition:
        return VERDICT_EDITION, edition
    if review:
        return VERDICT_REVIEW, review
    return (VERDICT_SAFE if confirmed else VERDICT_UNCONFIRMED), []
