"""ListenBrainz CF recordings cache and the session-based similar-recordings lookup."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import listenbrainz_auth, listening_playlists
from trackseerr import similar_artists as sa
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.storage import Database

MBID = "12f65dca-de8f-43fe-a65d-f12a02aaadf3"


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "lb.db"))
    database.upsert_user("u1", "alice", "a@x.io", is_admin=False)
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _reset():
    listenbrainz_auth.reset()
    yield
    listenbrainz_auth.reset()


def _cf_http(calls):
    def fake(url, *, params=None, headers=None, ok_statuses=(200,)):
        calls.append(url)
        if "/cf/recommendation/" in url:
            return {"payload": {"mbids": [{"recording_mbid": "r1"}]}}
        return {"r1": {"recording": {"name": "Song"}, "artist": {"name": "Band"}, "release": {"name": "LP"}}}

    return fake


def test_cf_recordings_cached_24h(db):
    calls: list[str] = []
    cfg = {"listenbrainz_username": "alice"}
    with patch.object(listening_playlists, "_scrobble_config", return_value=cfg), patch.object(
        listening_playlists, "get_json", side_effect=_cf_http(calls)
    ):
        first = listening_playlists.listenbrainz_recommendations(db, "u1")
        second = listening_playlists.listenbrainz_recommendations(db, "u1")
    assert [(i.artist_name, i.track_title, i.mbid) for i in second] == [("Band", "Song", "r1")]
    assert first == second
    assert len(calls) == 2  # one CF call and one metadata call, none for the second read
    hit, _payload = listening_playlists.MbMetadataStore(db).get("lb_cf_recordings:v2:u1:alice")
    assert hit


def test_cf_failure_cached_briefly(db):
    cfg = {"listenbrainz_username": "alice"}
    boom = MagicMock(side_effect=ImportListError("down", status=503))
    with patch.object(listening_playlists, "_scrobble_config", return_value=cfg), patch.object(
        listening_playlists, "get_json", boom
    ):
        assert listening_playlists.listenbrainz_recommendations(db, "u1") == []
        assert listening_playlists.listenbrainz_recommendations(db, "u1") == []
    assert boom.call_count == 1


def _rows():
    return [
        {"recording_mbid": MBID, "recording_name": "Self", "artist_credit_name": "X"},
        {
            "recording_mbid": "other", "recording_name": "Take On Me", "artist_credit_name": "a-ha",
            "release_name": "Hunting High and Low", "caa_release_mbid": "rel", "caa_id": 7,
        },
        {"recording_mbid": "no-name", "artist_credit_name": "Y"},
    ]


def test_similar_recordings_parsed_and_cached_7_days(db):
    with patch.object(sa, "get_json", return_value=_rows()) as http:
        first = sa.similar_recordings(db, MBID)
        second = sa.similar_recordings(db, MBID)
    assert http.call_count == 1
    assert first == second
    assert [(t.title, t.artist, t.album, t.recording_mbid) for t in first] == [
        ("Take On Me", "a-ha", "Hunting High and Low", "other")
    ]
    assert first[0].cover_url == "https://coverartarchive.org/release/rel/7-250.jpg"
    assert http.call_args.kwargs["params"]["recording_mbids"] == MBID


def test_similar_recordings_rate_limit_starts_cooldown(db):
    with patch.object(sa, "get_json", side_effect=ImportListError("slow down", status=429)):
        assert sa.similar_recordings(db, MBID) == []
    assert listenbrainz_auth.cooling_down()
    with patch.object(sa, "get_json") as http:
        assert sa.similar_recordings(db, "another") == []
    http.assert_not_called()


def test_similar_recordings_transient_failure_cached_briefly(db):
    import requests

    with patch.object(sa, "get_json", side_effect=requests.ConnectionError("down")) as http:
        assert sa.similar_recordings(db, MBID) == []
        assert sa.similar_recordings(db, MBID) == []
    assert http.call_count == 1
    assert not listenbrainz_auth.cooling_down()
