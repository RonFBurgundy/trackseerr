"""Genre fill from cached MusicBrainz details and the stored fame score."""

from pathlib import Path
from typing import Any, Iterator

import pytest

import trackseerr.artist_genre_fill as fill
from trackseerr.artist_fame import Fame
from trackseerr.storage import Database


class FakeEnricher:
    """``details`` are already cached (free); ``live`` answers a live lookup and is cached afterwards."""

    _store = None

    def __init__(self, details: dict[str, Any], live: dict[str, Any] | None = None) -> None:
        self.details = details
        self.live = live or {}
        self.live_calls: list[str] = []

    def _lookup(self, key: str) -> tuple[bool, Any]:
        assert key.startswith("artist_details:v5:")
        mbid = key.rsplit(":", 1)[-1]
        return (mbid in self.details, self.details.get(mbid))

    def get_artist_details(self, mbid: str, force: bool = False) -> Any:
        self.live_calls.append(mbid)
        found = self.live.get(mbid)
        self.details[mbid] = found
        return found


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "fill.db")
    yield database
    database.close()


def _artist(db: Database, aid: str, mbid: str | None, genres: str | None = None, owned: bool = True) -> None:
    db.upsert_library_artist({"id": aid, "name": aid, "mbid": mbid, "genres": genres})
    db.upsert_library_album({"id": f"al-{aid}", "artist_id": aid, "title": "A"})
    db.upsert_library_track({"id": f"t-{aid}", "album_id": f"al-{aid}", "artist_id": aid, "title": "T"})
    if owned:
        db.upsert_library_file(
            {"id": f"f-{aid}", "track_id": f"t-{aid}", "file_path": f"/m/{aid}.flac", "relative_path": f"{aid}.flac",
             "codec": "FLAC", "quality_name": "FLAC", "size_bytes": 1000}
        )


def _genres(db: Database, aid: str) -> Any:
    return db.conn.execute("SELECT genres FROM library_artists WHERE id = ?", (aid,)).fetchone()[0]


