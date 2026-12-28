"""Tests for the monthly taste-map timeline builder, caching, and endpoint."""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from trackseerr import spotify_history, taste_map, taste_profile
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import (
    get_config,
    get_current_user_or_api_key,
    get_db,
    get_discovery_client,
    get_media_client,
)
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.similar_artists import SimilarArtist
from trackseerr.storage import Database
from trackseerr.text_fold import genre_key

NOW = datetime.now(timezone.utc)
GENRES = {
    "Alpha": ["Rock"],
    "Beta": ["Rock", "Pop"],
    "Gamma": ["Jazz"],
    "Delta": ["Jazz"],
    "New Rock": ["Rock"],
    "New Jazz": ["Jazz"],
    "New Metal": ["Metal"],
    "Old Jazz": ["Jazz"],
    "Nu Artist": ["Nu-Disco"],
    "Era Folk": ["Indie Folk"],
    "Era HipHop": ["Hip Hop"],
}
SIMILAR = {
    "Alpha": [("New Rock", 0.9), ("Gamma", 0.5), ("New Metal", 0.8), ("Beta", 0.7)],
    "Gamma": [("New Jazz", 0.6), ("Old Jazz", 0.4)],
}


def _genres(_db, name, mbid=None, **_kw):
    return list(GENRES.get(name, []))


def _similar(_db, _discovery, name, mbid=None, limit=20, config=None):
    return [SimilarArtist(n, f"mbid-{n.split()[-1].lower()}", s, "test") for n, s in SIMILAR.get(name, [])][:limit]


@pytest.fixture(autouse=True)
def _patched():
    with (
        patch.object(taste_map, "artist_genres", _genres),
        patch.object(taste_profile, "artist_genres", _genres),
        patch.object(taste_map, "similar_artists", _similar),
        patch("trackseerr.artist_genres.artist_genres", _genres),
    ):
        yield


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "timeline.db"))
    try:
        yield database
    finally:
        database.close()


def _user(db: Database, uid: str) -> str:
    return db.upsert_user(uid, uid, f"{uid}@x.test", is_admin=False)["id"]


def _listen_at(db: Database, uid: str, artist: str, count: int, when: datetime) -> None:
    for i in range(count):
        db.insert_listen(uid, artist, f"T{i}-{when.isoformat()}", played_at=when - timedelta(minutes=i))


def _auth(user: dict, db: Database, config: Config) -> dict[str, str]:
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=get_or_create_secret_key(data_dir=config.data_dir),
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


class _FakeThread:
    started: ClassVar[list[Any]] = []

    def __init__(self, target, **_kw):
        self.target = target

    def start(self):
        type(self).started.append(self.target)


def test_timeline_months_span_first_listen_to_now(db: Database) -> None:
    uid = _user(db, "u1")
    anchor = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    _listen_at(db, uid, "Alpha", 4, datetime(2024, 10, 10, 12, 0, tzinfo=timezone.utc))
    _listen_at(db, uid, "Gamma", 4, NOW - timedelta(days=5))

    result = taste_map.build_taste_map_timeline(db, MagicMock(), uid, now=anchor)

    assert result["status"] == "ready"
    assert result["months"][0] == "2024-10"
    assert result["months"][-1] == "2026-12"
    assert len(result["months"]) == 27  # Oct 2024 .. Dec 2026 inclusive
    for series in (*result["genres"].values(), *result["artists"].values()):
        assert len(series) == len(result["months"])


