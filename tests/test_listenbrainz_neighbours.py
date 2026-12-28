"""Tests for the ListenBrainz "listeners like you" artist provider (mocked HTTP)."""

from pathlib import Path
from unittest.mock import patch

import pytest

from trackseerr import listenbrainz_auth
from trackseerr import listenbrainz_neighbours as ln
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "neighbours.db"))
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _reset():
    listenbrainz_auth.reset()
    with patch.object(ln, "REQUEST_SPACING_SECONDS", 0.0):
        yield
    listenbrainz_auth.reset()


def _link(db, username="me"):
    return patch.object(db, "get_scrobble_config", return_value={"listenbrainz_username": username})


def _fake(similar, tops, calls=None):
    def fake(url, **kwargs):
        if calls is not None:
            calls.append(url)
        if url.endswith("/similar-users"):
            return {"payload": similar}
        name = url.split("/stats/user/")[1].split("/")[0]
        return {"payload": {"artists": tops[name]}}

    return fake


def _a(name, mbid, count):
    return {"artist_name": name, "artist_mbid": mbid, "listen_count": count}


def test_no_username_returns_empty(db):
    with patch.object(db, "get_scrobble_config", return_value=None), patch.object(ln, "get_json") as gj:
        assert ln.neighbour_artists(db, "u1") == []
    gj.assert_not_called()


def test_scores_weight_similarity_and_share(db):
    similar = [{"user_name": "a", "similarity": 0.8}, {"user_name": "b", "similarity": 0.4}]
    tops = {
        "a": [_a("X", "mx", 75), _a("Y", "my", 25)],
        "b": [_a("X", "mx", 50), _a("Z", "mz", 50)],
    }
    with _link(db), patch.object(ln, "get_json", side_effect=_fake(similar, tops)):
        out = ln.neighbour_artists(db, "u1")
    by = {a.mbid: a for a in out}
    assert by["mx"].score == pytest.approx(0.8 * 0.75 + 0.4 * 0.5)
    assert by["my"].score == pytest.approx(0.8 * 0.25)
    assert by["mz"].score == pytest.approx(0.4 * 0.5)
    assert len(by["mx"].supporters) == 2
    assert [a.mbid for a in out][0] == "mx"


def test_cached_for_24h(db):
    calls: list[str] = []
    similar = [{"user_name": "a", "similarity": 0.5}]
    tops = {"a": [_a("X", "mx", 10)]}
    with _link(db), patch.object(ln, "get_json", side_effect=_fake(similar, tops, calls)):
        first = ln.neighbour_artists(db, "u1")
        n = len(calls)
        second = ln.neighbour_artists(db, "u1")
    assert first == second and first
    assert len(calls) == n


def test_cooldown_skips_network(db):
    listenbrainz_auth.note_failure(429)
    with _link(db), patch.object(ln, "get_json") as gj:
        assert ln.neighbour_artists(db, "u1") == []
    gj.assert_not_called()


def test_401_notes_failure(db):
    with _link(db), patch.object(ln, "get_json", side_effect=ImportListError("HTTP 401", status=401)):
        assert ln.neighbour_artists(db, "u1") == []
    assert listenbrainz_auth.cooling_down()


def test_neighbour_names_not_in_output(db):
    similar = [{"user_name": "secretuser", "similarity": 0.5}]
    tops = {"secretuser": [_a("X", "mx", 10)]}
    with _link(db), patch.object(ln, "get_json", side_effect=_fake(similar, tops)):
        out = ln.neighbour_artists(db, "u1")
    assert out and "secretuser" not in repr(out)


def _fake_status(similar, tops, bad):
    def fake(url, **kwargs):
        if url.endswith("/similar-users"):
            return {"payload": similar}
        name = url.split("/stats/user/")[1].split("/")[0]
        if name in bad:
            if bad[name] == 204:
                assert 204 in kwargs.get("ok_statuses", ())
                return None
            raise ImportListError("provider returned HTTP 404", status=404)
        return {"payload": {"artists": tops[name]}}

    return fake


_SIM3 = [{"user_name": "a", "similarity": 0.9}, {"user_name": "b", "similarity": 0.8}, {"user_name": "c", "similarity": 0.7}]
_TOPS3 = {"a": [_a("X", "mx", 10)], "b": [_a("Y", "my", 10)], "c": [_a("Z", "mz", 10)]}


def test_neighbour_without_stats_skipped(db):
    with _link(db), patch.object(ln, "get_json", side_effect=_fake_status(_SIM3, _TOPS3, {"a": 204})):
        out = ln.neighbour_artists(db, "u1")
    assert {a.mbid for a in out} == {"my", "mz"}


def test_deleted_neighbour_skipped(db):
    with _link(db), patch.object(ln, "get_json", side_effect=_fake_status(_SIM3, _TOPS3, {"b": 404})):
        out = ln.neighbour_artists(db, "u1")
    assert {a.mbid for a in out} == {"mx", "mz"}


def test_later_neighbours_still_fetched(db):
    calls: list[str] = []
    inner = _fake_status(_SIM3, _TOPS3, {"a": 404, "b": 204})

    def fake(url, **kw):
        calls.append(url)
        return inner(url, **kw)

    with _link(db), patch.object(ln, "get_json", side_effect=fake):
        out = ln.neighbour_artists(db, "u1")
    assert any("/stats/user/c/" in c for c in calls)
    assert [a.mbid for a in out] == ["mz"]


def test_finding_12_folds_artist_names_and_keys_cache_by_username(db):
    similar = [{"user_name": "a", "similarity": 0.5}, {"user_name": "b", "similarity": 0.5}]
    tops = {
        "a": [_a("Beyoncé", "", 10)],
        "b": [_a("Beyonce", "", 10)],
    }
    with _link(db, username="alice"), patch.object(ln, "get_json", side_effect=_fake(similar, tops)):
        out = ln.neighbour_artists(db, "u1")
    assert len(out) == 1
    assert len(out[0].supporters) == 2

    calls: list[str] = []
    with _link(db, username="bob"), patch.object(ln, "get_json", side_effect=_fake(similar, tops, calls)):
        ln.neighbour_artists(db, "u1")
    assert any("/user/bob/similar-users" in c for c in calls)
