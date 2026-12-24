"""Tailored per-user mixes (Discover Weekly, Daily Blend, Artist Radio) built from listen history and Deezer."""

import json
import logging
import random
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from trackseerr.artist_genres import artist_genres, genres_hit
from trackseerr.discovery_feedback import FeedbackView, load_feedback
from trackseerr.library_availability import get_item_availability
from trackseerr.recommend import score_candidates
from trackseerr.listening_playlists import listenbrainz_recommendations
from trackseerr.similar_artists import TopTrack, artist_top_tracks, similar_recordings
from trackseerr.storage_common import clean_library_name
from trackseerr.tag_options import clean_genres
from trackseerr.text_fold import genre_key
from trackseerr.models import Playlist, RequestStatus, Track
from trackseerr.media_servers import MEDIA_SERVER_SUBSONIC, MediaServerError, PlaylistSyncOptions, as_media_server
from trackseerr.redaction import redact_text, safe_exc  # noqa: F401 - pinned by test_exception_redaction
from trackseerr.item_history import TRIGGER_MIX, GrabTrigger
from trackseerr.request_submission import (
    RequestRejected,
    RequestSubmission,
    effective_quota_limits,
    run_submission_followups,
    submit_track_request,
    user_request_lock,
)

logger = logging.getLogger(__name__)

QUOTA_WINDOW_DAYS = 7
FAMILIAR_POOL_SIZE = 200
RELATED_PER_SEED = 4
TRACKS_PER_RELATED = 5
DEEP_TRACKS_FETCH = 25  # ranks 1-25 of an artist's top list are considered; ranks 6-25 are the "deeper cuts"
HEAD_PICKS = 2
DEEP_PICKS = 3
MIN_TRACKS_FOR_DEEP = 8
CF_SHARE = 0.4  # at most this share of a mix's discovery half comes from ListenBrainz recording picks
RADIO_SEED_RECORDINGS = 3
RELATED_FETCH_LIMIT = 10
DAILY_BLEND_MAX_WINDOW_DAYS = 3
MIX_SUFFIX = "TrackSeerr"

DEFAULT_NAMES = {
    "discover_weekly": f"Discover Weekly · {MIX_SUFFIX}",
    "daily_blend": f"Daily Blend · {MIX_SUFFIX}",
}


def default_mix_name(mix_type: str, seed_artist: Optional[str] = None) -> str:
    if mix_type == "artist_radio":
        return f"{(seed_artist or 'Artist').strip()} Radio · {MIX_SUFFIX}"
    return DEFAULT_NAMES.get(mix_type, f"Mix · {MIX_SUFFIX}")


class InsufficientHistoryError(Exception):
    """The user has no usable listen history to seed the mix from."""


@dataclass
class MixTrack:
    artist: str
    title: str
    album: Optional[str] = None
    origin: str = "familiar"  # "familiar" | "discovery"

    @property
    def key(self) -> tuple[str, str]:
        return (self.artist.strip().lower(), self.title.strip().lower())


@dataclass
class TailoredMixResult:
    mix_id: str
    generated_at: str
    total: int = 0
    available: int = 0
    missing: int = 0
    acquisitions_queued: int = 0
    quota_remaining: int = 0
    synced: bool = False
    sync_error: Optional[str] = None
    tracks: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Compilation
# ---------------------------------------------------------------------------


def _round_half_up(value: float) -> int:
    return int(value + 0.5)


def _interleave(familiar: list[MixTrack], discovery: list[MixTrack]) -> list[MixTrack]:
    """Deterministic even spread of discovery tracks among familiar ones."""
    total = len(familiar) + len(discovery)
    out: list[MixTrack] = []
    fi = di = 0
    for i in range(total):
        want_disc = _round_half_up((i + 1) * len(discovery) / total) if total else 0
        if (di < want_disc and di < len(discovery)) or fi >= len(familiar):
            out.append(discovery[di])
            di += 1
        else:
            out.append(familiar[fi])
            fi += 1
    return out


def _excluded_genre_keys(raw: Any) -> set[str]:
    """Compare-keys for a mix's excluded genres: official names plus anything the user typed that is not one."""
    entries = [str(g) for g in (raw or []) if str(g).strip()]
    return {genre_key(g) for g in clean_genres(entries)} | {genre_key(g) for g in entries}