def test_timeline_snapshot_is_trailing_three_months(db: Database) -> None:
    uid = _user(db, "u1")
    anchor = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    # Alpha played 100+ days before 2026-06-30; Gamma played ~80 days before 2026-06-30.
    _listen_at(db, uid, "Alpha", 6, datetime(2026, 3, 22, 12, 0, tzinfo=timezone.utc))
    _listen_at(db, uid, "Gamma", 6, datetime(2026, 4, 11, 12, 0, tzinfo=timezone.utc))
    _listen_at(db, uid, "Alpha", 6, NOW - timedelta(days=5))

    result = taste_map.build_taste_map_timeline(db, MagicMock(), uid, now=anchor)
    idx = {m: i for i, m in enumerate(result["months"])}

    # In 2026-03: Alpha was played; Gamma (2026-04) is in the future and must not leak backwards.
    assert result["artists"]["alpha"][idx["2026-03"]] == pytest.approx(1.0)
    assert result["artists"]["gamma"][idx["2026-03"]] == pytest.approx(0.0)
    assert result["genres"]["rock"][idx["2026-03"]] == pytest.approx(1.0)
    assert result["genres"]["jazz"][idx["2026-03"]] == pytest.approx(0.0)

    # In 2026-04: both Alpha and Gamma are inside the trailing 90-day window.
    assert result["artists"]["alpha"][idx["2026-04"]] == pytest.approx(1.0)
    assert result["artists"]["gamma"][idx["2026-04"]] == pytest.approx(1.0)

    # In 2026-06: Alpha's March play is 100 days before 2026-06-30 -> excluded; Gamma (80 days) -> included.
    assert result["artists"]["alpha"][idx["2026-06"]] == pytest.approx(0.0)
    assert result["genres"]["rock"][idx["2026-06"]] == pytest.approx(0.0)
    assert result["artists"]["gamma"][idx["2026-06"]] == pytest.approx(1.0)
    assert result["genres"]["jazz"][idx["2026-06"]] == pytest.approx(1.0)


def test_timeline_weights_normalised_per_snapshot(db: Database) -> None:
    uid = _user(db, "u1")
    # Put all listens within the last 30 days so the all-time map includes Alpha, Beta, Gamma, Delta.
    month1 = NOW - timedelta(days=65)
    # Use fixed anchor at NOW's month; seed two distinct eras:
    # Era 1 (15 months ago): Gamma dominates Jazz, Alpha absent.
    era1 = datetime(NOW.year - 1, NOW.month, 10, 12, 0, tzinfo=timezone.utc) - timedelta(days=95)
    _listen_at(db, uid, "Gamma", 9, era1)
    _listen_at(db, uid, "Delta", 3, era1)
    # Era 2 (recent): Alpha=9, Beta=3, Gamma=1 (Delta absent in this rolling year? No, era1 is > 12 months ago!).
    _listen_at(db, uid, "Alpha", 9, NOW - timedelta(days=3))
    _listen_at(db, uid, "Beta", 3, NOW - timedelta(days=3))
    _listen_at(db, uid, "Gamma", 1, NOW - timedelta(days=3))
    _listen_at(db, uid, "Delta", 1, month1)  # keeps Delta on all-time map too

    # Verify normalisation math at era1's month and at NOW's month.
    result = taste_map.build_taste_map_timeline(db, MagicMock(), uid, now=NOW)
    idx = {m: i for i, m in enumerate(result["months"])}

    # Every emitted weight is in [0, 1] and rounded to at most 3 decimal places.
    for series in (*result["genres"].values(), *result["artists"].values()):
        for w in series:
            assert 0.0 <= w <= 1.0
            assert w == round(w, 3)

    # At era1's month: only Gamma (9) and Delta (3) were played; Jazz=1.0, Rock=0.0, Pop=0.0.
    i1 = idx[f"{era1.year:04d}-{era1.month:02d}"]
    expected_delta = round(round(math.log1p(3), 3) / round(math.log1p(9), 3), 3)
    assert result["artists"]["gamma"][i1] == pytest.approx(1.0)
    assert result["artists"]["delta"][i1] == pytest.approx(expected_delta)
    assert result["artists"]["alpha"][i1] == pytest.approx(0.0)
    assert result["genres"]["jazz"][i1] == pytest.approx(1.0)
    assert result["genres"]["rock"][i1] == pytest.approx(0.0)
    assert result["genres"]["pop"][i1] == pytest.approx(0.0)

    # At current month: Alpha (9) is top artist (1.0), Beta (3) < 1.0, Rock (1.0) > Pop > 0.
    i_now = idx[f"{NOW.year:04d}-{NOW.month:02d}"]
    assert result["artists"]["alpha"][i_now] == pytest.approx(1.0)
    assert result["artists"]["beta"][i_now] == pytest.approx(expected_delta)
    assert result["genres"]["rock"][i_now] == pytest.approx(1.0)
    assert 0.0 < result["genres"]["pop"][i_now] < 1.0
    assert 0.0 < result["genres"]["jazz"][i_now] < 1.0


