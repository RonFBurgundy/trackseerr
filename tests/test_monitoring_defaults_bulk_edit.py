"""Monitor options (all/albums/singles_eps/existing/future/none), scan/add defaults and bulk-edit endpoints."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.artist_refresh import refresh_single_artist
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.library_monitoring import (
    ALBUM_MONITORED_SQL,
    NATIVE_MONITOR_OPTIONS,
    album_monitored_for_option,
)
from trackseerr.library_scanner import LibraryScanner
from trackseerr.mediacover import mediacover_service
from trackseerr.models import LibraryArtist, MusicRequest, RequestStatus
from trackseerr.storage import Database

# Reuse the authenticated TestClient fixtures of the library API tests.
from tests.test_library_api import (  # noqa: F401
    _auth_headers,
    app_and_client,
    seeded_users,
    test_config,
    test_db,
)

ADDED = "2024-06-15 10:00:00"


@pytest.fixture(autouse=True)
def _no_background_hydration():
    """The scanner launches a background refresh (network) for new artists; keep these tests offline."""
    with patch("trackseerr.artist_refresh_worker.artist_refresh_worker.refresh_once"):
        yield


def _helper(option: str, **kw: Any) -> bool:
    base: dict[str, Any] = dict(
        artist_monitored=True, album_type="album", has_files=False, release_date=None, year=None, artist_added_at=ADDED
    )
    base.update(kw)
    return album_monitored_for_option(option, **base)


class TestHelper:
    def test_options_constant(self):
        assert NATIVE_MONITOR_OPTIONS == (
            "all",
            "albums",
            "singles_eps",
            "existing",
            "existing_and_future",
            "future",
            "none",
        )

    @pytest.mark.parametrize("option", NATIVE_MONITOR_OPTIONS)
    def test_unmonitored_artist_is_always_false(self, option):
        assert _helper(option, artist_monitored=False, has_files=True, release_date="2030-01-01") is False

    def test_all(self):
        assert _helper("all", album_type="compilation") is True

    def test_albums(self):
        assert _helper("albums", album_type="album") is True
        assert _helper("albums", album_type="Studio") is True
        assert _helper("albums", album_type="single") is False
        assert _helper("albums", album_type="ep") is False
        assert _helper("albums", album_type=None) is True

    def test_singles_eps(self):
        assert _helper("singles_eps", album_type="single") is True
        assert _helper("singles_eps", album_type="EP") is True
        assert _helper("singles_eps", album_type="album") is False

    def test_existing(self):
        assert _helper("existing", has_files=True) is True
        assert _helper("existing", has_files=False) is False

    def test_future(self):
        assert _helper("future", release_date="2024-06-16") is True
        assert _helper("future", release_date="2024-06-15") is False  # strictly after
        assert _helper("future", release_date="2020-01-01") is False
        assert _helper("future", release_date="2025") is True
        assert _helper("future", release_date="2024") is False  # year-only pads to Jan 1
        assert _helper("future", year=2025) is True
        assert _helper("future", year=2023) is False
        assert _helper("future", release_date=None, year=None) is False  # unknown date
        assert _helper("future", release_date="garbage") is False
        assert _helper("future", release_date="2030-01-01", artist_added_at=None) is False

    def test_none_and_unknown(self):
        assert _helper("none") is False
        assert _helper("bogus") is False


def _seed_artist(db: Database, artist_id: str, option: str = "all", monitored: bool = True, created_at: str = ADDED):
    db.upsert_library_artist(
        {"id": artist_id, "name": artist_id, "monitored": monitored, "monitor_option": option, "created_at": created_at}
    )


def _seed_album(db: Database, album_id: str, artist_id: str, *, with_file: bool, **kw: Any):
    db.upsert_library_album({"id": album_id, "artist_id": artist_id, "title": album_id, "monitored": True, **kw})
    db.upsert_library_track(
        {"id": f"{album_id}-t1", "album_id": album_id, "artist_id": artist_id, "title": "t", "monitored": True}
    )
    if with_file:
        db.upsert_library_file(
            {
                "id": f"{album_id}-f1",
                "track_id": f"{album_id}-t1",
                "file_path": f"/m/{album_id}.flac",
                "relative_path": f"{album_id}.flac",
                "codec": "FLAC",
                "quality_name": "FLAC",
                "size_bytes": 1,
            }
        )


# ---------------------------------------------------------------- refresh

def test_refresh_new_albums_unmonitored_under_existing_but_existing_albums_keep_flag(test_db: Database):
    _seed_artist(test_db, "art-r", option="existing")
    test_db.upsert_library_artist(
        LibraryArtist(id="art-r", name="Band", mbid="mbid-band", monitored=True, monitor_option="existing")
    )
    test_db.upsert_library_album(
        {"id": "alb-have", "artist_id": "art-r", "title": "Owned", "mb_release_group_id": "rg-owned", "monitored": True}
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.get_artist_details.return_value = {"id": "mbid-band"}
    disco1 = [
        {"id": "rg-owned", "title": "Owned", "album_type": "album", "year": 2000},
        {"id": "rg-new1", "title": "New One", "album_type": "album", "year": 2001},
        {"id": "rg-new2", "title": "New Single", "album_type": "single", "year": 2002},
    ]
    enricher.get_artist_discography.return_value = disco1
    enricher.get_artist_discography_result.return_value = (disco1, True)
    enricher.get_release_group_tracks.return_value = []
    discovery = MagicMock()  # no real Deezer / iTunes lookups in tests
    discovery.get_artist_details.return_value = None
    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/c.jpg")):
        assert refresh_single_artist(artist_id="art-r", db=test_db, discovery_client=discovery, enricher=enricher)["success"] is True
    by_title = {a["title"]: a["monitored"] for a in test_db.list_library_albums(artist_id="art-r")}
    assert by_title == {"Owned": True, "New One": False, "New Single": False}


def test_refresh_new_albums_follow_all_option(test_db: Database):
    test_db.upsert_library_artist(
        LibraryArtist(id="art-a", name="Band2", mbid="mbid-b2", monitored=True, monitor_option="all")
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.get_artist_details.return_value = {"id": "mbid-b2"}
    disco2 = [{"id": "rg-x", "title": "X", "album_type": "album", "year": 2001}]
    enricher.get_artist_discography.return_value = disco2
    enricher.get_artist_discography_result.return_value = (disco2, True)
    enricher.get_release_group_tracks.return_value = []
    discovery = MagicMock()  # no real Deezer / iTunes lookups in tests
    discovery.get_artist_details.return_value = None
    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/c.jpg")):
        refresh_single_artist(artist_id="art-a", db=test_db, discovery_client=discovery, enricher=enricher)
    assert [a["monitored"] for a in test_db.list_library_albums(artist_id="art-a")] == [True]


# ---------------------------------------------------------------- scanner

def _scan_one(db: Database, root: Path, artist: str = "Band", album: str = "LP", total_tracks: int = 1) -> None:
    f = root / artist / album / "01 - Song.flac"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x")
    meta = {
        "title": "Song", "artist": artist, "album": album, "track_number": 1, "disc_number": 1, "year": 2000,
        "total_tracks": total_tracks, "duration": 10.0, "codec": "FLAC", "bitrate": 1, "sample_rate": 44100,
        "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(f.resolve()),
    }
    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=meta):
        LibraryScanner().scan(db, root_folder=str(root))


def test_scan_new_artist_gets_scan_default_and_rescan_keeps_user_choice(test_db: Database, tmp_path: Path):
    root = tmp_path / "music"
    _scan_one(test_db, root)
    artist = test_db.get_library_artist_by_name("Band")
    assert artist["monitor_option"] == "existing"  # default scan_monitor_option
    album = test_db.get_library_album_by_title(artist["id"], "LP")
    assert album["monitored"] is True  # real files stay monitored

    # user changes everything; a rescan that touches the rows (new mbid) must not revert it
    test_db.bulk_edit_library_artists([artist["id"]], monitored=False, monitor_option="none")
    test_db.bulk_set_albums_monitored([album["id"]], False)
    meta_mbid = {"musicbrainz_artistid": "mb-1", "musicbrainz_releasegroupid": "rg-1"}
    f = root / "Band" / "LP" / "01 - Song.flac"
    meta = {
        "title": "Song", "artist": "Band", "album": "LP", "track_number": 1, "disc_number": 1, "year": 2000,
        "total_tracks": 1, "duration": 10.0, "codec": "FLAC", "bitrate": 1, "sample_rate": 44100,
        "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(f.resolve()), **meta_mbid,
    }
    f.write_bytes(b"changed so the scanner re-reads the file")
    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=meta):
        LibraryScanner().scan(test_db, root_folder=str(root))
    artist2 = test_db.get_library_artist(artist["id"])
    assert artist2["mbid"] == "mb-1"  # the rescan did update the row ...
    assert artist2["monitored"] is False and artist2["monitor_option"] == "none"  # ... but not the user's choice
    album2 = test_db.get_library_album(album["id"])
    assert album2["mb_release_group_id"] == "rg-1" and album2["monitored"] is False


def test_scan_uses_configured_scan_option(test_db: Database, tmp_path: Path):
    test_db.update_media_management_settings({"scan_monitor_option": "future"})
    _scan_one(test_db, tmp_path / "music", artist="Other")
    assert test_db.get_library_artist_by_name("Other")["monitor_option"] == "future"


@pytest.mark.parametrize(
    "option, album_flag, single_flag",
    [
        ("existing", True, True),
        ("all", True, True),
        ("none", False, False),
        ("albums", True, False),
        ("singles_eps", False, True),
        ("future", False, False),  # files dated 2000, artist added now
    ],
)
def test_scan_applies_option_to_new_albums_and_tracks(
    test_db: Database, tmp_path: Path, option: str, album_flag: bool, single_flag: bool
):
    test_db.update_media_management_settings({"scan_monitor_option": option})
    root = tmp_path / "music"
    _scan_one(test_db, root, artist="Band", album="Full LP", total_tracks=10)
    _scan_one(test_db, root, artist="Band", album="Lone Single", total_tracks=1)
    artist = test_db.get_library_artist_by_name("Band")
    assert artist["monitor_option"] == option
    for title, expected in (("Full LP", album_flag), ("Lone Single", single_flag)):
        album = test_db.get_library_album_by_title(artist["id"], title)
        assert album["monitored"] is expected, (option, title)
        track = test_db.get_library_track_by_title(album["id"], "Song", 1)
        assert track["monitored"] is expected, (option, title, "track")


def test_scan_new_album_under_existing_artist_uses_artist_option(test_db: Database, tmp_path: Path):
    root = tmp_path / "music"
    _scan_one(test_db, root, artist="Band", album="First", total_tracks=10)
    artist = test_db.get_library_artist_by_name("Band")
    test_db.bulk_edit_library_artists([artist["id"]], monitor_option="none")
    _scan_one(test_db, root, artist="Band", album="Second", total_tracks=10)
    second = test_db.get_library_album_by_title(artist["id"], "Second")
    assert second["monitored"] is False
    assert test_db.get_library_track_by_title(second["id"], "Song", 1)["monitored"] is False
    assert test_db.get_library_album_by_title(artist["id"], "First")["monitored"] is True  # existing row untouched


# ---------------------------------------------------------------- single-artist route

@pytest.mark.parametrize("option", NATIVE_MONITOR_OPTIONS)
def test_set_artist_monitored_native_every_option(app_and_client, test_db, test_config, seeded_users, option):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_artist(test_db, "S", option="all")
    _seed_album(test_db, "s-own", "S", with_file=True, album_type="album", year=2000)
    _seed_album(test_db, "s-miss", "S", with_file=False, album_type="single", year=2001)
    r = client.put(
        "/api/library/artists/S/monitored", json={"monitored": True, "monitor_option": option}, headers=h
    )
    assert r.status_code == 200, r.text
    artist = test_db.get_library_artist("S")
    assert artist["monitor_option"] == option
    assert artist["monitored"] is (option != "none")
    for alb in test_db.list_library_albums(artist_id="S"):
        expected = album_monitored_for_option(
            option,
            artist_monitored=option != "none",
            album_type=alb["album_type"],
            has_files=alb["id"] == "s-own",
            release_date=alb.get("release_date"),
            year=alb.get("year"),
            artist_added_at=ADDED,
        )
        assert alb["monitored"] is expected, (option, alb["id"])
        assert test_db.get_library_track(f"{alb['id']}-t1")["monitored"] is expected


def test_set_artist_monitored_lidarr_preset_and_unsupported_option(app_and_client, test_db, test_config, seeded_users):
    from trackseerr.api.dependencies import get_lidarr_client

    app, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    test_db.conn.execute("UPDATE media_management_settings SET library_mode = 'lidarr' WHERE id = 1")
    test_db.conn.commit()
    lidarr = MagicMock()
    lidarr.fetch_artist_albums.return_value = []
    lidarr.set_artist_monitored.return_value = {"id": 7, "artistName": "X", "monitored": True}
    app.dependency_overrides[get_lidarr_client] = lambda: lidarr
    r = client.put("/api/library/artists/7/monitored", json={"monitored": True, "monitor_option": "existing"}, headers=h)
    assert r.status_code == 400, r.text
    assert "existing" in r.json()["detail"]
    lidarr.set_artist_monitored.assert_not_called()
    r = client.put("/api/library/artists/7/monitored", json={"monitored": True, "monitor_option": "all"}, headers=h)
    assert r.status_code == 200, r.text
    lidarr.set_artist_monitored.assert_called_once_with(7, True)


def test_lidarr_bulk_partial_failure_reports_progress(app_and_client, test_db, test_config, seeded_users):
    from trackseerr.api.dependencies import get_lidarr_client
    from trackseerr.clients.lidarr import LidarrApiError

    app, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    test_db.conn.execute("UPDATE media_management_settings SET library_mode = 'lidarr' WHERE id = 1")
    test_db.conn.commit()
    lidarr = MagicMock()
    lidarr.fetch_artist_albums.side_effect = [[], [], LidarrApiError("boom")]
    lidarr.set_artist_monitored.return_value = {"id": 1, "artistName": "X", "monitored": True}
    app.dependency_overrides[get_lidarr_client] = lambda: lidarr
    r = client.post(
        "/api/library/artists/bulk-edit", json={"artist_ids": ["1", "2", "3"], "monitor_option": "all"}, headers=h
    )
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert "artist 3" in detail and "2 of 3 artists were updated" in detail


# ---------------------------------------------------------------- SQL vs helper dates

@pytest.mark.parametrize(
    "release_date",
    ["2020-13-45", "2020-3-5", "2020-02-30", "2020-00-10", "0000-05-01", "20200101", "2020-01-01T00:00", "2025-01-02",
     "2025-07", "2025", "garbage", "", None],
)
def test_future_sql_and_helper_agree_on_malformed_dates(test_db: Database, release_date):
    _seed_artist(test_db, "D", option="future", created_at="2024-06-15 10:00:00")
    for year in (None, 2023, 2030):
        alb_id = f"d-{year}"
        _seed_album(test_db, alb_id, "D", with_file=False, release_date=release_date, year=year)
    test_db.bulk_edit_library_artists(["D"], monitor_option="future", apply_monitor_to_albums=True)
    for alb in test_db.list_library_albums(artist_id="D"):
        expected = album_monitored_for_option(
            "future", artist_monitored=True, album_type="album", has_files=False,
            release_date=alb.get("release_date"), year=alb.get("year"), artist_added_at="2024-06-15 10:00:00",
        )
        assert alb["monitored"] is expected, (release_date, alb["year"])


# ---------------------------------------------------------------- settings

def test_settings_defaults_roundtrip_and_validation(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    s = client.get("/api/settings/media-management", headers=h).json()["settings"]
    assert s["scan_monitor_option"] == "existing" and s["add_monitor_option"] == "existing"

    r = client.post(
        "/api/settings/media-management", json={"scan_monitor_option": "future", "add_monitor_option": "albums"}, headers=h
    )
    assert r.status_code == 200
    r = client.put("/api/settings/media-management", json={"add_monitor_option": "singles_eps"}, headers=h)
    assert r.status_code == 200
    s = client.get("/api/settings/media-management", headers=h).json()["settings"]
    assert s["scan_monitor_option"] == "future" and s["add_monitor_option"] == "singles_eps"

    bad = client.post("/api/settings/media-management", json={"scan_monitor_option": "everything"}, headers=h)
    assert bad.status_code == 422
    assert test_db.get_media_management_settings()["scan_monitor_option"] == "future"
    with pytest.raises(ValueError):
        test_db.update_media_management_settings({"add_monitor_option": "nope"})


# ---------------------------------------------------------------- ingest

def test_ingest_defaults_to_add_monitor_option(app_and_client, test_db, test_config, seeded_users):
    from trackseerr.api.dependencies import get_discovery_client

    app, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    discovery = MagicMock()
    discovery.get_artist_details.return_value = {"albums": [{"id": "d:1", "title": "A", "year": 2000}]}
    app.dependency_overrides[get_discovery_client] = lambda: discovery
    test_db.update_media_management_settings({"add_monitor_option": "none"})
    r = client.post(
        "/api/library/artists/ingest", json={"foreign_artist_id": "deezer:artist:1", "artist_name": "Ing"}, headers=h
    )
    assert r.status_code == 200, r.text
    art = test_db.get_library_artist_by_name("Ing")
    assert art["monitor_option"] == "none"
    assert [a["monitored"] for a in test_db.list_library_albums(artist_id=art["id"])] == [False]
    r = client.post(
        "/api/library/artists/ingest",
        json={"foreign_artist_id": "deezer:artist:2", "artist_name": "Ing2", "monitor_option": "future"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert test_db.get_library_artist_by_name("Ing2")["monitor_option"] == "future"
    assert [a["monitored"] for a in test_db.list_library_albums(artist_id=test_db.get_library_artist_by_name("Ing2")["id"])] == [False]


# ---------------------------------------------------------------- bulk edit

def _seed_bulk(db: Database) -> None:
    _seed_artist(db, "A1")
    _seed_artist(db, "A2")
    _seed_artist(db, "A3")
    _seed_album(db, "a1-own", "A1", with_file=True, album_type="album", year=2000)
    _seed_album(db, "a1-miss", "A1", with_file=False, album_type="album", year=2001)
    _seed_album(db, "a2-own", "A2", with_file=True, album_type="single", year=2000)
    _seed_album(db, "a2-miss", "A2", with_file=False, album_type="ep", year=2002)
    _seed_album(db, "a3-miss", "A3", with_file=False, album_type="album", year=2003)


def _flags(db: Database) -> dict[str, bool]:
    return {a["id"]: a["monitored"] for a in db.list_library_albums()}


def test_bulk_edit_artists_by_ids_existing_applies_to_albums(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_bulk(test_db)
    r = client.post(
        "/api/library/artists/bulk-edit",
        json={"artist_ids": ["A1", "A2"], "monitor_option": "existing", "apply_monitor_to_albums": True},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"artists_updated": 2, "albums_monitored": 2, "albums_unmonitored": 2}
    f = _flags(test_db)
    assert f == {"a1-own": True, "a1-miss": False, "a2-own": True, "a2-miss": False, "a3-miss": True}
    assert test_db.get_library_artist("A1")["monitor_option"] == "existing"
    assert test_db.get_library_artist("A3")["monitor_option"] == "all"
    # tracks follow their album, so unmonitored albums leave Wanted
    assert test_db.get_library_track("a1-miss-t1")["monitored"] is False
    assert test_db.get_library_track("a1-own-t1")["monitored"] is True
    wanted, _ = test_db.list_wanted("missing", 1, 50, "title", "asc")
    assert {w["album_id"] for w in wanted} == {"a3-miss"}
    assert {t["album_id"] for t in test_db.get_monitored_missing_catalog_tracks()} == {"a3-miss"}


def test_bulk_edit_artists_all_with_every_option_matches_helper(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    for option in NATIVE_MONITOR_OPTIONS:
        _seed_bulk(test_db)
        r = client.post(
            "/api/library/artists/bulk-edit",
            json={"all": True, "monitor_option": option, "apply_monitor_to_albums": True},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert r.json()["artists_updated"] == 3
        for alb in test_db.list_library_albums():
            expected = album_monitored_for_option(
                option,
                artist_monitored=True,
                album_type=alb["album_type"],
                has_files=alb["id"].endswith("-own"),
                release_date=alb.get("release_date"),
                year=alb.get("year"),
                artist_added_at=ADDED,
            )
            assert alb["monitored"] is expected, (option, alb["id"])


def test_bulk_edit_artists_future_uses_artist_created_at(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_artist(test_db, "F", created_at="2024-06-15 10:00:00")
    _seed_album(test_db, "f-old", "F", with_file=False, release_date="2024-06-15")
    _seed_album(test_db, "f-new", "F", with_file=False, release_date="2024-06-16")
    _seed_album(test_db, "f-yr", "F", with_file=False, year=2026)
    _seed_album(test_db, "f-unk", "F", with_file=False)
    r = client.post(
        "/api/library/artists/bulk-edit",
        json={"artist_ids": ["F"], "monitor_option": "future", "apply_monitor_to_albums": True},
        headers=h,
    )
    assert r.status_code == 200
    assert _flags(test_db) == {"f-old": False, "f-new": True, "f-yr": True, "f-unk": False}


def test_bulk_edit_artists_monitored_profile_and_unmonitored_artist(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_bulk(test_db)
    r = client.post(
        "/api/library/artists/bulk-edit",
        json={"artist_ids": ["A1"], "monitored": False, "quality_profile_id": None, "apply_monitor_to_albums": True},
        headers=h,
    )
    assert r.status_code == 200
    assert r.json() == {"artists_updated": 1, "albums_monitored": 0, "albums_unmonitored": 2}
    assert test_db.get_library_artist("A1")["monitored"] is False
    # without apply, albums are untouched
    r = client.post("/api/library/artists/bulk-edit", json={"artist_ids": ["A2"], "monitor_option": "none"}, headers=h)
    assert r.json() == {"artists_updated": 1, "albums_monitored": 0, "albums_unmonitored": 0}
    assert _flags(test_db)["a2-own"] is True


def test_bulk_edit_artists_validation(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    url = "/api/library/artists/bulk-edit"
    assert client.post(url, json={"artist_ids": ["A1"], "all": True, "monitored": True}, headers=h).status_code == 400
    assert client.post(url, json={"monitored": True}, headers=h).status_code == 400
    assert client.post(url, json={"artist_ids": [], "monitored": True}, headers=h).status_code == 400
    assert client.post(url, json={"artist_ids": ["A1"]}, headers=h).status_code == 400
    assert client.post(url, json={"artist_ids": ["A1"], "monitor_option": "bogus"}, headers=h).status_code == 422
    alice = _auth_headers(seeded_users["alice"], test_db, test_config)
    assert client.post(url, json={"all": True, "monitored": True}, headers=alice).status_code == 403


def test_bulk_edit_artists_chunks_large_id_lists(test_db: Database):
    for i in range(1300):
        _seed_artist(test_db, f"bulk-{i}")
    res = test_db.bulk_edit_library_artists([f"bulk-{i}" for i in range(1300)], monitor_option="none")
    assert res["artists_updated"] == 1300
    assert test_db.get_library_artist("bulk-1299")["monitor_option"] == "none"


def test_bulk_edit_albums(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_bulk(test_db)
    r = client.post(
        "/api/library/albums/bulk-edit", json={"album_ids": ["a1-miss", "a3-miss", "nope"], "monitored": False}, headers=h
    )
    assert r.status_code == 200
    assert r.json() == {"albums_updated": 2}
    f = _flags(test_db)
    assert f["a1-miss"] is False and f["a3-miss"] is False and f["a1-own"] is True
    assert test_db.get_library_track("a1-miss-t1")["monitored"] is False
    wanted, _ = test_db.list_wanted("missing", 1, 50, "title", "asc")
    assert {w["album_id"] for w in wanted} == {"a2-miss"}
    assert client.post("/api/library/albums/bulk-edit", json={"album_ids": [], "monitored": True}, headers=h).status_code == 400


def test_bulk_edit_albums_lidarr_mode_uses_single_call(app_and_client, test_db, test_config, seeded_users):
    from trackseerr.api.dependencies import get_lidarr_client

    app, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    test_db.conn.execute("UPDATE media_management_settings SET library_mode = 'lidarr' WHERE id = 1")
    test_db.conn.commit()
    lidarr = MagicMock()
    app.dependency_overrides[get_lidarr_client] = lambda: lidarr
    r = client.post("/api/library/albums/bulk-edit", json={"album_ids": ["4", "5"], "monitored": True}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"albums_updated": 2}
    lidarr.set_albums_monitored.assert_called_once_with([4, 5], True)
    r = client.post(
        "/api/library/artists/bulk-edit", json={"artist_ids": ["1", "2"], "monitored": False, "quality_profile_id": "3"}, headers=h
    )
    assert r.status_code == 200, r.text
    lidarr.bulk_edit_artists.assert_called_once_with([1, 2], monitored=False, quality_profile_id=3)
    r = client.post("/api/library/artists/bulk-edit", json={"artist_ids": ["1"], "monitor_option": "future"}, headers=h)
    assert r.status_code == 400


def _create_albums_only_profile(db: Database, name: str = "Albums Only") -> dict[str, Any]:
    return db.create_metadata_profile(name, ["album"], ["studio"])


def test_existing_and_future_python_and_sql_parity(test_db: Database):
    prof = _create_albums_only_profile(test_db)
    pid = int(prof["id"])

    _seed_artist(test_db, "EF-MON", option="existing_and_future", monitored=True, created_at=ADDED)
    test_db.conn.execute("UPDATE library_artists SET metadata_profile_id = ? WHERE id = ?", (pid, "EF-MON"))
    _seed_artist(test_db, "EF-OFF", option="existing_and_future", monitored=False, created_at=ADDED)
    test_db.conn.execute("UPDATE library_artists SET metadata_profile_id = ? WHERE id = ?", (pid, "EF-OFF"))
    test_db.conn.commit()

    # Owned past album outside profile (single) -> True
    _seed_album(
        test_db, "ef-own-out", "EF-MON", with_file=True, album_type="single", release_date="2020-01-01"
    )
    # Unowned past album inside profile -> False
    _seed_album(
        test_db, "ef-past-in", "EF-MON", with_file=False, album_type="album", release_date="2020-01-01"
    )
    # Unowned future album inside profile -> True
    _seed_album(
        test_db, "ef-fut-in", "EF-MON", with_file=False, album_type="album", release_date="2025-01-01"
    )
    # Unowned future album outside profile (single) -> False
    _seed_album(
        test_db, "ef-fut-out", "EF-MON", with_file=False, album_type="single", release_date="2025-01-01"
    )
    # Unmonitored artist with owned + future album -> False
    _seed_album(
        test_db, "ef-off-own", "EF-OFF", with_file=True, album_type="album", release_date="2025-01-01"
    )

    album_expr = ALBUM_MONITORED_SQL.format(opt="ar.monitor_option", art_mon="ar.monitored")
    sql_rows = test_db.conn.execute(
        f"SELECT a.id, ({album_expr}) AS sql_mon FROM library_albums a "
        "JOIN library_artists ar ON ar.id = a.artist_id"
    ).fetchall()
    sql_by_id = {r["id"]: bool(r["sql_mon"]) for r in sql_rows}

    cases = [
        ("ef-own-out", True, "single", True, "2020-01-01", True),
        ("ef-past-in", True, "album", False, "2020-01-01", False),
        ("ef-fut-in", True, "album", False, "2025-01-01", True),
        ("ef-fut-out", True, "single", False, "2025-01-01", False),
        ("ef-off-own", False, "album", True, "2025-01-01", False),
    ]
    for alb_id, art_mon, alb_type, has_files, rel_date, expected in cases:
        py_val = album_monitored_for_option(
            "existing_and_future",
            artist_monitored=art_mon,
            album_type=alb_type,
            has_files=has_files,
            release_date=rel_date,
            artist_added_at=ADDED,
            profile=prof,
            secondary_types=[],
        )
        assert py_val is expected, alb_id
        assert sql_by_id[alb_id] is expected, alb_id


def test_existing_and_future_track_granularity(test_db: Database):
    _seed_artist(test_db, "EF-TRK", option="none", monitored=True, created_at=ADDED)
    # Owned past album: 1 owned track + 1 unowned sibling track
    test_db.upsert_library_album(
        {
            "id": "past-own",
            "artist_id": "EF-TRK",
            "title": "Past Owned",
            "album_type": "album",
            "release_date": "2020-01-01",
            "monitored": False,
        }
    )
    test_db.upsert_library_track(
        {"id": "po-t1", "album_id": "past-own", "artist_id": "EF-TRK", "title": "Owned", "monitored": False}
    )
    test_db.upsert_library_track(
        {"id": "po-t2", "album_id": "past-own", "artist_id": "EF-TRK", "title": "Sibling", "monitored": False}
    )
    test_db.upsert_library_file(
        {
            "id": "po-f1",
            "track_id": "po-t1",
            "file_path": "/m/po-t1.flac",
            "relative_path": "po-t1.flac",
            "codec": "FLAC",
            "quality_name": "FLAC",
            "size_bytes": 1,
        }
    )
    # Future album released after created_at: 2 unowned tracks
    test_db.upsert_library_album(
        {
            "id": "fut-alb",
            "artist_id": "EF-TRK",
            "title": "Future",
            "album_type": "album",
            "release_date": "2025-02-01",
            "monitored": False,
        }
    )
    test_db.upsert_library_track(
        {"id": "fa-t1", "album_id": "fut-alb", "artist_id": "EF-TRK", "title": "F1", "monitored": False}
    )
    test_db.upsert_library_track(
        {"id": "fa-t2", "album_id": "fut-alb", "artist_id": "EF-TRK", "title": "F2", "monitored": False}
    )

    test_db.bulk_edit_library_artists(["EF-TRK"], monitor_option="existing_and_future", apply_monitor_to_albums=True)

    assert test_db.get_library_album("past-own")["monitored"] is True
    assert test_db.get_library_track("po-t1")["monitored"] is True
    assert test_db.get_library_track("po-t2")["monitored"] is False
    assert test_db.get_library_album("fut-alb")["monitored"] is True
    assert test_db.get_library_track("fa-t1")["monitored"] is True
    assert test_db.get_library_track("fa-t2")["monitored"] is True


def test_bulk_edit_preserve_monitored_keeps_hand_monitored_and_monitors_owned(
    app_and_client, test_db: Database, test_config, seeded_users
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_artist(test_db, "PM-1", option="none", monitored=True, created_at=ADDED)
    test_db.upsert_library_album(
        {"id": "pm-alb", "artist_id": "PM-1", "title": "Mix", "album_type": "album", "monitored": False}
    )
    for tid in ("pm-own1", "pm-own2"):
        test_db.upsert_library_track(
            {"id": tid, "album_id": "pm-alb", "artist_id": "PM-1", "title": tid, "monitored": False}
        )
        test_db.upsert_library_file(
            {
                "id": f"f-{tid}",
                "track_id": tid,
                "file_path": f"/m/{tid}.flac",
                "relative_path": f"{tid}.flac",
                "codec": "FLAC",
                "quality_name": "FLAC",
                "size_bytes": 1,
            }
        )
    test_db.upsert_library_track(
        {"id": "pm-hand", "album_id": "pm-alb", "artist_id": "PM-1", "title": "Hand", "monitored": True}
    )
    test_db.upsert_library_track(
        {"id": "pm-miss", "album_id": "pm-alb", "artist_id": "PM-1", "title": "Miss", "monitored": False}
    )

    r = client.post(
        "/api/library/artists/bulk-edit",
        json={
            "artist_ids": ["PM-1"],
            "monitor_option": "existing",
            "apply_monitor_to_albums": True,
            "preserve_monitored": True,
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert test_db.get_library_track("pm-own1")["monitored"] is True
    assert test_db.get_library_track("pm-own2")["monitored"] is True
    assert test_db.get_library_track("pm-hand")["monitored"] is True
    assert test_db.get_library_track("pm-miss")["monitored"] is False


def test_bulk_edit_preserve_monitored_rejects_unmonitor_artist(
    app_and_client, test_db: Database, test_config, seeded_users
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_artist(test_db, "PM-UNM", option="all", monitored=True)
    r = client.post(
        "/api/library/artists/bulk-edit",
        json={"artist_ids": ["PM-UNM"], "monitored": False, "preserve_monitored": True},
        headers=h,
    )
    assert r.status_code == 400


def _snapshot_monitored(db: Database) -> tuple[dict[str, bool], dict[str, bool]]:
    albums = {r["id"]: bool(r["monitored"]) for r in db.conn.execute("SELECT id, monitored FROM library_albums")}
    tracks = {r["id"]: bool(r["monitored"]) for r in db.conn.execute("SELECT id, monitored FROM library_tracks")}
    return albums, tracks


@pytest.mark.parametrize("preserve_monitored", [True, False])
def test_bulk_edit_preview_matches_actual_apply_replace_and_additive(
    app_and_client, test_db: Database, test_config, seeded_users, preserve_monitored: bool
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_artist(test_db, "PV-1", option="all", monitored=True, created_at=ADDED)
    # Owned album currently unmonitored -> should become monitored
    _seed_album(test_db, "pv-own", "PV-1", with_file=True, release_date="2020-01-01")
    test_db.bulk_set_albums_monitored(["pv-own"], False)
    # Unowned past album currently monitored -> unmonitored only when preserve_monitored=False
    _seed_album(test_db, "pv-miss", "PV-1", with_file=False, release_date="2020-01-01")

    before_alb, before_trk = _snapshot_monitored(test_db)
    payload = {
        "artist_ids": ["PV-1"],
        "monitor_option": "existing",
        "apply_monitor_to_albums": True,
        "preserve_monitored": preserve_monitored,
    }
    prev = client.post("/api/library/artists/bulk-edit/preview", json=payload, headers=h)
    assert prev.status_code == 200, prev.text
    p = prev.json()
    assert _snapshot_monitored(test_db) == (before_alb, before_trk)
    assert test_db.get_library_artist("PV-1")["monitor_option"] == "all"

    applied = client.post("/api/library/artists/bulk-edit", json=payload, headers=h)
    assert applied.status_code == 200, applied.text
    after_alb, after_trk = _snapshot_monitored(test_db)

    assert p == {
        "artists_affected": 1,
        "albums_to_monitor": sum(not before_alb[k] and after_alb[k] for k in before_alb),
        "albums_to_unmonitor": sum(before_alb[k] and not after_alb[k] for k in before_alb),
        "tracks_to_monitor": sum(not before_trk[k] and after_trk[k] for k in before_trk),
        "tracks_to_unmonitor": sum(before_trk[k] and not after_trk[k] for k in before_trk),
    }


def test_monitor_track_for_new_file_under_existing_and_future(test_db: Database):
    _seed_artist(test_db, "NF-EF", option="existing_and_future", monitored=True, created_at=ADDED)
    test_db.upsert_library_album(
        {"id": "nf-alb", "artist_id": "NF-EF", "title": "Past", "release_date": "2020-01-01", "monitored": False}
    )
    test_db.upsert_library_track(
        {"id": "nf-t1", "album_id": "nf-alb", "artist_id": "NF-EF", "title": "Song", "monitored": False}
    )
    test_db.upsert_library_file(
        {
            "id": "nf-f1",
            "track_id": "nf-t1",
            "file_path": "/m/nf-t1.flac",
            "relative_path": "nf-t1.flac",
            "codec": "FLAC",
            "quality_name": "FLAC",
            "size_bytes": 1,
        }
    )
    assert test_db.get_library_track("nf-t1")["monitored"] is True
    assert test_db.get_library_album("nf-alb")["monitored"] is True


def _seed_linked_request(
    db: Database,
    *,
    req_id: str,
    user_id: str,
    artist: str,
    title: str,
    item_type: str,
    album_id: str,
    track_id: str | None = None,
    status: RequestStatus = RequestStatus.PROCESSING,
) -> None:
    db.create_request(
        MusicRequest(
            id=req_id,
            user_id=user_id,
            item_type=item_type,
            title=title,
            artist=artist,
            status=status,
        )
    )
    db.set_request_catalog(req_id, status="seeded", track_id=track_id, album_id=album_id)


def test_bug12b_artist_unmonitor_by_hand_closes_linked_requests_and_auto_does_not(
    app_and_client, test_db: Database, test_config, seeded_users
):
    """BUG-12B: Artist-level by-hand unmonitors close linked open requests; automatic rules do not."""
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    user_id = seeded_users["admin"]["id"]

    # 1. Single artist toggle with cascade_children=False does NOT close requests
    _seed_artist(test_db, "B12-NC", option="all", monitored=True)
    _seed_album(test_db, "b12-nc-alb", "B12-NC", with_file=False)
    _seed_linked_request(
        test_db,
        req_id="req-nc-alb",
        user_id=user_id,
        artist="B12-NC",
        title="Album b12-nc-alb",
        item_type="album",
        album_id="b12-nc-alb",
    )
    r = client.put(
        "/api/library/artists/B12-NC/monitored",
        json={"monitored": False, "cascade_children": False},
        headers=h,
    )
    assert r.status_code == 200
    assert test_db.get_request("req-nc-alb")["status"] == "processing"

    # 2. Single artist toggle with cascade_children=True closes open album & track requests, leaves available untouched
    _seed_artist(test_db, "B12-C", option="all", monitored=True)
    _seed_album(test_db, "b12-c-alb", "B12-C", with_file=False)
    _seed_album(test_db, "b12-c-done", "B12-C", with_file=False)
    _seed_linked_request(
        test_db,
        req_id="req-c-alb",
        user_id=user_id,
        artist="B12-C",
        title="Album b12-c-alb",
        item_type="album",
        album_id="b12-c-alb",
    )
    _seed_linked_request(
        test_db,
        req_id="req-c-trk",
        user_id=user_id,
        artist="B12-C",
        title="Track 1",
        item_type="track",
        album_id="b12-c-alb",
        track_id="b12-c-alb-t1",
    )
    _seed_linked_request(
        test_db,
        req_id="req-c-done",
        user_id=user_id,
        artist="B12-C",
        title="Album b12-c-done",
        item_type="album",
        album_id="b12-c-done",
        status=RequestStatus.AVAILABLE,
    )
    r = client.put(
        "/api/library/artists/B12-C/monitored",
        json={"monitored": False, "cascade_children": True},
        headers=h,
    )
    assert r.status_code == 200
    for rid in ("req-c-alb", "req-c-trk"):
        req = test_db.get_request(rid)
        assert req["status"] == "rejected"
        assert req["status_reason"] == "unmonitored"
        assert req["status_message"] == "Unmonitored in library"
    assert test_db.get_request("req-c-done")["status"] == "available"

    # 3. Monitor preset "none" closes linked open requests
    _seed_artist(test_db, "B12-NONE", option="all", monitored=True)
    _seed_album(test_db, "b12-none-alb", "B12-NONE", with_file=False)
    _seed_linked_request(
        test_db,
        req_id="req-none-alb",
        user_id=user_id,
        artist="B12-NONE",
        title="Album b12-none-alb",
        item_type="album",
        album_id="b12-none-alb",
    )
    _seed_linked_request(
        test_db,
        req_id="req-none-trk",
        user_id=user_id,
        artist="B12-NONE",
        title="Track 1",
        item_type="track",
        album_id="b12-none-alb",
        track_id="b12-none-alb-t1",
    )
    r = client.put(
        "/api/library/artists/B12-NONE/monitored",
        json={"monitored": True, "monitor_option": "none"},
        headers=h,
    )
    assert r.status_code == 200
    for rid in ("req-none-alb", "req-none-trk"):
        req = test_db.get_request(rid)
        assert req["status"] == "rejected"
        assert req["status_reason"] == "unmonitored"
        assert req["status_message"] == "Unmonitored in library"

    # 3b. Switching monitor_option to "existing" by hand closes unowned unmonitored albums/tracks
    _seed_artist(test_db, "B12-EX", option="all", monitored=True)
    _seed_album(test_db, "b12-ex-own", "B12-EX", with_file=True)
    _seed_album(test_db, "b12-ex-miss", "B12-EX", with_file=False)
    _seed_linked_request(
        test_db,
        req_id="req-ex-miss",
        user_id=user_id,
        artist="B12-EX",
        title="Album b12-ex-miss",
        item_type="album",
        album_id="b12-ex-miss",
    )
    _seed_linked_request(
        test_db,
        req_id="req-ex-own",
        user_id=user_id,
        artist="B12-EX",
        title="Album b12-ex-own",
        item_type="album",
        album_id="b12-ex-own",
    )
    r = client.put(
        "/api/library/artists/B12-EX/monitored",
        json={"monitored": True, "monitor_option": "existing"},
        headers=h,
    )
    assert r.status_code == 200
    assert test_db.get_request("req-ex-miss")["status"] == "rejected"
    assert test_db.get_request("req-ex-miss")["status_reason"] == "unmonitored"
    assert test_db.get_request("req-ex-own")["status"] == "processing"

    # 4. Bulk artist edit to monitored=False closes linked open requests
    _seed_artist(test_db, "B12-BULK", option="all", monitored=True)
    _seed_album(test_db, "b12-bulk-alb", "B12-BULK", with_file=False)
    _seed_linked_request(
        test_db,
        req_id="req-bulk-alb",
        user_id=user_id,
        artist="B12-BULK",
        title="Album b12-bulk-alb",
        item_type="album",
        album_id="b12-bulk-alb",
    )
    _seed_linked_request(
        test_db,
        req_id="req-bulk-trk",
        user_id=user_id,
        artist="B12-BULK",
        title="Track 1",
        item_type="track",
        album_id="b12-bulk-alb",
        track_id="b12-bulk-alb-t1",
    )
    r = client.post(
        "/api/library/artists/bulk-edit",
        json={"artist_ids": ["B12-BULK"], "monitored": False},
        headers=h,
    )
    assert r.status_code == 200
    for rid in ("req-bulk-alb", "req-bulk-trk"):
        req = test_db.get_request(rid)
        assert req["status"] == "rejected"
        assert req["status_reason"] == "unmonitored"
        assert req["status_message"] == "Unmonitored in library"

    # 5. Non-by-hand (automatic) artist unmonitors NEVER close open requests
    _seed_artist(test_db, "B12-AUTO1", option="all", monitored=True)
    _seed_album(test_db, "b12-auto1-alb", "B12-AUTO1", with_file=False)
    _seed_linked_request(
        test_db,
        req_id="req-auto1",
        user_id=user_id,
        artist="B12-AUTO1",
        title="Album b12-auto1-alb",
        item_type="album",
        album_id="b12-auto1-alb",
    )
    test_db.set_artist_monitored("B12-AUTO1", False, cascade_children=True)
    assert test_db.get_request("req-auto1")["status"] == "processing"

    _seed_artist(test_db, "B12-AUTO2", option="all", monitored=True)
    _seed_album(test_db, "b12-auto2-alb", "B12-AUTO2", with_file=False)
    _seed_linked_request(
        test_db,
        req_id="req-auto2",
        user_id=user_id,
        artist="B12-AUTO2",
        title="Album b12-auto2-alb",
        item_type="album",
        album_id="b12-auto2-alb",
    )
    test_db.bulk_edit_library_artists(["B12-AUTO2"], monitored=False, apply_monitor_to_albums=True)
    assert test_db.get_request("req-auto2")["status"] == "processing"
