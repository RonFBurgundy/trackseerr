"""Pytest configuration and global fixtures for TrackSeerr test suite."""

import os
from pathlib import Path
import socket
from time import monotonic as _REAL_MONOTONIC, sleep as _REAL_SLEEP  # immune to tests patching time.*

# Response models reject undeclared keys under test (see api/response_models.py). Must precede any
# trackseerr import because ApiModel reads it at import time.
os.environ.setdefault("TRACKSEERR_STRICT_RESPONSES", "1")
# Disable background/manual GitHub update checks by default in tests so no test reaches api.github.com.
os.environ.setdefault("UPDATE_CHECK", "false")


import pytest

# The Lidarr contract tests need a real Lidarr: not even collected unless RUN_INTEGRATION=1 (docs/INTEGRATION_TESTS.md).
collect_ignore_glob = [] if os.environ.get("RUN_INTEGRATION") == "1" else ["integration/*"]


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_metadata_network: allow real DNS/HTTP to musicbrainz.org, brainzmash.cc, api.deezer.com, "
        "coverartarchive.org, itunes.apple.com (refused by default in tests)",
    )
    config.addinivalue_line(
        "markers",
        "real_mediacover_http: let MediaCoverService make real outbound HTTP (blocked by default in tests)",
    )
    config.addinivalue_line(
        "markers",
        "real_artist_art_fill: run real _fill_missing_artist_art during artist refresh (patched to a no-op by default in tests)",
    )
    config.addinivalue_line(
        "markers",
        "real_featured_covers: run real _fetch_playlist_metadata during GET /api/playlists/featured (stubbed by default in tests)",
    )
    config.addinivalue_line(
        "markers",
        "real_art_pipeline: keep the real art pre-cache / thumbnail pre-generate / startup-backfill schedulers "
        "instead of the autouse recording stubs",
    )
    config.addinivalue_line(
        "markers",
        "real_core_client: opt out of the autouse CoreClient.session_status mock so the real signed "
        "gateway->core call path runs (see tests/test_gateway_core_e2e.py)",
    )
    config.addinivalue_line(
        "markers",
        "real_scanner_hydration: opt out of autouse scanner hydration suppression so AutoArtistHydrationThread "
        "runs in tests that specifically test it",
    )
    config.addinivalue_line(
        "markers",
        "real_client_verify: opt out of the autouse download-client connection-verification stub so the real "
        "_verify_connection runs",
    )


@pytest.fixture(autouse=True)
def _stub_wikipedia_reach(request, monkeypatch):
    """Keep fame lookups off MusicBrainz and Wikidata; test_artist_fame exercises the real ones."""
    if request.module.__name__.endswith("test_artist_fame"):
        return
    from trackseerr import artist_fame

    monkeypatch.setattr(artist_fame, "_wiki_langs", lambda db, mbids, *a, **kw: {})


@pytest.fixture(autouse=True)
def _stub_self_heal_genre_fill(monkeypatch):
    """Self-Heal's genre/popularity stage reaches MusicBrainz and ListenBrainz: stub it to a no-op everywhere.

    The fill functions are tested directly (test_artist_genre_fill, test_artist_popularity) and the stage itself
    re-patches these names (test_self_heal_runs_genre_and_fame_stage)."""
    from trackseerr import library_self_heal

    monkeypatch.setattr(library_self_heal, "fill_artist_genres", lambda db, should_stop=None: 0)
    monkeypatch.setattr(library_self_heal, "fill_artist_fame", lambda db, should_stop=None: 0)


@pytest.fixture
def lb_live():
    """Request this fixture to keep the real ListenBrainz/MusicBrainz discovery lookups (see the autouse stub)."""
    return True


@pytest.fixture(autouse=True)
def _stub_listenbrainz_discovery_network(request, monkeypatch):
    """Keep Discover charts, fresh releases and release-row MusicBrainz searches off the network in tests.

    Tests that exercise the real lookups request the ``lb_live`` fixture."""
    if "lb_live" in request.fixturenames:
        return
    from trackseerr import for_me
    from trackseerr.clients.discovery import DiscoveryClient

    monkeypatch.setattr(DiscoveryClient, "_lb_sitewide", lambda self, kind: [])
    monkeypatch.setattr(DiscoveryClient, "_lb_fresh_releases", lambda self: [])
    monkeypatch.setattr(for_me, "_mb_search_release_group", lambda db, artist, title: None)


