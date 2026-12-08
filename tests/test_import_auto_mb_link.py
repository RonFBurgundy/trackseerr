"""Tests for post-import automatic MusicBrainz album linking."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from tests.test_compilation_filing import _group, _seed_album
from trackseerr import acquisition_catalog, read_only
from trackseerr.album_track_hydration import clear_negative_cache
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.match_suggestions import auto_match_album
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "test_import_auto_mb_link.db"))
    clear_negative_cache()
    yield database
    database.close()


def _rt(title: str, num: int, rec: str | None, seconds: float | None = None) -> dict[str, Any]:
    return {
        "track_number": num,
        "disc_number": 1,
        "title": title,
        "duration_seconds": seconds,
        "mb_recording_id": rec,
        "artist_credit": [],
    }


HITS = _group("rg-hits", "Hits", date="2001-01-01")
HITS_TRACKS = [_rt("Could I Be In Love", 1, "rec-bob", 200.0), _rt("Jamming", 2, "rec-jam", 210.0)]


def _enricher(
    groups_by_rec: dict[str, list[dict[str, Any]]] | None = None,
    rg_tracks: dict[str, list[dict[str, Any]]] | None = None,
    rg_search: dict[str, list[dict[str, Any]] | None] | None = None,
    rec_search: list[dict[str, Any]] | None = None,
    releases_by_rg: dict[str, list[dict[str, Any]]] | None = None,
) -> MagicMock:
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.get_recording_release_groups.side_effect = lambda rec: (groups_by_rec or {}).get(rec, [])
    enricher.get_release_group_tracks.side_effect = lambda rg, force=False: (rg_tracks or {}).get(rg, [])
    enricher.search_release_groups.side_effect = lambda artist, title, limit=10: (rg_search or {}).get(artist, [])
    enricher.search_recordings.side_effect = lambda artist, title, limit=10: rec_search if rec_search is not None else []
    if releases_by_rg is not None:
        enricher.get_release_group_releases.side_effect = lambda rg, force=False: releases_by_rg.get(rg, [])
    else:
        enricher.get_release_group_releases.return_value = []
    return enricher


def _two_track_album(
    db: Database,
    tmp_path: Path,
    album_id: str = "alb-un",
    rg_id: str | None = None,
    with_durations: bool = False,
) -> None:
    _seed_album(
        db,
        tmp_path,
        album_id,
        "Hits",
        [
            {"num": 1, "title": "Could I Be In Love", "rec_id": "rec-bob", "duration_seconds": 200.0 if with_durations else None},
            {"num": 2, "title": "Jamming", "rec_id": "rec-jam", "duration_seconds": 210.0 if with_durations else None},
        ],
        rg_id=rg_id,
    )


def test_auto_match_album_links_sure_match(db: Database, tmp_path: Path) -> None:
    _two_track_album(db, tmp_path, with_durations=True)
    enricher = _enricher({"rec-bob": [HITS], "rec-jam": [HITS]}, {"rg-hits": HITS_TRACKS})

    counts = auto_match_album(db, enricher, "alb-un")

    assert counts["albums"] == 1
    assert counts["applied"] == 1
    album = db.get_library_album("alb-un")
    assert album is not None
    assert album["mb_release_group_id"] == "rg-hits"


def test_auto_match_album_stores_suggestion_when_unsure(db: Database, tmp_path: Path) -> None:
    _two_track_album(db, tmp_path)
    partial = _group("rg-partial", "Hits", date="2005-01-01")
    enricher = _enricher(
        {"rec-bob": [partial]},
        {"rg-partial": [_rt("Could I Be In Love", 1, "rec-bob")]},
    )

    counts = auto_match_album(db, enricher, "alb-un")

    assert counts["albums"] == 1
    assert counts["suggested"] == 1
    assert counts["applied"] == 0
    album = db.get_library_album("alb-un")
    assert album is not None
    assert album["mb_release_group_id"] in (None, "")
    sugg = db.get_match_suggestion("alb-un")
    assert sugg is not None
    assert sugg["candidate"]["id"] == "rg-partial"


def test_auto_match_album_skips_already_linked(db: Database, tmp_path: Path) -> None:
    _two_track_album(db, tmp_path, album_id="alb-linked", rg_id="rg-existing")
    enricher = _enricher({"rec-bob": [HITS], "rec-jam": [HITS]}, {"rg-hits": HITS_TRACKS})

    counts = auto_match_album(db, enricher, "alb-linked")

    assert counts["albums"] == 0
    assert counts["applied"] == 0
    enricher.get_recording_release_groups.assert_not_called()


@pytest.mark.real_post_import_mb_link
def test_link_imported_albums_only_unlinked_albums(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_track_album(db, tmp_path, album_id="alb-linked", rg_id="rg-existing")
    _two_track_album(db, tmp_path, album_id="alb-un", rg_id=None)

    fake_enricher = _enricher()
    calls: list[tuple[Any, Any, str]] = []

    def fake_auto_match(database: Any, enricher: Any, album_id: str) -> dict[str, int]:
        calls.append((database, enricher, album_id))
        return {"albums": 1, "applied": 1}

    class SyncThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target
            self.name = name
            self.daemon = daemon

        def start(self) -> None:
            if self._target is not None:
                self._target()

    monkeypatch.setattr(acquisition_catalog, "auto_match_album", fake_auto_match)
    monkeypatch.setattr("trackseerr.mb_metadata_store.get_shared_enricher", lambda _db: fake_enricher)
    monkeypatch.setattr(acquisition_catalog.threading, "Thread", SyncThread)

    imported_paths = [
        str(tmp_path / "alb-linked-1.flac"),
        str(tmp_path / "alb-un-1.flac"),
    ]
    acquisition_catalog._link_imported_albums(db, imported_paths, {"import_link_musicbrainz": True})

    assert len(calls) == 1
    assert calls[0] == (db, fake_enricher, "alb-un")


@pytest.mark.real_post_import_mb_link
def test_link_imported_albums_noop_when_setting_off(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_track_album(db, tmp_path, album_id="alb-un", rg_id=None)

    thread_mock = MagicMock()
    auto_mock = MagicMock()
    monkeypatch.setattr(acquisition_catalog.threading, "Thread", thread_mock)
    monkeypatch.setattr(acquisition_catalog, "auto_match_album", auto_mock)

    acquisition_catalog._link_imported_albums(
        db,
        [str(tmp_path / "alb-un-1.flac")],
        {"import_link_musicbrainz": False},
    )

    thread_mock.assert_not_called()
    auto_mock.assert_not_called()


@pytest.mark.real_post_import_mb_link
def test_link_imported_albums_noop_in_read_only(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_track_album(db, tmp_path, album_id="alb-un", rg_id=None)

    thread_mock = MagicMock()
    auto_mock = MagicMock()
    monkeypatch.setattr(read_only, "is_read_only", lambda: True)
    monkeypatch.setattr(acquisition_catalog.threading, "Thread", thread_mock)
    monkeypatch.setattr(acquisition_catalog, "auto_match_album", auto_mock)

    acquisition_catalog._link_imported_albums(
        db,
        [str(tmp_path / "alb-un-1.flac")],
        {"import_link_musicbrainz": True},
    )

    thread_mock.assert_not_called()
    auto_mock.assert_not_called()