def _drop_excluded(
    tracks: list[MixTrack],
    excluded: set[str],
    genre_for: Callable[[str], list[str]],
    keep: Optional[set[str]] = None,
) -> list[MixTrack]:
    """Remove tracks whose artist is dominated (top 3 genres) by an excluded genre; ``keep`` artists are exempt."""
    if not excluded:
        return tracks
    kept: list[MixTrack] = []
    for t in tracks:
        if keep and t.artist.strip().lower() in keep:
            kept.append(t)
        elif genres_hit(genre_for(t.artist), excluded):
            logger.debug("Tailored mix: dropped '%s - %s' (excluded genre)", t.artist, t.title)
        else:
            kept.append(t)
    return kept


def _focus_genre_keys(raw: Any) -> set[str]:
    """Compare-keys for a mix's "focus on" genres (official names only; an empty set means no focus)."""
    return {genre_key(g) for g in clean_genres([str(g) for g in (raw or []) if str(g).strip()])}


def _focus_tracks(
    tracks: list[MixTrack],
    included: set[str],
    genre_for: Callable[[str], list[str]],
    keep: Optional[set[str]] = None,
) -> list[MixTrack]:
    """Keep only tracks whose artist's top 3 genres hit a focus genre; ``keep`` artists are exempt. No focus = no change."""
    if not included:
        return tracks
    return [
        t
        for t in tracks
        if (keep and t.artist.strip().lower() in keep) or genres_hit(genre_for(t.artist), included)
    ]


def _focus_seeds(seeds: list[str], included: set[str], genre_for: Callable[[str], list[str]]) -> list[str]:
    """Prefer seeds in the focus genres; when none qualify keep them all (the candidate filter still focuses the mix)."""
    if not included:
        return seeds
    return [s for s in seeds if genres_hit(genre_for(s), included)] or seeds


def _memo_genre_lookup(db: Any, mbids: dict[str, str]) -> Callable[[str], list[str]]:
    """Per-build artist genre lookup: each artist is resolved once, using the MBID found for it while gathering."""
    cache: dict[str, list[str]] = {}

    def genre_for(artist: str) -> list[str]:
        key = clean_library_name(artist)
        if key not in cache:
            cache[key] = artist_genres(db, artist, mbids.get(key))
        return cache[key]

    return genre_for


def _pick_tracks(tracks: list[TopTrack], rng: random.Random) -> list[TopTrack]:
    """2 of an artist's top 5 plus 3 from ranks 6-25; the plain top 5 when fewer than 8 tracks are known."""
    if len(tracks) < MIN_TRACKS_FOR_DEEP:
        return tracks[:TRACKS_PER_RELATED]
    head = tracks[:TRACKS_PER_RELATED]
    deep = tracks[TRACKS_PER_RELATED:DEEP_TRACKS_FETCH]
    picks = [head[i] for i in sorted(rng.sample(range(len(head)), min(HEAD_PICKS, len(head))))]
    picks += [deep[i] for i in sorted(rng.sample(range(len(deep)), min(DEEP_PICKS, len(deep))))]
    return picks


def _discovery_by_seed(
    db: Any,
    discovery: Any,
    seed: str,
    include_seed: bool,
    mbids: Optional[dict[str, str]] = None,
    app_config: Optional[Any] = None,
    view: Optional[FeedbackView] = None,
    rng_seed: str = "",
) -> list[MixTrack]:
    """Candidate discovery tracks for one seed: similar artists' top tracks (plus the seed's own for radio).

    Each artist contributes two of its top five and three deeper cuts (ranks 6-25), chosen deterministically from ``rng_seed``.

    ``mbids`` (when given) is filled with ``clean artist name -> mbid`` for the sources that carry one."""
    similar = score_candidates(
        db, discovery, [(seed, 1.0)], view=view, mode="close", limit=RELATED_PER_SEED,
        config=app_config, per_seed=RELATED_FETCH_LIMIT, prepool=12,
    )
    if not similar and not include_seed:
        logger.debug("Tailored mix: no similar artists for seed '%s'", seed)
        return []
    sources: list[tuple[str, Optional[str]]] = [(seed, None)] if include_seed else []
    sources.extend((a.name, a.mbid) for a in similar)
    candidates: list[MixTrack] = []
    for name, mbid in sources:
        if mbids is not None and mbid:
            mbids.setdefault(clean_library_name(name), mbid)
        top = artist_top_tracks(db, discovery, name, mbid=mbid, limit=DEEP_TRACKS_FETCH)
        for t in _pick_tracks(top, random.Random(f"{rng_seed}|{clean_library_name(name)}")):
            if t.title and t.artist:
                candidates.append(MixTrack(artist=t.artist, title=t.title, album=t.album, origin="discovery"))
    return candidates