@pytest.fixture(autouse=True)
def _stub_similar_artists_http(monkeypatch):
    """Keep similar-artist lookups (ListenBrainz labs/top recordings, Last.fm) off the network: no answer.

    Tests that exercise those providers patch ``similar_artists.get_json`` themselves, which overrides this."""
    from trackseerr import similar_artists

    monkeypatch.setattr(similar_artists, "get_json", lambda *a, **kw: None)


@pytest.fixture(autouse=True)
def _stub_apple_charts_network(request, monkeypatch):
    """Keep the What's hot background build (Apple feed + MusicBrainz) off the network in tests."""
    if request.path.name == "test_apple_charts.py":
        return
    from trackseerr import apple_charts

    monkeypatch.setattr(apple_charts, "_warm", lambda db, country, kind: None)


@pytest.fixture(autouse=True)
def _drain_background_builds():
    """Let For Me / taste map background builds finish so their threads never outlive the test
    (leaked threads would call patched global clocks like time.monotonic in later tests)."""
    yield
    import sys
    mods = [m for m in (sys.modules.get("trackseerr.for_me"), sys.modules.get("trackseerr.taste_map")) if m]
    deadline = _REAL_MONOTONIC() + 3.0
    while _REAL_MONOTONIC() < deadline and any(getattr(m, "_BUILDING", None) for m in mods):
        _REAL_SLEEP(0.02)


@pytest.fixture(autouse=True)
def _stub_similar_artists_network(request, monkeypatch):
    """Keep background For Me rebuilds from reaching MusicBrainz/ListenBrainz in tests."""
    targets: list[str] = []
    if request.path.name != "test_similar_artists.py":
        targets += [
            "trackseerr.for_me.similar_artists",
            "trackseerr.recommend.similar_artists",
            "trackseerr.tailored_mixes.similar_artists",
            "trackseerr.api.routes.account.similar_artists",
            "trackseerr.taste_map.similar_artists",
            "trackseerr.tailored_mixes.artist_top_tracks",
        ]
    if request.path.name != "test_artist_genres.py":
        targets += [
            "trackseerr.for_me.artist_genres",
            "trackseerr.artist_genres.artist_genres",
            "trackseerr.taste_profile.artist_genres",
            "trackseerr.discovery_feedback.artist_genres",
            "trackseerr.tailored_mixes.artist_genres",
            "trackseerr.show_taste.artist_genres",
            "trackseerr.taste_map.artist_genres",
            "trackseerr.recommend.artist_type",
        ]
    for target in targets:
        monkeypatch.setattr(target, lambda *a, **k: [], raising=False)


@pytest.fixture(autouse=True)
def _gateway_session_status_allows_by_default(request, monkeypatch):
    """Gateway tests have no real core: let session-status say "valid" unless a test overrides it.

    Opt out with ``@pytest.mark.real_core_client`` (module-level ``pytestmark`` works too); the real
    ``CoreClient.session_status`` then runs. The session-status cache is still cleared around the test.
    """
    from trackseerr import core_shared_settings
    from trackseerr.api import dependencies
    from trackseerr.clients.core_client import CoreClient

    dependencies.clear_session_status_cache()
    dependencies.clear_plex_identity_cache()
    core_shared_settings.clear_cache()
    if request.node.get_closest_marker("real_core_client") is None:
        monkeypatch.setattr(CoreClient, "session_status", lambda self, user_id, issued, **kw: (200, {"valid": True}))
        monkeypatch.setattr(CoreClient, "plex_identity", lambda self: (200, {"machine_identifier": "m1"}))
    yield
    dependencies.clear_session_status_cache()
    dependencies.clear_plex_identity_cache()
    core_shared_settings.clear_cache()


@pytest.fixture(autouse=True)
def _reset_listenbrainz_auth_between_tests():
    """The ListenBrainz admin-token memo and its 401/429 cool-down are process-global: a test that trips the
    cool-down would make every later listenbrainz_recommendations() call return [] without fetching."""
    from trackseerr import listenbrainz_auth

    listenbrainz_auth.reset()
    yield
    listenbrainz_auth.reset()


@pytest.fixture(autouse=True)
def _reset_mb_governors_between_tests():
    """Resets module-level host governors between tests so tests don't leak pacing or pause state."""
    from trackseerr.clients.mbid_enricher import _reset_governors

    _reset_governors()
    yield
    _reset_governors()