def test_genre_fill_uses_cached_mb_genres_for_empty_artists(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    many = ["rock", "pop", "jazz", "blues", "folk", "metal", "punk"]
    enricher = FakeEnricher({"m-empty": {"official_genres": many}, "m-keep": {"official_genres": ["jazz"]}})
    monkeypatch.setattr(fill, "get_shared_enricher", lambda _db: enricher)
    _artist(db, "empty", "m-empty")
    _artist(db, "keep", "m-keep", genres="Folk")
    assert fill.fill_artist_genres(db) == 1
    assert _genres(db, "empty") == "rock, pop, jazz, blues, folk"
    assert _genres(db, "keep") == "Folk"
    assert fill.fill_artist_genres(db) == 0  # safe to run twice


def test_genre_fill_skips_artists_without_files_or_mbid(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher({"m-nofile": {"official_genres": ["rock"]}, "m-miss": {}})
    monkeypatch.setattr(fill, "get_shared_enricher", lambda _db: enricher)
    _artist(db, "nofile", "m-nofile", owned=False)
    _artist(db, "nombid", None)
    _artist(db, "uncached", "m-other")  # not cached and the live lookup finds nothing
    assert fill.fill_artist_genres(db) == 0
    assert all(_genres(db, a) in (None, "") for a in ("nofile", "nombid", "uncached"))


def test_fame_fill_stores_score_0_to_100_and_leaves_unknown_null(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _artist(db, "star", "m-star")
    _artist(db, "nobody", "m-nobody")
    _artist(db, "unowned", "m-un", owned=False)
    seen: list[list[str]] = []

    def fake_fame(_db: Any, mbids: Any, **_kw: Any) -> dict[str, Fame]:
        seen.append(list(mbids))
        return {"m-star": Fame(1000, 40, 0.746)}

    monkeypatch.setattr(fill, "fame", fake_fame)
    assert fill.fill_artist_fame(db) == 1
    q = lambda a: db.conn.execute("SELECT fame FROM library_artists WHERE id = ?", (a,)).fetchone()[0]  # noqa: E731
    assert q("star") == 75 and q("nobody") is None and q("unowned") is None
    assert sorted(seen[0]) == ["m-nobody", "m-star"]


def test_fill_artist_genres_fetches_with_budget(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher(
        {"m-cached": {"official_genres": ["jazz"]}},
        live={f"m-{i}": {"official_genres": ["rock"]} for i in range(5)},
    )
    monkeypatch.setattr(fill, "get_shared_enricher", lambda _db: enricher)
    monkeypatch.setattr(fill, "GENRE_LOOKUP_BUDGET", 2)
    _artist(db, "cached", "m-cached")
    for i in range(5):
        _artist(db, f"live{i}", f"m-{i}")
    filled = fill.fill_artist_genres(db)
    assert len(enricher.live_calls) == 2  # live lookups capped; the cached artist cost nothing
    assert filled == 3 and _genres(db, "cached") == "jazz"
    assert fill.fill_artist_genres(db) == 2  # the second run continues with the next lookups
    assert len(enricher.live_calls) == 4


# ----------------------------------------------------------------------------------- rebuild task

def _rebuild(db: Database, monkeypatch: pytest.MonkeyPatch, enricher: FakeEnricher) -> Any:
    import trackseerr.artist_genre_rebuild as rebuild

    monkeypatch.setattr(rebuild, "get_shared_enricher", lambda _db: enricher)
    return rebuild


def _smart(db: Database, name: str, genres: list[str]) -> None:
    import json

    db.conn.execute(
        "INSERT INTO playlists (id, name, service, source_kind, source_ref) VALUES (?, ?, 'trackseerr', 'smart', ?)",
        (f"p-{name}", name, json.dumps({"filter": {"genres": genres}, "sort": "random", "limit": 10})),
    )
    db.conn.commit()


def test_rebuild_task_dry_run_reports_without_writing(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher(
        {
            "m-a": {"official_genres": ["rock", "pop"], "tag_genres": ["relic inn"]},
            "m-b": {"official_genres": ["jazz"]},
            "m-c": {"official_genres": [], "tag_genres": []},
        },
        live={"m-d": {"official_genres": ["folk"]}},
    )
    rebuild = _rebuild(db, monkeypatch, enricher)
    _artist(db, "a", "m-a", genres="rock, pop, relic inn, death by murder")
    _artist(db, "b", "m-b", genres="jazz")
    _artist(db, "c", "m-c", genres="blues")
    _artist(db, "d", "m-d")
    monkeypatch.setattr(rebuild, "GENRE_LOOKUP_BUDGET", 0)
    out = rebuild.run_rebuild(db, dry_run=True, budget=rebuild.FameBudget(0))
    assert out["dry_run"] is True
    assert (out["changed"], out["unchanged"], out["no_data"], out["not_looked_up"]) == (1, 1, 1, 1)
    assert out["examples"] == [{"artist": "a", "before": "rock, pop, relic inn, death by murder", "after": "rock, pop"}]
    assert "Dry run" in out["message"]
    assert _genres(db, "a") == "rock, pop, relic inn, death by murder" and _genres(db, "c") == "blues"
    assert enricher.live_calls == []


def test_rebuild_task_writes_and_is_idempotent(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    many = ["rock", "pop", "jazz", "blues", "folk", "metal"]
    enricher = FakeEnricher({"m-a": {"official_genres": many}, "m-c": {"official_genres": []}},
                            live={"m-d": {"official_genres": ["folk"]}})
    rebuild = _rebuild(db, monkeypatch, enricher)
    _artist(db, "a", "m-a", genres="rock, relic inn")
    _artist(db, "c", "m-c", genres="blues")
    _artist(db, "d", "m-d", genres="folk, decade")
    _artist(db, "nombid", None, genres="keepme")
    out = rebuild.run_rebuild(db)
    assert out["changed"] == 2 and out["no_data"] == 1 and out["dry_run"] is False
    assert _genres(db, "a") == "rock, pop, jazz, blues, folk"
    assert _genres(db, "d") == "folk" and _genres(db, "c") == "blues" and _genres(db, "nombid") == "keepme"
    again = rebuild.run_rebuild(db)
    assert again["changed"] == 0 and again["unchanged"] == 2
    assert _genres(db, "a") == "rock, pop, jazz, blues, folk"


def test_rebuild_dry_run_lists_affected_smart_collections(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher({"m-a": {"official_genres": ["rock"]}})
    rebuild = _rebuild(db, monkeypatch, enricher)
    _artist(db, "a", "m-a", genres="rock, relic inn")
    _smart(db, "Weird", ["relic inn"])
    _smart(db, "Rocky", ["Rock"])
    _smart(db, "Mixed", ["rock", "relic inn"])
    out = rebuild.run_rebuild(db, dry_run=True)
    assert sorted(out["collections"]) == ["Mixed", "Weird"]
    assert "Weird" in out["message"]
    real = rebuild.run_rebuild(db)
    assert sorted(real["collections"]) == ["Mixed", "Weird"]


def test_rebuild_task_is_registered_as_a_manual_task() -> None:
    from trackseerr import task_manager
    from trackseerr.api.routes.system import tasks

    spec = task_manager.TASKS["artist_genre_rebuild"]
    assert spec.name == "Rebuild artist genres" and spec.kind == task_manager.KIND_MANUAL
    assert "artist_genre_rebuild" in tasks.VALID_TASK_IDS and "artist_genre_rebuild" in tasks._MANUAL_RUNNABLE
    assert task_manager.WORKER_THREAD_TASKS["ManualArtistGenreRebuildTask"] == "artist_genre_rebuild"
