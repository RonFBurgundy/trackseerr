"""Genre fill from cached MusicBrainz details and the stored fame score."""

from pathlib import Path
from typing import Any, Iterator

import pytest

import trackseerr.artist_genre_fill as fill
from trackseerr.artist_fame import Fame
from trackseerr.storage import Database
from tests.test_library_api import (  # noqa: F401  (fixtures + helpers shared with the library API suite)
    _auth_headers,
    app_and_client,
    seeded_users,
    test_config,
    test_db,
)


class FakeEnricher:
    """``details`` are already cached (free); ``live`` answers a live lookup and is cached afterwards."""

    _store = None

    def __init__(self, details: dict[str, Any], live: dict[str, Any] | None = None) -> None:
        self.details = details
        self.live = live or {}
        self.live_calls: list[str] = []

    def get_artist_release_group_genres(self, mbid: str, force: bool = False) -> Any:
        return []

    def _lookup(self, key: str) -> tuple[bool, Any]:
        if not key.startswith("artist_details:v5:"):
            return False, None  # fallback-source caches (album genres, Last.fm): nothing cached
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
    _artist(db, "c", "m-c", genres="sillyname")
    _artist(db, "d", "m-d")
    monkeypatch.setattr(rebuild, "REBUILD_LOOKUP_BUDGET", 0)
    out = rebuild.run_rebuild(db, dry_run=True, budget=rebuild.FameBudget(0))
    assert out["dry_run"] is True
    assert (out["changed"], out["unchanged"], out["no_data"], out["not_looked_up"]) == (1, 1, 1, 1)
    assert out["examples"] == [{"artist": "a", "before": "rock, pop, relic inn, death by murder", "after": "rock, pop"}]
    assert "Dry run" in out["message"]
    assert _genres(db, "a") == "rock, pop, relic inn, death by murder" and _genres(db, "c") == "sillyname"
    assert enricher.live_calls == []


