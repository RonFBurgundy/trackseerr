"""Fallback genre sources: album genres, file tags and Last.fm for artists MusicBrainz gives no genres."""

from pathlib import Path
from typing import Any, Iterator

import pytest

import trackseerr.artist_genre_fill as fill
import trackseerr.artist_genre_rebuild as rebuild
import trackseerr.genre_sources as gs
from trackseerr.artist_fame import FameBudget
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.storage import Database


class FakeEnricher:
    """Caches nothing; records live calls. ``details`` answers artist details, ``rg`` album genres."""

    _store = None

    def __init__(self, rg: Any = None, details: Any = None) -> None:
        self.rg = rg or {}
        self.details = details or {}
        self.cache: dict[str, Any] = {}
        self.rg_calls: list[str] = []

    def _lookup(self, key: str) -> tuple[bool, Any]:
        return (key in self.cache, self.cache.get(key))

    def _remember(self, key: str, kind: str, data: Any, ttl: Any = None) -> None:
        self.cache[key] = data

    def get_artist_details(self, mbid: str, force: bool = False) -> Any:
        self.cache[f"artist_details:v5:{mbid}"] = self.details.get(mbid)
        return self.details.get(mbid)

    def get_artist_release_group_genres(self, mbid: str, force: bool = False) -> Any:
        self.rg_calls.append(mbid)
        return self.rg.get(mbid, [])


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "gs.db")
    yield database
    database.close()


def _artist(db: Database, aid: str, mbid: str | None = None, genres: str = "", files: int = 1) -> None:
    db.upsert_library_artist({"id": aid, "name": aid, "mbid": mbid, "genres": genres})
    db.upsert_library_album({"id": f"al-{aid}", "artist_id": aid, "title": "A"})
    for i in range(files):
        db.upsert_library_track({"id": f"t-{aid}-{i}", "album_id": f"al-{aid}", "artist_id": aid, "title": f"T{i}"})
        db.upsert_library_file(
            {"id": f"f-{aid}-{i}", "track_id": f"t-{aid}-{i}", "file_path": f"/m/{aid}-{i}.flac",
             "relative_path": f"{aid}-{i}.flac", "codec": "FLAC", "quality_name": "FLAC", "size_bytes": 1000}
        )


def _genres(db: Database, aid: str) -> Any:
    return db.conn.execute("SELECT genres FROM library_artists WHERE id = ?", (aid,)).fetchone()[0]


class _Resp:
    status_code = 200

    def __init__(self, body: Any) -> None:
        self._body = body

    def json(self) -> Any:
        return self._body


def test_album_genres_summed_by_votes_top_five() -> None:
    groups = [
        {"genres": [{"name": "house", "count": 3}, {"name": "deep house", "count": 1}, {"name": "ambient", "count": 1}]},
        {"genres": [{"name": "house", "count": 2}, {"name": "techno", "count": 4}, {"name": "idm", "count": 1}]},
        {"genres": [{"name": "acid", "count": 1}, {"name": "dub", "count": 1}]},
        {"genres": []},
    ]
    client = MbidEnricherClient()
    seen: list[tuple[str, Any]] = []

    def fake_request(url: str, params: Any = None, max_retries: int = 1) -> _Resp:
        seen.append((url, params))
        return _Resp({"release-groups": groups})

    client._request = fake_request  # type: ignore[method-assign]
    rows = client.get_artist_release_group_genres("ABC")
    assert rows is not None
    assert rows[0] == {"name": "house", "count": 5}
    assert [r["name"] for r in rows] == ["house", "techno", "acid", "ambient", "deep house", "dub", "idm"]
    assert seen[0][1]["inc"] == "genres" and seen[0][1]["limit"] == 100
    assert client.get_artist_release_group_genres("ABC") == rows and len(seen) == 1  # cached
    enricher = FakeEnricher(rg={"m": rows})
    assert gs.album_genres(None, "m", FameBudget(5), enricher) == ["house", "techno", "acid", "ambient", "deep house"]