def _recording_candidates(
    db: Any,
    discovery: Any,
    user_id: str,
    radio_seeds: list[str],
    mbids: dict[str, str],
    view: FeedbackView,
) -> list[MixTrack]:
    """Song-level discovery candidates: the owner's ListenBrainz picks, plus recordings that sessions of a radio seed's
    top three songs lead to. Empty when the owner has no ListenBrainz username and the mix is not a radio."""
    out: list[MixTrack] = []
    for item in listenbrainz_recommendations(db, user_id):
        if item.artist_name and item.track_title:
            out.append(MixTrack(item.artist_name, item.track_title, item.album_title or None, origin="discovery"))
    for seed in radio_seeds:
        tops = artist_top_tracks(db, discovery, seed, mbid=mbids.get(clean_library_name(seed)), limit=RADIO_SEED_RECORDINGS)
        for top in tops[:RADIO_SEED_RECORDINGS]:
            if not top.recording_mbid:
                continue
            for t in similar_recordings(db, top.recording_mbid):
                out.append(MixTrack(t.artist, t.title, t.album, origin="discovery"))
    return out


def _blend_recordings(
    db: Any,
    discovery: Any,
    pool: list[MixTrack],
    seen: set[tuple[str, str]],
    candidates: list[MixTrack],
    *,
    n_new: int,
    filters: Callable[[list[MixTrack]], list[MixTrack]],
    heard: Any,
) -> list[MixTrack]:
    """Spread up to ``CF_SHARE`` of the discovery half's slots over song-level candidates, interleaved with ``pool``."""
    cap = int(n_new * CF_SHARE)
    if not candidates or cap <= 0:
        return pool
    picks: list[MixTrack] = []
    for cand in filters(candidates):
        if len(picks) >= cap:
            break
        if cand.key in heard or cand.key in seen:
            continue
        if get_item_availability(db, artist_name=cand.artist, track_title=cand.title).get("in_library"):
            continue
        seen.add(cand.key)
        picks.append(cand)
    if not picks:
        return pool
    head = pool[: max(0, n_new - len(picks))]
    return _interleave(head, picks) + pool[len(head):]


def _history_seeds(db: Any, user_id: str, since_iso: str, view: FeedbackView) -> list[str]:
    """Up to 10 mix seeds: "more like this" artists, then top listens, then favorites; hidden artists never seed."""
    names = [*view.more_artists]
    names.extend(row["artist"] for row in db.top_artists(user_id, since_iso, limit=10) if row.get("artist"))
    names.extend(db.favorite_artist_names(user_id))
    seeds: list[str] = []
    have: set[str] = set()
    for name in names:
        clean = clean_library_name(name)
        if len(seeds) >= 10:
            break
        if clean and clean not in have and clean not in view.hidden_artists:
            have.add(clean)
            seeds.append(name)
    return seeds


def _drop_hidden_artists(tracks: list[MixTrack], hidden: frozenset[str]) -> list[MixTrack]:
    if not hidden:
        return tracks
    return [t for t in tracks if clean_library_name(t.artist) not in hidden]