@pytest.fixture(autouse=True)
def _generous_regex_budget(monkeypatch):
    """The per-title regex budget (0.25 s wall-clock) is a production safety net that rejects a release when it
    trips. On a loaded CI worker (xdist, leaked background threads, cold regex compiles) a stall can trip it and
    make a grab report "No acceptable releases", so tests get a long default. Tests that exercise the budget pass
    ``Budget(0)`` or force the timeout explicitly, so they are unaffected."""
    from trackseerr.safe_regex import Budget

    monkeypatch.setattr(Budget.__init__, "__defaults__", (600.0,))
    yield


@pytest.fixture(autouse=True)
def _reset_soulseek_state_between_tests():
    """Resets module-level Soulseek connection and outage state between tests."""
    from trackseerr.acquisition_coordinator import reset_soulseek_state

    reset_soulseek_state()
    yield
    reset_soulseek_state()


@pytest.fixture(autouse=True)
def _download_client_connection_ok(monkeypatch, request):
    """Saving an enabled download client now requires a passing connection test; existing tests create clients
    against unreachable hosts, so the verification seam reports success. Tests asserting rejection override it;
    tests that need the real check use @pytest.mark.real_client_verify."""
    if request.node.get_closest_marker("real_client_verify"):
        return
    monkeypatch.setattr(
        "trackseerr.api.routes.download_clients._verify_connection", lambda cfg: (True, "ok")
    )


@pytest.fixture(autouse=True)
def _reset_media_server_process_state():
    """The Plex owner account token, media-server change listeners, registry and refresh scheduler are process-wide:
    never let one test's state reach the next."""
    from trackseerr.config import set_plex_account_token
    from trackseerr.media_servers import refresh_scheduler, registry
    from trackseerr.media_servers import settings as media_server_settings

    def _reset() -> None:
        set_plex_account_token("")
        media_server_settings.clear_listeners()
        registry._reset_for_tests()
        refresh_scheduler.reset_for_tests()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _reset_job_tracker_state():
    """JobTracker is process-wide; never let one test's jobs reach the next."""
    from trackseerr.job_tracker import job_tracker

    job_tracker.clear()
    yield
    job_tracker.clear()


@pytest.fixture(autouse=True)
def _restore_root_logging():
    """Tiered ``create_app`` / ``cli.main`` call ``setup_logging``, which attaches handlers bound to the
    per-test captured ``sys.stdout``. Left on the root logger they hold a closed stream and break whichever
    test runs next (order-dependent failures under xdist). Remove whatever a test added and restore the level."""
    import logging

    root = logging.getLogger()
    before_handlers = list(root.handlers)
    before_level = root.level
    yield
    for handler in list(root.handlers):
        if handler not in before_handlers and type(handler).__name__ != "LogRingBuffer":
            root.removeHandler(handler)
            handler.close()
    root.setLevel(before_level)


@pytest.fixture(autouse=True)
def _reset_shared_metadata_clients():
    """Drop the process-wide MusicBrainz/Deezer clients so no test inherits another's db or mirror."""
    from trackseerr.mb_metadata_store import reset_shared_clients

    reset_shared_clients()
    yield
    reset_shared_clients()


@pytest.fixture(autouse=True)
def _stub_mbid_enricher(request, monkeypatch):
    """Autouse fixture that stubs MbidEnricherClient.lookup_track_mbids to return None without network calls.

    Opt out with ``@pytest.mark.real_mbid_enricher`` (module-level ``pytestmark`` works too) to allow
    real MusicBrainz network calls for tests that directly exercise the enricher's HTTP logic.
    """
    if request.node.get_closest_marker("real_mbid_enricher") is None:
        from unittest.mock import MagicMock
        from trackseerr.clients.mbid_enricher import MbidEnricherClient
        mock_method = MagicMock(return_value=None)
        monkeypatch.setattr(MbidEnricherClient, "lookup_track_mbids", mock_method)
        monkeypatch.setattr(MbidEnricherClient, "lookup_artist_mbid_by_url", MagicMock(return_value=None))
    yield


