"""Quality cutoff scoring for library files and manual library-wide recheck."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from trackseerr import delay_gate
from trackseerr.acquisition_coordinator import _to_quality_profile
from trackseerr.library_manager import get_library_mode
from trackseerr.quality import evaluate_release, parse_release_title

logger = logging.getLogger(__name__)


def evaluate_file_cutoff(
    quality_input: str,
    size_bytes: int,
    profile_dict: dict[str, Any] | None,
    artist_tags: list[str],
) -> tuple[bool, str]:
    """Score a library file's quality string against a profile, ignoring format score."""
    fallback_name = quality_input or "Unknown"
    if profile_dict is None:
        return True, fallback_name
    try:
        qp = _to_quality_profile(profile_dict)
        parsed = parse_release_title(str(quality_input))
        if parsed.quality == "Unknown" and quality_input:
            parsed.quality = str(quality_input)
        eval_result = evaluate_release(
            parsed, qp, size_bytes=size_bytes, artist_tags=artist_tags
        )
        # A library file is scored from a bare quality string (its release title is unknown), so
        # its format score is 0 and could never reach ``cutoff_format_score``: judge the quality
        # tier only, i.e. treat the format-score cutoff as met.
        bd = eval_result.breakdown
        cutoff_met = bool(
            bd.quality_cutoff_met if bd is not None else eval_result.meets_cutoff
        )
        quality_name = eval_result.parsed_quality or fallback_name
        return cutoff_met, quality_name
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning(
            "Cutoff evaluation error for %r: %s. Defaulting cutoff_met=True.",
            quality_input,
            exc,
        )
        return True, fallback_name


def _resolve_profile(
    db: Any,
    qp_id: Any,
    profile_cache: dict[Any, dict[str, Any] | None],
) -> dict[str, Any] | None:
    """Resolve and cache a quality profile by ID, falling back to the default profile."""
    if qp_id in profile_cache:
        return profile_cache[qp_id]
    profile_dict = db.get_quality_profile(qp_id) if qp_id else None
    if not profile_dict:
        if None in profile_cache:
            profile_dict = profile_cache[None]
        else:
            profile_dict = db.get_default_quality_profile()
            profile_cache[None] = profile_dict
    profile_cache[qp_id] = profile_dict
    return profile_dict


def _resolve_tags(
    db: Any,
    artist_id: str,
    artist_name: str | None,
    tag_cache: dict[str, list[str]],
) -> list[str]:
    """Resolve and cache artist tags for delay/cutoff evaluation."""
    if artist_id not in tag_cache:
        tag_cache[artist_id] = delay_gate.artist_tags(db, artist_name, artist_id)
    return tag_cache[artist_id]


_FAMILY_ALIASES = {"VORBIS": "OGG", "PCM": "WAV"}
_KNOWN_FAMILIES = {"FLAC", "MP3", "ALAC", "AAC", "OGG", "OPUS", "WAV"}


def _quality_family(value: str | None) -> str | None:
    """Return normalized codec family from the first word of ``value``, or None."""
    stripped = (value or "").strip()
    if not stripped:
        return None
    first_word = stripped.split(None, 1)[0].upper()
    family = _FAMILY_ALIASES.get(first_word, first_word)
    return family if family in _KNOWN_FAMILIES else None


def _scoring_input(
    quality_name: str | None,
    codec: str | None,
    bitrate: int | None,
) -> tuple[str, bool]:
    """Return ``(quality_string_to_score, contradicted)`` trusting codec on family mismatch."""
    qn_family = _quality_family(quality_name)
    codec_family = _quality_family(codec)
    if qn_family and codec_family and qn_family != codec_family:
        if codec_family == "MP3":
            scored = f"MP3 {round(bitrate / 1000)}" if bitrate else "MP3"
        elif codec_family == "FLAC":
            scored = "FLAC"
        else:
            scored = str(codec).strip()
        return scored, True
    return str(quality_name or codec or ""), False


def _score_batch(
    db: Any,
    batch: list[dict[str, Any]],
    profile_cache: dict[Any, dict[str, Any] | None],
    tag_cache: dict[str, list[str]],
) -> tuple[list[tuple[str, bool, str | None]], int, int, int]:
    """Score one batch of library file rows and return ``(updates, below, meets, fixed)``."""
    updates: list[tuple[str, bool, str | None]] = []
    now_below = 0
    now_meets = 0
    quality_name_fixed = 0
    for row in batch:
        quality_input, contradicted = _scoring_input(
            row.get("quality_name"),
            row.get("codec"),
            row.get("bitrate"),
        )
        size_bytes = int(row.get("size_bytes") or 0)
        artist_id = str(row.get("artist_id") or "")
        profile = _resolve_profile(db, row.get("quality_profile_id"), profile_cache)
        tags = _resolve_tags(db, artist_id, row.get("artist_name"), tag_cache)
        new_met, evaluated_name = evaluate_file_cutoff(quality_input, size_bytes, profile, tags)
        old_met = bool(row.get("cutoff_met"))
        if new_met != old_met or contradicted:
            fixed_name = evaluated_name if contradicted else None
            updates.append((str(row["id"]), new_met, fixed_name))
            if contradicted:
                quality_name_fixed += 1
            if new_met != old_met:
                if new_met:
                    now_meets += 1
                else:
                    now_below += 1
    return updates, now_below, now_meets, quality_name_fixed


def run_quality_cutoff_recheck(
    db: Any,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, int]:
    """Re-score every library file against its artist's quality profile and persist changes."""
    if get_library_mode(db) == "lidarr":
        logger.info("Recheck Quality Cutoff: skipped, library is in Lidarr mode")
        return {}

    profile_cache: dict[Any, dict[str, Any] | None] = {}
    tag_cache: dict[str, list[str]] = {}
    checked = 0
    now_below_cutoff = 0
    now_meets_cutoff = 0
    quality_name_fixed = 0

    for batch in db.iter_library_files_for_cutoff(batch_size=500):
        checked += len(batch)
        updates, below_delta, meets_delta, fixed_delta = _score_batch(
            db, batch, profile_cache, tag_cache
        )
        if updates:
            db.set_library_file_cutoff(updates)
        now_below_cutoff += below_delta
        now_meets_cutoff += meets_delta
        quality_name_fixed += fixed_delta
        if should_stop is not None and should_stop():
            break

    logger.info(
        "Recheck Quality Cutoff: checked %d file(s), %d now below cutoff, %d now meet cutoff, %d quality_name fixed",
        checked,
        now_below_cutoff,
        now_meets_cutoff,
        quality_name_fixed,
    )
    return {
        "checked": checked,
        "now_below_cutoff": now_below_cutoff,
        "now_meets_cutoff": now_meets_cutoff,
        "quality_name_fixed": quality_name_fixed,
    }
