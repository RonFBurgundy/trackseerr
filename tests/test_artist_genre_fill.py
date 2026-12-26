"""Genre fill from cached MusicBrainz details and the stored fame score."""

from pathlib import Path
from typing import Any, Iterator

import pytest

import trackseerr.artist_genre_fill as fill
from trackseerr.artist_fame import Fame
from trackseerr.storage import Database


class FakeEnricher:
    _store = None

    def __init__(self, details: dict[str, Any]) -> None:
        self.details = details

    def _lookup(self, key: str) -> tuple[bool, Any]:
        mbid = key.rsplit(":", 1)[-1]
        return (mbid in self.details, self.details.get(mbid))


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
    enricher = FakeEnricher({"m-empty": {"genres": many}, "m-keep": {"genres": ["jazz"]}})
    monkeypatch.setattr(fill, "get_shared_enricher", lambda _db: enricher)
    _artist(db, "empty", "m-empty")
    _artist(db, "keep", "m-keep", genres="Folk")
    assert fill.fill_artist_genres(db) == 1
    assert _genres(db, "empty") == "rock, pop, jazz, blues, folk"
    assert _genres(db, "keep") == "Folk"
    assert fill.fill_artist_genres(db) == 0  # safe to run twice


def test_genre_fill_skips_artists_without_files_or_mbid(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    enricher = FakeEnricher({"m-nofile": {"genres": ["rock"]}, "m-miss": {}})
    monkeypatch.setattr(fill, "get_shared_enricher", lambda _db: enricher)
    _artist(db, "nofile", "m-nofile", owned=False)
    _artist(db, "nombid", None)
    _artist(db, "uncached", "m-other")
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