def test_timeline_keys_match_time_map(db: Database) -> None:
    uid = _user(db, "u1")
    _listen_at(db, uid, "Alpha", 8, NOW - timedelta(days=3))
    _listen_at(db, uid, "Beta", 4, NOW - timedelta(days=5))
    _listen_at(db, uid, "Gamma", 6, NOW - timedelta(days=100))
    _listen_at(db, uid, "Nu Artist", 5, NOW - timedelta(days=10))

    recent_map = taste_map.build_taste_map(db, MagicMock(), uid, "365d")
    time_map = taste_map.build_taste_map(db, MagicMock(), uid, "time")
    timeline = taste_map.build_taste_map_timeline(db, MagicMock(), uid, now=NOW)

    expected_genres = {genre_key(g["name"]) for g in time_map["genres"]}
    expected_artists = {a["key"] for a in time_map["artists"]}
    discover_only = {a["key"] for a in recent_map["artists"] if a["reason"] is not None}

    assert "nu disco" in expected_genres  # verifies genre_key normalisation ("Nu-Disco" -> "nu disco")
    assert discover_only  # sanity: 365d map actually has discover-only artists
    assert set(timeline["genres"]) == expected_genres
    assert set(timeline["artists"]) == expected_artists
    assert discover_only.isdisjoint(timeline["artists"])


def test_time_map_islands_cover_every_era(db: Database) -> None:
    uid = _user(db, "u1")
    _listen_at(db, uid, "Era Folk", 6, datetime(2019, 6, 15, 12, 0, tzinfo=timezone.utc))
    _listen_at(db, uid, "Era HipHop", 6, NOW - timedelta(days=5))

    time_map = taste_map.build_taste_map(db, MagicMock(), uid, "time")
    timeline = taste_map.build_taste_map_timeline(db, MagicMock(), uid, now=NOW)
    idx = {m: i for i, m in enumerate(timeline["months"])}
    now_ym = f"{NOW.year:04d}-{NOW.month:02d}"

    assert {"indie folk", "hip hop"} <= {genre_key(g["name"]) for g in time_map["genres"]}
    assert timeline["genres"]["indie folk"][idx["2019-06"]] > 0.0
    assert timeline["genres"]["indie folk"][idx[now_ym]] == pytest.approx(0.0)
    assert timeline["genres"]["hip hop"][idx["2019-06"]] == pytest.approx(0.0)
    assert timeline["genres"]["hip hop"][idx[now_ym]] > 0.0


def test_time_map_positions_stable(db: Database) -> None:
    uid = _user(db, "u1")
    _listen_at(db, uid, "Era Folk", 6, datetime(2019, 6, 15, 12, 0, tzinfo=timezone.utc))
    _listen_at(db, uid, "Alpha", 5, datetime(2024, 3, 10, 12, 0, tzinfo=timezone.utc))
    _listen_at(db, uid, "Gamma", 4, datetime(2024, 8, 10, 12, 0, tzinfo=timezone.utc))

    first = taste_map.build_taste_map(db, MagicMock(), uid, "time")
    again = taste_map.build_taste_map(db, MagicMock(), uid, "time")
    early_now = taste_map._compute_time_map(db, uid, None, now=datetime(2025, 6, 15, tzinfo=timezone.utc))
    late_now = taste_map._compute_time_map(db, uid, None, now=datetime(2026, 12, 15, tzinfo=timezone.utc))

    pos_first = {g["name"]: (g["x"], g["y"]) for g in first["genres"]}
    assert pos_first == {g["name"]: (g["x"], g["y"]) for g in again["genres"]}
    assert pos_first == {g["name"]: (g["x"], g["y"]) for g in early_now["genres"]}
    assert pos_first == {g["name"]: (g["x"], g["y"]) for g in late_now["genres"]}