def compile_user_mix(  # noqa: C901
    db: Any, discovery: Any, config: dict[str, Any], now: Optional[datetime] = None, app_config: Optional[Any] = None
) -> list[MixTrack]:
    """Build the track list for a mix config row. Raises InsufficientHistoryError when there is nothing to seed from."""
    now = now or datetime.now(timezone.utc)
    user_id = str(config["user_id"])
    mix_type = config["mix_type"]
    track_count = int(config.get("track_count") or 30)
    ratio = float(config.get("discovery_ratio") if config.get("discovery_ratio") is not None else 0.7)
    window_days = int(config.get("seed_window_days") or 14)
    if mix_type == "daily_blend":
        window_days = min(window_days, DAILY_BLEND_MAX_WINDOW_DAYS)
    since_iso = (now - timedelta(days=window_days)).isoformat(timespec="seconds")

    view = load_feedback(db, user_id)
    excluded = _excluded_genre_keys(config.get("excluded_genres")) | set(view.hidden_genres)
    included = _focus_genre_keys(config.get("included_genres"))
    artist_mbids: dict[str, str] = {}
    genre_for = _memo_genre_lookup(db, artist_mbids)

    # Seeds
    if mix_type == "artist_radio":
        seed_artist = (config.get("seed_artist") or "").strip()
        if not seed_artist:
            raise ValueError("seed_artist is required for artist_radio")
        seeds = [seed_artist]
    else:
        seeds = _history_seeds(db, user_id, since_iso, view)
        if excluded:
            seeds = [s for s in seeds if not genres_hit(genre_for(s), excluded)]
        if not seeds:
            raise InsufficientHistoryError("Not enough listening history to build this mix yet")
        seeds = _focus_seeds(seeds, included, genre_for)
    seed_keys = {s.strip().lower() for s in seeds}
    is_radio = mix_type == "artist_radio"
    # A radio's seed is an explicit ask, so it stays even when the artist was hidden from Discover.
    hidden = view.hidden_artists - {clean_library_name(s) for s in seeds} if is_radio else view.hidden_artists

    heard = db.heard_track_keys(user_id)

    # Resolve the related-artist names for radio's familiar filter and gather discovery candidates per seed.
    per_seed: list[list[MixTrack]] = []
    related_names: set[str] = set()
    for seed in seeds:
        candidates = _discovery_by_seed(
            db, discovery, seed, include_seed=is_radio, mbids=artist_mbids, app_config=app_config, view=view,
            rng_seed=f"{config.get('id')}|{now.date().isoformat()}",
        )
        candidates = _drop_excluded(candidates, excluded, genre_for, keep=seed_keys if is_radio else None)
        candidates = _drop_hidden_artists(candidates, hidden)
        candidates = _focus_tracks(candidates, included, genre_for, keep=seed_keys if is_radio else None)
        if is_radio:
            related_names.update(c.artist.strip().lower() for c in candidates)
        per_seed.append(candidates)

    # Discovery pool: round-robin across seeds, excluding heard / seed artists (discover_weekly) / duplicates.
    seen: set[tuple[str, str]] = set()
    discovery_pool: list[MixTrack] = []
    cursors = [0] * len(per_seed)
    progressed = True
    while progressed:
        progressed = False
        for idx, candidates in enumerate(per_seed):
            while cursors[idx] < len(candidates):
                cand = candidates[cursors[idx]]
                cursors[idx] += 1
                if cand.key in heard or cand.key in seen:
                    continue
                if mix_type == "discover_weekly" and cand.artist.strip().lower() in seed_keys:
                    continue
                seen.add(cand.key)
                discovery_pool.append(cand)
                progressed = True
                break

    discovery_pool = _blend_recordings(
        db, discovery, discovery_pool, seen,
        _recording_candidates(db, discovery, user_id, seeds if is_radio else [], artist_mbids, view),
        n_new=_round_half_up(track_count * ratio),
        filters=lambda ts: _focus_tracks(
            _drop_hidden_artists(_drop_excluded(ts, excluded, genre_for, keep=seed_keys if is_radio else None), hidden),
            included, genre_for, keep=seed_keys if is_radio else None,
        ),
        heard=heard,
    )

    # Familiar pool
    familiar_pool: list[MixTrack] = []
    familiar_seen: set[tuple[str, str]] = set()
    allowed_artists = seed_keys | related_names
    familiar_rows: list[MixTrack] = []
    for row in db.top_tracks(user_id, since_iso, limit=FAMILIAR_POOL_SIZE):
        artist, title = row.get("artist"), row.get("title")
        if not artist or not title:
            continue
        if is_radio and artist.strip().lower() not in allowed_artists:
            continue
        familiar_rows.append(MixTrack(artist=artist, title=title, album=row.get("album"), origin="familiar"))
    familiar_rows = _drop_hidden_artists(familiar_rows, hidden)
    familiar_rows = _focus_tracks(familiar_rows, included, genre_for, keep=seed_keys if is_radio else None)
    for track in _drop_excluded(familiar_rows, excluded, genre_for, keep=seed_keys if is_radio else None):
        if track.key in familiar_seen:
            continue
        familiar_seen.add(track.key)
        familiar_pool.append(track)

    # Blend
    n_new = _round_half_up(track_count * ratio)
    chosen_disc = discovery_pool[:n_new]
    chosen_fam = familiar_pool[: track_count - len(chosen_disc)]
    chosen_disc = discovery_pool[: track_count - len(chosen_fam)]
    chosen_fam_set = {t.key for t in chosen_fam}
    chosen_disc = [t for t in chosen_disc if t.key not in chosen_fam_set]
    return _interleave(chosen_fam, chosen_disc)