def _stop_worker_singletons_started_since(before: set) -> None:
    """Stop the module-level worker singletons (pending/backlog/RSS/acquisition/artist-refresh/import-list/mix)
    whose thread a test started and left running, so they cannot outlive their test's DB."""
    import threading

    from trackseerr import (
        acquisition_worker,
        artist_refresh_worker,
        backlog_worker,
        import_list_worker,
        mix_worker,
        pending_worker,
        update_check,
    )

    workers = {
        "PendingReleaseWorkerThread": pending_worker.pending_worker,
        "WantedBacklogWorkerThread": backlog_worker.backlog_worker,
        "RSSSyncWorkerThread": backlog_worker.rss_worker,
        "AcquisitionWorkerThread": acquisition_worker.acquisition_worker,
        "ArtistRefreshWorkerThread": artist_refresh_worker.artist_refresh_worker,
        "ImportListWorkerThread": import_list_worker.import_list_worker,
        "MixWorkerThread": mix_worker.mix_worker,
        "UpdateCheckWorkerThread": update_check.update_check_worker,
    }
    for thread in [t for t in threading.enumerate() if t not in before and t.name in workers]:
        workers[thread.name].stop()
        thread.join(timeout=10)

    hydration_threads = [t for t in threading.enumerate() if t not in before and t.name == "AutoArtistHydrationThread"]
    if hydration_threads:
        artist_refresh_worker.artist_refresh_worker._stop_event.set()
        for thread in hydration_threads:
            thread.join(timeout=5)
        artist_refresh_worker.artist_refresh_worker._stop_event.clear()


@pytest.fixture(autouse=True)
def _no_background_scanner_hydration(request, monkeypatch):
    """The scanner launches a daemon thread that hydrates new artists from MusicBrainz/Deezer. Never in tests,
    unless explicitly opted in with @pytest.mark.real_scanner_hydration."""
    if request.node.get_closest_marker("real_scanner_hydration") is not None:
        yield
        return

    from trackseerr.library_scanner import LibraryScanner

    monkeypatch.setattr(LibraryScanner, "_launch_auto_hydration", lambda self, db, artist_ids: None)
    yield


@pytest.fixture(autouse=True)
def _no_post_import_mb_link(request, monkeypatch):
    """Native imports launch a daemon thread (post-import-mb-link) that reaches MusicBrainz. Never in tests,
    unless explicitly opted in with @pytest.mark.real_post_import_mb_link."""
    if request.node.get_closest_marker("real_post_import_mb_link") is not None:
        yield
        return

    monkeypatch.setattr("trackseerr.acquisition_catalog._link_imported_albums", lambda *a, **k: None)
    yield


@pytest.fixture(autouse=True)
def _stop_scheduler_threads_started_by_the_test():
    """``cli.main`` starts the sync scheduler and the Lidarr auto-trickle runner as daemon threads that live until
    process exit. Left running they outlive their test (and its DB) for the rest of the xdist worker, burn CPU
    alongside every later test and, whenever a later test replaces ``time.sleep`` with a no-op, spin hot. Stop and
    join whatever the test started."""
    import threading

    from trackseerr import cli

    names = {"ScheduledSyncWorker", "ScheduledLidarrTrickleWorker"}
    before = set(threading.enumerate())
    yield
    _stop_worker_singletons_started_since(before)
    started = [t for t in threading.enumerate() if t.name in names and t not in before]
    if not started:
        return
    cli._shutdown_event.set()
    try:
        for thread in started:
            thread.join(timeout=10)
    finally:
        cli._shutdown_event.clear()


@pytest.fixture(autouse=True)
def _reset_library_manager_guard():
    """The work-guard counters are module state; a test that dies mid-work must not leave later tests unable to switch."""
    from trackseerr import library_manager

    with library_manager._guard_lock:
        for mode in library_manager._in_flight:
            library_manager._in_flight[mode] = 0
    yield


@pytest.fixture(autouse=True)
def _reset_lidarr_add_defaults_cache():
    """Root-folder defaults are cached per process (keyed by URL and key); tests reusing a URL must not share them."""
    from trackseerr.clients.lidarr import invalidate_add_defaults

    invalidate_add_defaults()
    yield
    invalidate_add_defaults()


@pytest.fixture(autouse=True)
def _isolated_lidarr_cover_cache(tmp_path, monkeypatch):
    """Fetched Lidarr covers are cached on disk under the mediacover base dir: keep that per-test, never shared."""
    from trackseerr.mediacover import mediacover_service

    base = tmp_path / "mediacover-base"
    monkeypatch.setattr(mediacover_service, "base_dir", base)
    # artists_dir/albums_dir are resolved once at construction (/data or /config); a stale one makes every cached
    # download fail on a read-only /data and writes outside the per-test sandbox.
    monkeypatch.setattr(mediacover_service, "artists_dir", base / "mediacover" / "artists")
    monkeypatch.setattr(mediacover_service, "albums_dir", base / "mediacover" / "albums")


