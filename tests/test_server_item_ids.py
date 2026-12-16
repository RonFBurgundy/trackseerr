"""Remembered media-server item ids: schema, store, Plex prefetch/save, and invalidation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.album_track_hydration import clear_negative_cache
from trackseerr.clients.plex import PlexClient
from trackseerr.models import Track
from trackseerr.playlist_identity import LibraryHit
from trackseerr.storage import SCHEMA_VERSION, Database

KEY = "plex:machine-1"


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "ids.db"))
    clear_negative_cache()
    yield database
    database.close()


def _plex_track(rating_key: int, file_path: str) -> SimpleNamespace:
    return SimpleNamespace(
        ratingKey=rating_key, title="Harvest", media=[SimpleNamespace(parts=[SimpleNamespace(file=file_path)])]
    )


def _hit(track_id: str = "trk-1", path: str = "/data/Neil Young/Harvest (1972)/02 - Harvest.flac") -> LibraryHit:
    return LibraryHit(
        track_id=track_id, title="Harvest", artist="Neil Young", album="Harvest", file_path=path, via="musicbrainz"
    )


def _client(machine_id: str = "machine-1") -> PlexClient:
    with patch("trackseerr.clients.plex.PlexServer"):
        client = PlexClient("http://localhost:32400", "token")
    client.server.machineIdentifier = machine_id
    return client


def _rows(db: Database) -> list[tuple]:
    return [tuple(r) for r in db.conn.execute(
        "SELECT server_key, entity, library_id, item_id, file_tail FROM server_item_ids ORDER BY library_id"
    ).fetchall()]


def _seed_track(db: Database, track_id: str = "trk-1", path: str = "/music/A/Al/01 s.flac") -> None:
    db.upsert_library_artist({"id": "art-1", "name": "A"})
    db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Al"})
    db.upsert_library_track(
        {"id": track_id, "album_id": "alb-1", "artist_id": "art-1", "title": "s", "track_number": 1, "disc_number": 1}
    )
    db.upsert_library_file(
        {"id": f"file-{track_id}", "track_id": track_id, "file_path": path, "relative_path": "01 s.flac",
         "codec": "flac", "quality_name": "FLAC", "size_bytes": 10}
    )


def test_migration_creates_server_item_ids_and_fresh_schema_matches(db: Database) -> None:
    assert SCHEMA_VERSION >= 130
    cols = [r[1] for r in db.conn.execute("PRAGMA table_info(server_item_ids)").fetchall()]
    assert cols == ["server_key", "entity", "library_id", "item_id", "file_tail", "verified_at"]
    # A v129 DB (table absent) gains it by running the migration, and re-running is harmless.
    db.conn.execute("DROP TABLE server_item_ids")
    cur = db.conn.cursor()
    db._migration_v130(cur)
    db._migration_v130(cur)
    migrated = [r[1] for r in db.conn.execute("PRAGMA table_info(server_item_ids)").fetchall()]
    assert migrated == cols
    idx = [r[1] for r in db.conn.execute("PRAGMA index_list(server_item_ids)").fetchall()]
    assert "idx_server_item_ids_item" in idx
    with pytest.raises(Exception):
        db.conn.execute("INSERT INTO server_item_ids (server_key, entity, library_id, item_id) VALUES ('k','bogus','1','2')")


def test_store_roundtrip_and_forget(db: Database) -> None:
    db.save_server_item_id(KEY, "track", "t1", "100", "Al/01.flac")
    db.save_server_item_id(KEY, "track", "t2", "200", "Al/02.flac")
    db.save_server_item_id("plex:other", "track", "t1", "999", "Al/01.flac")
    db.save_server_item_id(KEY, "track", "t1", "101", "Al/01.flac")  # upsert
    assert db.get_server_item_ids(KEY, "track", ["t1", "t2", "t3"]) == {
        "t1": ("101", "Al/01.flac"),
        "t2": ("200", "Al/02.flac"),
    }
    assert db.forget_server_item_ids(KEY, "track", ["t1"]) == 1
    assert "t1" not in db.get_server_item_ids(KEY, "track", ["t1"])
    assert db.get_server_item_ids("plex:other", "track", ["t1"]) == {"t1": ("999", "Al/01.flac")}
    assert db.forget_server_items_for_tracks(["t1", "t2"]) == 2  # other server's t1 and ours t2
    assert _rows(db) == []
    ids = [f"t{i}" for i in range(1200)]
    for i in ids[:3]:
        db.save_server_item_id(KEY, "track", i, "1", "")
    assert len(db.get_server_item_ids(KEY, "track", ids)) == 3


def test_first_match_saves_rating_key(db: Database) -> None:
    client = _client()
    item = _plex_track(77, "/plex/Neil Young/Harvest (1972)/02 - Harvest.flac")
    section = MagicMock(title="Music", type="artist")
    album = MagicMock(parentTitle="Neil Young")
    album.tracks.return_value = [item]
    section.searchAlbums.return_value = [album]
    client.server.library.sections.return_value = [section]
    assert client._plex_item_for_file(_hit(), db) is item
    section.searchAlbums.assert_called_once()
    assert _rows(db) == [(KEY, "track", "trk-1", "77", "Harvest (1972)/02 - Harvest.flac")]


def test_prefetched_item_skips_search(db: Database) -> None:
    client = _client()
    tail = "Harvest (1972)/02 - Harvest.flac"
    db.save_server_item_id(KEY, "track", "trk-1", "77", tail)
    item = _plex_track(77, "/plex/NY/Harvest (1972)/02 - Harvest.flac")
    client.server.fetchItems.return_value = [item]
    client.prefetch_server_items(db, [_hit()])
    client.server.fetchItems.assert_called_once_with("/library/metadata/77")
    assert client._plex_item_for_file(_hit(), db) is item
    client.server.search.assert_not_called()
    client.server.library.sections.assert_not_called()


def test_stale_cached_id_forgotten_and_researched(db: Database) -> None:
    client = _client()
    db.save_server_item_id(KEY, "track", "trk-1", "77", "Harvest (1972)/02 - Harvest.flac")
    client.server.fetchItems.return_value = [_plex_track(77, "/plex/NY/Other/09 - Else.flac")]
    client.prefetch_server_items(db, [_hit()])
    assert db.get_server_item_ids(KEY, "track", ["trk-1"]) == {}
    fresh = _plex_track(88, "/plex/NY/Harvest (1972)/02 - Harvest.flac")
    client.server.library.sections.return_value = []
    client.server.search.return_value = [fresh]
    assert client._plex_item_for_file(_hit(), db) is fresh
    client.server.search.assert_called_once()
    assert _rows(db) == [(KEY, "track", "trk-1", "88", "Harvest (1972)/02 - Harvest.flac")]


def test_cached_tail_differs_from_current_path_is_forgotten(db: Database) -> None:
    client = _client()
    db.save_server_item_id(KEY, "track", "trk-1", "77", "Old Album/02 - Harvest.flac")
    client.prefetch_server_items(db, [_hit()])
    client.server.fetchItems.assert_not_called()
    assert _rows(db) == []


def test_prefetch_uses_one_request_per_100(db: Database) -> None:
    client = _client()
    hits = []
    for i in range(250):
        db.save_server_item_id(KEY, "track", f"t{i}", str(1000 + i), f"Al/{i}.flac")
        hits.append(_hit(f"t{i}", f"/data/A/Al/{i}.flac"))

    def fetch(path: str) -> list[SimpleNamespace]:
        keys = path.rsplit("/", 1)[1].split(",")
        return [_plex_track(int(k), f"/plex/A/Al/{int(k) - 1000}.flac") for k in keys]

    client.server.fetchItems.side_effect = fetch
    client.prefetch_server_items(db, hits)
    assert client.server.fetchItems.call_count == 3
    assert len(client._prefetched_items) == 250


def test_batch_rejected_falls_back_to_per_key(db: Database) -> None:
    from plexapi.exceptions import BadRequest

    client = _client()
    db.save_server_item_id(KEY, "track", "trk-1", "77", "Harvest (1972)/02 - Harvest.flac")
    client.server.fetchItems.side_effect = BadRequest("nope")
    client.server.fetchItem.return_value = _plex_track(77, "/p/Harvest (1972)/02 - Harvest.flac")
    client.prefetch_server_items(db, [_hit()])
    client.server.fetchItem.assert_called_once_with(77)
    assert "trk-1" in client._prefetched_items


def test_plex_error_during_prefetch_keeps_cache_and_searches(db: Database) -> None:
    from plexapi.exceptions import Unauthorized

    client = _client()
    db.save_server_item_id(KEY, "track", "trk-1", "77", "Harvest (1972)/02 - Harvest.flac")
    client.server.fetchItems.side_effect = Unauthorized("x")
    client.prefetch_server_items(db, [_hit()])
    assert client._prefetched_items == {}
    assert len(_rows(db)) == 1


def test_second_playlist_sync_makes_fewer_plex_searches(db: Database) -> None:
    client = _client()
    item = _plex_track(77, "/plex/NY/Harvest (1972)/02 - Harvest.flac")
    section = MagicMock(title="Music", type="artist")
    album = MagicMock(parentTitle="Neil Young")
    album.tracks.return_value = [item]
    section.searchAlbums.return_value = [album]
    client.server.library.sections.return_value = [section]
    client.server.fetchItems.return_value = [item]
    tracks = [Track(title="Harvest", artist="Neil Young", album="Harvest")]
    for _ in range(2):
        matched, missing = client.match_playlist_tracks(tracks, db=db, library_hits={0: _hit()})
        assert matched == [item] and not missing
    assert section.searchAlbums.call_count == 1
    assert client._prefetched_items == {}


def test_file_path_change_forgets_ids(db: Database) -> None:
    _seed_track(db)
    db.save_server_item_id(KEY, "track", "trk-1", "5", "Al/01 s.flac")
    # Rescan with identical data keeps the cache.
    db.upsert_library_file(
        {"id": "file-trk-1", "track_id": "trk-1", "file_path": "/music/A/Al/01 s.flac", "relative_path": "01 s.flac",
         "codec": "flac", "quality_name": "FLAC", "size_bytes": 10}
    )
    assert len(_rows(db)) == 1
    # Moving the file (upsert with a new path) forgets it.
    db.upsert_library_file(
        {"id": "file-trk-1", "track_id": "trk-1", "file_path": "/music/A/New/01 s.flac", "relative_path": "01 s.flac",
         "codec": "flac", "quality_name": "FLAC", "size_bytes": 10}
    )
    assert _rows(db) == []


def test_repoint_delete_relink_and_track_delete_forget_ids(db: Database) -> None:
    _seed_track(db)
    db.upsert_library_track(
        {"id": "trk-2", "album_id": "alb-1", "artist_id": "art-1", "title": "t", "track_number": 2, "disc_number": 1}
    )

    def remember(*tids: str) -> None:
        for t in tids:
            db.save_server_item_id(KEY, "track", t, "1", "x/y")

    remember("trk-1")
    assert db.repoint_library_files_under("/music/A", "/music/B", "/music") == 1
    assert _rows(db) == []
    remember("trk-1", "trk-2")
    assert db.relink_library_file("file-trk-1", "trk-2")
    assert _rows(db) == []
    remember("trk-1", "trk-2")
    assert db.delete_library_file("file-trk-1")
    assert [r[2] for r in _rows(db)] == ["trk-1"]
    assert db.delete_library_track("trk-1")
    assert _rows(db) == []


def test_no_machine_identifier_disables_cache(db: Database) -> None:
    client = _client(machine_id="")
    assert client.server_key is None
    db.save_server_item_id(KEY, "track", "trk-1", "77", "Harvest (1972)/02 - Harvest.flac")
    client.prefetch_server_items(db, [_hit()])
    client.server.fetchItems.assert_not_called()
    item = _plex_track(88, "/plex/NY/Harvest (1972)/02 - Harvest.flac")
    client.server.library.sections.return_value = []
    client.server.search.return_value = [item]
    assert client._plex_item_for_file(_hit(), db) is item
    assert _rows(db) == [(KEY, "track", "trk-1", "77", "Harvest (1972)/02 - Harvest.flac")]