# ---------------------------------------------------------------------------
# Generate + sync
# ---------------------------------------------------------------------------


def _queue_acquisition(
    db: Any, app_config: Any, config_row: dict[str, Any], user: dict[str, Any], track: MixTrack
) -> Optional[RequestSubmission]:
    """Submit a track request for the mix owner through the shared request policy.

    Notifications and the native grab are deferred: the caller holds ``user_request_lock`` and must call
    ``run_submission_followups`` after releasing it. Returns the submission, or None when policy refused it
    (duplicate or already in the library); raises ``RequestRejected`` with
    code ``quota`` once the owner's request quota is exhausted. Requests of users without AUTO_APPROVE are PENDING.
    """
    try:
        submission = submit_track_request(
            db,
            app_config,
            user,
            track.title,
            track.artist,
            track.album,
            quality_profile_id=config_row.get("quality_profile_id"),
            source="mix",
            defer_followups=True,
            trigger=GrabTrigger(
                TRIGGER_MIX, ref=str(config_row["id"]), label=config_row.get("name"), actor_user_id=str(user["id"])
            ),
        )
    except RequestRejected as exc:
        if exc.code in ("duplicate", "in_library"):
            logger.info("Mix acquisition skipped (%s) for %s - %s", exc.code, track.artist, track.title)
            return None
        raise
    db.add_mix_acquisition(config_row["id"], str(submission.request["id"]))
    return submission


def _push_mix(
    db: Any,
    app_config: Any,
    mix_id: Any,
    user: dict[str, Any],
    playlist: Playlist,
    servers: list[tuple[Any, Any]],
    result: TailoredMixResult,
) -> None:
    """Push a compiled mix playlist to every configured playlist server."""
    from trackseerr.media_servers.user_logins import sync_subsonic_for_users

    options = PlaylistSyncOptions.from_config(app_config, db=db)
    multi = len(servers) > 1
    any_synced = False
    first_error: Optional[str] = None

    def _with_prefix(server_name: str, msg: str) -> str:
        return f"{server_name}: {msg}" if (multi and server_name) else msg

    for rec, adapter in servers:
        server_name = rec.name if rec is not None else ""
        try:
            if rec is not None and rec.kind == MEDIA_SERVER_SUBSONIC:
                sync_results = sync_subsonic_for_users(
                    db, app_config, rec, adapter, playlist, [user["username"]], options
                )
            else:
                sync_results = adapter.sync_playlist(playlist, [user["username"]], options)
            synced = any(r.success for r in sync_results)
            if synced:
                any_synced = True
            errors = [r.error for r in sync_results if getattr(r, "error", "")]
            if errors:
                if first_error is None:
                    first_error = _with_prefix(server_name, redact_text(str(errors[0])))
            elif not synced and first_error is None:
                first_error = _with_prefix(server_name, "Media server sync did not complete")
        except MediaServerError as exc:
            # The adapter already redacted the cause (Plex/requests text can embed the X-Plex-Token URL).
            logger.warning(
                "Tailored mix %s %s sync failed (%s)",
                mix_id,
                server_name or "media server",
                exc.safe_detail,
            )
            logger.debug("Tailored mix sync traceback", exc_info=True)
            if first_error is None:
                first_error = _with_prefix(server_name, f"Media server sync failed ({exc.safe_detail})")

    result.synced = any_synced
    result.sync_error = first_error


