"""Tests for the similar-artist sources module (ListenBrainz, MusicBrainz, Deezer, Last.fm)."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import listenbrainz_auth
from trackseerr import similar_artists as sa
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.clients.mbid_enricher import MbidEnricherClient, _reset_governors
from trackseerr.mb_metadata_store import MbMetadataStore, reset_shared_enricher
from trackseerr.storage import Database

SEED = "seed-mbid"


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "similar.db"))
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _reset():
    reset_shared_enricher()
    _reset_governors()
    listenbrainz_auth.reset()
    yield
    reset_shared_enricher()
    listenbrainz_auth.reset()


def _enricher(related=None, mbid=SEED):
    enricher = MagicMock()
    enricher.resolve_artist_mbid.return_value = (True, mbid)
    enricher.get_artist_details.return_value = {"related_artists": related or []}
    return enricher


def _lb(rows):
    return lambda url, **kw: rows if "similar-artists" in url else []


def _run(db, discovery=None, enricher=None, http=None, **kw):
    discovery = discovery or MagicMock()
    if not isinstance(discovery.get_related_artists.return_value, list):
        discovery.get_related_artists.return_value = []
    with patch.object(sa, "get_shared_enricher", return_value=enricher or _enricher()), patch.object(
        sa, "get_json", side_effect=http or _lb([])
    ):
        return sa.similar_artists(db, discovery, "Seed Band", **kw)


def test_listenbrainz_scores_normalized_and_seed_dropped(db):
    rows = [
        {"artist_mbid": SEED, "name": "Seed Band", "score": 900},
        {"artist_mbid": "a", "name": "Alpha", "score": 200},
        {"artist_mbid": "b", "name": "Beta", "score": 100},
    ]
    out = _run(db, mbid=SEED, http=_lb(rows))
    assert [(a.name, a.score, a.source) for a in out] == [("Alpha", 1.0, "listenbrainz"), ("Beta", 0.5, "listenbrainz")]


def test_musicbrainz_relations_added_alias_skipped(db):
    related = [
        {"mbid": "m1", "name": "Member One", "relation": "member"},
        {"mbid": "c1", "name": "Collab", "relation": "collaboration"},
        {"mbid": "al", "name": "Alias", "relation": "alias"},
    ]
    out = _run(db, mbid=SEED, enricher=_enricher(related))
    assert {a.name: (a.score, a.relation) for a in out} == {"Member One": (0.6, "member"), "Collab": (0.4, "collaboration")}


def test_deezer_only_called_when_short(db):
    rows = [{"artist_mbid": f"x{i}", "name": f"Art {i}", "score": 10 - i} for i in range(3)]
    discovery = MagicMock()
    _run(db, discovery=discovery, mbid=SEED, http=_lb(rows), limit=3)
    discovery.get_related_artists.assert_not_called()


def test_deezer_fills_picture_and_id(db):
    discovery = MagicMock()
    discovery.search_artist.return_value = {"id": "deezer:artist:13"}
    discovery.get_related_artists.return_value = [
        {"id": "7", "name": "Dz One", "picture": "http://img/1"},
        {"id": "8", "name": "Dz Two", "picture": "http://img/2"},
    ]
    out = _run(db, discovery=discovery, mbid=SEED)
    discovery.get_related_artists.assert_called_once_with("13", limit=100)
    assert out[0].name == "Dz One" and out[0].picture == "http://img/1" and out[0].deezer_id == "7"
    assert out[0].score == pytest.approx(0.9) and out[1].score == pytest.approx(0.45)


def test_lastfm_never_called_without_key(db):
    calls = []

    def http(url, **kw):
        calls.append(url)
        return []

    with patch("trackseerr.scrobbling.get_lastfm_credentials", return_value=("", "", False)):
        out = _run(db, mbid=SEED, http=http)
    assert out == []
    assert not any("audioscrobbler" in u for u in calls)


def test_lastfm_last_resort_with_key(db):
    def http(url, **kw):
        if "audioscrobbler" in url:
            assert kw["params"]["api_key"] == "KEY" and kw["params"]["artist"] == "Seed Band"
            return {"similarartists": {"artist": [{"name": "Fm One", "mbid": "", "match": "0.8"}]}}
        return []

    with patch("trackseerr.scrobbling.get_lastfm_credentials", return_value=("KEY", "S", False)):
        out = _run(db, mbid=SEED, http=http)
    assert [(a.name, a.mbid, a.score, a.source) for a in out] == [("Fm One", None, 0.8, "lastfm")]


def test_merge_by_mbid_and_clean_name_boosts_score(db):
    rows = [{"artist_mbid": "a", "name": "Alpha", "score": 10}, {"artist_mbid": "b", "name": "Beta", "score": 5}]
    related = [{"mbid": "a", "name": "Alpha", "relation": "member"}]
    discovery = MagicMock()
    discovery.search_artist.return_value = {"id": "deezer:artist:1"}
    discovery.get_related_artists.return_value = [{"id": "9", "name": "beta", "picture": "http://p"}]
    out = _run(db, discovery=discovery, mbid=SEED, http=_lb(rows), enricher=_enricher(related))
    by = {a.name: a for a in out}
    assert by["Alpha"].score == 1.0 and by["Alpha"].relation == "member"
    assert by["Beta"].score == 1.0 and by["Beta"].picture == "http://p" and by["Beta"].mbid == "b"
    assert len(out) == 2


def test_provider_failure_does_not_empty_result(db):
    def http(url, **kw):
        raise ImportListError("boom")

    related = [{"mbid": "m1", "name": "Member One", "relation": "band"}]
    out = _run(db, mbid=SEED, http=http, enricher=_enricher(related))
    assert [a.name for a in out] == ["Member One"]


def test_no_mbid_skips_lb_and_mb(db):
    enricher = _enricher(mbid=None)
    http = MagicMock(return_value=[])
    out = _run(db, enricher=enricher, http=http)
    assert out == []
    http.assert_not_called()
    enricher.get_artist_details.assert_not_called()


def test_cache_hit_skips_http(db):
    rows = [{"artist_mbid": "a", "name": "Alpha", "score": 10}]
    first = _run(db, mbid=SEED, http=_lb(rows))
    http = MagicMock()
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(sa, "get_json", http):
        second = sa.similar_artists(db, MagicMock(), "Seed Band", mbid=SEED)
    http.assert_not_called()
    assert second == first and first[0].name == "Alpha"


def test_empty_result_cached_negative(db):
    assert _run(db, mbid=SEED) == []
    hit, payload = MbMetadataStore(db).get(f"similar_artists:v2:{SEED}")
    assert hit and payload == []


def test_top_tracks_from_listenbrainz_with_cover(db):
    rows = [
        {"recording_name": "Song", "artist_name": "Seed Band", "release_name": "LP", "recording_mbid": "r1",
         "caa_release_mbid": "rel", "caa_id": 55},
        {"recording_name": "Bare", "artist_name": "Seed Band"},
    ]
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(sa, "get_json", return_value=rows):
        out = sa.artist_top_tracks(db, MagicMock(), "Seed Band", mbid=SEED, limit=5)
    assert out[0] == sa.TopTrack("Song", "Seed Band", "LP", "r1", "https://coverartarchive.org/release/rel/55-250.jpg")
    assert out[1].cover_url is None


def test_top_tracks_falls_back_to_deezer(db):
    discovery = MagicMock()
    discovery.search_artist.return_value = {"id": "deezer:artist:13"}
    discovery.get_artist_top_tracks.return_value = [{"title": "Dz Song", "artist": "Seed Band", "album": "Dz LP"}]
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(
        sa, "get_json", side_effect=ImportListError("down")
    ):
        out = sa.artist_top_tracks(db, discovery, "Seed Band", mbid=SEED, limit=3)
    discovery.get_artist_top_tracks.assert_called_once_with("13", limit=3)
    assert out == [sa.TopTrack("Dz Song", "Seed Band", "Dz LP")]


def test_artist_picture_from_top_recording(db, monkeypatch):
    monkeypatch.setattr(sa, "artist_photo", lambda *a, **k: None)  # no Commons photo
    rows = [{"recording_name": "Song", "artist_name": "Seed Band", "caa_release_mbid": "rel", "caa_id": 55}]
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(sa, "get_json", return_value=rows):
        assert sa.artist_picture(db, MagicMock(), "Seed Band", SEED) == "https://coverartarchive.org/release/rel/55-250.jpg"
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(
        sa, "get_json", return_value=[{"recording_name": "Bare", "artist_name": "Other"}]
    ):
        assert sa.artist_picture(db, MagicMock(), "Other", "other-mbid") is None


def test_resolve_discovery_artist_deezer_then_itunes():
    discovery = MagicMock()
    discovery.search_artist.return_value = {"id": "deezer:artist:13", "image_url": "http://img"}
    assert sa.resolve_discovery_artist(discovery, "Seed Band") == {"id": "deezer:artist:13", "picture": "http://img"}

    discovery.search_artist.return_value = None
    discovery._search_itunes.return_value = [
        {"artist": "Other Act", "artist_discovery_id": "itunes:artist:1"},
        {"artist": "Seed Band", "artist_discovery_id": "itunes:artist:42"},
    ]
    assert sa.resolve_discovery_artist(discovery, "Seed Band") == {"id": "itunes:artist:42", "picture": None}

    discovery._search_itunes.return_value = []
    assert sa.resolve_discovery_artist(discovery, "Seed Band") is None


def test_artist_details_returns_related_artists(db):
    store = MbMetadataStore(db)
    client = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=store)
    payload = {
        "id": "band-1",
        "name": "The Band",
        "type": "Group",
        "relations": [
            {"type": "member of band", "direction": "backward", "ended": True, "artist": {"id": "p1", "name": "Pete"}},
            {"type": "member of band", "direction": "forward", "artist": {"id": "b2", "name": "Big Band"}},
            {"type": "subgroup", "direction": "forward", "artist": {"id": "s1", "name": "Sub"}},
            {"type": "collaboration", "artist": {"id": "c1", "name": "Collab"}},
            {"type": "is person", "artist": {"id": "al1", "name": "Alias"}},
            {"type": "member of band", "direction": "backward", "artist": {"id": "p1", "name": "Pete"}},
            {"type": "collaboration", "artist": {"name": "No Id"}},
            {"type": "producer", "artist": {"id": "x", "name": "Skip"}},
        ],
    }
    resp = MagicMock(status_code=200)
    resp.json.return_value = payload
    with patch.object(client._session, "get", return_value=resp):
        details = client.get_artist_details("band-1")
    assert details["related_artists"] == [
        {"mbid": "p1", "name": "Pete", "relation": "member"},
        {"mbid": "b2", "name": "Big Band", "relation": "band"},
        {"mbid": "s1", "name": "Sub", "relation": "subgroup"},
        {"mbid": "c1", "name": "Collab", "relation": "collaboration"},
        {"mbid": "al1", "name": "Alias", "relation": "alias"},
    ]
    row = db.conn.execute("SELECT payload_json FROM mb_metadata_cache WHERE cache_key = 'artist_details:v5:band-1'").fetchone()
    assert json.loads(row["payload_json"])["related_artists"][0]["mbid"] == "p1"


def test_similar_artists_single_cache_entry_sliced(db):
    rows = [{"artist_mbid": f"x{i}", "name": f"Art {i}", "score": 100 - i} for i in range(80)]
    calls = []

    def http(url, **kw):
        calls.append(url)
        return rows if "similar-artists" in url else []

    small = _run(db, mbid=SEED, http=http, limit=10)
    big = _run(db, mbid=SEED, http=http, limit=60)
    assert len(small) == 10 and len(big) == 60
    assert [a.name for a in big[:10]] == [a.name for a in small]
    assert len([c for c in calls if "similar-artists" in c]) == 1


def test_provider_failure_not_negative_cached(db):
    def http(url, **kw):
        raise ImportListError("boom")

    assert _run(db, mbid=SEED, http=http) == []
    hit, _payload = MbMetadataStore(db).get(f"similar_artists:v2:{SEED}")
    assert not hit


def test_clean_empty_is_negative_cached(db):
    assert _run(db, mbid=SEED, http=_lb([])) == []
    hit, payload = MbMetadataStore(db).get(f"similar_artists:v2:{SEED}")
    assert hit and payload == []


def test_audit_1_cache_only_never_touches_network(db):
    enricher = _enricher()
    with patch.object(sa, "get_shared_enricher", return_value=enricher), patch.object(
        sa, "get_json", side_effect=AssertionError("network")
    ):
        assert sa.similar_artists(db, MagicMock(), "Seed Band", mbid=SEED, cache_only=True) == []
    enricher.resolve_artist_mbid.assert_not_called()
    hit, _p = MbMetadataStore(db).get(f"similar_artists:v2:{SEED}")
    assert not hit  # a cache-only miss caches nothing
    # Once warm, cache_only returns the cached answer.
    _run(db, mbid=SEED, http=_lb([{"artist_mbid": "a", "name": "Alpha", "score": 5}]))
    with patch.object(sa, "get_shared_enricher", return_value=enricher), patch.object(
        sa, "get_json", side_effect=AssertionError("network")
    ):
        out = sa.similar_artists(db, MagicMock(), "Seed Band", mbid=SEED, cache_only=True)
    assert [a.name for a in out] == ["Alpha"]


def test_audit_3_top_tracks_failure_gets_short_negative_entry(db):
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(
        sa, "get_json", side_effect=ImportListError("limited", status=429)
    ):
        assert sa._cached_listenbrainz_top(db, SEED, 5) == []
    hit, payload = MbMetadataStore(db).get(f"lb_top_tracks:v1:{SEED}")
    assert hit and payload == []  # short entry so repeat views do not refetch
    row = db.conn.execute(
        "SELECT fetched_at, expires_at FROM mb_metadata_cache WHERE cache_key = ?", (f"lb_top_tracks:v1:{SEED}",)
    ).fetchone()
    from datetime import datetime

    ttl = (datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["fetched_at"])).total_seconds()
    assert 20 * 60 - 1 <= ttl <= 20 * 60 + 1


def test_top_tracks_failure_negative_cached(db):
    http = MagicMock(side_effect=ImportListError("down", status=429))
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(sa, "get_json", http):
        sa._cached_listenbrainz_top(db, SEED, 5)
        sa._cached_listenbrainz_top(db, SEED, 5)
    assert http.call_count == 1


def test_top_tracks_sends_token_header(db):
    db.upsert_user("u1", "alice", "a@x.io", is_admin=True)
    db.upsert_scrobble_config("u1", listenbrainz_token="tok-123")
    http = MagicMock(return_value=[])
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(sa, "get_json", http):
        sa._cached_listenbrainz_top(db, SEED, 5)
        sa._listenbrainz_similar(db, SEED)
    assert http.call_count == 2
    for call in http.call_args_list:
        assert call.kwargs["headers"] == {"Authorization": "Token tok-123"}


def test_401_falls_back_to_deezer_once(db, caplog):
    discovery = MagicMock()
    discovery.search_artist.return_value = {"id": "deezer:artist:13"}
    discovery.get_artist_top_tracks.return_value = [{"title": "Dz", "artist": "A", "album": "L"}]
    http = MagicMock(side_effect=ImportListError("provider returned HTTP 401", status=401))
    with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(sa, "get_json", http):
        with caplog.at_level("WARNING"):
            first = sa.artist_top_tracks(db, discovery, "A", mbid="m1", limit=3)
            second = sa.artist_top_tracks(db, discovery, "A", mbid="m2", limit=3)
            third = sa.artist_top_tracks(db, discovery, "B", mbid="m3", limit=3)
    assert first == second == third and first[0].title == "Dz"
    assert http.call_count == 1  # cool-down skips ListenBrainz after the first 401
    assert len([r for r in caplog.records if "pausing ListenBrainz" in r.getMessage()]) == 1


def test_audit_20_top_tracks_cache_shared_across_limits(db):
    rows = [{"recording_name": f"S{i}", "artist_name": "Seed Band"} for i in range(8)]
    with patch.object(sa, "get_json", return_value=rows) as http:
        assert len(sa._cached_listenbrainz_top(db, SEED, 1)) == 1
        assert len(sa._cached_listenbrainz_top(db, SEED, 5)) == 5
        assert len(sa._cached_listenbrainz_top(db, SEED, 10)) == 8
    assert http.call_count == 1


def _ttl(db, key):
    from datetime import datetime

    row = db.conn.execute(
        "SELECT fetched_at, expires_at FROM mb_metadata_cache WHERE cache_key = ?", (key,)
    ).fetchone()
    return (datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["fetched_at"])).total_seconds()


def test_cooldown_skip_not_cached_long(db):
    listenbrainz_auth.note_failure(429)
    related = [{"mbid": "rel-1", "name": "Related", "relation": "member"}]
    # empty result while LB is paused: never a negative entry
    assert _run(db, mbid=SEED, http=_lb([])) == []
    hit, _p = MbMetadataStore(db).get(f"similar_artists:v2:{SEED}")
    assert not hit
    # non-empty partial result: cached, but only for the degraded TTL
    enricher = _enricher(related=related)
    out = _run(db, mbid=SEED, http=_lb([]), enricher=enricher)
    assert [a.name for a in out] == ["Related"]
    assert _ttl(db, f"similar_artists:v2:{SEED}") <= sa.DEGRADED_TTL * 1.16


def test_top_tracks_transient_failure_not_cached(db):
    for exc in (ImportListError("boom"), ImportListError("bad gateway", status=502)):
        with patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(
            sa, "get_json", side_effect=exc
        ):
            assert sa._cached_listenbrainz_top(db, SEED, 5) == []
        hit, _p = MbMetadataStore(db).get(f"lb_top_tracks:v1:{SEED}")
        assert not hit


def test_top_tracks_invalid_json_cached_briefly(db, caplog):
    http = MagicMock(side_effect=ImportListError("provider returned invalid JSON"))
    with caplog.at_level("INFO"), patch.object(sa, "get_shared_enricher", return_value=_enricher()), patch.object(
        sa, "get_json", http
    ):
        assert sa._cached_listenbrainz_top(db, SEED, 5) == []
        assert sa._cached_listenbrainz_top(db, SEED, 5) == []
    assert http.call_count == 1  # second view served from the short negative entry
    assert not listenbrainz_auth.cooling_down()  # no global cool-down
    assert not [r for r in caplog.records if r.levelname == "WARNING" and "top tracks" in r.getMessage()]
    row = db.conn.execute(
        "SELECT fetched_at, expires_at FROM mb_metadata_cache WHERE cache_key = ?", (f"lb_top_tracks:v1:{SEED}",)
    ).fetchone()
    from datetime import datetime

    ttl = (datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["fetched_at"])).total_seconds()
    assert 20 * 60 - 1 <= ttl <= 20 * 60 + 1
