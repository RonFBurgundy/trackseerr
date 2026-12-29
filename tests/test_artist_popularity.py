"""Tests for ListenBrainz listener counts: batching, caching, negative caching, failure handling."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from trackseerr import artist_popularity as ap
from trackseerr import listenbrainz_auth
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "pop.db"))
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _reset_auth():
    listenbrainz_auth.reset()
    yield
    listenbrainz_auth.reset()


def _resp(rows):
    resp = MagicMock()
    resp.json.return_value = rows
    resp.raise_for_status.return_value = None
    return resp


def _row(mbid, users):
    return {"artist_mbid": mbid, "total_listen_count": users * 10, "total_user_count": users}


def test_batches_of_100(db):
    mbids = [f"m{i}" for i in range(250)]
    with patch.object(ap.requests, "post", side_effect=lambda url, json, **kw: _resp([_row(m, 5) for m in json["artist_mbids"]])) as post:
        counts = ap.listener_counts(db, mbids)
    assert [len(c.kwargs["json"]["artist_mbids"]) for c in post.call_args_list] == [100, 100, 50]
    assert len(counts) == 250 and counts["m7"] == 5
    assert post.call_args.kwargs["timeout"] == 10


def test_cache_hit_skips_request(db):
    with patch.object(ap.requests, "post", return_value=_resp([_row("m1", 42)])) as post:
        assert ap.listener_counts(db, ["m1"]) == {"m1": 42}
        assert ap.listener_counts(db, ["m1"]) == {"m1": 42}
    assert post.call_count == 1


def test_missing_artist_negative_cached(db):
    with patch.object(ap.requests, "post", return_value=_resp([_row("m1", 42)])) as post:
        assert ap.listener_counts(db, ["m1", "ghost"]) == {"m1": 42}
        assert ap.listener_counts(db, ["m1", "ghost"]) == {"m1": 42}
    assert post.call_count == 1


def test_request_failure_returns_cached_and_does_not_cache_misses(db):
    with patch.object(ap.requests, "post", return_value=_resp([_row("m1", 42)])):
        ap.listener_counts(db, ["m1"])
    with patch.object(ap.requests, "post", side_effect=requests.ConnectionError("down")) as post:
        assert ap.listener_counts(db, ["m1", "m2"]) == {"m1": 42}
    assert post.call_count == 1
    with patch.object(ap.requests, "post", return_value=_resp([_row("m2", 7)])) as post:
        assert ap.listener_counts(db, ["m1", "m2"]) == {"m1": 42, "m2": 7}
    assert post.call_count == 1


def test_bad_json_returns_cached(db):
    resp = _resp(None)
    resp.json.side_effect = ValueError("bad")
    with patch.object(ap.requests, "post", return_value=resp):
        assert ap.listener_counts(db, ["m1"]) == {}


def test_empty_input_makes_no_request(db):
    with patch.object(ap.requests, "post") as post:
        assert ap.listener_counts(db, ["", ""]) == {}
    post.assert_not_called()


def test_listener_counts_sends_token(db):
    with patch.object(ap.listenbrainz_auth, "service_headers", return_value={"Authorization": "Token abc"}):
        with patch.object(ap.requests, "post", return_value=_resp([_row("m1", 3)])) as post:
            assert ap.listener_counts(db, ["m1"]) == {"m1": 3}
    assert post.call_args.kwargs["headers"]["Authorization"] == "Token abc"


def test_listener_counts_skips_during_cooldown(db):
    with patch.object(ap.requests, "post", return_value=_resp([_row("m1", 42)])):
        ap.listener_counts(db, ["m1"])
    listenbrainz_auth.note_failure(429)
    with patch.object(ap.requests, "post") as post:
        assert ap.listener_counts(db, ["m1", "m2"]) == {"m1": 42}
    post.assert_not_called()


def test_listener_counts_429_starts_cooldown(db):
    err = requests.HTTPError("429")
    err.response = MagicMock(status_code=429)
    resp = _resp([])
    resp.raise_for_status.side_effect = err
    with patch.object(ap.requests, "post", return_value=resp):
        assert ap.listener_counts(db, ["m1"]) == {}
    assert listenbrainz_auth.cooling_down()


def test_connection_error_stops_remaining_batches(db):
    mbids = [f"m{i}" for i in range(250)]
    with patch.object(ap.requests, "post", side_effect=requests.ConnectionError("down")) as post:
        assert ap.listener_counts(db, mbids) == {}
    assert post.call_count == 1


def test_fame_cache_only_makes_no_listenbrainz_request(db):
    from trackseerr.artist_fame import fame

    with patch.object(ap.requests, "post", return_value=_resp([_row("m1", 42)])) as post:
        assert ap.listener_counts(db, ["m1"], allow_network=False) == {}
        fame(db, ["m1"], allow_network=False)
        assert post.call_count == 0
        ap.listener_counts(db, ["m1"])
        assert post.call_count == 1
        assert ap.listener_counts(db, ["m1"], allow_network=False) == {"m1": 42}
        assert post.call_count == 1
