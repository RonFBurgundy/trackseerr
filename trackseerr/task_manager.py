"""Task manager core: the registry of background tasks, persisted run history and editable schedules.

* ``TASKS`` is the one table describing every background job (kind, default interval, editable presets).
* ``record_task_run`` is the one context manager every execution path (scheduled loop iteration, manual run, startup,
  event trigger) wraps itself in. It writes a ``task_runs`` row on start and finishes it as success, failed or
  cancelled. Recording problems never break the work being recorded.
* ``effective_interval_seconds`` resolves a task's interval: DB override > config/env value > code default.
* ``wait_for_next_cycle`` is the sleep every interval loop uses. It re-reads the effective interval each second, so
  an edited schedule takes effect without a restart.

This module imports nothing heavy so any worker can import it without a cycle.
"""

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Optional, Protocol

from trackseerr.redaction import redact_text, safe_exc

logger = logging.getLogger(__name__)

KIND_INTERVAL = "interval"  # fixed period between runs
KIND_CONTINUOUS = "continuous"  # event/queue-driven loop with a short poll; only ticks that did work are recorded
KIND_MANUAL = "manual"  # runs on demand only

TRIGGER_SCHEDULED = "scheduled"
TRIGGER_MANUAL = "manual"
TRIGGER_STARTUP = "startup"
TRIGGER_EVENT = "event"

STATUS_RUNNING = "running"
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

RETENTION_DAYS = 7
PRUNE_EVERY_SECONDS = 24 * 3600
MESSAGE_LIMIT = 500
OVERRIDE_KEY_PREFIX = "task_schedule_override:"

_MIN = 60
_HOUR = 3600
_DAY = 86400
# The only intervals an admin may pick from: 5m, 15m, 30m, 1h, 2h, 6h, 12h, 24h, 3d, 7d, 14d.
ALL_PRESETS: tuple[int, ...] = (5 * _MIN, 15 * _MIN, 30 * _MIN, _HOUR, 2 * _HOUR, 6 * _HOUR, 12 * _HOUR, _DAY, 3 * _DAY, 7 * _DAY, 14 * _DAY)


def _presets(minimum: int, maximum: Optional[int] = None) -> tuple[int, ...]:
    return tuple(p for p in ALL_PRESETS if p >= minimum and (maximum is None or p <= maximum))


GROUP_LIBRARY = "library"
GROUP_ACQUISITION = "acquisition"
GROUP_METADATA = "metadata"
GROUP_MAINTENANCE = "maintenance"
GROUP_PLAYLISTS = "playlists"
GROUP_ORDER = (GROUP_LIBRARY, GROUP_ACQUISITION, GROUP_METADATA, GROUP_MAINTENANCE, GROUP_PLAYLISTS)
GROUP_LABELS = {
    GROUP_LIBRARY: "Library",
    GROUP_ACQUISITION: "Acquisition",
    GROUP_METADATA: "Metadata & art",
    GROUP_MAINTENANCE: "Maintenance",
    GROUP_PLAYLISTS: "Playlists & listening",
}


@dataclass(frozen=True)
class TaskSpec:
    id: str
    name: str
    description: str
    kind: str
    default_interval_seconds: Optional[int] = None  # code default; config/env may override it (see _CONFIG_INTERVALS)
    presets: tuple[int, ...] = ()  # empty = schedule not editable
    group: str = GROUP_MAINTENANCE
    supports_dry_run: bool = False  # a manual run can be previewed (POST /run?dry_run=true) and reports a last result

    @property
    def editable(self) -> bool:
        return self.kind == KIND_INTERVAL and bool(self.presets)