def test_timeline_building_then_ready(db: Database) -> None:
    uid = _user(db, "u1")
    _listen_at(db, uid, "Alpha", 6, NOW - timedelta(days=3))
    _FakeThread.started = []

    with patch.object(taste_map.threading, "Thread", _FakeThread):
        first = taste_map.get_taste_map_timeline(db, MagicMock(), uid)
        assert first["status"] == "building"
        assert first["months"] == []
        assert first["genres"] == {}
        assert first["artists"] == {}
        assert len(_FakeThread.started) == 1

        # Second call while still building is single-flight: no second thread spawned.
        second = taste_map.get_taste_map_timeline(db, MagicMock(), uid)
        assert second["status"] == "building"
        assert len(_FakeThread.started) == 1

        # Background worker finishes.
        _FakeThread.started[0]()
        ready = taste_map.get_taste_map_timeline(db, MagicMock(), uid)

    assert ready["status"] == "ready"
    assert ready["months"]
    assert "rock" in ready["genres"]
    assert "alpha" in ready["artists"]
    assert taste_map._TIMELINE_BUILDING == set()


def test_timeline_cache_invalidated_by_new_listens(db: Database) -> None:
    uid = _user(db, "u1")
    _listen_at(db, uid, "Alpha", 5, NOW - timedelta(days=10))

    calls = 0
    real_compute = taste_map._compute_timeline

    def counting(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_compute(*args, **kwargs)

    with patch.object(taste_map, "_compute_timeline", counting):
        first = taste_map.build_taste_map_timeline(db, MagicMock(), uid)
        assert calls == 1
        # Cached on repeat call with same listens & feedback.
        again = taste_map.build_taste_map_timeline(db, MagicMock(), uid)
        assert calls == 1
        assert again == first

        # A new play changes the listens stamp -> rebuilds.
        _listen_at(db, uid, "Gamma", 5, NOW - timedelta(days=1))
        # Also bust the all-time map cache so Gamma appears on the all-time map too.
        spotify_history.invalidate_user_discovery(db, uid)
        rebuilt = taste_map.build_taste_map_timeline(db, MagicMock(), uid)
        assert calls == 2
        assert "gamma" in rebuilt["artists"]

        # Even without calling invalidate_user_discovery, adding a listen alone changes the timeline cache key.
        _listen_at(db, uid, "Beta", 4, NOW - timedelta(minutes=30))
        taste_map.build_taste_map_timeline(db, MagicMock(), uid)
        assert calls == 3


def test_timeline_cache_invalidated_by_feedback_and_spotify_import(db: Database) -> None:
    uid = _user(db, "u1")
    other = _user(db, "u2")
    _listen_at(db, uid, "Alpha", 5, NOW - timedelta(days=3))
    _listen_at(db, other, "Gamma", 5, NOW - timedelta(days=3))

    k1_before = taste_map._timeline_cache_key(db, uid)
    taste_map.build_taste_map_timeline(db, MagicMock(), uid)
    k2 = taste_map._timeline_cache_key(db, other)
    taste_map.build_taste_map_timeline(db, MagicMock(), other)

    # Spotify import invalidation deletes uid's timeline cache entry without touching other user.
    store = MbMetadataStore(db)
    assert store.get(k1_before)[0] is True
    assert store.get(k2)[0] is True
    spotify_history.invalidate_user_discovery(db, uid)
    assert store.get(k1_before) == (False, None)
    assert store.get(k2)[0] is True

    # Feedback edit changes the timeline cache key too.
    db.add_discovery_feedback(uid, "hide_genre", "Jazz")
    assert taste_map._timeline_cache_key(db, uid) != k1_before


def test_timeline_empty_when_no_listens(db: Database) -> None:
    uid = _user(db, "u1")
    result = taste_map.build_taste_map_timeline(db, MagicMock(), uid)
    assert result["status"] == "ready"
    assert result["months"] == []
    assert result["genres"] == {}
    assert result["artists"] == {}


def test_timeline_ignores_cached_listenbrainz_and_library_fallback(db: Database) -> None:
    uid = _user(db, "u1")
    anchor = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    # Seed a gap year between 2024-01 and 2026-12, plus a library artist and cached ListenBrainz stats.
    _listen_at(db, uid, "Alpha", 6, datetime(2024, 1, 10, 12, 0, tzinfo=timezone.utc))
    _listen_at(db, uid, "Alpha", 6, NOW - timedelta(days=3))
    _listen_at(db, uid, "Gamma", 6, NOW - timedelta(days=3))
    db.upsert_library_artist({"id": "lib-gamma", "name": "Gamma"})
    db.upsert_scrobble_config(uid, listenbrainz_username="u1_lb")
    store = MbMetadataStore(db)
    for rng in ("month", "half_yearly", "all_time"):
        store.put(
            f"lb_user_artists:v1:{uid}:{rng}",
            "lb_user_artists",
            [{"name": "Gamma", "mbid": "", "count": 99}],
            3600,
        )

    with patch("trackseerr.listenbrainz_user_stats.get_json", side_effect=AssertionError("must not call LB")):
        result = taste_map.build_taste_map_timeline(db, MagicMock(), uid, now=anchor)
    idx = {m: i for i, m in enumerate(result["months"])}

    # In 2024-01: Gamma was not played locally -> must stay 0.0 despite cached LB stats.
    assert result["artists"]["alpha"][idx["2024-01"]] == pytest.approx(1.0)
    assert result["artists"]["gamma"][idx["2024-01"]] == pytest.approx(0.0)
    # In 2025-06 (gap year with 0 plays in rolling 12 months): neither library fallback nor LB may leak in.
    assert result["artists"]["alpha"][idx["2025-06"]] == pytest.approx(0.0)
    assert result["artists"]["gamma"][idx["2025-06"]] == pytest.approx(0.0)


def test_timeline_build_error_clears_flight(db: Database) -> None:
    uid = _user(db, "u1")
    with patch.object(taste_map, "_build_and_store_timeline", side_effect=httpx.ConnectError("offline")):
        taste_map.get_taste_map_timeline(db, MagicMock(), uid)
        for _ in range(100):
            if uid not in taste_map._TIMELINE_BUILDING:
                break
            time.sleep(0.02)
    assert uid not in taste_map._TIMELINE_BUILDING


def test_timeline_route_auth_and_response(db: Database, tmp_path: Path) -> None:
    config = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_discovery_client] = lambda: MagicMock()
    app.dependency_overrides[get_media_client] = lambda: None
    client = TestClient(app)

    user = db.upsert_user("u1", "u1", "u1@x.test", is_admin=False)
    _listen_at(db, user["id"], "Alpha", 6, NOW - timedelta(days=3))

    # Unauthenticated -> 401.
    assert client.get("/api/discovery/map/timeline").status_code == 401

    # Authenticated user -> building, then ready.
    headers = _auth(user, db, config)
    _FakeThread.started = []
    with patch.object(taste_map.threading, "Thread", _FakeThread):
        building = client.get("/api/discovery/map/timeline", headers=headers)
        assert building.status_code == 200
        body = building.json()
        assert body["status"] == "building" and body["months"] == []
        _FakeThread.started[0]()
        ready = client.get("/api/discovery/map/timeline", headers=headers)
        assert ready.status_code == 200
        ready_body = ready.json()
        assert ready_body["status"] == "ready"
        assert ready_body["months"]
        assert "rock" in ready_body["genres"]
        assert "alpha" in ready_body["artists"]

    # Bare API key -> 403.
    app.dependency_overrides[get_current_user_or_api_key] = lambda: {"id": "admin1", "via_api_key": True}
    assert client.get("/api/discovery/map/timeline").status_code == 403