def test_file_tag_genres_split_filtered_ranked(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _artist(db, "x", files=4)
    tags = {
        "/m/x-0.flac": "House; Deep House",
        "/m/x-1.flac": "house/ambient",
        "/m/x-2.flac": "Zorblax Junk\x00house, techno",
        "/m/x-3.flac": None,
    }

    def fake_inspect(path: str) -> dict[str, Any]:
        if path == "/m/x-3.flac":
            raise ValueError("corrupt")
        return {"genre": tags[path]}

    monkeypatch.setattr(gs, "inspect_audio_file", fake_inspect)
    found = gs.file_tag_genres(db, "x")
    assert found[0].lower() == "house"
    assert set(found) <= {"house", "deep house", "ambient", "techno"}
    assert not any("zorblax" in g.lower() for g in found)
    assert len(found) <= 5


def test_lastfm_toptags_filtered_and_skipped_without_key(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_get_json(url: str, *, params: Any = None, **_kw: Any) -> Any:
        calls.append(params)
        return {"toptags": {"tag": [
            {"name": "seen live", "count": 100}, {"name": "techno", "count": 80}, {"name": "house", "count": 90},
        ]}}

    monkeypatch.setattr(gs, "get_json", fake_get_json)
    enricher = FakeEnricher()
    monkeypatch.setattr(gs, "lastfm_key", lambda _db: "")
    assert gs.lastfm_genres(db, "m", "Name", FameBudget(5), enricher) == [] and calls == []
    monkeypatch.setattr(gs, "lastfm_key", lambda _db: "KEY")
    budget = FameBudget(5)
    assert gs.lastfm_genres(db, "m", "Name", budget, enricher) == ["house", "techno"]
    assert calls[0]["mbid"] == "m" and budget.remaining == 4
    assert gs.lastfm_genres(db, "m", "Name", budget, enricher) == ["house", "techno"]  # cached: no call, no cost
    assert len(calls) == 1 and budget.remaining == 4
    assert gs.lastfm_genres(db, "", "Solo", budget, enricher) == ["house", "techno"]
    assert calls[1]["artist"] == "Solo"
    assert gs.lastfm_genres(db, "m2", "N", FameBudget(0), FakeEnricher()) == []  # budget spent


def test_fallback_order_stops_at_first_source_with_genres(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(gs, "album_genres", lambda *a, **k: order.append("albums") or [])
    monkeypatch.setattr(gs, "file_tag_genres", lambda *a, **k: order.append("files") or ["jazz"])
    monkeypatch.setattr(gs, "lastfm_genres", lambda *a, **k: order.append("lastfm") or ["rock"])
    artist = {"id": "x", "name": "X", "mbid": "m"}
    assert gs.fallback_genres_with_source(db, artist, FameBudget(3), FakeEnricher()) == (["jazz"], "files")
    assert order == ["albums", "files"]
    monkeypatch.setattr(gs, "file_tag_genres", lambda *a, **k: [])
    assert gs.fallback_genres(db, artist, FameBudget(3), FakeEnricher()) == ["rock"]
    monkeypatch.setattr(gs, "lastfm_genres", lambda *a, **k: [])
    assert gs.fallback_genres_with_source(db, artist, FameBudget(3), FakeEnricher()) == ([], None)


def test_fill_uses_fallback_for_empty_artists_and_counts_sources(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher(
        rg={"m-alb": [{"name": "house", "count": 3}]}, details={"m-mb": {"official_genres": ["jazz"]}}
    )
    monkeypatch.setattr(fill, "get_shared_enricher", lambda _db: enricher)
    monkeypatch.setattr(gs, "file_tag_genres", lambda _db, aid: ["techno"] if aid == "files" else [])
    monkeypatch.setattr(gs, "lastfm_genres", lambda _db, mbid, name, budget, enricher=None: ["rock"] if name == "fm" else [])
    _artist(db, "mb", "m-mb")
    _artist(db, "alb", "m-alb")
    _artist(db, "files", "m-files")
    _artist(db, "fm")  # no MBID: Last.fm by name
    _artist(db, "none", "m-none")
    _artist(db, "keep", "m-k", genres="Folk")
    counts = fill.fill_artist_genres_detailed(db)
    assert counts == {"filled": 4, "from_albums": 1, "from_files": 1, "from_lastfm": 1}
    assert [_genres(db, a) for a in ("mb", "alb", "files", "fm")] == ["jazz", "house", "techno", "rock"]
    assert _genres(db, "none") in (None, "") and _genres(db, "keep") == "Folk"
    assert fill.fill_artist_genres(db) == 0  # safe to run twice


def test_rebuild_dry_run_shows_fallback_source_in_examples(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher(rg={"m-alb": [{"name": "house", "count": 3}, {"name": "deep house", "count": 1}]})
    enricher.cache["artist_details:v5:m-alb"] = {"official_genres": []}
    monkeypatch.setattr(rebuild, "get_shared_enricher", lambda _db: enricher)
    monkeypatch.setattr(gs, "file_tag_genres", lambda *a, **k: [])
    monkeypatch.setattr(gs, "lastfm_genres", lambda *a, **k: [])
    _artist(db, "alb", "m-alb")
    result = rebuild.run_rebuild(db, dry_run=True)
    assert result["from_albums"] == 1 and result["changed"] == 1
    assert result["examples"][0]["after"] == "house, deep house (from albums)"
    assert "from album genres" in result["message"]
    assert _genres(db, "alb") in (None, "")  # dry run writes nothing
    real = rebuild.run_rebuild(db)
    assert _genres(db, "alb") == "house, deep house" and real["from_albums"] == 1


def test_file_tag_genres_stored_lower_case_canonical(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _artist(db, "files", "m-files")
    monkeypatch.setattr(gs, "_sample_files", lambda _db, _aid: ["/tmp/f1.flac"])
    monkeypatch.setattr(gs, "inspect_audio_file", lambda _p: {"genre": "Deep House; House; Hip-Hop"})
    assert set(gs.file_tag_genres(db, "files")) == {"deep house", "house", "hip hop"}
