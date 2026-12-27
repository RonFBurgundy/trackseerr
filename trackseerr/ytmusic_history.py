"""Parse a YouTube Music listening history from a Google Takeout ``watch-history.json`` into plays.

The Takeout file mixes YouTube Music with plain YouTube. Only YouTube Music rows with a channel are kept. There is
no play length in the file, so every play has ``ms_played == 0`` (unknown); the ``time`` of a row is when the watch
started. Storage, the batch jobs and the ListenBrainz push all live in ``spotify_history`` and are shared.

``spotify_history`` imports this module lazily (inside the functions that need it), so the imports below are safe.
"""

from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from trackseerr import spotify_history
from trackseerr.storage_common import clean_library_name
from trackseerr.spotify_history import ParsedHistory, Play

SOURCE = spotify_history.YTMUSIC_SOURCE

_SPOTIFY_KEYS = ("ts", "endTime", "master_metadata_track_name")
_MUSIC_HOST = "music.youtube.com"

_KNOWN_PREFIXES = (
    "Watched ",
    "Has visto ",
    "Vous avez regardé ",
    "Hai guardato ",
    "Assistiu a ",
    "Je hebt ",
    "Obejrzano: ",
    "Просмотрено: ",
)
_KNOWN_SUFFIXES = (" angesehen", " bekeken", " をご覧になりました")

_AFFIX_MIN_LEN = 2
_AFFIX_MAX_LEN = 30
_AFFIX_SHARE = 0.9
_AFFIX_MIN_ROWS = 3

_TAG_WORDS = (
    "official video",
    "official music video",
    "official audio",
    "official lyric video",
    "lyric video",
    "lyrics",
    "visualizer",
    "official visualizer",
    "audio",
    "hd",
    "4k",
    "mv",
    "m/v",
)
_TRAILING_TAG = re.compile(
    r"\s*[(\[]\s*(?:" + "|".join(re.escape(w) for w in _TAG_WORDS) + r")\s*[)\]]\s*$",
    re.IGNORECASE,
)
_TOPIC_SUFFIX = " - Topic"
_SPLIT_DASHES = (" - ", " – ", " — ")
_PIPE_SEPARATORS = (" || ", " | ")
_QUOTE_PAIRS = (("\"", "\""), ("\u201c", "\u201d"), ("'", "'"))


def is_takeout_history(rows: list[Any]) -> bool:
    """True when the rows look like a Takeout watch history (and not a Spotify streaming history)."""
    saw_takeout = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        if any(key in row for key in _SPOTIFY_KEYS):
            return False
        if "titleUrl" in row and "time" in row:
            saw_takeout = True
    return saw_takeout


def _is_music_row(row: dict[str, Any]) -> bool:
    if row.get("header") == "YouTube Music":
        return True
    url = row.get("titleUrl")
    if not isinstance(url, str):
        return False
    try:
        return (urlparse(url).hostname or "").lower() == _MUSIC_HOST
    except ValueError:
        return False


def _channel_name(row: dict[str, Any]) -> str:
    subtitles = row.get("subtitles")
    if not isinstance(subtitles, list) or not subtitles or not isinstance(subtitles[0], dict):
        return ""
    return spotify_history._clean(subtitles[0].get("name"))


def _video_id(row: dict[str, Any]) -> Optional[str]:
    url = row.get("titleUrl")
    if not isinstance(url, str):
        return None
    try:
        values = parse_qs(urlparse(url).query).get("v")
    except ValueError:
        return None
    return values[0] if values and values[0] else None


def _common_prefix(titles: list[str]) -> str:
    first, last = min(titles), max(titles)
    n = 0
    while n < len(first) and n < len(last) and first[n] == last[n]:
        n += 1
    return first[:n]


def _detect_prefix(titles: list[str]) -> str:
    common = _common_prefix(titles)
    cut = common.rfind(" ")
    if cut < 0:
        return ""
    prefix = common[: cut + 1]
    if not _AFFIX_MIN_LEN <= len(prefix) <= _AFFIX_MAX_LEN:
        return ""
    share = sum(1 for t in titles if t.startswith(prefix)) / len(titles)
    return prefix if share >= _AFFIX_SHARE else ""


def _detect_suffix(titles: list[str]) -> str:
    reversed_titles = [t[::-1] for t in titles]
    common = _common_prefix(reversed_titles)[::-1]
    cut = common.find(" ")
    if cut < 0:
        return ""
    suffix = common[cut:]
    if not _AFFIX_MIN_LEN <= len(suffix) <= _AFFIX_MAX_LEN:
        return ""
    share = sum(1 for t in titles if t.endswith(suffix)) / len(titles)
    return suffix if share >= _AFFIX_SHARE else ""


def _best_known(titles: list[str], options: tuple[str, ...], *, at_start: bool) -> str:
    best, best_count = "", 0
    for option in options:
        count = sum(1 for t in titles if (t.startswith(option) if at_start else t.endswith(option)))
        if count > best_count:
            best, best_count = option, count
    return best