class _BlockedHttp:
    """Stands in for ``mediacover.requests``: real outbound HTTP is refused unless a test mocks ``requests.get``."""

    def __init__(self) -> None:
        import requests

        self._requests = requests
        self._real_get = requests.get
        self.get = self._get
        self.blocked: list[str] = []

    def _get(self, url, *args, **kwargs):
        current = self._requests.get  # honours ``patch("requests.get")`` as well as ``patch.object(mc.requests, "get")``
        if current is not self._real_get:
            return current(url, *args, **kwargs)
        self.blocked.append(url)
        raise self._requests.ConnectionError(f"real HTTP blocked in tests: {url}")

    def __getattr__(self, name):
        return getattr(self._requests, name)


@pytest.fixture(autouse=True)
def _isolated_mediacover_service(request, monkeypatch):
    """The MediaCoverService singleton owns a background download pool, an in-flight map, a negative cache and per-host
    circuit-breaker state. Without this, one test's queued downloads (real coverartarchive/Deezer fetches) run during a
    later test and starve its waits. Real HTTP is blocked by default (opt in with ``@pytest.mark.real_mediacover_http``),
    and the pool and failure memory are reset after every test."""
    import trackseerr.mediacover as mc

    svc = mc.mediacover_service

    def _reset() -> None:
        with svc._state_lock:
            executor, svc._executor = svc._executor, None
            svc._inflight.clear()
            svc._negative.clear()
            svc._host_failures.clear()
            svc._host_open_until.clear()
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)

    _reset()  # also at setup: a stray thread from an earlier test may have dirtied it after that test's teardown
    if not request.node.get_closest_marker("real_mediacover_http"):
        monkeypatch.setattr(mc, "requests", _BlockedHttp())
    yield
    _reset()


@pytest.fixture(autouse=True)
def _stub_artist_art_fill_by_default(request, monkeypatch):
    """_fill_missing_artist_art calls discovery_client.search_artist on every refresh of an artist without a
    picture, which hits api.deezer.com when DiscoveryClient is unstubbed. Opt in with
    ``@pytest.mark.real_artist_art_fill``."""
    if not request.node.get_closest_marker("real_artist_art_fill"):
        import trackseerr.artist_refresh as ar

        monkeypatch.setattr(ar, "_fill_missing_artist_art", lambda _st: None)


@pytest.fixture(autouse=True)
def _stub_featured_covers_by_default(request, monkeypatch):
    """GET /api/playlists/featured calls _fetch_playlist_metadata, which hits Deezer/Spotify when unstubbed.
    Opt out with ``@pytest.mark.real_featured_covers``."""
    if not request.node.get_closest_marker("real_featured_covers"):
        import trackseerr.api.routes.playlists as playlists_routes

        with playlists_routes._FEATURED_COVER_LOCK:
            playlists_routes._FEATURED_COVER_CACHE.clear()
        monkeypatch.setattr(
            playlists_routes,
            "_featured_with_live_covers",
            lambda *_a, **_k: [dict(c) for c in playlists_routes.FEATURED_CHARTS],
        )
        yield
        with playlists_routes._FEATURED_COVER_LOCK:
            playlists_routes._FEATURED_COVER_CACHE.clear()
    else:
        yield


_BANNED_HOSTS = ("audioscrobbler.com", "musicbrainz.org", "brainzmash.cc", "api.deezer.com", "deezer.com", "coverartarchive.org", "itunes.apple.com", "listenbrainz.org")
_real_getaddrinfo = socket.getaddrinfo
_network_violations: list[str] = []