# Every background job. Keep in step with WORKER_THREAD_TASKS below (a test enforces completeness).
TASKS: dict[str, TaskSpec] = {
    spec.id: spec
    for spec in (
        # Disk scan is started by an admin (or the setup flow); there is no scheduled scan.
        TaskSpec(
            "filesystem_scan",
            "Media Library Disk Scanner",
            "Scans local audio storage, extracts Mutagen tags, and indexes media into the library catalog.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "inbox_import",
            "Inbox Import",
            "Imports CD rips and store downloads from the Inbox folder when every file matches one album; the rest wait for Manual Import.",
            KIND_INTERVAL,
            15 * _MIN,
            _presets(5 * _MIN),
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "lidarr_migration",
            "Lidarr Library Import",
            "Imports the Lidarr catalog (artists, albums, tracks, files) into TrackSeerr and switches the library manager to TrackSeerr when it finishes.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
        # Calls Spotify/Deezer/the media server: not more often than every 15m to stay clear of rate limits. Config: WAIT_SECONDS.
        TaskSpec(
            "playlist_sync",
            "Playlist Sync",
            "Syncs enabled playlists to your media server.",
            KIND_INTERVAL,
            _DAY,
            _presets(15 * _MIN),
            group=GROUP_PLAYLISTS,
        ),
        TaskSpec(
            "playlist_request_repair",
            "Repair Playlist Requests",
            "Reopens playlist requests that were marked done with a different version of the song (for example the album cut instead of the remix you asked for), and queues playlist songs that were never requested. Runs only when you start it.",
            KIND_MANUAL,
            group=GROUP_PLAYLISTS,
        ),
        # Searches indexers per wanted item: >=15m so indexer API limits are respected.
        # Config: BACKLOG_SEARCH_INTERVAL_MINUTES.
        TaskSpec(
            "wanted_backlog_sweep",
            "Monitored Missing & Upgrade Search Sweep",
            "Sweeps unfulfilled requests and missing library tracks against indexers for new releases or quality upgrades.",
            KIND_INTERVAL,
            _HOUR,
            _presets(15 * _MIN),
            group=GROUP_ACQUISITION,
        ),
        # RSS feeds are cheap but indexers ban aggressive polling: >=15m; beyond 6h it stops being "recent releases".
        # Config: RSS_SYNC_INTERVAL_MINUTES.
        TaskSpec(
            "indexer_rss_sync",
            "Torznab / Newznab RSS Sync",
            "Monitors indexer recent releases for incoming tracks and albums matching pending requests.",
            KIND_INTERVAL,
            15 * _MIN,
            _presets(15 * _MIN, 6 * _HOUR),
            group=GROUP_ACQUISITION,
        ),
        # Paced pushes into Lidarr (MusicBrainz rate limits): >=15m. Settings: Lidarr auto-trickle interval.
        TaskSpec(
            "lidarr_auto_trickle",
            "Lidarr Trickle Worker",
            "Trickles missing tracks into Lidarr with paced delays to prevent MusicBrainz rate limits.",
            KIND_INTERVAL,
            30 * _MIN,
            _presets(15 * _MIN),
            group=GROUP_LIBRARY,
        ),
        # Polls active download clients every few seconds; only ticks that found downloads are recorded.
        TaskSpec(
            "download_queue_monitor",
            "Acquisition Worker",
            "Monitors active download clients, processes finished downloads, tags audio files, and moves them to the library.",
            KIND_CONTINUOUS,
            group=GROUP_ACQUISITION,
        ),
        # Hits MusicBrainz/Deezer for every stale artist: >=6h (the worker also skips artists refreshed recently).
        TaskSpec(
            "artist_metadata_refresh",
            "Artist Metadata & Discography Refresh",
            "Refreshes artist metadata, canonical discographies, full tracklists, and artwork cache from BrainzMash / MusicBrainz and Deezer.",
            KIND_INTERVAL,
            _DAY,
            _presets(6 * _HOUR),
            group=GROUP_METADATA,
        ),
        # Calls Ticketmaster, SeatGeek, Edmtrain, Showpass and MusicBrainz: not more often than every 6h.
        TaskSpec(
            "concert_refresh",
            "Concert Refresh",
            "Finds upcoming shows by artists in your library near each user's saved city, from Ticketmaster, SeatGeek, Edmtrain, Showpass and MusicBrainz.",
            KIND_INTERVAL,
            _DAY,
            _presets(6 * _HOUR),
            group=GROUP_METADATA,
        ),
        # Builds every user's Discover page and taste map through MusicBrainz: not more often than hourly.
        TaskSpec(
            "discover_warm",
            "Discover Warm-up",
            "Builds each user's Discover page and taste map ahead of time so they open ready.",
            KIND_INTERVAL,
            6 * _HOUR,
            _presets(_HOUR),
            group=GROUP_METADATA,
        ),
        # One cheap PUT to slskd per client; imports and renames also trigger it (debounced), so daily is a safety net.
        TaskSpec(
            "slskd_share_rescan",
            "Soulseek Share Rescan",
            "Asks Soulseek (slskd) to rescan your shared folders so other users see your current files. Also runs on its own after imports, renames and moves.",
            KIND_INTERVAL,
            _DAY,
            _presets(6 * _HOUR),
            group=GROUP_LIBRARY,
        ),
        # Local file stats only and missing-only, so it may run often (>=1h); also triggered by scans and Lidarr imports.
        TaskSpec(
            "art_thumbnail_backfill",
            "Artwork Thumbnail Backfill",
            "Makes missing thumbnails for the artwork of artists and of albums you own or monitor (other albums get theirs when opened) and removes thumbnails nothing uses. Skips finished items, so it is safe to re-run.",
            KIND_INTERVAL,
            _DAY,
            _presets(_HOUR),
            group=GROUP_METADATA,
        ),
        TaskSpec(
            "unowned_art_cleanup",
            "Unowned Artwork Cleanup",
            "Deletes saved cover art for albums and artists you don't have and haven't monitored when nobody has viewed it in 90 days. It downloads again if someone opens it.",
            KIND_INTERVAL,
            7 * _DAY,
            _presets(_DAY),
            group=GROUP_METADATA,
        ),
        # Talks to download clients and deletes files: >=1h is plenty frequent.
        TaskSpec(
            "seed_cleanup",
            "Seed Cleanup",
            "Removes finished torrents per the 'When seeding is done' setting and flags torrents TrackSeerr no longer tracks for review.",
            KIND_INTERVAL,
            _DAY,
            _presets(_HOUR),
            group=GROUP_MAINTENANCE,
        ),
        # Reads torrent pack file lists from pack-scanning indexers.
        TaskSpec(
            "pack_index",
            "Pack Index",
            "Reads the file lists of pack and pool torrents from indexers set to index packs, so songs inside them can be found. Only the small .torrent files are downloaded.",
            KIND_INTERVAL,
            6 * _HOUR,
            _presets(_HOUR),
            group=GROUP_ACQUISITION,
        ),
        # Walks the whole music folder and the media server index: heavy, so daily at most.
        TaskSpec(
            "library_health",
            "Library Health Check",
            "Compares the music folder with what the media server indexes and records what is missing, stale or weakly matched.",
            KIND_INTERVAL,
            7 * _DAY,
            _presets(_DAY),
            group=GROUP_MAINTENANCE,
        ),
        # Directory pruning by age; the retention days setting decides what is deleted, this only sets how often to look.
        TaskSpec(
            "recycle_bin_cleanup",
            "Recycle Bin cleanup",
            "Deletes recycle bin folders older than the configured number of days.",
            KIND_INTERVAL,
            _DAY,
            _presets(6 * _HOUR),
            group=GROUP_MAINTENANCE,
        ),
        # Polls every minute, but each stuck request backs off on its own schedule; only sweeps that re-sent
        # something are recorded.
        TaskSpec(
            "lidarr_request_retry",
            "Retry Stuck Lidarr Requests",
            "Re-sends approved requests Lidarr could not finish yet (releases still loading, rate limits, failed monitoring) on a backoff schedule. Each stuck request backs off on its own schedule (2m, 5m, 15m, 1h, 6h, then daily); Lidarr is contacted only for requests that are due.",
            KIND_CONTINUOUS,
            group=GROUP_ACQUISITION,
        ),
        # Polls every minute for delay-profile releases whose wait has passed; only ticks that released something
        # are recorded.
        TaskSpec(
            "pending_releases",
            "Delay-Profile Pending Releases",
            "Grabs releases held back by a delay profile once their wait is over, after re-checking they are still wanted.",
            KIND_CONTINUOUS,
            group=GROUP_ACQUISITION,
        ),
        # Wakes every 5 minutes; each import list has its own schedule, so only ticks that synced a list are recorded.
        TaskSpec(
            "import_list_sync",
            "Import List Sync",
            "Syncs the import lists (Spotify, Last.fm, ListenBrainz and others) that are due.",
            KIND_CONTINUOUS,
            group=GROUP_ACQUISITION,
        ),
        # Regenerates tailored mixes that are due. Generation reads listening history only: 30m to daily.
        TaskSpec(
            "mix_generation",
            "Tailored Mix Generation",
            "Regenerates the tailored mixes that are due from listening history and syncs them to the media server.",
            KIND_INTERVAL,
            _HOUR,
            _presets(30 * _MIN, _DAY),
            group=GROUP_PLAYLISTS,
        ),
        # Ticks every 30s; the history poll and forward retries gate themselves, so only ticks that did work are
        # recorded.
        TaskSpec(
            "scrobble_sync",
            "Scrobble Sync",
            "Polls the media server play history and forwards scrobbles to Last.fm and ListenBrainz, retrying failures.",
            KIND_CONTINUOUS,
            group=GROUP_PLAYLISTS,
        ),
        # Database snapshot and retention pruning: weekly default, editable presets (1d, 3d, 7d, 14d).
        TaskSpec(
            "backup",
            "Database Backup & Retention",
            "Snapshots the SQLite database with WAL safety, creates compressed backup archives, and deletes backups older than the retention period.",
            KIND_INTERVAL,
            7 * _DAY,
            _presets(_DAY),
            group=GROUP_MAINTENANCE,
        ),
        # Software update check against GitHub releases: 12h default interval, editable presets.
        TaskSpec(
            "update_check",
            "Software Update Check",
            "Checks GitHub releases for new TrackSeerr versions.",
            KIND_INTERVAL,
            12 * _HOUR,
            _presets(6 * _HOUR),
            group=GROUP_MAINTENANCE,
        ),
        TaskSpec(
            "listenbrainz_history",
            "ListenBrainz History",
            "Copies each user's ListenBrainz listens into TrackSeerr so plays from Navidrome and other players "
            "count like Plex plays.",
            KIND_INTERVAL,
            15 * _MIN,
            _presets(15 * _MIN),
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "rating_issue_sweep",
            "Low Rating Check",
            "Reads star ratings from Plex and Navidrome and opens an issue for each song or album rated at or below the threshold set on the media server.",
            KIND_INTERVAL,
            _HOUR,
            _presets(15 * _MIN),
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "health_check",
            "Health Checks",
            "Tests indexers, download clients, the media server and free disk space, and watches for stalled downloads. Sends a notification when something breaks or recovers.",
            KIND_INTERVAL,
            5 * _MIN,
            _presets(_MIN, _HOUR),
            group=GROUP_MAINTENANCE,
        ),
        TaskSpec(
            "discovery_relink",
            "Relink Deezer/iTunes ids",
            "Rewrites old Deezer and iTunes ids stored on requests, issues and alias suggestions to MusicBrainz ids, "
            "only where the match is certain. Does at most 2,000 rows a run and picks up where it stopped. Safe to re-run.",
            KIND_MANUAL,
            group=GROUP_METADATA,
            supports_dry_run=True,
        ),
        TaskSpec(
            "artist_genre_rebuild",
            "Rebuild artist genres",
            "Replaces artist genres with MusicBrainz's official genres, most-voted first. Run the dry run first.",
            KIND_MANUAL,
            group=GROUP_METADATA,
            supports_dry_run=True,
        ),
        TaskSpec(
            "track_credits_backfill",
            "Track Artist Credits Backfill",
            "Fills per-track artist credits (performer, featured, remixer) from MusicBrainz and file tags for "
            "tracks that have none. Safe to re-run.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "acoustid_contribute",
            "AcoustID Contribution",
            "Submits fingerprints of your files that have MusicBrainz recording IDs to AcoustID, "
            "skipping ones AcoustID already knows or that look mislabeled. Needs an AcoustID user key (Media Management). "
            "Resumable.",
            KIND_MANUAL,
            group=GROUP_METADATA,
        ),
        TaskSpec(
            "mb_release_match",
            "MusicBrainz Release Match",
            "Picks the MusicBrainz release for each album (from its release group) so retag can write release "
            "and recording IDs. Resumable; ~1 request/second.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "library_self_heal",
            "Library Self-Heal",
            "Repairs artists, fills MusicBrainz IDs from AcoustID, links albums and picks editions, applies the renames Rename Files marks as safe, then writes tag fixes it is sure about. Albums from a different edition go to Needs review. Pause it to stop automatic renames and tag fixes.",
            KIND_INTERVAL,
            7 * _DAY,
            _presets(_DAY),
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "library_retag",
            "Library Retag",
            "Rewrites tags (titles, numbers, dates and MusicBrainz IDs) on every library file whose tags differ from the catalog. Resumable and cancellable.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "rename_verify",
            "Rename Files Audio Check",
            "Listens to the files you picked in Rename Files with AcoustID and flags any that hold a different song.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "wrong_files_check",
            "Wrong Files Check",
            "Listens to every library file with AcoustID and lists files that hold a different song from the one they're filed as. Started from Library tools → Wrong files.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "quality_cutoff_recheck",
            "Recheck Quality Cutoff",
            "Scores every file in your library against its quality profile again, so files below the cutoff show orange and can be upgraded. Run it after changing a quality profile or after a Lidarr import. Runs only when you start it.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
        TaskSpec(
            "slskd_soften_peer_blocks",
            "Unblock Other Soulseek Users",
            "Turns old Soulseek blocks caused by a user being offline or slow into short timeouts, so those copies get tried again and only users who keep failing wait longer. Safe to run twice.",
            KIND_MANUAL,
            group=GROUP_LIBRARY,
        ),
    )
}

# Interval tasks whose period comes from config/env or settings when no override is set (returns seconds or None).
_CONFIG_INTERVALS: dict[str, Callable[[Any, Any], Optional[int]]] = {}


def _positive(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if value > 0 else None


def _sync_interval(db: Any, config: Any) -> Optional[int]:
    return _positive(getattr(config, "wait_seconds", None))


def _backlog_interval(db: Any, config: Any) -> Optional[int]:
    minutes = _positive(getattr(config, "backlog_search_interval_minutes", None))
    return minutes * 60 if minutes else None


def _rss_interval(db: Any, config: Any) -> Optional[int]:
    minutes = _positive(getattr(config, "rss_sync_interval_minutes", None))
    return minutes * 60 if minutes else None


def _trickle_interval(db: Any, config: Any) -> Optional[int]:
    minutes: Optional[int] = None
    try:
        settings = db.get_lidarr_settings()
        if isinstance(settings, dict):
            minutes = _positive(settings.get("auto_trickle_interval_minutes"))
    except sqlite3.Error as exc:
        logger.warning("Could not read the Lidarr trickle interval setting: %s", safe_exc(exc))
    if minutes is None:
        minutes = _positive(getattr(config, "lidarr_auto_trickle_interval_minutes", None))
    return minutes * 60 if minutes else None


_CONFIG_INTERVALS.update(
    {
        "playlist_sync": _sync_interval,
        "wanted_backlog_sweep": _backlog_interval,
        "indexer_rss_sync": _rss_interval,
        "lidarr_auto_trickle": _trickle_interval,
    }
)


# Every thread the package starts, mapped to the registry task it runs. tests/test_task_manager.py fails when a new
# constant-named thread appears that is in neither this table nor NON_TASK_THREADS.
WORKER_THREAD_TASKS: dict[str, str] = {
    "ScheduledSyncWorker": "playlist_sync",
    "ScheduledLidarrTrickleWorker": "lidarr_auto_trickle",
    "LidarrTrickleWorkerThread": "lidarr_auto_trickle",
    "WantedBacklogWorkerThread": "wanted_backlog_sweep",
    "WantedManualSearchThread": "wanted_backlog_sweep",
    "WantedAlbumReplacementThread": "wanted_backlog_sweep",
    "RSSSyncWorkerThread": "indexer_rss_sync",
    "ArtistRefreshWorkerThread": "artist_metadata_refresh",
    "AutoArtistHydrationThread": "artist_metadata_refresh",
    "AcquisitionWorkerThread": "download_queue_monitor",
    "PendingReleaseWorkerThread": "pending_releases",
    "ImportListWorkerThread": "import_list_sync",
    "MixWorkerThread": "mix_generation",
    "ScrobbleWorkerThread": "scrobble_sync",
    "LibraryScannerThread": "filesystem_scan",
    "LibraryHealthWorkerThread": "library_health",
    "LibraryHealthCheck": "library_health",
    "SeedCleanupWorkerThread": "seed_cleanup",
    "SeedCleanup": "seed_cleanup",
    "PackIndexWorkerThread": "pack_index",
    "ManualPackIndexTask": "pack_index",
    "RecycleBinWorkerThread": "recycle_bin_cleanup",
    "RecycleBinCleanup": "recycle_bin_cleanup",
    "InboxWorkerThread": "inbox_import",
    "InboxImport": "inbox_import",
    "ConcertRefreshWorkerThread": "concert_refresh",
    "ManualConcertRefreshTask": "concert_refresh",
    "DiscoverWarmWorkerThread": "discover_warm",
    "ManualDiscoverWarmTask": "discover_warm",
    "ManualDiscoveryRelinkTask": "discovery_relink",
    "ManualArtistGenreRebuildTask": "artist_genre_rebuild",
    "SlskdShareRescanWorkerThread": "slskd_share_rescan",
    "ManualSlskdShareRescanTask": "slskd_share_rescan",
    "ArtStartupBackfill": "art_thumbnail_backfill",
    "ArtBackfillScheduler": "art_thumbnail_backfill",
    "ArtBackfillEvent": "art_thumbnail_backfill",
    "ArtCacheCleanupScheduler": "unowned_art_cleanup",
    "ManualArtCacheCleanupTask": "unowned_art_cleanup",
    "ManualScanTask": "filesystem_scan",
    "ManualSyncTask": "playlist_sync",
    "ManualBacklogTask": "wanted_backlog_sweep",
    "ManualRSSTask": "indexer_rss_sync",
    "ManualLidarrTask": "lidarr_auto_trickle",
    "ManualRequestRetryTask": "lidarr_request_retry",
    "ManualAcquisitionTask": "download_queue_monitor",
    "ManualArtistRefreshTask": "artist_metadata_refresh",
    "ArtBackfillTask": "art_thumbnail_backfill",
    "ManualScrobbleSyncTask": "scrobble_sync",
    "ManualMixGenerationTask": "mix_generation",
    "BackupWorkerThread": "backup",
    "ManualBackupTask": "backup",
    "UpdateCheckWorkerThread": "update_check",
    "ManualUpdateCheckTask": "update_check",
    "RatingIssueWorkerThread": "rating_issue_sweep",
    "ManualRatingIssueTask": "rating_issue_sweep",
    "ListenBrainzHistoryWorkerThread": "listenbrainz_history",
    "ManualListenBrainzHistoryTask": "listenbrainz_history",
    "HealthCheckWorkerThread": "health_check",
    "ManualHealthCheckTask": "health_check",
    "ManualTrackCreditsTask": "track_credits_backfill",
    "ManualAcoustidContributeTask": "acoustid_contribute",
    "ManualMbReleaseMatchTask": "mb_release_match",
    "StartupArtistRepairTask": "mb_release_match",
    "ManualPlaylistRequestRepairTask": "playlist_request_repair",
    "ManualQualityCutoffRecheckTask": "quality_cutoff_recheck",
    "ManualSlskdSoftenPeerBlocksTask": "slskd_soften_peer_blocks",
    "LibrarySelfHealWorkerThread": "library_self_heal",
    "ManualLibrarySelfHealTask": "library_self_heal",
    "ManualLibraryRetagTask": "library_retag",
    "LidarrMigrationThread": "lidarr_migration",
    "rename-verify": "rename_verify",
    "wrong-files-check": "wrong_files_check",
}

NON_TASK_THREADS: dict[str, str] = {
    "GatewayLinkWorker": "heartbeat of the gateway process to the core; runs in the gateway, which serves no task API "
    "and keeps no run history; the core reports gateway health separately",
    "media-server-probe": "one-shot connectivity probe with a timeout, started per status request",
    "lidarr-list-refresh": "request-driven cache refresh of the Lidarr list snapshot, not a scheduled job",
    "BootInit": "one-shot post-bind startup sequence (starts the real workers), not a recurring job",
    "BootListenLog": "one-shot boot log line once the server socket is bound",
    "media-server-user-discovery": "one-shot user import when a media server connects, not a recurring job",
    "BackupRestartThread": "one-shot delay thread before sending SIGTERM after database restore, not a recurring job",
    "ImportFingerprintThread": "per-import queue that fingerprints newly imported files; driven by imports, not a scheduled job",
    "post-import-mb-link": "one-shot per import batch that links newly imported albums to MusicBrainz; not a scheduled job",
    "lb-discover-charts": "request-driven cache refresh of ListenBrainz discover charts, not a scheduled job",
    "apple-charts": "on-demand, single-flight cache warmer for Apple Music chart rows, not a scheduled job",
    "deezer-cover-warm": "on-demand, single-flight cache warmer for Deezer chart covers, not a scheduled job",
    "retag-files": "short background retag after a manual album/file action",
}


# ---------------------------------------------------------------------------------------------------------------
# Run recording
# ---------------------------------------------------------------------------------------------------------------


class TaskCancelled(Exception):
    """Raise inside ``record_task_run`` to finish the run as cancelled."""


class RunHandle:
    """Lets the body of a ``record_task_run`` block attach a message or mark the run cancelled / failed / a no-op."""

    def __init__(self) -> None:
        self.message: Optional[str] = None
        self.cancelled = False
        self.failed: Optional[str] = None  # set when the run ended badly without raising
        self.discard = False  # the run turned out to be a no-op: remove the row
        self.stop_event = threading.Event()
        self.progress_current: int = 0
        self.progress_total: Optional[int] = None
        self.stage: Optional[str] = None

    def should_stop(self) -> bool:
        return self.stop_event.is_set()

    def set_progress(self, current: int, total: Optional[int] = None) -> None:
        self.progress_current = current
        self.progress_total = total

    def set_stage(self, index: int, count: int, label: str) -> None:
        self.stage = f"Step {index} of {count} · {label}"
        self.progress_current = 0
        self.progress_total = None

    def apply_result(self, result: Any) -> None:
        """Takes the outcome from a worker's result dict (``status == already_running`` discards the run)."""
        if not isinstance(result, dict):
            return
        if result.get("status") == "already_running":
            self.discard = True
            return
        from trackseerr.job_tracker import summarize_result

        self.message = summarize_result(result)


_manual_runs: dict[str, RunHandle] = {}
_manual_runs_lock = threading.Lock()
_shutting_down = threading.Event()


def begin_shutdown() -> None:
    _shutting_down.set()


def is_shutting_down() -> bool:
    return _shutting_down.is_set()


def register_manual_run(task_id: str, handle: RunHandle) -> None:
    with _manual_runs_lock:
        _manual_runs[task_id] = handle


def unregister_manual_run(task_id: str, handle: RunHandle) -> None:
    with _manual_runs_lock:
        if _manual_runs.get(task_id) is handle:
            _manual_runs.pop(task_id, None)


def request_cancel(task_id: str) -> bool:
    with _manual_runs_lock:
        handle = _manual_runs.get(task_id)
        if handle is None:
            return False
        handle.stop_event.set()
    logger.info("Cancellation requested for manual run of task '%s'", task_id)
    return True


def is_cancellable(task_id: str) -> bool:
    with _manual_runs_lock:
        return task_id in _manual_runs


def manual_run_progress(task_id: str) -> Optional[tuple[int, Optional[int], Optional[str]]]:
    with _manual_runs_lock:
        handle = _manual_runs.get(task_id)
        if handle is None:
            return None
        if handle.progress_total is not None or handle.progress_current > 0 or handle.stage is not None:
            return (handle.progress_current, handle.progress_total, handle.stage)
        return None


def cancel_all_manual_runs() -> int:
    with _manual_runs_lock:
        handles = list(_manual_runs.values())
        for handle in handles:
            handle.stop_event.set()
        count = len(handles)
    if count > 0:
        logger.info("Cancellation requested for %d manual task run(s)", count)
    return count


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(message: Optional[str]) -> Optional[str]:
    if not message:
        return None
    return redact_text(str(message))[:MESSAGE_LIMIT]


_prune_lock = threading.Lock()
_last_prune_monotonic: Optional[float] = None


def maybe_prune(db: Any, force: bool = False) -> int:
    """Deletes runs older than RETENTION_DAYS, at most once per PRUNE_EVERY_SECONDS per process. Returns rows removed."""
    global _last_prune_monotonic
    with _prune_lock:
        now = time.monotonic()
        if not force and _last_prune_monotonic is not None and now - _last_prune_monotonic < PRUNE_EVERY_SECONDS:
            return 0
        _last_prune_monotonic = now
    cutoff = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat()
    try:
        removed = int(db.prune_task_runs(cutoff))
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("Could not prune task run history: %s", safe_exc(exc))
        return 0
    if removed:
        logger.info("Pruned %d task run(s) older than %d days", removed, RETENTION_DAYS)
    return removed


def startup_housekeeping(db: Any) -> int:
    """Marks runs a previous process left ``running`` as failed, and prunes old history. Returns rows closed."""
    closed = 0
    try:
        closed = int(db.fail_interrupted_task_runs(_now_iso(), "interrupted by restart"))
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("Could not close interrupted task runs: %s", safe_exc(exc))
    if closed:
        logger.info("Marked %d interrupted task run(s) as failed", closed)
    maybe_prune(db, force=True)
    return closed


def _begin(db: Any, task_id: str, trigger: str) -> Optional[int]:
    maybe_prune(db)
    try:
        return int(db.start_task_run(task_id, trigger, _now_iso()))
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("Could not record the start of task '%s': %s", task_id, safe_exc(exc))
        return None


TASK_FAILED_NOTIFY_COOLDOWN_SECONDS = 3600


def _notify_task_failed(db: Any, task_id: str, message: Optional[str]) -> None:
    get_kv = getattr(db, "get_kv", None)
    if callable(get_kv):
        key = f"task_failed_notified:{task_id}"
        try:
            raw = get_kv(key)
            if isinstance(raw, str):
                last_dt = datetime.fromisoformat(raw)
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - last_dt).total_seconds()
                if 0 <= age < TASK_FAILED_NOTIFY_COOLDOWN_SECONDS:
                    logger.debug(
                        "Throttling task_failed notification for '%s' (last sent %.1fs ago)",
                        task_id,
                        age,
                    )
                    return
        except (sqlite3.Error, ValueError) as exc:
            logger.debug("Could not read task_failed throttle key for '%s': %s", task_id, safe_exc(exc))

    try:
        from trackseerr.models import NotificationEvent
        from trackseerr.notifications import notification_dispatcher

        spec = TASKS.get(task_id)
        label = spec.name if spec else task_id
        notification_dispatcher.dispatch(
            NotificationEvent.TASK_FAILED,
            {
                "task_id": task_id,
                "label": label,
                "message": message or "Task failed",
            },
            db=db,
        )
    except (sqlite3.Error, ValueError) as exc:
        logger.warning("Failed to dispatch task_failed notification for '%s': %s", task_id, safe_exc(exc))
        return

    set_kv = getattr(db, "set_kv", None)
    if callable(set_kv):
        try:
            set_kv(f"task_failed_notified:{task_id}", datetime.now(timezone.utc).isoformat())
        except (sqlite3.Error, ValueError) as exc:
            logger.warning("Could not record task_failed notification timestamp for '%s': %s", task_id, safe_exc(exc))


def _end(db: Any, run_id: Optional[int], task_id: str, status: str, message: Optional[str], t0: float) -> None:
    if run_id is None:
        return
    try:
        db.finish_task_run(run_id, status, _now_iso(), _clip(message), int((time.monotonic() - t0) * 1000))
    except sqlite3.Error as exc:
        logger.warning("Could not record the end of task '%s': %s", task_id, safe_exc(exc))
    if status == STATUS_FAILED:
        _notify_task_failed(db, task_id, message)


@contextmanager
def record_task_run(db: Any, task_id: str, trigger: str) -> Iterator[RunHandle]:
    """Records one execution of ``task_id``. An exception finishes the run as failed (cause logged) and propagates,
    so the caller's own error handling is unchanged. ``TaskCancelled`` (or ``handle.cancelled``) finishes it as
    cancelled; ``handle.discard`` removes the row."""
    handle = RunHandle()
    t0 = time.monotonic()
    run_id = _begin(db, task_id, trigger)
    try:
        yield handle
    except TaskCancelled:
        _end(db, run_id, task_id, STATUS_CANCELLED, handle.message or "cancelled", t0)
    except Exception as exc:
        logger.error("Task '%s' (%s) failed: %s", task_id, trigger, safe_exc(exc))
        _end(db, run_id, task_id, STATUS_FAILED, safe_exc(exc), t0)
        raise
    except BaseException:
        # Interpreter shutdown or thread teardown: the run did not complete, and the exception must keep propagating.
        _end(db, run_id, task_id, STATUS_CANCELLED, "interrupted", t0)
        raise
    else:
        if handle.discard:
            if run_id is not None:
                try:
                    db.delete_task_run(run_id)
                except sqlite3.Error as exc:
                    logger.warning("Could not discard the no-op run of '%s': %s", task_id, safe_exc(exc))
        elif handle.failed is not None:
            _end(db, run_id, task_id, STATUS_FAILED, handle.failed, t0)
        elif handle.cancelled:
            _end(db, run_id, task_id, STATUS_CANCELLED, handle.message or "cancelled", t0)
        else:
            _end(db, run_id, task_id, STATUS_SUCCESS, handle.message, t0)


def record_finished_run(
    db: Any,
    task_id: str,
    trigger: str,
    started_monotonic: float,
    message: Optional[str] = None,
    status: str = STATUS_SUCCESS,
) -> None:
    """Records an already-finished run. Polling loops use it so idle ticks write nothing: they time the tick, and
    call this only when it did work."""
    duration_ms = int((time.monotonic() - started_monotonic) * 1000)
    finished = datetime.now(timezone.utc)
    started = finished - timedelta(milliseconds=duration_ms)
    try:
        run_id = int(db.start_task_run(task_id, trigger, started.isoformat()))
        db.finish_task_run(run_id, status, finished.isoformat(), _clip(message), duration_ms)
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("Could not record a run of task '%s': %s", task_id, safe_exc(exc))
    if status == STATUS_FAILED:
        _notify_task_failed(db, task_id, message)


# ---------------------------------------------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------------------------------------------

PAUSE_KEY_PREFIX = "task_paused:"
PAUSABLE_TASKS: frozenset[str] = frozenset({
    "playlist_sync",
    "wanted_backlog_sweep",
    "indexer_rss_sync",
    "artist_metadata_refresh",
    "art_thumbnail_backfill",
    "unowned_art_cleanup",
    "mix_generation",
    "seed_cleanup",
    "pack_index",
    "recycle_bin_cleanup",
    "inbox_import",
    "backup",
    "update_check",
    "rating_issue_sweep",
    "listenbrainz_history",
    "health_check",
    "library_self_heal",
})

for _pausable_id in PAUSABLE_TASKS:
    assert _pausable_id in TASKS and TASKS[_pausable_id].kind == KIND_INTERVAL, (
        f"Pausable task '{_pausable_id}' must be a KIND_INTERVAL task in TASKS"
    )


def pause_key(task_id: str) -> str:
    return PAUSE_KEY_PREFIX + task_id


def is_paused(db: Any, task_id: str) -> bool:
    if task_id not in PAUSABLE_TASKS:
        return False
    try:
        return db.get_kv(pause_key(task_id)) == "1"
    except sqlite3.Error as exc:
        logger.warning("Could not read the paused status of '%s': %s", task_id, safe_exc(exc))
        return False


def set_paused(db: Any, task_id: str, paused: bool) -> None:
    if task_id not in PAUSABLE_TASKS:
        raise ValueError(f"Task '{task_id}' cannot be paused")
    if paused:
        db.set_kv(pause_key(task_id), "1")
    else:
        db.delete_kv(pause_key(task_id))


def override_key(task_id: str) -> str:
    return OVERRIDE_KEY_PREFIX + task_id


def get_interval_override(db: Any, task_id: str) -> Optional[int]:
    try:
        raw = db.get_kv(override_key(task_id))
    except sqlite3.Error as exc:
        logger.warning("Could not read the schedule override of '%s': %s", task_id, safe_exc(exc))
        return None
    if not isinstance(raw, str):
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def set_interval_override(db: Any, task_id: str, seconds: Optional[int]) -> None:
    """Stores a preset interval for the task; ``None`` clears the override (back to config/default)."""
    if seconds is None:
        db.delete_kv(override_key(task_id))
    else:
        db.set_kv(override_key(task_id), str(int(seconds)))


def default_interval_seconds(db: Any, config: Any, task_id: str) -> Optional[int]:
    """What a reset returns to: the config/env/settings value when set, else the code default."""
    spec = TASKS.get(task_id)
    if spec is None or spec.kind != KIND_INTERVAL:
        return None
    resolver = _CONFIG_INTERVALS.get(task_id)
    configured = resolver(db, config) if resolver is not None and config is not None else None
    return configured or spec.default_interval_seconds


def schedule_disabled(config: Any, task_id: str) -> bool:
    """True when the task's loop is not started at all: ``WAIT_SECONDS=0`` means playlist sync runs on demand only
    (``cli`` gates the sync scheduler on ``wait_seconds > 0``)."""
    if task_id != "playlist_sync" or config is None:
        return False
    value = getattr(config, "wait_seconds", None)
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value <= 0


def effective_interval_seconds(db: Any, config: Any, task_id: str) -> Optional[int]:
    """DB override > config/env value > code default. None for tasks without an interval."""
    spec = TASKS.get(task_id)
    if spec is None or spec.kind != KIND_INTERVAL:
        return None
    if spec.editable:
        override = get_interval_override(db, task_id)
        if override is not None:
            return override
    return default_interval_seconds(db, config, task_id)


class IntervalCallable(Protocol):
    task_id: str

    def __call__(self) -> float: ...

    def paused(self) -> bool: ...


def interval_fn(db: Any, config: Any, task_id: str) -> IntervalCallable:
    """A callable returning the task's current effective interval. Falls back to the last good value on errors."""
    last: list[float] = [float(default_interval_seconds(db, config, task_id) or 60)]

    def current() -> float:
        try:
            value = effective_interval_seconds(db, config, task_id)
        except sqlite3.Error as exc:
            logger.warning("Could not resolve the interval of '%s': %s", task_id, safe_exc(exc))
            return last[0]
        if value:
            last[0] = float(value)
        return last[0]

    current.task_id = task_id  # type: ignore[attr-defined]
    current.paused = lambda: is_paused(db, task_id)  # type: ignore[attr-defined]
    return current  # type: ignore[return-value]


def wait_for_next_cycle(
    stop_event: threading.Event,
    interval: Callable[[], float],
    step: float = 1.0,
    task_id: str | None = None,
) -> bool:
    """Sleeps until ``interval()`` seconds have passed, re-reading the interval every ``step`` seconds so a changed
    schedule takes effect at once (a shorter interval ends the sleep early, a longer one extends it).
    If paused after the interval has elapsed, waits until resumed or stopped.
    Returns True when ``stop_event`` was set."""
    t0 = time.monotonic()
    while True:
        remaining = float(interval()) - (time.monotonic() - t0)
        if remaining <= 0:
            break
        if stop_event.wait(min(step, remaining)):
            return True

    paused_fn = getattr(interval, "paused", None)
    if callable(paused_fn) and paused_fn():
        tid = task_id or getattr(interval, "task_id", None)
        task_label = f"Task '{tid}'" if tid else "A paused task"
        logger.info("%s is paused; holding until resumed", task_label)
        while callable(paused_fn) and paused_fn():
            if stop_event.wait(step):
                return True
        if stop_event.is_set():
            return True
        logger.info("%s resumed", task_label)
        return False

    return stop_event.is_set()


def parse_iso(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def seconds_until_due(db: Any, task_id: str, interval_seconds: float) -> float:
    """Seconds until the next run: last finished run's end + interval. 0 when it never ran.

    Runs closed as interrupted by a restart do not count, so the task runs again soon after boot.
    """
    try:
        last = db.get_last_schedulable_task_run(task_id)
    except sqlite3.Error as exc:
        logger.warning("Could not read the last run of '%s': %s", task_id, safe_exc(exc))
        return 0.0
    finished = parse_iso(last.get("finished_at")) if last else None
    if finished is None:
        return 0.0
    return max(0.0, (finished + timedelta(seconds=interval_seconds) - datetime.now(timezone.utc)).total_seconds())


def next_run_at(spec: TaskSpec, interval_seconds: Optional[int], last_finished_at: Optional[str]) -> Optional[str]:
    """Last run end + interval for interval tasks that have run; None otherwise."""
    if spec.kind != KIND_INTERVAL or not interval_seconds:
        return None
    finished = parse_iso(last_finished_at)
    if finished is None:
        return None
    return (finished + timedelta(seconds=interval_seconds)).isoformat()


def format_interval(seconds: Optional[int]) -> str:
    if not seconds:
        return "Manual / On Demand"
    if seconds % _DAY == 0:
        return f"Every {seconds // _DAY}d" if seconds != _DAY else "Every 24h"
    if seconds % _HOUR == 0:
        return f"Every {seconds // _HOUR}h"
    if seconds % _MIN == 0:
        return f"Every {seconds // _MIN}m"
    return f"Every {seconds}s"
