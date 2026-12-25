"""Discover search leads with MusicBrainz and blends Deezer/iTunes in only when MusicBrainz is weak."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import threading
import time

import pytest

from trackseerr import fallback_sources
from trackseerr.clients import discovery_mb_search as mbs
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.clients.mbid_enricher import MbidEnricherClient, fuzzy_field_query
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "s.db"))
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DEEZER_FALLBACK", raising=False)
    monkeypatch.delenv("ITUNES_FALLBACK", raising=False)
    fallback_sources.reset_cache()
    yield
    fallback_sources.reset_cache()


def _rg(rg_id: str, title: str, artist: str, score: int, artist_id: str = "a1") -> dict[str, Any]:
    return {
        "id": rg_id, "title": title, "score": score, "artist_credit": artist, "artist_ids": [artist_id],
        "first_release_date": "1997-05-21",
    }


def _art(mbid: str, name: str, score: int) -> dict[str, Any]:
    return {"id": mbid, "name": name, "score": score, "type": "Group", "disambiguation": ""}


def _deezer_album(title: str, artist: str) -> dict[str, Any]:
    return {
        "id": f"deezer:album:{title}", "item_type": "album", "title": title, "artist": artist, "album": title,
        "cover_url": None, "preview_url": None, "release_date": None, "status": "none",
    }


def _client(db: Database, enricher: MagicMock, deezer: list[dict[str, Any]] | None = None):
    client = DiscoveryClient(store=MbMetadataStore(db), db=db)
    client.session = MagicMock()
    provider = MagicMock(return_value=deezer or [])
    client._provider_search = provider  # type: ignore[method-assign]
    patcher = patch.object(mbs, "get_shared_enricher", return_value=enricher)
    patcher.start()
    return client, provider, patcher


def _enricher(artists: list | None = None, rgs: list | None = None, recs: list | None = None) -> MagicMock:
    enr = MagicMock()
    enr.search_artists.return_value = artists if artists is not None else []
    enr.search_release_groups_text.return_value = rgs if rgs is not None else []
    enr.search_recordings_text.return_value = recs if recs is not None else []
    return enr


def _rec(rec_id: str, title: str, artist: str, score: int, album: str = "Album", artist_id: str = "a1") -> dict[str, Any]:
    return {
        "id": rec_id, "title": title, "score": score, "length_ms": 200000, "artist_credit": artist,
        "artist_names": [artist], "artist_ids": [artist_id],
        "release_groups": [{"id": f"rg-{rec_id}", "title": album, "primary_type": "Album", "secondary_types": [],
                            "is_various": False}],
    }


def _deezer_track(title: str, artist: str) -> dict[str, Any]:
    return {
        "id": f"deezer:track:{title}", "item_type": "track", "title": title, "artist": artist, "album": "X",
        "cover_url": None, "preview_url": "http://p", "release_date": None, "status": "none",
    }


def test_mb_results_lead(db: Database) -> None:
    enr = _enricher(artists=[_art("m1", "Radiohead", 100), _art("m2", "Radio Head Tribute", 80), _art("m3", "R", 70)])
    client, provider, patcher = _client(db, enr, [_deezer_album("Radiohead", "Radiohead")])
    try:
        out = client.search("Radiohead", "artist", 10)
    finally:
        patcher.stop()
    assert out[0]["id"] == "musicbrainz:artist:m1"
    assert out[0]["item_type"] == "artist"
    assert {i["id"] for i in out} == {"musicbrainz:artist:m1", "musicbrainz:artist:m2", "musicbrainz:artist:m3"}


def test_fuzzy_query_built_for_long_terms() -> None:
    clause = fuzzy_field_query("artist", 'Radiohead OK "x"')
    assert 'artist:"Radiohead OK  x"^3' in clause or 'artist:"Radiohead OK x"' in clause.replace("  ", " ")
    assert "Radiohead~" in clause
    assert "OK AND" in clause or "AND OK" in clause  # short terms stay exact
    assert "OK~" not in clause
    assert fuzzy_field_query("artist", '"" \\ /') == ""


def test_album_query_split_artist_title(db: Database) -> None:
    enr = MagicMock()

    def artists(q: str, limit: int = 10):
        return [_art("a1", "Radiohead", 100)] if q == "Radiohead" else [_art("zz", "Nope", 40)]

    def rgs(title: str, artist: str | None = None, limit: int = 10, any_field: bool = False):
        if artist == "Radiohead" and title == "OK Computer":
            return [_rg("r1", "OK Computer", "Radiohead", 100)]
        return []

    enr.search_artists.side_effect = artists
    enr.search_release_groups_text.side_effect = rgs
    client, _provider, patcher = _client(db, enr)
    try:
        out = client.search("Radiohead OK Computer", "album", 5)
    finally:
        patcher.stop()
    assert out[0]["id"] == "musicbrainz:release-group:r1"
    assert out[0]["cover_url"].endswith("/release-group/r1/front-250")
    assert out[0]["artist_discovery_id"] == "musicbrainz:artist:a1"


def test_blend_when_mb_weak(db: Database) -> None:
    enr = _enricher(rgs=[_rg("r1", "Kid A", "Radiohead", 60)])
    client, provider, patcher = _client(db, enr, [_deezer_album("Amnesiac", "Radiohead")])
    try:
        out = client.search("kid a", "album", 10)
    finally:
        patcher.stop()
    provider.assert_called_once()
    assert {i["id"] for i in out} == {"musicbrainz:release-group:r1", "deezer:album:Amnesiac"}


def test_no_blend_when_mb_strong(db: Database) -> None:
    rgs = [_rg(f"r{i}", f"Album {i}", "Band", 95) for i in range(4)]
    client, provider, patcher = _client(db, _enricher(rgs=rgs), [_deezer_album("X", "Y")])
    try:
        out = client.search("album", "album", 10)
    finally:
        patcher.stop()
    assert len(out) == 4  # strong and 3+ results: the Deezer card is not blended in
    assert all(i["id"].startswith("musicbrainz:") for i in out)


def test_fallbacks_off_mb_only(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEZER_FALLBACK", "0")
    monkeypatch.setenv("ITUNES_FALLBACK", "0")
    fallback_sources.reset_cache()
    enr = _enricher(rgs=[_rg("r1", "Kid A", "Radiohead", 60)])
    client = DiscoveryClient(store=MbMetadataStore(db), db=db)
    client.session = MagicMock()
    with patch.object(mbs, "get_shared_enricher", return_value=enr), patch(
        "trackseerr.clients.discovery.requests.get"
    ) as net:
        out = client.search("kid a", "album", 10)
    client.session.get.assert_not_called()
    net.assert_not_called()
    assert [i["id"] for i in out] == ["musicbrainz:release-group:r1"]


def test_dedupe_prefers_mb_card(db: Database) -> None:
    enr = _enricher(rgs=[_rg("r1", "OK Computer", "Radiohead", 70)])
    client, _provider, patcher = _client(db, enr, [_deezer_album("OK Computer", "Radiohead")])
    try:
        out = client.search("OK Computer", "album", 10)
    finally:
        patcher.stop()
    assert [i["id"] for i in out] == ["musicbrainz:release-group:r1"]


def test_mb_unavailable_falls_back_to_providers(db: Database) -> None:
    enr = MagicMock()
    enr.search_artists.return_value = None
    client, provider, patcher = _client(db, enr, [_deezer_album("A", "B")])
    try:
        out = client.search("a", "artist", 5)
    finally:
        patcher.stop()
    provider.assert_called_once()
    assert out and out[0]["id"] == "deezer:album:A"


def test_enricher_search_artists_parses_and_caches() -> None:
    enr = MbidEnricherClient(base_url="http://mb.test", timeout=1.0)
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"artists": [{"id": "m1", "name": "Radiohead", "score": 100}, {"name": "no id"}]}
    with patch.object(enr, "_request", return_value=resp) as req:
        first = enr.search_artists("Radiohed")
        second = enr.search_artists("radiohed")
    assert first == second == [{"id": "m1", "name": "Radiohead", "score": 100, "type": None, "disambiguation": ""}]
    assert req.call_count == 1
    assert "Radiohed~" in req.call_args.kwargs["params"]["query"]


def _slow(gate: threading.Event, result: list[dict[str, Any]], calls: list[str]):
    def run(query: str, limit: int = 10):
        calls.append(query)
        gate.wait(5)
        return result

    return run


def test_search_returns_fallback_when_mb_slow(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mbs, "MB_BUDGET_WITH_FALLBACK", 0.2)
    gate, calls = threading.Event(), []
    enr = MagicMock()
    enr.search_artists.side_effect = _slow(gate, [_art("m1", "Radiohead", 100)], calls)
    client, _provider, patcher = _client(db, enr, [_deezer_album("Radiohead", "Radiohead")])
    try:
        started = time.monotonic()
        out = client.search("Radiohead", "artist", 5)
        elapsed = time.monotonic() - started
    finally:
        gate.set()
        patcher.stop()
    assert elapsed < 2.0
    assert [i["id"] for i in out] == ["deezer:album:Radiohead"]
    assert client._get_cached("search:Radiohead:artist:5") is None  # a partial answer is never cached


def test_mb_result_cached_for_next_search(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mbs, "MB_BUDGET_WITH_FALLBACK", 0.2)
    gate = threading.Event()
    enr = MbidEnricherClient(base_url="http://mb.test", timeout=1.0, store=MbMetadataStore(db))
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"artists": [{"id": "m1", "name": "Radiohead", "score": 100}]}
    calls: list[str] = []

    def request(url: str, params: dict | None = None, **_kw: Any):
        calls.append(url)
        gate.wait(5)
        return resp

    client, _provider, patcher = _client(db, enr, [_deezer_album("Radiohead", "Radiohead")])
    try:
        with patch.object(enr, "_request", side_effect=request):
            first = client.search("Radiohead", "artist", 3)
            assert first[0]["id"].startswith("deezer:")
            gate.set()
            for _ in range(100):
                if not client._mb_inflight:
                    break
                time.sleep(0.05)
            second = client.search("Radiohead", "artist", 3)
    finally:
        gate.set()
        patcher.stop()
    assert second[0]["id"] == "musicbrainz:artist:m1"
    assert len(calls) == 1  # the background run filled the cache; the second search did no new request


def test_single_flight_per_query(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mbs, "MB_BUDGET_WITH_FALLBACK", 0.3)
    gate, calls = threading.Event(), []
    enr = MagicMock()
    enr.search_artists.side_effect = _slow(gate, [_art("m1", "Radiohead", 100)], calls)
    client, _provider, patcher = _client(db, enr, [])
    try:
        threads = [threading.Thread(target=client.search, args=("Radiohead", "artist", 5)) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
    finally:
        gate.set()
        patcher.stop()
    assert len(calls) == 1


def test_mb_only_waits_longer(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEZER_FALLBACK", "0")
    monkeypatch.setenv("ITUNES_FALLBACK", "0")
    fallback_sources.reset_cache()
    monkeypatch.setattr(mbs, "MB_BUDGET_WITH_FALLBACK", 0.05)
    monkeypatch.setattr(mbs, "MB_BUDGET_MB_ONLY", 3.0)

    def slow(query: str, limit: int = 10):
        time.sleep(0.4)
        return [_art("m1", "Radiohead", 100)]

    enr = MagicMock()
    enr.search_artists.side_effect = slow
    client = DiscoveryClient(store=MbMetadataStore(db), db=db)
    with patch.object(mbs, "get_shared_enricher", return_value=enr):
        out = client.search("Radiohead", "artist", 5)
    assert [i["id"] for i in out] == ["musicbrainz:artist:m1"]


def test_track_mb_results_lead(db: Database) -> None:
    recs = [_rec("t1", "Creep", "Radiohead", 100, "Pablo Honey"), _rec("t2", "Creeping", "Other", 90),
            _rec("t3", "Creep (live)", "Radiohead", 88)]
    client, provider, patcher = _client(db, _enricher(recs=recs), [_deezer_track("Creep", "Radiohead")])
    try:
        out = client.search("Creep", "track", 10)
    finally:
        patcher.stop()
    assert out[0]["id"] == "musicbrainz:recording:t1"
    assert out[0]["item_type"] == "track"
    assert out[0]["album"] == "Pablo Honey"
    assert out[0]["cover_url"].endswith("/release-group/rg-t1/front-250")
    assert out[0]["album_discovery_id"] == "musicbrainz:release-group:rg-t1"
    assert out[0]["artist_discovery_id"] == "musicbrainz:artist:a1"
    assert not any(i["id"].startswith("deezer:") for i in out)  # strong MusicBrainz answer: no blend


def test_track_artist_title_split(db: Database) -> None:
    enr = MagicMock()
    enr.search_artists.side_effect = lambda q, limit=10: [_art("a1", "Radiohead", 100)] if q == "Radiohead" else []
    calls: list[tuple[str, str | None]] = []

    def recs(query: str, artist: str | None = None, limit: int = 10):
        calls.append((query, artist))
        return [_rec("t1", "Creep", "Radiohead", 100)] if (query, artist) == ("Creep", "Radiohead") else []

    enr.search_recordings_text.side_effect = recs
    client, _provider, patcher = _client(db, enr)
    try:
        out = client.search("Radiohead Creep", "track", 5)
    finally:
        patcher.stop()
    assert out[0]["id"] == "musicbrainz:recording:t1"
    assert calls == [("Creep", "Radiohead")]  # the >= 90 split hit means the plain query never ran


def test_track_plain_query_when_split_misses(db: Database) -> None:
    enr = MagicMock()
    enr.search_artists.return_value = []
    enr.search_recordings_text.return_value = [_rec("t1", "Yesterday", "The Beatles", 95)]
    client, _provider, patcher = _client(db, enr)
    try:
        out = client.search("Yesterday", "track", 5)
    finally:
        patcher.stop()
    enr.search_recordings_text.assert_called_once_with("Yesterday", None, 25)
    assert out[0]["id"] == "musicbrainz:recording:t1"


def test_track_blend_when_weak(db: Database) -> None:
    enr = _enricher(recs=[_rec("t1", "Kid A", "Radiohead", 60)])
    client, provider, patcher = _client(db, enr, [_deezer_track("Everything In Its Right Place", "Radiohead")])
    try:
        out = client.search("kid a", "track", 10)
    finally:
        patcher.stop()
    provider.assert_called_once()
    assert {i["id"] for i in out} == {"musicbrainz:recording:t1", "deezer:track:Everything In Its Right Place"}


def test_track_fallback_when_slow(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mbs, "MB_BUDGET_WITH_FALLBACK", 0.2)
    gate = threading.Event()
    enr = MagicMock()
    enr.search_artists.return_value = []

    def slow(query: str, artist: str | None = None, limit: int = 10):
        gate.wait(5)
        return [_rec("t1", "Creep", "Radiohead", 100)]

    enr.search_recordings_text.side_effect = slow
    client, _provider, patcher = _client(db, enr, [_deezer_track("Creep", "Radiohead")])
    try:
        started = time.monotonic()
        out = client.search("Creep", "track", 5)
        elapsed = time.monotonic() - started
    finally:
        gate.set()
        patcher.stop()
    assert elapsed < 2.0
    assert [i["id"] for i in out] == ["deezer:track:Creep"]
    assert client._get_cached("search:Creep:track:5") is None  # a fallback answer is never cached


def test_type_all_tracks_from_mb(db: Database) -> None:
    rgs = [_rg(f"r{i}", f"Creep Album {i}", "Band", 95) for i in range(3)]
    recs = [_rec(f"t{i}", f"Creep {i}", "Radiohead", 95) for i in range(3)]
    client, _provider, patcher = _client(
        db, _enricher(rgs=rgs, recs=recs), [_deezer_track("Creep", "Radiohead"), _deezer_album("Creep", "Radiohead")]
    )
    try:
        out = client.search("Creep", "all", 10)
    finally:
        patcher.stop()
    ids = {i["id"] for i in out}
    assert {f"musicbrainz:recording:t{i}" for i in range(3)} <= ids
    assert {f"musicbrainz:release-group:r{i}" for i in range(3)} <= ids
    assert not any(i.startswith("deezer:") for i in ids)  # both halves strong: nothing blended


def test_enricher_search_recordings_text_parses_and_caches() -> None:
    enr = MbidEnricherClient(base_url="http://mb.test", timeout=1.0)
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"recordings": [{
        "id": "t1", "title": "Creep", "score": 100, "length": 238000,
        "artist-credit": [{"name": "Radiohead", "artist": {"id": "a1", "name": "Radiohead"}}],
        "releases": [{"release-group": {"id": "rg1", "title": "Pablo Honey", "primary-type": "Album"}}],
    }, {"title": "no id"}]}
    with patch.object(enr, "_request", return_value=resp) as req:
        first = enr.search_recordings_text("Crep", "Radiohead", 5)
        second = enr.search_recordings_text("crep", "radiohead", 5)
    assert first == second and len(first) == 1
    assert first[0]["id"] == "t1" and first[0]["length_ms"] == 238000 and first[0]["artist_ids"] == ["a1"]
    assert first[0]["release_groups"][0]["id"] == "rg1"
    assert req.call_count == 1
    query = req.call_args.kwargs["params"]["query"]
    assert "Crep~" in query and 'artist:"Radiohead"' in query