def _guarded_getaddrinfo(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else str(host or "")
    if any(name == h or name.endswith("." + h) for h in _BANNED_HOSTS):
        import threading
        import traceback

        where = " <- ".join(
            f"{f.name}@{Path(f.filename).name}:{f.lineno}" for f in reversed(traceback.extract_stack()[-14:-1])
        )
        _network_violations.append(f"{name} [thread {threading.current_thread().name}] {where}")
        raise socket.gaierror(socket.EAI_NONAME, f"real network to {name} blocked in tests")
    return _real_getaddrinfo(host, *args, **kwargs)


@pytest.fixture(autouse=True)
def _no_real_metadata_network(request, monkeypatch):
    """No test may resolve musicbrainz.org, brainzmash.cc, api.deezer.com, coverartarchive.org, itunes.apple.com or listenbrainz.org:
    those must be mocked. Name resolution is refused for every client library (and every thread, including strays that
    outlive their test), and any attempt fails the test it landed in. Opt out with ``@pytest.mark.real_metadata_network``."""
    if request.node.get_closest_marker("real_metadata_network"):
        yield
        return
    _network_violations.clear()
    monkeypatch.setattr(socket, "getaddrinfo", _guarded_getaddrinfo)
    yield
    if _network_violations:
        seen = list(dict.fromkeys(_network_violations))
        _network_violations.clear()
        pytest.fail(f"real outbound network attempted ({len(seen)} distinct):\n" + "\n".join(seen[:5]), pytrace=False)


@pytest.fixture(autouse=True)
def _offline_cover_art_archive(monkeypatch):
    """The acquisition import path fetches an embedded-cover fallback with ``httpx.get`` straight from the Cover Art
    Archive. Answer those (and only those) with a 404 so tests that mock the MBID lookup stay offline; a test that
    patches ``httpx.get`` itself overrides this."""
    import httpx

    real_get = httpx.get

    def _get(url, *args, **kwargs):
        host = (httpx.URL(str(url)).host or "").lower()
        if any(host == h or host.endswith("." + h) for h in _BANNED_HOSTS):
            return httpx.Response(404, request=httpx.Request("GET", str(url)))
        return real_get(url, *args, **kwargs)

    monkeypatch.setattr(httpx, "get", _get)


@pytest.fixture(autouse=True)
def _reset_art_executors():
    """The art pre-cache and thumbnail pre-generation pools are module singletons that outlive a test. Cancel what is
    queued and drop the pools (a fresh one is built, with a fresh stop event, on next use) at setup and teardown."""
    from trackseerr import art_pipeline

    art_pipeline.shutdown()
    yield
    art_pipeline.shutdown()


@pytest.fixture(autouse=True)
def _fresh_album_hydration_state():
    """The hydration negative cache is process-global; a failed attempt in one test must not skip the next."""
    from trackseerr.album_track_hydration import clear_negative_cache

    clear_negative_cache()
    yield
    clear_negative_cache()


class _BackgroundJobs:
    def __init__(self) -> None:
        self.pending: list = []

    def run(self) -> int:
        """Runs the queued background jobs now, in order; returns how many ran."""
        jobs, self.pending = self.pending, []
        for _name, target in jobs:
            target()
        return len(jobs)


@pytest.fixture(autouse=True)
def background_jobs(monkeypatch):
    """Route-layer background jobs (``library._run_in_background``) are queued, not threaded: drive them with
    ``background_jobs.run()`` so tests stay deterministic and offline."""
    from trackseerr import artist_ingest
    from trackseerr.api.routes.library import artists

    jobs = _BackgroundJobs()
    monkeypatch.setattr(artists, "_run_in_background", lambda target, name: jobs.pending.append((name, target)))
    monkeypatch.setattr(artist_ingest, "_run_in_background", lambda target, name: jobs.pending.append((name, target)))
    return jobs


@pytest.fixture(autouse=True)
def _reset_artist_refresh_worker_stop_event():
    """``cli.main`` shutdown calls ``artist_refresh_worker.stop()`` on the process-wide singleton, which sets its stop
    event for good (only ``start()`` clears it, and tests stub ``start``). A later ``refresh_once`` would then abort
    its cycle immediately and refresh nothing, so clear it around every test."""
    from trackseerr.artist_refresh_worker import artist_refresh_worker

    artist_refresh_worker._stop_event.clear()
    yield
    artist_refresh_worker._stop_event.clear()


class _ArtSchedulerCalls:
    """Records calls to the art background schedulers that the autouse stub swapped in."""

    def __init__(self):
        self.precache: list[tuple] = []
        self.pregenerate: list[tuple] = []
        self.startup_backfill: list[tuple] = []
        self.event_backfill: list[str] = []
        self.scheduler_start: list[tuple] = []


@pytest.fixture(autouse=True)
def art_scheduler_calls(request, monkeypatch):
    """Art pre-cache, thumbnail pre-generation, startup backfill and cover fallback start threads/pools that outlive
    a test, so every test gets recording no-ops. Opt back in to the real ones with ``@pytest.mark.real_art_pipeline``
    (or the ``real_art_pipeline`` fixture); the recorder is still returned but stays empty."""
    from trackseerr import art_fallback, art_pipeline, art_thumbs

    calls = _ArtSchedulerCalls()
    if request.node.get_closest_marker("real_art_pipeline") or "real_art_pipeline" in request.fixturenames:
        yield calls
        art_pipeline.stop_startup_backfill()
        art_fallback.shutdown()
        return
    monkeypatch.setattr(
        art_pipeline, "schedule_precache", lambda *a, **kw: calls.precache.append((a, kw)) or None
    )
    monkeypatch.setattr(
        art_thumbs, "schedule_pregenerate", lambda *a, **kw: calls.pregenerate.append((a, kw)) or False
    )
    monkeypatch.setattr(
        art_pipeline, "start_startup_backfill", lambda *a, **kw: calls.startup_backfill.append((a, kw)) or None
    )
    # Library scans / Lidarr imports ask for a backfill, and boot starts the daily scheduler: neither may spawn threads.
    monkeypatch.setattr(
        art_pipeline, "request_backfill_after_event", lambda db, source: calls.event_backfill.append(source) or None
    )
    monkeypatch.setattr(
        art_pipeline.art_backfill_scheduler, "start", lambda *a, **kw: calls.scheduler_start.append((a, kw)) or False
    )
    monkeypatch.setattr(art_fallback, "request_album_cover_fallback", lambda *a, **kw: False)
    monkeypatch.setattr(art_fallback, "request_artist_image_fallback", lambda *a, **kw: False)
    yield calls


@pytest.fixture
def real_art_pipeline(art_scheduler_calls):
    """Opt-in marker fixture: keeps the real art schedulers for this test and drains their pools afterwards."""
    from trackseerr import art_pipeline

    yield
    art_pipeline.wait_idle(5)


@pytest.fixture(autouse=True)
def _clear_download_roots_cache():
    """The per-client download-roots cache is process-global; keep tests independent of each other."""
    from trackseerr.download_roots import clear_roots_cache

    clear_roots_cache()
    yield
    clear_roots_cache()


@pytest.fixture(autouse=True)
def _clear_library_summary_cache():
    """The library summary cache is process-global; keep tests independent of each other."""
    from trackseerr.library_summary_cache import clear_summary_cache

    clear_summary_cache()
    yield
    clear_summary_cache()



@pytest.fixture(autouse=True)
def _drop_fastapi_callable_classification_caches():
    """FastAPI memoises "is this dependency a (async) generator / coroutine?" in module-level ``lru_cache``s keyed by
    the dependency callable (4096 entries each). Tests install per-test ``dependency_overrides`` such as
    ``lambda: test_db``; the cache keeps each lambda, and through its closure the whole per-test Database/Config,
    alive for the rest of the worker (~12 MB per app-building test, ~3 GB per xdist worker by the end of a run)."""
    yield
    from fastapi.dependencies import models

    for value in vars(models).values():
        clear = getattr(value, "cache_clear", None)
        if callable(clear):
            clear()

# --- optional memory profiling (TRACKSEERR_TEST_MEM=<file prefix>): per-module RSS deltas for each xdist worker ---
_mem_log = os.environ.get("TRACKSEERR_TEST_MEM")
if _mem_log:
    import resource as _resource

    _mem_state = {"mod": None, "start": 0, "rows": []}

    def _rss_mb() -> float:
        with open("/proc/self/statm") as fh:
            return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576

    def _mem_flush(worker: str) -> None:
        with open(f"{_mem_log}.{worker}", "w") as fh:
            fh.write(f"peak_maxrss_mb {_resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss / 1024:.0f}\n")
            for mod, start, end in sorted(_mem_state["rows"], key=lambda r: r[1] - r[2]):
                fh.write(f"{end - start:+8.0f} MB  end={end:6.0f}  {mod}\n")

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_teardown(item, nextitem):
        mod = item.module.__name__
        if _mem_state["mod"] != mod:
            _mem_state["mod"], _mem_state["start"] = mod, _rss_mb()
            _mem_state["rows"].append([mod, _mem_state["start"], _mem_state["start"]])
        _mem_state["rows"][-1][2] = _rss_mb()
        _mem_flush(os.environ.get("PYTEST_XDIST_WORKER", "main"))