def test_timeline_66_months_performance(db: Database) -> None:
    uid = _user(db, "perf")
    anchor = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    artists = [f"Artist {i}" for i in range(40)]
    genre_pool = ["Rock", "Jazz", "Pop", "Electronic", "Folk", "Metal", "Indie Rock", "Soul"]
    synth_genres = {a: [genre_pool[i % len(genre_pool)], genre_pool[(i + 3) % len(genre_pool)]] for i, a in enumerate(artists)}

    # Bulk-insert 66 months x 100 plays = 6,600 listens (2021-07 .. 2026-12).
    rows: list[tuple[str, str, str, str, str]] = []
    y, m = 2021, 7
    for month_idx in range(66):
        base = datetime(y, m, 15, 12, 0, tzinfo=timezone.utc)
        for p in range(100):
            artist = artists[(month_idx + p) % len(artists)]
            played = (base + timedelta(minutes=p)).isoformat(timespec="seconds")
            rows.append((uid, artist, f"Track {p}", played, "spotify_import"))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    with db._lock:
        db.conn.executemany(
            "INSERT INTO user_listens (user_id, artist, title, played_at, source) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        db.conn.commit()

    def _synth(_db, name, mbid=None, **_kw):
        return list(synth_genres.get(name, []))

    with (
        patch.object(taste_map, "artist_genres", _synth),
        patch.object(taste_profile, "artist_genres", _synth),
        patch("trackseerr.artist_genres.artist_genres", _synth),
    ):
        # Warm the all-time map first (typical steady state) and time the 66-month timeline build.
        taste_map.build_taste_map(db, MagicMock(), uid, "all")
        t0 = time.perf_counter()
        result = taste_map.build_taste_map_timeline(db, MagicMock(), uid, now=anchor)
        elapsed = time.perf_counter() - t0

    assert len(result["months"]) == 66
    assert result["months"][0] == "2021-07"
    assert result["months"][-1] == "2026-12"
    assert elapsed < 10.0, f"66-month timeline build took {elapsed:.2f}s (budget: 10s)"


def test_finding_5_timeline_memo_and_single_season_compute(db: Database) -> None:
    uid = _user(db, "u1")
    anchor = datetime(2026, 3, 15, 12, 0, tzinfo=timezone.utc)
    _listen_at(db, uid, "Alpha", 5, datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc))
    _listen_at(db, uid, "Gamma", 5, datetime(2026, 2, 10, 12, 0, tzinfo=timezone.utc))

    season_calls = 0
    real_season = taste_map._season_profiles

    def spy_season(*args: Any, **kwargs: Any):
        nonlocal season_calls
        season_calls += 1
        return real_season(*args, **kwargs)

    genre_calls: dict[str, int] = {}

    def spy_genres(_db, name, mbid=None, **_kw):
        genre_calls[name] = genre_calls.get(name, 0) + 1
        return list(GENRES.get(name, []))

    with (
        patch.object(taste_map, "_season_profiles", spy_season),
        patch.object(taste_map, "artist_genres", spy_genres),
        patch.object(taste_profile, "artist_genres", spy_genres),
        patch("trackseerr.artist_genres.artist_genres", spy_genres),
    ):
        taste_map.build_taste_map_timeline(db, MagicMock(), uid, now=anchor)

    assert season_calls == 1
    assert genre_calls.get("Alpha") == 1
    assert genre_calls.get("Gamma") == 1