def test_rebuild_task_writes_and_is_idempotent(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    many = ["rock", "pop", "jazz", "blues", "folk", "metal"]
    enricher = FakeEnricher({"m-a": {"official_genres": many}, "m-c": {"official_genres": []}},
                            live={"m-d": {"official_genres": ["folk"]}})
    rebuild = _rebuild(db, monkeypatch, enricher)
    _artist(db, "a", "m-a", genres="rock, relic inn")
    _artist(db, "c", "m-c", genres="sillyname")
    _artist(db, "d", "m-d", genres="folk, decade")
    _artist(db, "nombid", None, genres="keepme")
    out = rebuild.run_rebuild(db)
    assert out["changed"] == 2 and out["no_data"] == 2 and out["dry_run"] is False  # c + unlinked nombid
    assert _genres(db, "a") == "rock, pop, jazz, blues, folk"
    assert _genres(db, "d") == "folk" and _genres(db, "c") == "sillyname" and _genres(db, "nombid") == "keepme"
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


def test_rebuild_cleans_artists_without_mb_genres(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher({"m-a": {"official_genres": [], "tag_genres": []}, "m-b": {}, "m-c": {}})
    rebuild = _rebuild(db, monkeypatch, enricher)
    _artist(db, "a", "m-a", genres="dance-punk, alternative rock, rock, rock and indie, sillyname, warp")
    _artist(db, "b", "m-b", genres="sillyname, warp")
    _artist(db, "c", "m-c", genres="rock, jazz")
    dry = rebuild.run_rebuild(db, dry_run=True)
    assert (dry["changed"], dry["unchanged"], dry["no_data"]) == (1, 1, 1)
    assert dry["examples"] == [{
        "artist": "a", "before": "dance-punk, alternative rock, rock, rock and indie, sillyname, warp",
        "after": "dance-punk, alternative rock, rock",
    }]
    assert _genres(db, "a").endswith("warp")
    out = rebuild.run_rebuild(db)
    assert (out["changed"], out["unchanged"], out["no_data"]) == (1, 1, 1)
    assert _genres(db, "a") == "dance-punk, alternative rock, rock"
    assert _genres(db, "b") == "sillyname, warp" and _genres(db, "c") == "rock, jazz"
    again = rebuild.run_rebuild(db)
    assert again["changed"] == 0 and again["unchanged"] == 2


def test_rebuild_cleans_unlinked_artists_without_lookups(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher({})
    rebuild = _rebuild(db, monkeypatch, enricher)
    _artist(db, "bang", None, genres="dance-punk, alternative rock, rock, rock and indie, sillyname, warp")
    _artist(db, "junk", "", genres="sillyname, warp")
    _artist(db, "clean", None, genres="rock, jazz")
    dry = rebuild.run_rebuild(db, dry_run=True, budget=rebuild.FameBudget(0))
    assert (dry["changed"], dry["unchanged"], dry["no_data"], dry["not_looked_up"]) == (1, 1, 1, 0)
    assert dry["examples"][0]["artist"] == "bang" and dry["examples"][0]["after"] == "dance-punk, alternative rock, rock"
    assert _genres(db, "bang").endswith("warp")
    out = rebuild.run_rebuild(db)
    assert (out["changed"], out["unchanged"], out["no_data"]) == (1, 1, 1)
    assert _genres(db, "bang") == "dance-punk, alternative rock, rock"
    assert _genres(db, "junk") == "sillyname, warp" and _genres(db, "clean") == "rock, jazz"
    assert enricher.live_calls == []


def test_rebuild_task_is_registered_as_a_manual_task() -> None:
    from trackseerr import task_manager
    from trackseerr.api.routes.system import tasks

    spec = task_manager.TASKS["artist_genre_rebuild"]
    assert spec.name == "Rebuild artist genres" and spec.kind == task_manager.KIND_MANUAL
    assert "artist_genre_rebuild" in tasks.VALID_TASK_IDS and "artist_genre_rebuild" in tasks._MANUAL_RUNNABLE
    assert task_manager.WORKER_THREAD_TASKS["ManualArtistGenreRebuildTask"] == "artist_genre_rebuild"


# ------------------------------------------------------------------------------- dry run from the Tasks page

@pytest.fixture(autouse=True)
def _fresh_rebuild_status() -> Iterator[None]:
    import trackseerr.artist_genre_rebuild as rebuild_mod

    rebuild_mod._last_run.clear()
    yield
    rebuild_mod._last_run.clear()


def _wait_idle(rebuild: Any) -> None:
    import time

    for _ in range(200):
        if not rebuild.get_status()["running"]:
            return
        time.sleep(0.02)
    raise AssertionError("genre rebuild did not finish")


def test_tasks_list_marks_dry_run_support(app_and_client: Any, test_db: Database, test_config: Any, seeded_users: Any) -> None:
    from trackseerr import task_manager
    from trackseerr.api.routes.system import tasks

    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    listed = {t["id"]: t for t in client.get("/api/system/tasks", headers=h).json()}
    assert listed["discovery_relink"]["supports_dry_run"] is True
    assert listed["artist_genre_rebuild"]["supports_dry_run"] is True
    assert listed["filesystem_scan"]["supports_dry_run"] is False
    assert listed["artist_genre_rebuild"]["last_result"] is None and listed["filesystem_scan"]["last_result"] is None
    assert {i for i, spec in task_manager.TASKS.items() if spec.supports_dry_run} == set(tasks._DRY_RUN_RESULTS)


def test_run_endpoint_dry_run_reaches_genre_rebuild_without_writing(
    app_and_client: Any, test_db: Database, test_config: Any, seeded_users: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    enricher = FakeEnricher({"m-a": {"official_genres": ["rock", "pop"]}})
    rebuild = _rebuild(test_db, monkeypatch, enricher)
    _artist(test_db, "a", "m-a", genres="rock, pop, relic inn")
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    assert client.post("/api/system/tasks/artist_genre_rebuild/run?dry_run=true", headers=h).status_code == 200
    _wait_idle(rebuild)
    assert _genres(test_db, "a") == "rock, pop, relic inn"
    item = {t["id"]: t for t in client.get("/api/system/tasks", headers=h).json()}["artist_genre_rebuild"]
    result = item["last_result"]
    assert result["dry_run"] is True and result["changed"] == 1 and result["has_collections"] is True
    assert result["examples"] == [{"name": "a", "before": "rock, pop, relic inn", "after": "rock, pop"}]


def test_genre_rebuild_last_result_kept_after_dry_run(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher({"m-a": {"official_genres": ["rock", "pop"]}})
    rebuild = _rebuild(db, monkeypatch, enricher)
    _artist(db, "a", "m-a", genres="rock, relic inn")
    assert rebuild.last_result() is None
    rebuild._run_locked(db, True)
    kept = rebuild.last_result()
    assert kept is not None and kept["dry_run"] is True and kept["changed"] == 1 and kept["finished_at"]
    assert _genres(db, "a") == "rock, relic inn"
    rebuild._run_locked(db, False)
    real = rebuild.last_result()
    assert real is not None and real["dry_run"] is False and real["changed"] == 1
    assert _genres(db, "a") == "rock, pop"
    assert rebuild.REBUILD_LOOKUP_BUDGET == 2500 and fill.GENRE_LOOKUP_BUDGET == 300


def test_rebuild_skips_various_artists(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID

    enricher = FakeEnricher({VARIOUS_ARTISTS_MBID: {"official_genres": ["pop", "jazz"]}})
    rebuild = _rebuild(db, monkeypatch, enricher)
    _artist(db, "va_mbid", VARIOUS_ARTISTS_MBID, genres="keep me")
    _artist(db, "va_unlinked", "", genres="")
    with db._lock:
        db.conn.execute("UPDATE library_artists SET name = 'Various Artists', clean_name = 'various artists' WHERE id = 'va_unlinked'")
        db.conn.commit()
    result = rebuild.run_rebuild(db)
    assert result["unchanged"] == 2
    assert result["changed"] == 0
    assert result["examples"] == []
    assert _genres(db, "va_mbid") == "keep me"
    assert _genres(db, "va_unlinked") == ""
    assert enricher.live_calls == []


def test_fill_skips_special_purpose_artists(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID

    enricher = FakeEnricher({}, live={
        VARIOUS_ARTISTS_MBID: {"official_genres": ["pop"]},
        "125ec42a-7229-4250-afc5-e057484327fe": {"official_genres": ["rock"]},
        "m-real": {"official_genres": ["jazz"]},
    })
    monkeypatch.setattr(fill, "get_shared_enricher", lambda _db: enricher)
    _artist(db, "va", VARIOUS_ARTISTS_MBID)
    _artist(db, "unk", "125ec42a-7229-4250-afc5-e057484327fe")
    _artist(db, "real", "m-real")
    counts = fill.fill_artist_genres_detailed(db)
    assert counts["filled"] == 1
    assert _genres(db, "va") in (None, "")
    assert _genres(db, "unk") in (None, "")
    assert _genres(db, "real") == "jazz"
    assert enricher.live_calls == ["m-real"]


def test_genre_fill_skips_fallbacks_when_budget_exhausted(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher({}, live={
        "m-1": {"official_genres": ["rock"]},
        "m-2": {"official_genres": ["jazz"]},
    })
    monkeypatch.setattr(fill, "get_shared_enricher", lambda _db: enricher)
    monkeypatch.setattr(fill, "GENRE_LOOKUP_BUDGET", 1)
    fallback_calls: list[str] = []

    def _forbid_fallback(_db: Any, artist: dict[str, str], *_args: Any) -> tuple[list[str], None]:
        fallback_calls.append(artist["id"])
        return ["pop"], None

    monkeypatch.setattr(fill, "fallback_genres_with_source", _forbid_fallback)
    _artist(db, "a1", "m-1")
    _artist(db, "a2", "m-2")

    counts = fill.fill_artist_genres_detailed(db)
    assert counts["filled"] == 1
    assert _genres(db, "a1") == "rock"
    assert _genres(db, "a2") in (None, "")
    assert fallback_calls == []
    assert enricher.live_calls == ["m-1"]
