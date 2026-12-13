"""Tests for album_edition_pin: schema migration, edition pinning, refresh hydration, and auto release matching."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.album_track_hydration import clear_negative_cache, hydrate_album_tracks
from trackseerr.artist_refresh import _hydrate_deezer_album_tracks, _RefreshState, _update_album_from_release_group, refresh_single_artist
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.list_monitoring import _hydrate_album_tracks as list_hydrate_album_tracks
from trackseerr.mediacover import mediacover_service
from trackseerr.models import LibraryAlbum, LibraryArtist
from trackseerr.release_matching import _match_one_album, match_album_releases
from trackseerr.request_catalog import _hydrate_album_tracks as catalog_hydrate_album_tracks
from trackseerr.storage import SCHEMA_VERSION, Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "test_album_edition_pin.db"))
    yield database
    database.close()


def _seed_artist_and_album(
    db: Database,
    *,
    artist_id: str = "art-pin-1",
    album_id: str = "alb-pin-1",
    rg_id: str = "rg-pin-1",
    release_id: str | None = None,
) -> None:
    db.upsert_library_artist(
        LibraryArtist(id=artist_id, name="Pin Artist", mbid="mbid-pin-art", monitored=True, monitor_option="all")
    )
    db.upsert_library_album(
        LibraryAlbum(
            id=album_id,
            artist_id=artist_id,
            title="Pin Album",
            mb_release_group_id=rg_id,
            mb_release_id=release_id,
            monitored=True,
        )
    )


def _make_enricher(*, default_tracks: list[dict], releases: list[dict]) -> MagicMock:
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.get_artist_details.return_value = {"id": "mbid-pin-art"}
    disco = [{"id": "rg-pin-1", "title": "Pin Album", "album_type": "album", "year": 2020}]
    enricher.get_artist_discography.return_value = disco
    enricher.get_artist_discography_result.return_value = (disco, True)
    enricher.source_available.return_value = True
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    enricher.get_release_group_tracks.return_value = default_tracks
    enricher.get_release_group_releases.return_value = releases
    return enricher


def _make_discovery() -> MagicMock:
    discovery = MagicMock()
    discovery.search_artist.return_value = None
    discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    return discovery


def _default_12_tracks() -> list[dict]:
    return [
        {
            "track_number": i,
            "disc_number": 1,
            "title": f"Track {i}",
            "duration_seconds": 180.0,
            "mb_recording_id": f"rec-std-{i}",
        }
        for i in range(1, 13)
    ]


def _deluxe_16_release(release_id: str = "rel-deluxe") -> dict:
    disc1 = [
        {
            "position": i,
            "title": f"Track {i}",
            "length": 180000,
            "recording_id": f"rec-std-{i}",
        }
        for i in range(1, 13)
    ]
    disc2 = [
        {
            "position": i,
            "title": f"Bonus {i}",
            "length": 200000,
            "recording_id": f"rec-bonus-{i}",
        }
        for i in range(1, 5)
    ]
    return {
        "id": release_id,
        "media": [
            {"position": 1, "tracks": disc1},
            {"position": 2, "tracks": disc2},
        ],
    }


def test_migration_adds_edition_pinned_default_zero(db: Database):
    assert SCHEMA_VERSION >= 129
    _seed_artist_and_album(db)

    album = db.get_library_album("alb-pin-1")
    assert album is not None
    assert album["edition_pinned"] == 0

    with db._lock:
        cur = db.conn.cursor()
        db._migration_v129(cur)
        db.conn.commit()
    album_after = db.get_library_album("alb-pin-1")
    assert album_after is not None
    assert album_after["edition_pinned"] == 0


def test_set_album_edition_sets_release_and_pin(db: Database):
    _seed_artist_and_album(db)

    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)
    album = db.get_library_album("alb-pin-1")
    assert album is not None
    assert album["mb_release_id"] == "rel-deluxe"
    assert album["edition_pinned"] is True

    db.set_album_edition("alb-pin-1", "rel-std", pinned=False)
    album = db.get_library_album("alb-pin-1")
    assert album is not None
    assert album["mb_release_id"] == "rel-std"
    assert album["edition_pinned"] is False


def test_upsert_album_keeps_pin(db: Database):
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)

    db.upsert_library_album(
        LibraryAlbum(
            id="alb-pin-1",
            artist_id="art-pin-1",
            title="Pin Album (Updated)",
            mb_release_group_id="rg-pin-1",
            mb_release_id="rel-deluxe",
            monitored=True,
        )
    )
    album = db.get_library_album("alb-pin-1")
    assert album is not None
    assert album["title"] == "Pin Album (Updated)"
    assert album["mb_release_id"] == "rel-deluxe"
    assert album["edition_pinned"] is True


def test_refresh_uses_pinned_release_tracklist(db: Database):
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)
    db.upsert_library_track(
        {
            "id": "existing-trk-1",
            "album_id": "alb-pin-1",
            "artist_id": "art-pin-1",
            "title": "Track 1 (Old Name)",
            "track_number": 1,
            "disc_number": 1,
            "monitored": True,
            "mb_recording_id": "rec-std-1",
        }
    )

    enricher = _make_enricher(
        default_tracks=_default_12_tracks(),
        releases=[_deluxe_16_release("rel-deluxe")],
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-pin-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = db.list_library_tracks(album_id="alb-pin-1", limit=100)
    assert len(tracks) == 16
    disc2_tracks = [t for t in tracks if t["disc_number"] == 2]
    assert len(disc2_tracks) == 4
    assert sorted(t["track_number"] for t in disc2_tracks) == [1, 2, 3, 4]
    matched = [t for t in tracks if t["mb_recording_id"] == "rec-std-1"]
    assert len(matched) == 1
    assert matched[0]["id"] == "existing-trk-1"
    enricher.get_release_group_tracks.assert_not_called()


def test_refresh_pinned_release_missing_skips(db: Database):
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-missing", pinned=True)
    db.upsert_library_track(
        {
            "id": "existing-trk-1",
            "album_id": "alb-pin-1",
            "artist_id": "art-pin-1",
            "title": "Original Track",
            "track_number": 9,
            "disc_number": 1,
            "monitored": True,
            "mb_recording_id": "rec-std-1",
        }
    )

    enricher = _make_enricher(
        default_tracks=_default_12_tracks(),
        releases=[_deluxe_16_release("rel-other")],
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-pin-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = db.list_library_tracks(album_id="alb-pin-1", limit=100)
    assert len(tracks) == 1
    assert tracks[0]["id"] == "existing-trk-1"
    assert tracks[0]["track_number"] == 9
    enricher.get_release_group_tracks.assert_not_called()


def test_refresh_unpinned_unchanged(db: Database):
    _seed_artist_and_album(db)

    enricher = _make_enricher(
        default_tracks=_default_12_tracks(),
        releases=[_deluxe_16_release("rel-deluxe")],
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-pin-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = db.list_library_tracks(album_id="alb-pin-1", limit=100)
    assert len(tracks) == 12
    enricher.get_release_group_tracks.assert_called_once()


def test_auto_release_match_skips_pinned_album(db: Database):
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)

    enricher = MagicMock()
    enricher.get_release_group_releases.return_value = [_deluxe_16_release("rel-other")]

    album = db.get_library_album("alb-pin-1")
    assert album is not None
    counts: dict[str, int] = {"matched": 0, "no_match": 0, "no_releases": 0, "recordings_filled": 0}
    _match_one_album(db, enricher, album, counts)

    assert counts["pinned"] == 1
    assert counts["matched"] == 0
    enricher.get_release_group_releases.assert_not_called()

    after = db.get_library_album("alb-pin-1")
    assert after is not None
    assert after["mb_release_id"] == "rel-deluxe"
    assert after["edition_pinned"] is True

    # Also verify match_album_releases does not touch pinned albums
    batch_counts = match_album_releases(db, enricher)
    assert batch_counts["matched"] == 0
    enricher.get_release_group_releases.assert_not_called()


def test_deezer_fallback_skips_pinned_album(db: Database):
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)
    db.upsert_library_track(
        {
            "id": "existing-trk-1",
            "album_id": "alb-pin-1",
            "artist_id": "art-pin-1",
            "title": "Pinned Track 1",
            "track_number": 1,
            "disc_number": 2,
            "monitored": True,
        }
    )

    discovery = _make_discovery()
    discovery.get_album_details.return_value = {
        "track_count": 2,
        "tracks": [
            {"id": "dz-1", "title": "Deezer Track 1", "track_number": 1, "disc_number": 1, "duration_seconds": 180.0},
            {"id": "dz-2", "title": "Deezer Track 2", "track_number": 2, "disc_number": 1, "duration_seconds": 200.0},
        ],
    }
    enricher = _make_enricher(default_tracks=[], releases=[])
    st = _RefreshState(
        artist_id="art-pin-1",
        artist={"id": "art-pin-1", "name": "Pin Artist", "monitor_option": "all"},
        db=db,
        enricher=enricher,
        discovery_client=discovery,
        force=False,
        artist_name="Pin Artist",
        metadata_profile=None,
        mbid="mbid-pin-art",
        foreign_artist_id="dz-art-1",
    )

    _hydrate_deezer_album_tracks(st, "dz-alb-1", "alb-pin-1")

    discovery.get_album_details.assert_not_called()
    tracks = db.list_library_tracks(album_id="alb-pin-1", limit=100)
    assert len(tracks) == 1
    assert tracks[0]["id"] == "existing-trk-1"
    assert tracks[0]["title"] == "Pinned Track 1"


def test_hydrate_album_tracks_uses_pinned_release(db: Database):
    clear_negative_cache()
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)

    enricher = _make_enricher(
        default_tracks=_default_12_tracks(),
        releases=[_deluxe_16_release("rel-deluxe")],
    )

    created = hydrate_album_tracks(db, enricher, "alb-pin-1")
    assert created == 16
    tracks = db.list_library_tracks(album_id="alb-pin-1", limit=100)
    assert len(tracks) == 16
    assert any(t["disc_number"] == 2 for t in tracks)
    enricher.get_release_group_tracks.assert_not_called()


def test_hydrate_album_tracks_pinned_missing_skips_without_negative_cache(db: Database):
    clear_negative_cache()
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-missing", pinned=True)

    enricher = _make_enricher(
        default_tracks=_default_12_tracks(),
        releases=[_deluxe_16_release("rel-other")],
    )

    created = hydrate_album_tracks(db, enricher, "alb-pin-1")
    assert created == 0
    assert db.list_library_tracks(album_id="alb-pin-1", limit=100) == []
    enricher.get_release_group_tracks.assert_not_called()

    # Subsequent call after release appears must not be blocked by negative cache.
    enricher.get_release_group_releases.return_value = [_deluxe_16_release("rel-missing")]
    assert hydrate_album_tracks(db, enricher, "alb-pin-1") == 16


def test_list_monitoring_hydrate_uses_pinned_release(db: Database):
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)

    enricher = _make_enricher(
        default_tracks=_default_12_tracks(),
        releases=[_deluxe_16_release("rel-deluxe")],
    )

    list_hydrate_album_tracks(db, enricher, "art-pin-1", "alb-pin-1", "rg-pin-1")

    tracks = db.list_library_tracks(album_id="alb-pin-1", limit=100)
    assert len(tracks) == 16
    assert any(t["disc_number"] == 2 for t in tracks)
    enricher.get_release_group_tracks.assert_not_called()


def test_request_catalog_fill_missing_leaves_pinned_album_alone(db: Database):
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)
    db.upsert_library_track(
        {
            "id": "pinned-trk-1",
            "album_id": "alb-pin-1",
            "artist_id": "art-pin-1",
            "title": "Pinned Track 1",
            "track_number": 1,
            "disc_number": 1,
            "monitored": True,
        }
    )

    discovery = _make_discovery()
    discovery.get_album_details.return_value = {
        "tracks": [
            {"id": "dz-1", "title": "Deezer Replacement", "track_number": 1, "disc_number": 1, "duration_seconds": 180.0},
            {"id": "dz-2", "title": "Deezer Extra", "track_number": 2, "disc_number": 1, "duration_seconds": 190.0},
        ]
    }

    result = catalog_hydrate_album_tracks(
        db, discovery, "art-pin-1", "alb-pin-1", "dz-alb-1", fill_missing=True
    )

    discovery.get_album_details.assert_not_called()
    assert len(result) == 1
    assert result[0]["id"] == "pinned-trk-1"
    tracks = db.list_library_tracks(album_id="alb-pin-1", limit=100)
    assert len(tracks) == 1
    assert tracks[0]["title"] == "Pinned Track 1"


def test_update_album_from_release_group_change_clears_pin(db: Database):
    _seed_artist_and_album(db, rg_id="rg-old")
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)
    existing = db.get_library_album("alb-pin-1")
    assert existing is not None

    _update_album_from_release_group(db, existing, {"id": "rg-new", "title": "Pin Album"}, "rg-new")

    after = db.get_library_album("alb-pin-1")
    assert after is not None
    assert after["mb_release_group_id"] == "rg-new"

def test_drop_wrong_discography_unpins_album(db: Database):
    from trackseerr.artist_repair import _drop_wrong_discography
    from trackseerr.models import LibraryTrack

    _seed_artist_and_album(db, release_id="rel-deluxe")
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)
    db.upsert_library_track(
        LibraryTrack(
            id="trk-pin-1",
            album_id="alb-pin-1",
            artist_id="art-pin-1",
            title="Track 1",
            track_number=1,
        )
    )
    with db._lock:
        db.conn.execute("UPDATE library_tracks SET has_file = 1 WHERE id = ?", ("trk-pin-1",))
        db.conn.commit()

    _drop_wrong_discography(db, "art-pin-1")

    after = db.get_library_album("alb-pin-1")
    assert after is not None
    assert after["mb_release_group_id"] is None
    assert after["mb_release_id"] is None
    assert after["edition_pinned"] is False


def test_merge_album_rows_carries_pin_to_unpinned_keeper(db: Database):
    from trackseerr.artist_repair import _merge_album_rows

    _seed_artist_and_album(db, album_id="alb-keep", release_id=None)
    db.upsert_library_album(
        LibraryAlbum(
            id="alb-dupe",
            artist_id="art-pin-1",
            title="Pin Album",
            mb_release_group_id="rg-pin-1",
            mb_release_id="rel-deluxe",
            monitored=True,
        )
    )
    db.set_album_edition("alb-dupe", "rel-deluxe", pinned=True)

    with db._lock:
        cur = db.conn.cursor()
        dupe_row = cur.execute("SELECT * FROM library_albums WHERE id = ?", ("alb-dupe",)).fetchone()
        assert dupe_row is not None
        _merge_album_rows(cur, "alb-keep", dupe_row, "art-pin-1")
        db.conn.commit()

    keeper = db.get_library_album("alb-keep")
    assert keeper is not None
    assert keeper["mb_release_id"] == "rel-deluxe"
    assert keeper["edition_pinned"] is True


def test_placeholder_repair_unpins_album(db: Database):
    from trackseerr.models import LibraryTrack
    from trackseerr.release_matching import _repair_one_placeholder_album

    _seed_artist_and_album(db, release_id="rel-deluxe")
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)
    db.upsert_library_track(
        LibraryTrack(
            id="trk-pin-1",
            album_id="alb-pin-1",
            artist_id="art-pin-1",
            title="Track 1",
            track_number=1,
        )
    )
    with db._lock:
        db.conn.execute("UPDATE library_tracks SET has_file = 1 WHERE id = ?", ("trk-pin-1",))
        db.conn.commit()
    album = db.get_library_album("alb-pin-1")
    assert album is not None

    counts = {"albums": 0, "unlinked": 0, "wanted_removed": 0, "emptied": 0}
    _repair_one_placeholder_album(db, MagicMock(), album, counts)

    assert counts["unlinked"] == 1
    after = db.get_library_album("alb-pin-1")
    assert after is not None
    assert after["mb_release_group_id"] == ""
    assert after["mb_release_id"] == ""
    assert after["edition_pinned"] is False


def test_refresh_pinned_total_tracks_not_below_filed_count(db: Database):
    _seed_artist_and_album(db)
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)
    # 16 tracks on pinned release, plus 1 extra filed track (17 filed total).
    for i in range(1, 18):
        trk_id = f"filed-trk-{i}"
        db.upsert_library_track(
            {
                "id": trk_id,
                "album_id": "alb-pin-1",
                "artist_id": "art-pin-1",
                "title": f"Filed Track {i}",
                "track_number": i,
                "disc_number": 1,
                "monitored": True,
            }
        )
        with db._lock:
            db.conn.execute(
                "INSERT INTO library_files "
                "(id, track_id, file_path, relative_path, codec, quality_name, size_bytes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"file-{i}", trk_id, f"/music/t{i}.flac", f"t{i}.flac", "FLAC", "FLAC", 1000),
            )
            db.conn.commit()

    enricher = _make_enricher(
        default_tracks=_default_12_tracks(),
        releases=[_deluxe_16_release("rel-deluxe")],
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-pin-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    after = db.get_library_album("alb-pin-1")
    assert after is not None
    assert after["total_tracks"] == 17

def test_iter_albums_missing_release_skips_pinned(db: Database):
    from trackseerr.models import LibraryTrack

    _seed_artist_and_album(db, release_id=None)
    db.set_album_edition("alb-pin-1", "", pinned=True)
    db.upsert_library_track(
        LibraryTrack(
            id="trk-pin-1",
            album_id="alb-pin-1",
            artist_id="art-pin-1",
            title="Track 1",
            track_number=1,
        )
    )
    with db._lock:
        db.conn.execute("UPDATE library_tracks SET has_file = 1 WHERE id = ?", ("trk-pin-1",))
        db.conn.commit()

    assert list(db.iter_albums_missing_release()) == []
    assert db.count_albums_missing_release() == 0


def test_set_album_mb_release_group_id_unpins_on_change_only(db: Database):
    _seed_artist_and_album(db, release_id="rel-deluxe")
    db.set_album_edition("alb-pin-1", "rel-deluxe", pinned=True)

    db.set_album_mb_release_group_id("alb-pin-1", "rg-pin-1")
    same = db.get_library_album("alb-pin-1")
    assert same is not None
    assert same["edition_pinned"] is True

    db.set_album_mb_release_group_id("alb-pin-1", "rg-other")
    changed = db.get_library_album("alb-pin-1")
    assert changed is not None
    assert changed["mb_release_group_id"] == "rg-other"
    assert changed["edition_pinned"] is False