def generate_and_sync(
    db: Any,
    plex_client: Any,
    discovery: Any,
    config_row: dict[str, Any],
    app_config: Any,
) -> TailoredMixResult:
    """Compile a mix, split by library availability, optionally queue acquisitions, sync to Plex, persist the result."""
    now = datetime.now(timezone.utc)
    mix_id = config_row["id"]
    user_id = str(config_row["user_id"])
    tracks = compile_user_mix(db, discovery, config_row, now=now, app_config=app_config)

    # The owner row comes from the DB, never from the request context.
    user = db.get_user(user_id)
    max_weekly = int(config_row.get("max_weekly_acquisitions") or 0)
    if user is not None and not user.get("is_admin"):
        max_weekly = min(max_weekly, effective_quota_limits(db, user_id)["tracks"])
    auto_acquire = bool(config_row.get("auto_acquire_missing")) and user is not None
    since_iso = (now - timedelta(days=QUOTA_WINDOW_DAYS)).isoformat(timespec="seconds")
    used = db.count_mix_acquisitions_since(user_id, since_iso)

    out_tracks: list[dict[str, Any]] = []
    available_tracks: list[MixTrack] = []
    queued = 0
    for t in tracks:
        info = get_item_availability(db, artist_name=t.artist, track_title=t.title)
        if info.get("status") in ("available", "cutoff_unmet"):
            status_label = "available"
            available_tracks.append(t)
        else:
            status_label = "missing"
            if auto_acquire and user is not None and used + queued < max_weekly:
                try:
                    submission = None
                    with user_request_lock(user_id):
                        # Re-count under the per-user lock so concurrent generations cannot overshoot the cap.
                        if db.count_mix_acquisitions_since(user_id, since_iso) < max_weekly:
                            submission = _queue_acquisition(db, app_config, config_row, user, t)
                    if submission is not None:
                        # Network follow-ups (notifications, native grab) run outside the lock.
                        run_submission_followups(db, user, submission, source="mix", config=app_config)
                        if submission.grabbed:
                            db.update_request_status(str(submission.request["id"]), RequestStatus.PROCESSING)
                        queued += 1
                        status_label = "queued"
                except RequestRejected as exc:
                    logger.info("Mix %s: request quota reached, no further acquisitions (%s)", mix_id, exc.detail)
                    auto_acquire = False
                except (ValueError, RuntimeError) as exc:
                    logger.error("Could not queue acquisition for %s - %s: %s", t.artist, t.title, exc)
        out_tracks.append(
            {"artist": t.artist, "title": t.title, "album": t.album, "origin": t.origin, "status": status_label}
        )

    result = TailoredMixResult(
        mix_id=mix_id,
        generated_at=now.isoformat(timespec="seconds"),
        total=len(tracks),
        available=len(available_tracks),
        missing=len(tracks) - len(available_tracks),
        acquisitions_queued=queued,
        quota_remaining=max(0, max_weekly - db.count_mix_acquisitions_since(user_id, since_iso)),
        tracks=out_tracks,
    )

    from trackseerr.media_servers import registry

    if registry.is_installed():
        servers: list[tuple[Any, Any]] = list(registry.media_servers(registry.ROLE_PLAYLISTS))
        primary = registry.primary_record()
        if primary is not None:
            servers.sort(key=lambda pair: 0 if pair[0] is not None and pair[0].id == primary.id else 1)
    else:
        fallback = as_media_server(plex_client)
        servers = [(None, fallback)] if fallback is not None else []

    if not servers:
        result.sync_error = "No media server connected"
    elif not user:
        result.sync_error = "Mix owner not found"
    elif not available_tracks:
        result.sync_error = "No tracks from this mix are in the library yet"
    else:
        playlist = Playlist(
            id=f"tailored-mix-{mix_id}",
            name=config_row["name"],
            description="Generated by TrackSeerr",
            tracks=[Track(title=t.title, artist=t.artist, album=t.album or "") for t in available_tracks],
        )
        _push_mix(db, app_config, mix_id, user, playlist, servers, result)

    db.record_mix_result(mix_id, json.dumps(result.to_dict()))
    return result


__all__ = [
    "InsufficientHistoryError",
    "MixTrack",
    "TailoredMixResult",
    "compile_user_mix",
    "default_mix_name",
    "generate_and_sync",
]
