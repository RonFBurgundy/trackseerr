"""Audio file to catalog track reconciliation and matching for Trackseerr."""

from collections import OrderedDict
import difflib
import logging
from pathlib import Path
import re
import threading
from typing import Any, Optional


from trackseerr.censored import censored_pattern, is_censored
from trackseerr.library import (
    FingerprintUnavailable,
    fingerprint_and_lookup,
)
from trackseerr.lidarr_release import (
    _BRACKETED,
    _DASH_SPLIT,
    _fold,
    _is_noise,
    _squash,
    norm_title,
    strip_dash_noise_parts,
    titles_match,
)
from trackseerr.media_servers.song_scoring import version_words
from trackseerr.rename_verification import _same_song
from trackseerr.search_terms import primary_artist, title_core
from trackseerr.storage import Database, clean_library_name
from trackseerr.storage_common import compact_library_name
from trackseerr.text_fold import scripts_disjoint


logger = logging.getLogger(__name__)


def reconcile_audio_file_to_track(
    meta: dict[str, Any],
    candidate_tracks: list[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Reconciles an audio file's metadata against expected library tracks; returns only the track.

    Thin wrapper over reconcile_audio_file_to_track_scored (see it for the matching hierarchy).
    """
    return reconcile_audio_file_to_track_scored(meta, candidate_tracks)[0]



def _clean_qualifier(text: str) -> str:
    if _is_noise(text):
        return ""
    kept = [_squash(p) for p in re.split(r"[,;]", text) if not _is_noise(p)]
    return " ".join(p for p in kept if p)


def _title_qualifiers(title: str) -> frozenset[str]:
    """The identity-changing qualifiers of a title (instrumental, live, remix...); noise like "remastered" is ignored."""
    folded = _fold(title)
    found = {_clean_qualifier(m.group(1)) for m in _BRACKETED.finditer(folded)}
    parts = strip_dash_noise_parts(_DASH_SPLIT.split(_BRACKETED.sub(" ", folded)))
    found.update(_clean_qualifier(p) for p in parts[1:])
    return frozenset(q for q in found if q)


def _effective_file_title(meta: dict[str, Any]) -> str:
    """The file's tag title, upgraded to the file-name title when the name carries a version qualifier the tag lacks."""
    tag_title = meta.get("title") or ""
    file_path = meta.get("file_path")
    if not file_path:
        return tag_title
    stem = Path(file_path).stem
    stem_title = stem.lstrip("0123456789 ._-)") or stem
    if not tag_title:
        return stem_title
    # Only a bracketed qualifier in the file name counts: a "Artist - Title" stem would otherwise read as a dash suffix.
    known = _title_qualifiers(tag_title)
    extra = [
        q
        for q in (_squash(m.group(1)) for m in _BRACKETED.finditer(_fold(stem_title)) if not _is_noise(m.group(1)))
        if q and q not in known
    ]
    return f"{tag_title} ({' '.join(extra)})" if extra else tag_title


def _number_match_title_ok(track_title: str, file_title: str) -> bool:
    """A disc+track number match only counts when the titles are compatible (same song, same version)."""
    if not clean_library_name(file_title):
        return True
    if (
        titles_match(track_title, file_title)
        or same_song_title(track_title, file_title)
        or same_song_title(file_title, track_title)
    ):
        return True
    if _title_qualifiers(track_title) != _title_qualifiers(file_title):
        return False
    ratio = difflib.SequenceMatcher(
        None, clean_library_name(track_title), clean_library_name(file_title)
    ).ratio()
    return ratio >= 0.85


MATCH_STRONG = "strong"



MATCH_WEAK = "weak"



MATCH_NONE = "none"


WEAK_REASONS: tuple[str, ...] = (
    "number_tie_duration",
    "number_tie_first",
    "title_duplicate",
    "title_tie_duration",
    "title_tie_first",
    "title_close",
    "title_close_tie_duration",
    "title_close_tie_first",
    "wanted_preferred",
)


def _durations_conflict(file_seconds: Any, track_seconds: Any) -> bool:
    """True only when both are numbers > 0 and abs(a - b) > max(30.0, 0.15 * max(a, b))."""
    if file_seconds is None or track_seconds is None:
        return False
    try:
        a = float(file_seconds)
        b = float(track_seconds)
    except (TypeError, ValueError):
        return False
    if a <= 0 or b <= 0:
        return False
    return abs(a - b) > max(30.0, 0.15 * max(a, b))




def _closest_by_duration(cands: list[dict[str, Any]], file_dur: Any) -> Optional[dict[str, Any]]:
    """Return the candidate with the smallest duration difference to ``file_dur``, or None if none can be compared."""
    if file_dur is None:
        return None
    with_dur = [t for t in cands if t.get("duration_seconds") is not None]
    if not with_dur:
        return None
    target = float(file_dur)
    return min(with_dur, key=lambda t: abs(float(t["duration_seconds"]) - target))


def _break_tie_by_duration(
    cands: list[dict[str, Any]],
    file_dur: Any,
    *,
    dur_reason: str,
    first_reason: str,
    allow_strong: bool = False,
    closest_on_first: bool = False,
) -> tuple[dict[str, Any], str, Optional[str]]:
    """Disambiguate tied candidates by duration (<=5s, or <=3s unique for strong when allowed)."""
    if file_dur is not None:
        target = float(file_dur)
        dur_matches = [
            t
            for t in cands
            if t.get("duration_seconds") is not None
            and abs(float(t["duration_seconds"]) - target) <= 5.0
        ]
        if allow_strong and len(dur_matches) == 1 and abs(float(dur_matches[0]["duration_seconds"]) - target) <= 3.0:
            return dur_matches[0], MATCH_STRONG, None
        if dur_matches:
            closest = _closest_by_duration(dur_matches, target)
            return closest or dur_matches[0], MATCH_WEAK, dur_reason
    if closest_on_first:
        closest = _closest_by_duration(cands, file_dur)
        if closest is not None:
            return closest, MATCH_WEAK, first_reason
    return cands[0], MATCH_WEAK, first_reason


def reconcile_audio_file_to_track_explained(  # noqa: C901
    meta: dict[str, Any],
    candidate_tracks: list[dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], str, Optional[str]]:
    """Reconciles an audio file's metadata against a list of expected library tracks.

    Matching hierarchy:
    1. Exact match on disc_number and track_number (if mutagen extracted valid track number).
    2. Title similarity match (exact compact or normalized ``titles_match`` title, or fuzzy ratio >= 0.85).
    3. Duration tolerance match (within 5 seconds) if multiple candidates match title.

    Returns (track, strength, reason). Strength is "strong" for a unique disc+track number match, a number match
    disambiguated to one by exact title, a unique compact-title match, or a title tie broken to a single
    candidate within 3.0s; "weak" for other fallback picks (ambiguous picks, multi-candidate or >3.0s duration
    tie-breaks, fuzzy matches); "none" when nothing matched. Strong and none matches yield reason=None; weak matches
    yield one of WEAK_REASONS.
    """
    if not candidate_tracks:
        return None, MATCH_NONE, None

    file_track = meta.get("track_number")
    file_disc = meta.get("disc_number") or 1
    has_valid_track_num = isinstance(file_track, int) and file_track > 0
    file_title = _effective_file_title(meta)

    # 1. Exact match on disc_number and track_number (if mutagen extracted valid track number)
    if has_valid_track_num:
        num_matches = [
            t
            for t in candidate_tracks
            if int(t.get("track_number") or 1) == file_track
            and int(t.get("disc_number") or 1) == int(file_disc)
            and _number_match_title_ok(t.get("title") or "", file_title)
        ]
        if len(num_matches) == 1:
            return num_matches[0], MATCH_STRONG, None
        elif len(num_matches) > 1:
            clean_title = clean_library_name(_fold(file_title))
            title_matches = [
                t
                for t in num_matches
                if clean_library_name(_fold(t.get("title") or "")) == clean_title
            ]
            if len(title_matches) == 1:
                return title_matches[0], MATCH_STRONG, None
            file_dur = meta.get("duration") or meta.get("duration_seconds")
            return _break_tie_by_duration(
                num_matches,
                file_dur,
                dur_reason="number_tie_duration",
                first_reason="number_tie_first",
                allow_strong=False,
                closest_on_first=True,
            )

    # 2. Clean title similarity match
    meta_title = file_title
    clean_meta = clean_library_name(meta_title)
    compact_meta = compact_library_name(_fold(meta_title))
    if not clean_meta and meta.get("file_path"):
        stem = Path(meta["file_path"]).stem
        meta_title = stem
        clean_meta = clean_library_name(stem)
        compact_meta = compact_library_name(_fold(stem))

    if clean_meta:
        file_dur = meta.get("duration") or meta.get("duration_seconds")
        # Exact folded compact title match (&/and, Pt./Part, Vol./Volume, rmx/remix, letter-adjacent $/s)
        title_hits = [
            t
            for t in candidate_tracks
            if compact_library_name(_fold(t.get("title") or "")) == compact_meta
        ]
        exact_title_matches = [
            t
            for t in title_hits
            if not _durations_conflict(file_dur, t.get("duration_seconds"))
        ]
        if len(exact_title_matches) == 1:
            if len(title_hits) == 1:
                return exact_title_matches[0], MATCH_STRONG, None
            return exact_title_matches[0], MATCH_WEAK, "title_duplicate"
        elif len(exact_title_matches) > 1:
            # 3. Duration tolerance match (within 5 seconds) if multiple candidates match title
            return _break_tie_by_duration(
                exact_title_matches,
                file_dur,
                dur_reason="title_tie_duration",
                first_reason="title_tie_first",
                allow_strong=True,
                closest_on_first=True,
            )

        # Fuzzy title match with ratio >= 0.85
        fuzzy_candidates: list[tuple[float, dict[str, Any]]] = []
        for t in candidate_tracks:
            if _durations_conflict(file_dur, t.get("duration_seconds")):
                continue
            clean_t = clean_library_name(t.get("title") or "")
            if not clean_t:
                continue
            ratio = difflib.SequenceMatcher(None, clean_t, clean_meta).ratio()
            if ratio >= 0.85:
                fuzzy_candidates.append((ratio, t))

        if fuzzy_candidates:
            fuzzy_candidates.sort(key=lambda x: x[0], reverse=True)
            top_ratio = fuzzy_candidates[0][0]
            top_matches = [t for r, t in fuzzy_candidates if abs(r - top_ratio) < 0.001]
            if len(top_matches) == 1:
                return top_matches[0], MATCH_WEAK, "title_close"

            # 3. Duration tolerance match if multiple fuzzy candidates
            return _break_tie_by_duration(
                top_matches,
                file_dur,
                dur_reason="title_close_tie_duration",
                first_reason="title_close_tie_first",
            )

    return None, MATCH_NONE, None


def reconcile_audio_file_to_track_scored(
    meta: dict[str, Any],
    candidate_tracks: list[dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], str]:
    """Reconciles an audio file's metadata against expected library tracks; returns (track, strength).

    Thin wrapper over reconcile_audio_file_to_track_explained (see it for the matching hierarchy).
    """
    track, strength, _ = reconcile_audio_file_to_track_explained(meta, candidate_tracks)
    return track, strength



FINGERPRINT_MIN_SCORE = 0.80
_LOOKUP_CACHE_MAX = 256
_LOOKUP_CACHE: OrderedDict[tuple[str, int, int, str], dict[str, Any]] = OrderedDict()
_LOOKUP_CACHE_LOCK = threading.Lock()


def _cached_lookup(file_path: Path, api_key: str) -> dict[str, Any]:
    """Looks up a file's AcoustID fingerprint with an LRU cache keyed by path, size, mtime_ns, and API key."""
    path = Path(file_path)
    try:
        st = path.stat()
    except OSError:
        return fingerprint_and_lookup(file_path, api_key)

    key = (str(path), st.st_size, st.st_mtime_ns, api_key)
    with _LOOKUP_CACHE_LOCK:
        cached = _LOOKUP_CACHE.get(key)
        if cached is not None:
            _LOOKUP_CACHE.move_to_end(key)
            return cached

    result = fingerprint_and_lookup(file_path, api_key)
    with _LOOKUP_CACHE_LOCK:
        _LOOKUP_CACHE[key] = result
        _LOOKUP_CACHE.move_to_end(key)
        if len(_LOOKUP_CACHE) > _LOOKUP_CACHE_MAX:
            _LOOKUP_CACHE.popitem(last=False)
    return result



def _title_guard_blocks(
    file_path: Path,
    file_title: Optional[str],
    tag_track: Optional[dict[str, Any]],
    candidate: dict[str, Any],
) -> bool:
    """True when the tag match agrees with file_title and the candidate names a different song."""
    if not file_title or tag_track is None:
        return False
    tag_title = tag_track.get("title") or ""
    cand_title = candidate.get("title") or ""
    if _same_song(file_title, tag_title) and not _same_song(file_title, cand_title):
        logger.info(
            "Import match for %s decided by tag-title-kept (fingerprint pointed at '%s')",
            file_path.name,
            cand_title,
        )
        return True
    return False


def _pick_recording_hit(
    good: list[dict[str, Any]],
    remaining_tracks: list[dict[str, Any]],
    file_title: Optional[str],
) -> Optional[dict[str, Any]]:
    """Selects the best recording-id match, preferring one whose title matches file_title."""
    score_rank = {m["recording_id"]: idx for idx, m in enumerate(good) if m.get("recording_id")}
    rec_hits = [t for t in remaining_tracks if t.get("mb_recording_id") in score_rank]
    if not rec_hits:
        return None
    rec_hits.sort(key=lambda t: score_rank[t["mb_recording_id"]])
    if file_title:
        for hit in rec_hits:
            if _same_song(file_title, hit.get("title") or ""):
                return hit
    return rec_hits[0]


def _pick_title_hit(
    good: list[dict[str, Any]],
    remaining_tracks: list[dict[str, Any]],
) -> Optional[tuple[dict[str, Any], str]]:
    """Selects the first unique title match among good AcoustID matches (best first)."""
    for match in good:
        raw_fp_title = match.get("title") or ""
        fp_title = clean_library_name(_fold(raw_fp_title))
        if not fp_title:
            continue
        title_hits = [t for t in remaining_tracks if clean_library_name(_fold(t.get("title") or "")) == fp_title]
        if len(title_hits) == 1:
            return title_hits[0], fp_title
    return None


def _fingerprint_fallback_match_explained(
    file_path: Path,
    media_settings: dict[str, Any],
    remaining_tracks: list[dict[str, Any]],
    tag_track: Optional[dict[str, Any]],
    strength: str,
    file_title: Optional[str] = None,
) -> tuple[Optional[dict[str, Any]], bool]:
    """Resolves a weak or missing tag match via AcoustID fingerprinting; returns ``(track, confirmed_by_fingerprint)``.

    Only runs when the tag match is not strong, import_fingerprint is 'unsure' or 'all', and an AcoustID key is set.
    ``confirmed_by_fingerprint`` is True whenever AcoustID confirmed ``tag_track`` or selected a track.
    """
    if strength == MATCH_STRONG:
        logger.info("Import match for %s decided by tag-strong", file_path.name)
        return tag_track, False
    api_key = media_settings.get("acoustid_api_key")
    if not (media_settings.get("import_fingerprint", "all") in ("unsure", "all") and api_key):
        logger.info("Import match for %s decided by tag-weak-kept (fingerprint fallback disabled)", file_path.name)
        return tag_track, False

    try:
        lookup = _cached_lookup(file_path, api_key)
    except FingerprintUnavailable as exc:
        logger.info("Import match for %s decided by tag-weak-kept (%s)", file_path.name, exc)
        return tag_track, False

    good = (
        [m for m in (lookup.get("matches") or []) if float(m.get("score") or 0.0) >= FINGERPRINT_MIN_SCORE]
        if lookup and lookup.get("status") == "ok"
        else []
    )
    if good:
        match_ids = {m["recording_id"] for m in good if m.get("recording_id")}
        if tag_track is not None and tag_track.get("mb_recording_id") in match_ids:
            logger.info("Import match for %s decided by fingerprint-confirms-tag", file_path.name)
            return tag_track, True

        rec_hit = _pick_recording_hit(good, remaining_tracks, file_title)
        if rec_hit is not None:
            if _title_guard_blocks(file_path, file_title, tag_track, rec_hit):
                return tag_track, False
            logger.info(
                "Import match for %s decided by fingerprint-recording (%s)",
                file_path.name,
                rec_hit.get("mb_recording_id"),
            )
            return rec_hit, True

        title_hit = _pick_title_hit(good, remaining_tracks)
        if title_hit is not None:
            cand, fp_title = title_hit
            if _title_guard_blocks(file_path, file_title, tag_track, cand):
                return tag_track, False
            logger.info("Import match for %s decided by fingerprint-title (%s)", file_path.name, fp_title)
            return cand, True

    logger.info("Import match for %s decided by tag-weak-kept (strength=%s)", file_path.name, strength)
    return tag_track, False


def _fingerprint_fallback_match(
    file_path: Path,
    media_settings: dict[str, Any],
    remaining_tracks: list[dict[str, Any]],
    tag_track: Optional[dict[str, Any]],
    strength: str,
    file_title: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Resolves a weak or missing tag match via AcoustID fingerprinting; returns the tag result when it cannot improve."""
    return _fingerprint_fallback_match_explained(
        file_path,
        media_settings,
        remaining_tracks,
        tag_track,
        strength,
        file_title=file_title,
    )[0]


def _has_extra_version_word(matched_title: str, track_title: str) -> bool:
    """True when the matched title contains an identity version word absent from the catalog title."""
    return bool(set(version_words(matched_title)) - set(version_words(track_title)))


def _durations_differ_too_much(file_duration: Any, catalog_duration: Any) -> bool:
    """True when both durations are positive numbers differing by more than max(12s, 5% of catalog)."""
    if file_duration is None or catalog_duration is None:
        return False
    try:
        f_dur = float(file_duration)
        c_dur = float(catalog_duration)
    except (TypeError, ValueError):
        return False
    if f_dur <= 0 or c_dur <= 0:
        return False
    return abs(f_dur - c_dur) > max(12.0, 0.05 * c_dur)


def _different_version_result(match: dict[str, Any]) -> dict[str, Any]:
    """Build a fingerprint_verdict rejection payload marked as different_version."""
    return {
        "wrong_song": {
            "title": match["title"],
            "artist": match.get("artist"),
            "score": match["score"],
            "recording_id": match.get("recording_id"),
            "different_version": True,
        },
        "acoustid_id": None,
    }


def fingerprint_verdict(
    file_path: Path,
    media_settings: dict[str, Any],
    track: Optional[dict[str, Any]],
    artist_name: Optional[str] = None,
    file_duration: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Checks AcoustID matches against a matched catalog track; returns {wrong_song, acoustid_id} or None."""
    if track is None:
        return None
    api_key = media_settings.get("acoustid_api_key")
    if media_settings.get("import_fingerprint") != "all" or not api_key:
        return None

    try:
        lookup = _cached_lookup(file_path, api_key)
    except FingerprintUnavailable as exc:
        logger.info("Wrong-song fingerprint check skipped for %s (%s)", Path(file_path).name, exc)
        return None

    if not lookup or lookup.get("status") != "ok":
        return None

    good = sorted(
        (m for m in (lookup.get("matches") or []) if float(m.get("score") or 0.0) >= FINGERPRINT_MIN_SCORE),
        key=lambda m: float(m.get("score") or 0.0),
        reverse=True,
    )
    if not good:
        return None

    track_rec_id = track.get("mb_recording_id")
    if track_rec_id:
        rec_match = next((m for m in good if m.get("recording_id") == track_rec_id), None)
        if rec_match is not None:
            return {"wrong_song": None, "acoustid_id": rec_match.get("acoustid_id")}

    track_title = track.get("title") or ""
    title_match = next(
        (
            m
            for m in good
            if m.get("title")
            and (
                same_song_title(m.get("title"), track_title)
                or same_song_title(track_title, m.get("title"))
            )
        ),
        None,
    )
    if title_match is not None:
        if track_rec_id and (
            _has_extra_version_word(title_match.get("title") or "", track_title)
            or _durations_differ_too_much(file_duration, track.get("duration_seconds"))
        ):
            logger.info(
                "Import match for %s rejected as different version: audio is %s",
                Path(file_path).name,
                title_match["title"],
            )
            return _different_version_result(title_match)
        return {"wrong_song": None, "acoustid_id": title_match.get("acoustid_id")}

    if _durations_within(file_duration, track.get("duration_seconds"), 10.0):
        related_match = next(
            (
                m
                for m in good
                if _same_artist_related_title(m.get("artist"), artist_name, m.get("title"), track_title)
                and not (track_rec_id and _has_extra_version_word(m.get("title") or "", track_title))
            ),
            None,
        )
        if related_match is not None:
            logger.info("Fingerprint title differs but same artist and related title; accepting")
            return {"wrong_song": None, "acoustid_id": related_match.get("acoustid_id")}

    best = good[0]
    if not best.get("title"):
        return None
    if scripts_disjoint(best.get("title"), track_title) and _durations_within(
        file_duration, track.get("duration_seconds"), 5.0
    ):
        logger.info(
            "Fingerprint title %r is in another script than %r and the length matches; not calling it a wrong song",
            best["title"],
            track_title,
        )
        return {"wrong_song": None, "acoustid_id": None}
    if (
        track_rec_id
        and _has_extra_version_word(best["title"], track_title)
        and same_song_title(title_core(best["title"]), title_core(track_title))
    ):
        logger.info(
            "Import match for %s rejected as different version: audio is %s",
            Path(file_path).name,
            best["title"],
        )
        return _different_version_result(best)
    logger.info("Import match for %s rejected by fingerprint: audio is %s", Path(file_path).name, best["title"])
    return {
        "wrong_song": {
            "title": best["title"],
            "artist": best.get("artist"),
            "score": best["score"],
            "recording_id": best.get("recording_id"),
        },
        "acoustid_id": None,
    }



def _album_sort_preference(db: Database, alb: dict[str, Any]) -> tuple[int, int, int, int]:
    linked = 1 if alb.get("mb_release_id") or alb.get("mb_release_group_id") else 0
    is_album = 1 if alb.get("album_type") == "album" else 0
    track_count = 0
    total = alb.get("total_tracks")
    if total is not None:
        try:
            track_count = int(total)
        except (TypeError, ValueError):
            track_count = 0
    if track_count <= 0 and alb.get("id"):
        track_count = len(db.list_library_tracks(album_id=str(alb["id"]), limit=1000))
    has_tracks = 1 if track_count > 0 else 0
    return (has_tracks, is_album, linked, track_count)


def _resolve_candidate_artist_id(
    db: Database,
    target_album: Optional[dict[str, Any]],
    art_cand: Optional[dict[str, Any]],
    art_name_cand: Optional[str],
) -> Optional[str]:
    if target_album:
        return str(target_album.get("artist_id") or "")
    if art_cand:
        return str(art_cand.get("id") or "")
    if art_name_cand:
        artist_row = db.get_library_artist_by_name(art_name_cand)
        if artist_row:
            return str(artist_row.get("id") or "")
    return None


def _find_sibling_albums(
    db: Database,
    artist_id: str,
    lookup_title: str,
    target_album: Optional[dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    norm_lookup = norm_title(lookup_title)
    if not norm_lookup:
        return target_album, []
    candidates = [
        a
        for a in db.list_library_albums(artist_id=artist_id, limit=1000)
        if norm_title(a.get("title") or "") == norm_lookup
    ]
    if not target_album and candidates:
        candidates.sort(key=lambda a: _album_sort_preference(db, a), reverse=True)
        return candidates[0], candidates[1:]
    if target_album:
        target_id = str(target_album.get("id") or "")
        return target_album, [a for a in candidates if str(a.get("id") or "") != target_id]
    return None, []


def _collect_tracks_deduped(
    db: Database,
    target_album: Optional[dict[str, Any]],
    siblings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    expected_tracks: list[dict[str, Any]] = []
    seen_track_ids: set[str] = set()
    albums = ([target_album] if target_album else []) + siblings
    for alb in albums:
        for t in db.list_library_tracks(album_id=str(alb["id"]), limit=1000):
            tid = str(t.get("id") or "")
            if not tid or tid not in seen_track_ids:
                if tid:
                    seen_track_ids.add(tid)
                expected_tracks.append(t)
    return expected_tracks


def resolve_download_expected_tracks(
    db: Database,
    item: dict[str, Any],
    req: Optional[dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    """The catalog album a native download targets and that album's tracks (the tracks the import expects).

    Resolution order: the download's album_id, its track's album, then artist name + album title.
    Returns (None, []) when the download cannot be tied to a catalog album.
    """
    target_album = None
    if item.get("album_id"):
        target_album = db.get_library_album(item["album_id"])
    elif item.get("track_id"):
        req_track = db.get_library_track(item["track_id"])
        if req_track:
            target_album = db.get_library_album(req_track["album_id"])
    if not target_album and req and req.get("id") is not None:
        cat_track_id, cat_album_id = db.get_request_catalog_link(str(req["id"]))
        if cat_track_id:
            cat_track = db.get_library_track(cat_track_id)
            if cat_track and cat_track.get("album_id"):
                target_album = db.get_library_album(str(cat_track["album_id"]))
        if not target_album and cat_album_id:
            target_album = db.get_library_album(cat_album_id)

    art_name_cand = item.get("artist") or (req.get("artist") if req else None)
    alb_title_cand = (
        (item.get("title") if item.get("item_type") == "album" else None)
        or (req.get("album") if req else None)
        or (target_album.get("title") if target_album else None)
        or (req.get("title") if req else None)
        or item.get("title")
    )
    art_cand = None
    if not target_album and art_name_cand and alb_title_cand:
        art_cand = db.get_library_artist_by_name(art_name_cand)
        if art_cand:
            target_album = db.get_library_album_by_title(art_cand["id"], alb_title_cand)

    siblings: list[dict[str, Any]] = []
    if not item.get("album_id") and alb_title_cand:
        artist_id = _resolve_candidate_artist_id(db, target_album, art_cand, art_name_cand)
        if artist_id:
            target_album, siblings = _find_sibling_albums(db, artist_id, alb_title_cand, target_album)

    expected_tracks = _collect_tracks_deduped(db, target_album, siblings)
    return target_album, expected_tracks


_LEADING_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)


def _strip_leading_article(text: str) -> str:
    return _LEADING_ARTICLE_RE.sub("", text).strip()


def same_song_title(owned_title: Any, wanted_title: Any) -> bool:
    """Returns True when owned_title and wanted_title refer to the same song."""
    if titles_match(owned_title, wanted_title):
        return True

    norm_owned = norm_title(owned_title)
    norm_wanted = norm_title(wanted_title)
    if norm_owned and norm_wanted:
        art_owned = _strip_leading_article(norm_owned)
        art_wanted = _strip_leading_article(norm_wanted)
        if art_owned and art_owned == art_wanted:
            return True

    owned_raw = str(owned_title or "")
    wanted_raw = str(wanted_title or "")
    if " / " in owned_raw and " / " not in wanted_raw:
        first_segment = owned_raw.split(" / ", 1)[0].strip()
        if titles_match(first_segment, wanted_title):
            return True

    return False


_SEQUEL_MARKERS = frozenset({"ii", "iii", "iv", "2", "3", "part", "pt", "vol", "volume", "reprise"})


def _durations_within(a: Any, b: Any, max_diff: float = 10.0) -> bool:
    """True when both durations are positive numbers within max_diff seconds."""
    if a is None or b is None:
        return False
    try:
        fa = float(a)
        fb = float(b)
    except (TypeError, ValueError):
        return False
    if fa <= 0 or fb <= 0:
        return False
    return abs(fa - fb) <= max_diff


def _artist_forms(name: str) -> set[str]:
    """Folded artist name variants: full and primary_artist, with and without leading 'the'."""
    forms: set[str] = set()
    for raw in (name, primary_artist(name)):
        cleaned = clean_library_name(raw)
        if not cleaned:
            continue
        forms.add(cleaned)
        if cleaned.startswith("the ") and len(cleaned) > 4:
            forms.add(cleaned[4:].strip())
    return forms


def _same_artist_related_title(
    match_artist: Optional[str],
    expected_artist: Optional[str],
    match_title: Optional[str],
    expected_title: Optional[str],
) -> bool:
    """True when match_artist matches expected_artist and the shorter title core is a non-sequel prefix of the longer."""
    if not match_artist or not expected_artist or not match_title or not expected_title:
        return False
    if not (_artist_forms(match_artist) & _artist_forms(expected_artist)):
        return False
    match_words = norm_title(title_core(match_title)).split()
    expected_words = norm_title(title_core(expected_title)).split()
    if not match_words or not expected_words:
        return False
    short, long = (
        (match_words, expected_words)
        if len(match_words) <= len(expected_words)
        else (expected_words, match_words)
    )
    if long[: len(short)] != short:
        return False
    extra = long[len(short) :]
    return not any(w in _SEQUEL_MARKERS for w in extra)


def _censored_titles_match(left: str, right: str) -> bool:
    """Symmetric censored-title match when qualifiers match."""
    if not left or not right:
        return False
    if _title_qualifiers(left) != _title_qualifiers(right):
        return False
    if not (is_censored(left) or is_censored(right)):
        return False
    for masked, plain in ((left, right), (right, left)):
        pattern = censored_pattern(masked)
        if pattern is not None and pattern.fullmatch(clean_library_name(plain)):
            return True
    return False


def match_owned_equivalent(
    candidates: list[dict[str, Any]],
    title: str,
    duration_seconds: Optional[float] = None,
    exclude_track_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Matches a title against candidate tracks using normalized title and duration tolerance."""
    if not norm_title(title):
        return None
    exact_matched: list[dict[str, Any]] = []
    loose_matched: list[dict[str, Any]] = []
    for track in candidates:
        if exclude_track_id is not None and str(track.get("id")) == str(exclude_track_id):
            continue
        cand_dur = track.get("duration_seconds")
        try:
            cand_dur_val = float(cand_dur) if cand_dur is not None else None
        except (ValueError, TypeError):
            cand_dur_val = None
        try:
            target_dur_val = float(duration_seconds) if duration_seconds is not None else None
        except (ValueError, TypeError):
            target_dur_val = None

        cand_title = str(track.get("title") or "")
        if titles_match(cand_title, title) or _censored_titles_match(cand_title, title):
            if (
                target_dur_val is not None
                and target_dur_val > 0
                and cand_dur_val is not None
                and cand_dur_val > 0
                and abs(target_dur_val - cand_dur_val) > 5.0
            ):
                continue
            exact_matched.append(track)
        elif same_song_title(track.get("title"), title):
            if (
                target_dur_val is not None
                and target_dur_val > 0
                and cand_dur_val is not None
                and cand_dur_val > 0
                and abs(target_dur_val - cand_dur_val) <= 5.0
            ):
                loose_matched.append(track)

    for pool in (exact_matched, loose_matched):
        if pool:
            for cand in pool:
                if cand.get("cutoff_met"):
                    return cand
            return pool[0]
    return None


def _track_title_and_duration(track: Optional[dict[str, Any]]) -> Optional[tuple[str, Optional[float]]]:
    """Extracts (title, duration_seconds) from a catalog track row when title is non-empty."""
    if not track or not track.get("title"):
        return None
    dur = track.get("duration_seconds")
    try:
        dur_val = float(dur) if dur is not None else None
    except (ValueError, TypeError):
        dur_val = None
    return (str(track["title"]), dur_val)


def wanted_song(db: Database, item: dict[str, Any]) -> tuple[Optional[str], Optional[float]]:
    """Returns the song a download was for as (title, duration_seconds).

    Resolves to (track["title"], track["duration_seconds"]) when item["track_id"] resolves
    via db.get_library_track; else (request["title"], None) via db.get_request(item["request_id"])
    when set; else (None, None). Never uses item["title"].
    """
    track_id = item.get("track_id")
    if track_id is not None:
        resolved = _track_title_and_duration(db.get_library_track(str(track_id)))
        if resolved is not None:
            return resolved
    req_id = item.get("request_id")
    if req_id is not None:
        req = db.get_request(str(req_id))
        if req and req.get("title"):
            return (req["title"], None)
    return (None, None)


def find_owned_equivalent(
    db: Database,
    artist_id: Optional[str],
    title: str,
    duration_seconds: Optional[float] = None,
    exclude_track_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Finds an already-owned track by the same artist with matching normalized title and duration."""
    if not artist_id or not norm_title(title):
        return None
    if db.get_media_management_settings().get("allow_multiple_editions"):
        return None
    candidates = db.list_filed_tracks_for_artist(str(artist_id))
    return match_owned_equivalent(
        candidates=candidates,
        title=title,
        duration_seconds=duration_seconds,
        exclude_track_id=exclude_track_id,
    )


def download_artist_id(
    db: Database,
    item: dict[str, Any],
    target_album: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """Resolves target artist ID from download track, target album, or artist name."""
    if item.get("track_id"):
        trk = db.get_library_track(str(item["track_id"]))
        if trk and trk.get("artist_id"):
            return str(trk["artist_id"])
    if target_album and target_album.get("artist_id"):
        return str(target_album["artist_id"])
    if item.get("album_id"):
        alb = db.get_library_album(str(item["album_id"]))
        if alb and alb.get("artist_id"):
            return str(alb["artist_id"])
    if item.get("artist"):
        art = db.get_library_artist_by_name(str(item["artist"]))
        if art and art.get("id"):
            return str(art["id"])
    return None


def candidate_artist_ids(
    db: Database,
    item: dict[str, Any],
    tag_artist: Optional[str] = None,
) -> list[str]:
    """De-duplicated candidate artist IDs from download item and tag artist name."""
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(aid: Optional[str]) -> None:
        if aid and aid not in seen:
            seen.add(aid)
            candidates.append(aid)

    # 1. _download_artist_id-style resolution
    _add(download_artist_id(db, item))

    # 2. primary_artist(name) for the item's artist
    item_artist = item.get("artist")
    if item_artist:
        item_artist_str = str(item_artist).strip()
        art = db.get_library_artist_by_name(item_artist_str)
        if art and art.get("id"):
            _add(str(art["id"]))
        pri = primary_artist(item_artist_str)
        if pri and pri != item_artist_str:
            art_pri = db.get_library_artist_by_name(pri)
            if art_pri and art_pri.get("id"):
                _add(str(art_pri["id"]))

    # 3. tag_artist resolution (direct name and primary_artist(name))
    if tag_artist:
        tag_artist_str = str(tag_artist).strip()
        if tag_artist_str:
            art = db.get_library_artist_by_name(tag_artist_str)
            if art and art.get("id"):
                _add(str(art["id"]))
            pri_tag = primary_artist(tag_artist_str)
            if pri_tag and pri_tag != tag_artist_str:
                art_pri = db.get_library_artist_by_name(pri_tag)
                if art_pri and art_pri.get("id"):
                    _add(str(art_pri["id"]))

    return candidates


def find_owned_for_item(
    db: Database,
    item: dict[str, Any],
    title: str,
    duration_seconds: Optional[float] = None,
    exclude_track_id: Optional[str] = None,
    tag_artist: Optional[str] = None,
    artist_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Finds an already-owned track across candidate artists matching title and duration."""
    candidates: list[str] = []
    seen: set[str] = set()
    if artist_id:
        aid = str(artist_id)
        seen.add(aid)
        candidates.append(aid)
    for aid in candidate_artist_ids(db, item, tag_artist):
        if aid not in seen:
            seen.add(aid)
            candidates.append(aid)
    for aid in candidates:
        owned = find_owned_equivalent(
            db,
            aid,
            title,
            duration_seconds=duration_seconds,
            exclude_track_id=exclude_track_id,
        )
        if owned is not None:
            return owned
    return None


_CROSS_ALBUM_DURATION_TOLERANCE = 5.0  # seconds; remasters of the same recording often differ by 3-5 s


def find_fileless_equivalent(
    db: Database,
    artist_ids: list[str],
    title: str,
    duration_seconds: Optional[float] = None,
    isrc: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Finds a unique file-less track across candidate artists matching title and duration within 5.0s.

    A title-matching candidate whose ISRC equals ``isrc`` (case-insensitive) matches regardless of duration.
    """
    if not artist_ids or not norm_title(title):
        return None
    try:
        target_dur = float(duration_seconds) if duration_seconds is not None else None
    except (ValueError, TypeError):
        target_dur = None
    want_isrc = str(isrc or "").strip().upper()
    if (target_dur is None or target_dur <= 0) and not want_isrc:
        return None

    matched: list[dict[str, Any]] = []
    seen_track_ids: set[str] = set()

    for artist_id in artist_ids:
        if not artist_id:
            continue
        tracks = db.list_fileless_tracks_for_artist(str(artist_id))
        for track in tracks:
            tid = str(track.get("id") or "")
            if not tid or tid in seen_track_ids:
                continue
            seen_track_ids.add(tid)
            if not titles_match(track.get("title"), title):
                continue
            if want_isrc and str(track.get("isrc") or "").strip().upper() == want_isrc:
                matched.append(track)
                continue
            if target_dur is None or target_dur <= 0:
                continue
            cand_dur = track.get("duration_seconds")
            try:
                cand_dur_val = float(cand_dur) if cand_dur is not None else None
            except (ValueError, TypeError):
                cand_dur_val = None
            if cand_dur_val is None or cand_dur_val <= 0:
                continue
            if abs(cand_dur_val - target_dur) <= _CROSS_ALBUM_DURATION_TOLERANCE:
                matched.append(track)

    if len(matched) == 1:
        return matched[0]
    return None


