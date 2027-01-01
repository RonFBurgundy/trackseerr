"""Tests for the per-user taste profile (artist and genre weights)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
from unittest.mock import patch

import pytest

from trackseerr import taste_profile
from trackseerr.discovery_feedback import FeedbackView
from trackseerr.storage import Database
from trackseerr.taste_profile import build_taste_profile

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "taste.db"))
    try:
        yield database
    finally:
        database.close()


@pytest.fixture(autouse=True)
def _genres():
    table = {"Alpha": ["Rock", "Pop"], "Beta": ["Rock"], "Gamma": ["Jazz"], "Fav": ["Folk", "Rock"]}
    with patch.object(taste_profile, "artist_genres", lambda _db, name, mbid=None: list(table.get(name, []))):
        yield


def _user(db: Database, uid: str) -> str:
    return db.upsert_user(uid, uid, f"{uid}@x.test", is_admin=False)["id"]


def _listen(db: Database, uid: str, artist: str, count: int, days_ago: float) -> None:
    for i in range(count):
        db.insert_listen(uid, artist, f"T{i}", played_at=NOW - timedelta(days=days_ago, minutes=i))


def test_listens_weighted_by_recency(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Alpha", 3, 5)  # counted in the 30, 90 and 365 day windows
    _listen(db, uid, "Beta", 3, 200)  # only the 365 day window
    profile = build_taste_profile(db, uid, FeedbackView(), now=NOW)
    weights = dict(profile.artists)
    assert weights["Alpha"] == pytest.approx(round(math.log1p(3) * 6, 3))
    assert weights["Beta"] == pytest.approx(round(math.log1p(3) * 1, 3))
    assert [a for a, _ in profile.artists][:2] == ["Alpha", "Beta"]
    assert profile.genres[0][0] == "Rock"


def test_favorites_and_more_like_this_boost(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Alpha", 1, 5)
    db.replace_favorite_artists(uid, [{"name": "Fav", "rating": 4}])
    plain = build_taste_profile(db, uid, FeedbackView(), now=NOW)
    assert dict(plain.artists)["Fav"] == pytest.approx(6.0)
    boosted = build_taste_profile(db, uid, FeedbackView(more_artists=("Gamma", "fav")), now=NOW)
    weights = dict(boosted.artists)
    assert weights["Gamma"] == pytest.approx(4.0)
    assert weights["Fav"] == pytest.approx(6.0)  # a favourite that is also "more like this" counts once (larger weight)


def test_hidden_artist_and_genre_removed(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Alpha", 3, 5)
    _listen(db, uid, "Gamma", 3, 5)
    view = FeedbackView(hidden_artists=frozenset({"alpha"}), hidden_genres=frozenset({"jazz"}))
    profile = build_taste_profile(db, uid, view, now=NOW)
    assert "Alpha" not in dict(profile.artists)
    assert "Jazz" not in dict(profile.genres)
    assert "Rock" not in dict(profile.genres)  # only Alpha supported Rock, and Alpha is hidden


def test_liked_genre_present_without_artists(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Alpha", 3, 5)
    db.add_discovery_feedback(uid, "like_genre", "Shoegaze")
    profile = build_taste_profile(db, uid, None, now=NOW)
    genres = dict(profile.genres)
    liked = {k.lower(): v for k, v in genres.items()}
    assert "shoegaze" in liked
    assert liked["shoegaze"] == pytest.approx(round(genres["Rock"] * 0.25, 3))


def test_library_fallback(db: Database) -> None:
    uid = _user(db, "u1")
    with patch("trackseerr.for_me._similar_library_seeds", return_value=["Alpha", "Gamma"]):
        profile = build_taste_profile(db, uid, FeedbackView(), now=NOW)
    assert dict(profile.artists) == {"Alpha": 1.0, "Gamma": 1.0}
    assert {g for g, _ in profile.genres} == {"Rock", "Pop", "Jazz"}


def test_profile_is_per_user(db: Database) -> None:
    one, two = _user(db, "u1"), _user(db, "u2")
    _listen(db, one, "Alpha", 3, 5)
    _listen(db, two, "Gamma", 3, 5)
    with patch("trackseerr.for_me._similar_library_seeds", return_value=[]):
        assert [a for a, _ in build_taste_profile(db, one, FeedbackView(), now=NOW).artists] == ["Alpha"]
        assert [a for a, _ in build_taste_profile(db, two, FeedbackView(), now=NOW).artists] == ["Gamma"]


def test_profile_counts_unified_like_once(db: Database) -> None:
    uid = _user(db, "u1")
    db.add_favorite_artist(uid, "Gamma", rating=4)  # what More like this now does
    weights = dict(build_taste_profile(db, uid, FeedbackView(more_artists=("Gamma",)), now=NOW).artists)
    assert weights["Gamma"] == pytest.approx(6.0)
    db.replace_favorite_artists(uid, [{"name": "Gamma", "rating": 2}])  # favourite weaker than the bonus: bonus wins
    weights = dict(build_taste_profile(db, uid, FeedbackView(more_artists=("Gamma",)), now=NOW).artists)
    assert weights["Gamma"] == pytest.approx(4.0)


# --- ListenBrainz listening as a taste source ---------------------------------------------------------------------


def _lb_body(*pairs: tuple[str, int]) -> dict:
    return {"payload": {"artists": [{"artist_name": n, "artist_mbid": "", "listen_count": c} for n, c in pairs]}}


@pytest.fixture
def lb_user(db: Database):
    from trackseerr import listenbrainz_auth

    listenbrainz_auth.reset()
    uid = _user(db, "megan")
    db.upsert_scrobble_config(uid, listenbrainz_username="megan_lb")
    yield uid
    listenbrainz_auth.reset()


def test_listenbrainz_stats_used_when_no_local_listens(db: Database, lb_user: str) -> None:
    calls: list[str] = []

    def fake_get(url, *, params=None, headers=None, ok_statuses=(200,)):
        calls.append(params["range"])
        return _lb_body(("Gamma", 20))

    with patch("trackseerr.listenbrainz_user_stats.get_json", fake_get), patch(
        "trackseerr.for_me._similar_library_seeds", return_value=["Alpha"]
    ):
        profile = build_taste_profile(db, lb_user, FeedbackView(), now=NOW, fetch_remote=True)
    assert [a for a, _ in profile.artists] == ["Gamma"]
    assert profile.source == "personal"
    assert dict(profile.artists)["Gamma"] == pytest.approx(round(math.log1p(20) * 6, 3))
    assert sorted(calls) == ["all_time", "half_yearly", "month"]


def test_listenbrainz_and_local_max_not_sum(db: Database, lb_user: str) -> None:
    _listen(db, lb_user, "Alpha", 3, 5)  # local weight log1p(3) * 6
    local = round(math.log1p(3) * 6, 3)
    lb_small = _lb_body(("Alpha", 1), ("Beta", 4))  # Alpha below local, Beta only on ListenBrainz
    with patch("trackseerr.listenbrainz_user_stats.get_json", return_value=lb_small):
        profile = build_taste_profile(db, lb_user, FeedbackView(), now=NOW, fetch_remote=True)
    weights = dict(profile.artists)
    assert weights["Alpha"] == pytest.approx(local)
    assert weights["Beta"] == pytest.approx(round(math.log1p(4) * 6, 3))
    lb_big = _lb_body(("Alpha", 50))
    with db._lock:
        db.conn.execute("DELETE FROM mb_metadata_cache WHERE cache_key LIKE 'lb_user_artists:%'")
        db.conn.commit()
    with patch("trackseerr.listenbrainz_user_stats.get_json", return_value=lb_big):
        weights = dict(build_taste_profile(db, lb_user, FeedbackView(), now=NOW, fetch_remote=True).artists)
    assert weights["Alpha"] == pytest.approx(round(math.log1p(50) * 6, 3))  # the larger one, not local + LB


def test_library_fallback_only_when_nothing_personal(db: Database, lb_user: str) -> None:
    other = _user(db, "nobody")
    with patch("trackseerr.for_me._similar_library_seeds", return_value=["Alpha"]):
        assert build_taste_profile(db, other, FeedbackView(), now=NOW).source == "library"
        assert taste_profile.profile_source(db, other) == "library"
        with patch("trackseerr.listenbrainz_user_stats.get_json", return_value=_lb_body(("Gamma", 3))):
            built = build_taste_profile(db, lb_user, FeedbackView(), now=NOW, fetch_remote=True)
            assert built.source == "personal" and "Alpha" not in dict(built.artists)
            assert taste_profile.profile_source(db, lb_user) == "personal"  # now served from the cache
        db.add_favorite_artist(other, "Fav", rating=4)
        assert taste_profile.profile_source(db, other) == "personal"


def test_lb_stats_cache_only_in_request_path(db: Database, lb_user: str) -> None:
    with patch("trackseerr.listenbrainz_user_stats.get_json") as fake, patch(
        "trackseerr.for_me._similar_library_seeds", return_value=["Alpha"]
    ):
        profile = build_taste_profile(db, lb_user, FeedbackView(), now=NOW)  # fetch_remote defaults to False
    fake.assert_not_called()
    assert profile.source == "library"


def test_lb_stats_204_not_ready(db: Database, lb_user: str) -> None:
    with patch("trackseerr.listenbrainz_user_stats.get_json", return_value=None) as fake, patch(
        "trackseerr.for_me._similar_library_seeds", return_value=["Alpha"]
    ):
        first = build_taste_profile(db, lb_user, FeedbackView(), now=NOW, fetch_remote=True)
        calls_after_first = fake.call_count
        build_taste_profile(db, lb_user, FeedbackView(), now=NOW, fetch_remote=True)
    assert first.source == "library"
    assert fake.call_count == calls_after_first  # the short failure cache stops an immediate retry


def test_listenbrainz_stats_skipped_when_history_imported(db: Database, lb_user: str) -> None:
    def save(done: bool) -> None:
        db.save_listenbrainz_history_state(
            lb_user, newest_ts=2, oldest_ts=1, backfill_done=done, last_run_at=None, last_error=None, imported_delta=0
        )

    def build(fake) -> None:
        fake.reset_mock()
        build_taste_profile(db, lb_user, FeedbackView(), now=NOW, fetch_remote=True)

    _listen(db, lb_user, "Alpha", 3, 5)
    with patch("trackseerr.listenbrainz_user_stats.user_artist_stats", return_value=[]) as fake:
        build(fake)
        fake.assert_called()  # no import yet
        save(False)
        build(fake)
        fake.assert_called()  # backfill still running
        save(True)
        build(fake)
        fake.assert_not_called()
        db.upsert_scrobble_config(lb_user, listenbrainz_import_enabled=False)
        build(fake)
        fake.assert_called()