def _affix_strippers(titles: list[str]) -> tuple[str, str]:
    """The ``(prefix, suffix)`` wording around video titles in this file ("Watched ", " angesehen", ...).

    Known languages are tried first. Only when none of them matched any title is the wording detected from the
    titles themselves (the shared start or end of nearly all of them), which covers languages not on the list.
    """
    prefix = _best_known(titles, _KNOWN_PREFIXES, at_start=True)
    suffix = _best_known(titles, _KNOWN_SUFFIXES, at_start=False)
    if prefix or suffix or len(titles) < _AFFIX_MIN_ROWS:
        return prefix, suffix
    return _detect_prefix(titles), _detect_suffix(titles)


def _strip_affixes(title: str, prefix: str, suffix: str) -> str:
    if prefix and title.startswith(prefix):
        title = title[len(prefix):]
    if suffix and title.endswith(suffix):
        title = title[: -len(suffix)]
    return title.strip()


def _strip_tags(title: str) -> str:
    while True:
        stripped = _TRAILING_TAG.sub("", title)
        if stripped == title:
            return title.strip()
        title = stripped


def _split_artist_title(title: str) -> Optional[tuple[str, str]]:
    positions = [(title.find(d), d) for d in _SPLIT_DASHES if d in title]
    if not positions:
        return None
    pos, dash = min(positions)
    left, right = title[:pos].strip(), title[pos + len(dash):].strip()
    return (left, right) if left and right else None


def _channel_artist(channel: str) -> str:
    """The channel name with a trailing "VEVO" removed."""
    if channel.upper().endswith("VEVO") and len(channel) > 4:
        return channel[:-4].strip()
    return channel


def _same_name(a: str, b: str) -> bool:
    folded = clean_library_name(a)
    return bool(folded) and folded == clean_library_name(b)


def _pipe_split(channel: str, title: str) -> Optional[tuple[str, str]]:
    """Split "Channel || Title" only when the left side is the channel (pipes also appear inside real titles)."""
    for sep in _PIPE_SEPARATORS:
        left, found, right = title.partition(sep)
        if found and right.strip() and _same_name(left, channel):
            return left.strip(), right.strip()
    return None


def _unquote(title: str) -> str:
    for opening, closing in _QUOTE_PAIRS:
        if len(title) > 2 and title.startswith(opening) and title.endswith(closing):
            return title[1:-1].strip()
    return title


def _split_for_channel(channel: str, title: str) -> Optional[tuple[str, str]]:
    base = _channel_artist(channel)
    piped = _pipe_split(base, title)
    if piped is not None:
        return piped
    split = _split_artist_title(title)
    if split is None:
        return None
    left, right = split
    if _same_name(right, base) and not _same_name(left, base):
        return right, left
    return split


def _artist_and_title(channel: str, title: str) -> tuple[str, str]:
    if channel.endswith(_TOPIC_SUFFIX):
        return channel[: -len(_TOPIC_SUFFIX)].strip(), title
    split = _split_for_channel(channel, title)
    if split is not None:
        return split[0], _unquote(split[1])
    return _channel_artist(channel), _unquote(title)


def _candidate_rows(rows: list[Any], out: ParsedHistory) -> list[tuple[dict[str, Any], str, str]]:
    """Rows that are YouTube Music watches with a channel and a usable time, as ``(row, channel, raw title)``."""
    kept: list[tuple[dict[str, Any], str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            out.skipped_other += 1
            continue
        out.rows_seen += 1
        channel = _channel_name(row)
        raw_title = spotify_history._clean(row.get("title"))
        if (
            not _is_music_row(row)
            or not channel
            or not raw_title
            or spotify_history._parse_time(row.get("time")) is None
        ):
            out.skipped_other += 1
            continue
        kept.append((row, channel, raw_title))
    return kept


def parse_watch_history(rows: list[Any], out: ParsedHistory) -> None:
    """Add the YouTube Music watches in ``rows`` to ``out`` as plays (length unknown, ``ms_played`` 0)."""
    kept = _candidate_rows(rows, out)
    prefix, suffix = _affix_strippers([raw for _, _, raw in kept])
    seen: set[tuple[str, str, str]] = set()
    for row, channel, raw_title in kept:
        title = _strip_tags(_strip_affixes(raw_title, prefix, suffix))
        artist, title = _artist_and_title(channel, title)
        title = title.strip()
        played = spotify_history._parse_time(row.get("time"))
        if not artist or not title or played is None:
            out.skipped_other += 1
            continue
        key = (artist, title, played.isoformat())
        if key in seen:
            out.skipped_other += 1
            continue
        seen.add(key)
        out.plays.append(Play(artist, title, None, played, 0, None, SOURCE, _video_id(row)))
