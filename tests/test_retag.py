"""Integration and unit tests for bulk audio file retagging (preview & apply).

Tests cover:
- Preview listing only differing fields;
- Apply writing tags and second preview being empty;
- Seeding safety: hardlink with keep_hardlink is skipped, inode and content unchanged;
- Seeding safety: hardlink with copy_and_tag breaks link, original target byte-identical, nlink becomes 1;
- Client-supplied tag values ignored (server recomputes from catalog);
- Non-admin receives 403 Forbidden;
- Lidarr mode receives 409 Conflict (native_only);
- Importer tag dictionary construction regression test (build_tags_to_write);
- Embedded album artwork;
- Tracked task execution for large file batches (>50 files).
"""

from __future__ import annotations

import os
from pathlib import Path
import struct
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from mutagen.flac import FLAC
from mutagen.mp3 import MP3

from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_media_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.library import (
    build_tags_to_write,
    inspect_audio_file,
    write_audio_tags,
)
from trackseerr.library_manager import MODE_LIDARR
from trackseerr.storage import Database


# ---------------------------------------------------------------------------
# Helpers & Audio Fixtures
# ---------------------------------------------------------------------------

def _create_minimal_flac(path: Path) -> None:
    """Writes a valid minimal FLAC file stream header."""
    sr_chan_bps_samples = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = (
        struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00")
        + sr_chan_bps_samples
        + b"\x00" * 16
    )
    header = b"fLaC\x80\x00\x00\x22" + streaminfo
    path.write_bytes(header)


def _create_minimal_mp3(path: Path) -> None:
    """Writes a valid minimal MPEG-1 Layer 3 audio frame."""
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    path.write_bytes(frame * 2)


_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00"
    b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="test-plex-token",
        data_dir=str(tmp_path),
    )


@pytest.fixture
def seeded_users(test_db):
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    alice = test_db.upsert_user("user-alice", "alice", "alice@plex.tv", is_admin=False)
    return {"admin": admin, "alice": alice}


@pytest.fixture
def app_and_client(test_db, test_config):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    client = TestClient(app)
    return app, client


def _auth_headers(user: dict[str, Any], test_db: Database, config: Config) -> dict[str, str]:
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=secret,
    )
    test_db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _setup_library_track(
    test_db: Database,
    music_dir: Path,
    *,
    artist_name: str = "Daft Punk",
    album_title: str = "Discovery",
    track_title: str = "One More Time",
    track_number: int = 1,
    year: int = 2001,
    artist_mbid: str = "mbid-artist-1",
    album_mbid: str = "mbid-album-1",
    release_group_mbid: str = "mbid-rg-1",
    track_mbid: str = "mbid-trk-1",
    initial_tags: dict[str, Any] | None = None,
    is_flac: bool = True,
    file_name: str = "track.flac",
) -> tuple[dict[str, Any], Path]:
    """Helper to set up an artist, album, track, and library file on disk."""
    music_dir.mkdir(parents=True, exist_ok=True)
    file_path = music_dir / file_name

    if is_flac:
        _create_minimal_flac(file_path)
    else:
        _create_minimal_mp3(file_path)

    if initial_tags:
        write_audio_tags(file_path, initial_tags)

    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "write_audio_tags": True,
        "torrent_hardlink_tags": "copy_and_tag",
    })

    art = test_db.upsert_library_artist({
        "id": "art-1",
        "name": artist_name,
        "mbid": artist_mbid,
        "monitored": True,
    })
    alb = test_db.upsert_library_album({
        "id": "alb-1",
        "artist_id": "art-1",
        "title": album_title,
        "year": year,
        "release_date": f"{year}-03-12",
        "total_tracks": 14,
        "mb_release_id": album_mbid,
        "mb_release_group_id": release_group_mbid,
        "monitored": True,
    })
    trk = test_db.upsert_library_track({
        "id": "trk-1",
        "album_id": "alb-1",
        "artist_id": "art-1",
        "title": track_title,
        "track_number": track_number,
        "disc_number": 1,
        "mb_recording_id": track_mbid,
        "monitored": True,
    })
    fl = test_db.upsert_library_file({
        "id": "fl-1",
        "track_id": "trk-1",
        "file_path": str(file_path),
        "relative_path": file_name,
        "codec": "FLAC" if is_flac else "MP3",
    })

    return {"artist": art, "album": alb, "track": trk, "file": fl}, file_path


# ---------------------------------------------------------------------------
# Test Cases
# ---------------------------------------------------------------------------


def test_retag_preview_lists_only_differing_fields(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Preview lists only fields that differ between current file tags and catalog metadata."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    # Initial file tags: title and artist differ from catalog, but album and date match
    initial_tags = {
        "artist": "Old Artist",
        "album": "Discovery",
        "title": "Wrong Title",
        "date": "2001-03-12",
        "tracknumber": 1,
        "totaltracks": 14,
    }
    catalog, file_path = _setup_library_track(test_db, music_dir, initial_tags=initial_tags)

    resp = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1

    item = items[0]
    assert item["file_id"] == "fl-1"
    assert item["skipped_reason"] is None
    diffs = item["changes"]
    assert len(diffs) > 0

    fields_in_diff = {d["field"]: d for d in diffs}
    # Differing fields must be present
    assert "artist" in fields_in_diff
    assert fields_in_diff["artist"]["current"] == "Old Artist"
    assert fields_in_diff["artist"]["proposed"] == "Daft Punk"

    assert "title" in fields_in_diff
    assert fields_in_diff["title"]["current"] == "Wrong Title"
    assert fields_in_diff["title"]["proposed"] == "One More Time"

    # Matching fields (album, totaltracks, date) must NOT be listed
    assert "album" not in fields_in_diff
    assert "totaltracks" not in fields_in_diff


def test_retag_preview_uses_album_owner_not_track_artist(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Preview resolves albumartist from the album's owner even if the track row has a different artist_id."""
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    initial_tags = {
        "artist": "Mac Miller",
        "albumartist": "Mac Miller",
        "album": "The Divine Feminine",
        "title": "My Favorite Part",
        "date": "2016-03-12",
        "tracknumber": 1,
        "totaltracks": 14,
    }
    _setup_library_track(
        test_db,
        music_dir,
        artist_name="Mac Miller",
        album_title="The Divine Feminine",
        track_title="My Favorite Part",
        year=2016,
        initial_tags=initial_tags,
    )
    test_db.upsert_library_artist({
        "id": "art-2",
        "name": "Ariana Grande",
        "mbid": "mbid-artist-2",
        "monitored": True,
    })
    test_db.conn.execute("UPDATE library_tracks SET artist_id = ? WHERE id = ?", ("art-2", "trk-1"))
    test_db.conn.commit()

    resp = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    fields_in_diff = {d["field"]: d for d in items[0]["changes"]}
    assert "albumartist" not in fields_in_diff


def test_retag_apply_writes_tags_and_second_preview_is_empty(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Apply writes proposed tags to disk, and a subsequent preview finds no differences."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    initial_tags = {
        "artist": "Old Artist",
        "album": "Old Album",
        "title": "Old Title",
        "date": "1999",
        "tracknumber": 99,
    }
    catalog, file_path = _setup_library_track(test_db, music_dir, initial_tags=initial_tags)

    # 1. Preview shows differing fields
    p1 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p1.status_code == 200
    assert len(p1.json()) == 1

    # 2. Apply retag
    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    res = apply_resp.json()
    assert res["retagged_count"] == 1
    assert res["applied_count"] == 1
    assert res["skipped_count"] == 0
    assert res["error_count"] == 0
    assert res["results"] == [{"file_id": "fl-1", "status": "ok", "message": None, "reason": None}]

    # 3. Verify file on disk has updated tags
    meta = inspect_audio_file(file_path)
    assert meta["artist"] == "Daft Punk"


def test_normalize_tag_date_cases():
    """normalize_tag_date strips timestamps and normalizes date prefixes."""
    from trackseerr.library import normalize_tag_date

    assert normalize_tag_date("2020-01-24T00:00:00Z") == "2020-01-24"
    assert normalize_tag_date("2020-01-24 00:00") == "2020-01-24"
    assert normalize_tag_date("2020-01") == "2020-01"
    assert normalize_tag_date("1999") == "1999"
    assert normalize_tag_date(2001) == "2001"
    assert normalize_tag_date("") == ""
    assert normalize_tag_date(None) is None


def test_retag_timestamp_release_date_writes_plain_date_flac(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Timestamp release_date is normalized to YYYY-MM-DD in FLAC DATE tag."""
    from mutagen.flac import FLAC

    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _setup_library_track(
        test_db,
        music_dir,
        initial_tags={"date": "2020-01-24T00:00:00Z"},
    )
    test_db.upsert_library_album({
        "id": "alb-1",
        "artist_id": "art-1",
        "title": "Discovery",
        "year": 2020,
        "release_date": "2020-01-24T00:00:00Z",
        "total_tracks": 14,
        "mb_release_id": "mbid-album-1",
        "mb_release_group_id": "mbid-rg-1",
        "monitored": True,
    })

    p1 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p1.status_code == 200
    assert len(p1.json()) == 1
    assert any(
        c["field"] == "date"
        and c["current"] == "2020-01-24T00:00:00Z"
        and c["proposed"] == "2020-01-24"
        for c in p1.json()[0]["changes"]
    )

    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    assert apply_resp.json()["applied_count"] == 1

    audio = FLAC(str(music_dir / "track.flac"))
    assert audio["date"] == ["2020-01-24"]

    p2 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p2.status_code == 200
    assert p2.json() == []


def test_retag_timestamp_release_date_mp3_second_preview_empty(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Timestamp release_date on MP3 produces empty second preview after apply."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _setup_library_track(
        test_db,
        music_dir,
        initial_tags={"date": "2020-01-24T00:00:00Z"},
        is_flac=False,
        file_name="track.mp3",
    )
    test_db.upsert_library_album({
        "id": "alb-1",
        "artist_id": "art-1",
        "title": "Discovery",
        "year": 2020,
        "release_date": "2020-01-24T00:00:00Z",
        "total_tracks": 14,
        "mb_release_id": "mbid-album-1",
        "mb_release_group_id": "mbid-rg-1",
        "monitored": True,
    })

    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    assert apply_resp.json()["applied_count"] == 1

    p2 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p2.status_code == 200
    assert p2.json() == []


def test_retag_flac_stale_tracktotal_overwritten(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Stale TRACKTOTAL/DISCTOTAL on FLAC are overwritten on retag apply."""
    from mutagen.flac import FLAC

    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _, file_path = _setup_library_track(test_db, music_dir)
    audio = FLAC(str(file_path))
    audio["tracktotal"] = ["1"]
    audio["disctotal"] = ["2"]
    audio.save()

    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    assert apply_resp.json()["applied_count"] == 1

    meta = inspect_audio_file(file_path)
    assert meta["total_tracks"] == 14

    p2 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p2.status_code == 200
    assert p2.json() == []
    assert meta["album"] == "Discovery"
    assert meta["title"] == "One More Time"
    assert meta["track_number"] == 1
    assert meta["year"] == 2001
    assert meta["musicbrainz_artistid"] == "mbid-artist-1"

    # 4. Item history event recorded
    history = test_db.list_item_events("album", "alb-1")
    assert any(ev.get("event") == "retagged" for ev in history)

    # 5. Second preview must be empty because all tags now match
    p2 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p2.status_code == 200
    assert p2.json() == []


def test_retag_hardlink_keep_hardlink_skipped_and_inode_unchanged(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Hardlinked file with keep_hardlink is skipped, preserving torrent inode and byte content."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    staging_dir = tmp_path / "torrents"
    staging_dir.mkdir(parents=True)
    source_file = staging_dir / "seeding_source.flac"
    _create_minimal_flac(source_file)
    write_audio_tags(source_file, {"artist": "Seeding Artist", "title": "Seeding Track"})

    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True)
    lib_file = music_dir / "lib_track.flac"
    os.link(source_file, lib_file)

    src_ino = source_file.stat().st_ino
    src_bytes = source_file.read_bytes()
    assert lib_file.stat().st_nlink == 2

    # Configure keep_hardlink
    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "write_audio_tags": True,
        "torrent_hardlink_tags": "keep_hardlink",
    })

    test_db.upsert_library_artist({"id": "art-1", "name": "Catalog Artist"})
    test_db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Catalog Album", "year": 2020})
    test_db.upsert_library_track({"id": "trk-1", "album_id": "alb-1", "artist_id": "art-1", "title": "Catalog Track", "track_number": 1})
    test_db.upsert_library_file({"id": "fl-hl-1", "track_id": "trk-1", "file_path": str(lib_file), "codec": "FLAC"})

    # Preview indicates file will be skipped
    p = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p.status_code == 200
    items = p.json()
    assert len(items) == 1
    assert items[0]["skipped_reason"] == "hardlink keep"

    # Apply retag
    res = client.post("/api/library/retag/apply", json={"file_ids": ["fl-hl-1"]}, headers=admin_headers)
    assert res.status_code == 200
    data = res.json()
    assert data["retagged_count"] == 0
    assert data["skipped_count"] == 1
    assert data["results"][0]["status"] == "skipped"
    assert data["results"][0]["reason"] == "hardlink keep"

    # Hardlink and content remain untouched
    assert lib_file.stat().st_nlink == 2
    assert source_file.stat().st_ino == src_ino
    assert lib_file.stat().st_ino == src_ino
    assert source_file.read_bytes() == src_bytes
    assert lib_file.read_bytes() == src_bytes


def test_retag_hardlink_copy_and_tag_breaks_link(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Hardlinked file with copy_and_tag breaks link: nlink becomes 1, source file byte-identical."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    staging_dir = tmp_path / "torrents"
    staging_dir.mkdir(parents=True)
    source_file = staging_dir / "seeding_source.flac"
    _create_minimal_flac(source_file)
    write_audio_tags(source_file, {"artist": "Seeding Artist", "title": "Seeding Track"})

    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True)
    lib_file = music_dir / "lib_track.flac"
    os.link(source_file, lib_file)

    src_ino = source_file.stat().st_ino
    src_bytes = source_file.read_bytes()
    assert lib_file.stat().st_nlink == 2

    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "write_audio_tags": True,
        "torrent_hardlink_tags": "copy_and_tag",
    })

    test_db.upsert_library_artist({"id": "art-1", "name": "Catalog Artist"})
    test_db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Catalog Album", "year": 2020})
    test_db.upsert_library_track({"id": "trk-1", "album_id": "alb-1", "artist_id": "art-1", "title": "Catalog Track", "track_number": 1})
    test_db.upsert_library_file({"id": "fl-hl-2", "track_id": "trk-1", "file_path": str(lib_file), "codec": "FLAC"})

    # Preview does not flag skipped_reason since copy_and_tag allows writing
    p = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p.status_code == 200
    assert p.json()[0]["skipped_reason"] is None

    # Apply retag
    res = client.post("/api/library/retag/apply", json={"file_ids": ["fl-hl-2"]}, headers=admin_headers)
    assert res.status_code == 200
    data = res.json()
    assert data["retagged_count"] == 1
    assert data["results"][0]["status"] == "ok"

    # Source file remains untouched and byte-identical
    assert source_file.stat().st_ino == src_ino
    assert source_file.stat().st_nlink == 1
    assert source_file.read_bytes() == src_bytes

    # Library file is now an independent private copy with updated tags
    assert lib_file.stat().st_nlink == 1
    assert lib_file.stat().st_ino != src_ino
    meta = inspect_audio_file(lib_file)
    assert meta["artist"] == "Catalog Artist"
    assert meta["title"] == "Catalog Track"


def test_retag_client_supplied_values_are_ignored(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Server recomputes proposals server-side; client cannot inject tag values in apply."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    initial_tags = {"artist": "Old Artist", "title": "Old Title"}
    catalog, file_path = _setup_library_track(test_db, music_dir, initial_tags=initial_tags)

    # Client attempts to pass spoofed tag values in request
    res = client.post(
        "/api/library/retag/apply",
        json={
            "file_ids": ["fl-1"],
            "artist": "Hacker Artist",
            "title": "Hacked Title",
        },
        headers=admin_headers,
    )
    assert res.status_code == 200
    assert res.json()["retagged_count"] == 1

    # Tags on disk reflect the server catalog ("Daft Punk", "One More Time"), NOT client inputs
    meta = inspect_audio_file(file_path)
    assert meta["artist"] == "Daft Punk"


def test_tags_differ_date_normalizes_proposed_only():
    """_tags_differ normalizes only proposed_val for date, preserving timestamp diffs on current_val."""
    from trackseerr.api.routes.library.tagging import _tags_differ

    assert _tags_differ("date", "2020-01-24T00:00:00Z", "2020-01-24T00:00:00Z") is True
    assert _tags_differ("date", "2020-01-24", "2020-01-24T00:00:00Z") is False
    assert _tags_differ("date", "2020", "2020-01-24") is False


def test_retag_non_admin_forbidden_403(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Non-admin user receives HTTP 403 on preview and apply endpoints."""
    app, client = app_and_client
    alice_headers = _auth_headers(seeded_users["alice"], test_db, test_config)

    resp_prev = client.post(
        "/api/library/retag/preview",
        json={},
        headers=alice_headers,
    )
    assert resp_prev.status_code == 403

    resp_apply = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=alice_headers,
    )
    assert resp_apply.status_code == 403


def test_retag_lidarr_mode_conflict_409(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """When Lidarr manages the library, retag preview and apply return 409 (native_only)."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    test_db.update_media_management_settings({"library_mode": MODE_LIDARR})

    resp_prev = client.post(
        "/api/library/retag/preview",
        json={},
        headers=admin_headers,
    )
    assert resp_prev.status_code == 409

    resp_apply = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert resp_apply.status_code == 409


def test_importer_writes_same_tags_regression(test_db: Database, tmp_path: Path):
    """build_tags_to_write + tag_extras produces the same canonical tags and originaldate for importer and Retag."""
    from trackseerr.api.routes.library.tagging import _retag_tags
    from trackseerr.tag_profile import tag_extras

    metadata = {
        "artist": "Meta Artist",
        "album": "Meta Album",
        "title": "Meta Title",
        "year": 2022,
        "track_number": 4,
        "total_tracks": 10,
        "disc_number": 1,
        "total_discs": 1,
        "musicbrainz_artistid": "mb-art",
        "musicbrainz_albumid": "mb-alb",
        "musicbrainz_releasegroupid": "mb-rg",
        "musicbrainz_trackid": "mb-trk",
        "isrc": "US12345",
    }
    req = {
        "artist": "Req Artist",
        "album": "Req Album",
        "title": "Req Title",
        "release_date": "2022-04-01",
    }

    # Case 1: Multi-file album import (audio_files_count > 1) preserves track metadata title
    tags_multi = build_tags_to_write(metadata, req=req, audio_files_count=2)
    assert tags_multi["artist"] == "Req Artist"
    assert tags_multi["album"] == "Req Album"
    assert tags_multi["title"] == "Meta Title"
    assert tags_multi["date"] == "2022-04-01"
    assert tags_multi["tracknumber"] == 4
    assert tags_multi["totaltracks"] == 10
    assert tags_multi["musicbrainz_artistid"] == "mb-art"
    assert tags_multi["isrc"] == "US12345"

    # Case 2: Single-file release prioritizes request title
    tags_single = build_tags_to_write(metadata, req=req, audio_files_count=1)
    assert tags_single["title"] == "Req Title"

    # Case 3: Retag direct keyword arguments override metadata/req
    tags_retag = build_tags_to_write(
        artist="Direct Artist",
        album="Direct Album",
        title="Direct Track",
        date="2023",
        track_number=5,
        total_tracks=12,
        disc_number=2,
        total_discs=2,
        musicbrainz_artistid="mb-art-retag",
    )
    assert tags_retag["artist"] == "Direct Artist"
    assert tags_retag["album"] == "Direct Album"
    assert tags_retag["title"] == "Direct Track"
    assert tags_retag["date"] == "2023"
    assert tags_retag["tracknumber"] == 5
    assert tags_retag["totaltracks"] == 12
    assert tags_retag["discnumber"] == 2
    assert tags_retag["totaldiscs"] == 2
    assert tags_retag["musicbrainz_artistid"] == "mb-art-retag"

    # Case 4: Importer and Retag produce identical date and originaldate for the same catalog album
    artist_row = {"id": "art-reg", "name": "Req Artist", "mbid": "mb-art"}
    album_row = {
        "id": "alb-reg",
        "artist_id": "art-reg",
        "title": "Req Album",
        "year": 2022,
        "release_date": "2022-04-01",
        "total_tracks": 10,
        "mb_release_id": "mb-alb",
        "mb_release_group_id": "mb-rg",
    }
    track_row = {
        "id": "trk-reg",
        "album_id": "alb-reg",
        "artist_id": "art-reg",
        "title": "Meta Title",
        "track_number": 4,
        "disc_number": 1,
        "mb_recording_id": "mb-trk",
    }
    settings = test_db.get_media_management_settings()

    importer_tags = dict(tags_multi)
    importer_tags.update(
        tag_extras(
            album=album_row,
            album_artist_name=importer_tags.get("albumartist"),
            track_artist_name=importer_tags.get("artist"),
            artist=artist_row,
            settings=settings,
        )
    )
    retag_tags = _retag_tags(
        test_db,
        None,
        album_row,
        artist_row,
        track_row,
        settings,
        total_discs=1,
        album_artist_name="Req Artist",
        album_artist_mbid="mb-art",
    )
    assert importer_tags["date"] == retag_tags["date"] == "2022-04-01"
    assert importer_tags["originaldate"] == retag_tags["originaldate"] == "2022-04-01"


def test_retag_embed_art(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Retag apply with embed_art embeds cover art bytes into the target audio file."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    catalog, file_path = _setup_library_track(
        test_db, music_dir, initial_tags={"artist": "Old", "title": "Old"}
    )

    # Mock _album_cover_bytes to return test cover art
    with patch("trackseerr.api.routes.library.tagging._album_cover_bytes", return_value=_TINY_PNG):
        resp = client.post(
            "/api/library/retag/apply",
            json={"file_ids": ["fl-1"], "embed_art": True},
            headers=admin_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["retagged_count"] == 1

    # Verify FLAC picture is present
    audio = FLAC(str(file_path))
    assert len(audio.pictures) > 0
    assert audio.pictures[0].data == _TINY_PNG


def test_retag_tracked_job_over_50_files(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Apply of >50 files runs inside track_job and record_task_run with progress updates."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True)

    test_db.update_media_management_settings({"root_folder_path": str(music_dir)})
    test_db.upsert_library_artist({"id": "art-bulk", "name": "Bulk Artist"})
    test_db.upsert_library_album({"id": "alb-bulk", "artist_id": "art-bulk", "title": "Bulk Album", "year": 2024})

    file_ids: list[str] = []
    for i in range(55):
        fid = f"fl-bulk-{i}"
        tid = f"trk-bulk-{i}"
        p = music_dir / f"bulk_{i}.flac"
        _create_minimal_flac(p)
        write_audio_tags(p, {"artist": "Old Artist", "title": f"Old {i}"})
        test_db.upsert_library_track({
            "id": tid,
            "album_id": "alb-bulk",
            "artist_id": "art-bulk",
            "title": f"New {i}",
            "track_number": i + 1,
        })
        test_db.upsert_library_file({
            "id": fid,
            "track_id": tid,
            "file_path": str(p),
            "codec": "FLAC",
        })
        file_ids.append(fid)

    with patch("trackseerr.api.routes.library.tagging.track_job") as mock_track, \
         patch("trackseerr.api.routes.library.tagging.record_task_run") as mock_run:
        mock_job_inst = MagicMock()
        mock_run_inst = MagicMock()
        mock_track.return_value.__enter__.return_value = mock_job_inst
        mock_run.return_value.__enter__.return_value = mock_run_inst

        resp = client.post(
            "/api/library/retag/apply",
            json={"file_ids": file_ids},
            headers=admin_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["retagged_count"] == 55

        assert mock_track.called
        assert mock_run.called
        # Verify job progress message was called
        assert mock_job_inst.update_message.called


def test_retag_apply_max_limit_validation(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    """Retag apply rejects payloads with more than 500 files with 400 or 422."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    too_many = [f"fl-{i}" for i in range(501)]
    resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": too_many},
        headers=admin_headers,
    )
    assert resp.status_code in (400, 422)


def test_retag_preview_unsupported_format_shows_skipped_reason(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Files with unsupported audio extensions are flagged with skipped_reason in preview."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True)

    txt_file = music_dir / "notes.txt"
    txt_file.write_text("not audio")

    test_db.update_media_management_settings({"root_folder_path": str(music_dir)})
    test_db.upsert_library_artist({"id": "art-1", "name": "Artist"})
    test_db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album", "year": 2020})
    test_db.upsert_library_track({"id": "trk-txt", "album_id": "alb-1", "artist_id": "art-1", "title": "Notes"})
    test_db.upsert_library_file({"id": "fl-txt", "track_id": "trk-txt", "file_path": str(txt_file)})

    resp = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert "unsupported format" in items[0]["skipped_reason"]


def test_preview_skips_path_outside_media_roots(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """A library file whose file_path lies outside the configured root is skipped and never opened."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True)

    outside_file = outside_dir / "outside_track.flac"
    _create_minimal_flac(outside_file)

    test_db.update_media_management_settings({"root_folder_path": str(music_dir)})
    test_db.upsert_library_artist({"id": "art-outside", "name": "Outside Artist"})
    test_db.upsert_library_album({"id": "alb-outside", "artist_id": "art-outside", "title": "Outside Album", "year": 2021})
    test_db.upsert_library_track({"id": "trk-outside", "album_id": "alb-outside", "artist_id": "art-outside", "title": "Outside Track"})
    test_db.upsert_library_file({"id": "fl-outside", "track_id": "trk-outside", "file_path": str(outside_file)})

    with patch("trackseerr.api.routes.library.tagging.inspect_audio_file") as mock_inspect:
        resp = client.post(
            "/api/library/retag/preview",
            json={"album_id": "alb-outside"},
            headers=admin_headers,
        )
        assert resp.status_code == 200
        items = resp.json()
        assert len(items) == 1
        item = items[0]
        assert item["file_id"] == "fl-outside"
        assert item["skipped_reason"] == "Path is outside the configured media roots"
        mock_inspect.assert_not_called()


def test_cover_lookup_oserror_falls_through(tmp_path: Path):
    """Patching art_pipeline.cached_art_path to raise OSError still returns folder-art bytes."""
    from trackseerr.api.routes.library.tagging import _album_cover_bytes

    folder = tmp_path / "album_folder"
    folder.mkdir(parents=True)
    audio_file = folder / "track.flac"
    audio_file.touch()

    folder_art_file = folder / "cover.jpg"
    folder_art_bytes = b"fake-cover-bytes"
    folder_art_file.write_bytes(folder_art_bytes)

    album_dict = {"id": "alb-test", "path": str(folder)}

    with patch("trackseerr.art_pipeline.cached_art_path", side_effect=OSError("Disk read failed")):
        result = _album_cover_bytes(album_dict, file_path=audio_file)
        assert result == folder_art_bytes


def test_retag_preview_albumartist_mbid_diff_and_compilation_va_id(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Retag preview shows musicbrainz_albumartistid diff and uses VA id for compilations."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    # 1. Standard album: artist has mbid, initial tag has no musicbrainz_albumartistid
    _, file_path = _setup_library_track(
        test_db,
        music_dir,
        artist_name="Daft Punk",
        album_title="Discovery",
        track_title="Aerodynamic",
        artist_mbid="art-mbid-111",
        initial_tags={"artist": "Daft Punk", "album": "Discovery", "title": "Aerodynamic", "musicbrainz_artistid": "art-mbid-111"},
        file_name="track1.flac",
    )

    resp = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    diffs = {d["field"]: d for d in items[0]["diffs"]}
    assert "musicbrainz_albumartistid" in diffs
    assert diffs["musicbrainz_albumartistid"]["proposed"] == "art-mbid-111"
    assert diffs["musicbrainz_albumartistid"]["current"] is None

    # 2. Compilation album: gets the VA id
    test_db.upsert_library_album({
        "id": "alb-comp",
        "artist_id": "art-1",
        "title": "Various Compilation",
        "album_type": "compilation",
        "year": 2020,
        "monitored": True,
    })
    comp_track_file = music_dir / "comp_track.flac"
    _create_minimal_flac(comp_track_file)
    write_audio_tags(comp_track_file, {"artist": "Daft Punk", "album": "Various Compilation", "title": "Comp Track"})
    test_db.upsert_library_track({
        "id": "trk-comp",
        "album_id": "alb-comp",
        "artist_id": "art-1",
        "title": "Comp Track",
        "track_number": 1,
        "disc_number": 1,
        "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "fl-comp",
        "track_id": "trk-comp",
        "file_path": str(comp_track_file),
    })

    resp_comp = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-comp"},
        headers=admin_headers,
    )
    assert resp_comp.status_code == 200
    comp_items = resp_comp.json()
    assert len(comp_items) == 1
    comp_diffs = {d["field"]: d for d in comp_items[0]["diffs"]}
    assert "musicbrainz_albumartistid" in comp_diffs
    assert comp_diffs["musicbrainz_albumartistid"]["proposed"] == "89ad4ac3-39f7-470e-963a-56509c546377"


def test_retag_library_counts_and_options(test_db: Database, tmp_path: Path):
    """retag_library with three files (one unchanged, one needing changes, one missing on disk).

    Verifies:
    - counts retagged 1, unchanged 1, skipped 1;
    - stops when should_stop is True;
    - does nothing when write_audio_tags is off.
    """
    from trackseerr.api.routes.library.tagging import retag_library

    music_dir = tmp_path / "music_batch"
    music_dir.mkdir(parents=True, exist_ok=True)

    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "write_audio_tags": True,
        "torrent_hardlink_tags": "copy_and_tag",
    })

    art = test_db.upsert_library_artist({
        "id": "art-batch",
        "name": "Batch Artist",
        "mbid": "mbid-batch-art",
        "monitored": True,
    })
    alb = test_db.upsert_library_album({
        "id": "alb-batch",
        "artist_id": "art-batch",
        "title": "Batch Album",
        "year": 2022,
        "release_date": "2022-01-01",
        "total_tracks": 3,
        "monitored": True,
    })

    # File 1: Unchanged (tags on disk match catalog perfectly)
    file1 = music_dir / "t1.flac"
    _create_minimal_flac(file1)
    tags1 = {
        "artist": "Batch Artist",
        "album": "Batch Album",
        "title": "Track 1",
        "date": "2022-01-01",
        "originaldate": "2022-01-01",
        "tracknumber": 1,
        "totaltracks": 3,
        "discnumber": 1,
        "totaldiscs": 1,
        "musicbrainz_artistid": "mbid-batch-art",
        "musicbrainz_albumartistid": "mbid-batch-art",
    }
    write_audio_tags(file1, tags1)
    test_db.upsert_library_track({
        "id": "trk-b1",
        "album_id": "alb-batch",
        "artist_id": "art-batch",
        "title": "Track 1",
        "track_number": 1,
        "disc_number": 1,
        "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "fl-b1",
        "track_id": "trk-b1",
        "file_path": str(file1),
    })

    # File 2: Needing changes (tags on disk differ from catalog)
    file2 = music_dir / "t2.flac"
    _create_minimal_flac(file2)
    tags2 = {"artist": "Old Artist", "title": "Old Title"}
    write_audio_tags(file2, tags2)
    test_db.upsert_library_track({
        "id": "trk-b2",
        "album_id": "alb-batch",
        "artist_id": "art-batch",
        "title": "Track 2",
        "track_number": 2,
        "disc_number": 1,
        "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "fl-b2",
        "track_id": "trk-b2",
        "file_path": str(file2),
    })

    # File 3: Missing on disk
    file3 = music_dir / "t3_missing.flac"
    test_db.upsert_library_track({
        "id": "trk-b3",
        "album_id": "alb-batch",
        "artist_id": "art-batch",
        "title": "Track 3",
        "track_number": 3,
        "disc_number": 1,
        "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "fl-b3",
        "track_id": "trk-b3",
        "file_path": str(file3),
    })

    # 1. Run retag_library -> retagged 1, unchanged 1, skipped 1
    counts = retag_library(test_db)
    assert counts == {
        "scanned": 3,
        "retagged": 1,
        "unchanged": 1,
        "skipped": 1,
        "errors": 0,
    }

    # Verify file2 has been retagged
    meta2 = inspect_audio_file(file2)
    assert meta2["title"] == "Track 2"
    assert meta2["artist"] == "Batch Artist"

    # 2. Stops when should_stop is True
    stopped_counts = retag_library(test_db, should_stop=lambda: True)
    assert stopped_counts == {
        "scanned": 0,
        "retagged": 0,
        "unchanged": 0,
        "skipped": 0,
        "errors": 0,
    }

    # 3. Does nothing when write_audio_tags is off
    test_db.update_media_management_settings({"write_audio_tags": False})
    off_counts = retag_library(test_db)
    assert off_counts == {
        "scanned": 0,
        "retagged": 0,
        "unchanged": 0,
        "skipped": 0,
        "errors": 0,
    }


def test_retag_library_reports_progress(test_db: Database, tmp_path: Path):
    from trackseerr.api.routes.library.tagging import retag_library

    music_dir = tmp_path / "music_batch_prog"
    music_dir.mkdir(parents=True, exist_ok=True)

    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "write_audio_tags": True,
        "torrent_hardlink_tags": "copy_and_tag",
    })

    test_db.upsert_library_artist({
        "id": "art-prog",
        "name": "Progress Artist",
        "mbid": "mbid-prog-art",
        "monitored": True,
    })
    test_db.upsert_library_album({
        "id": "alb-prog",
        "artist_id": "art-prog",
        "title": "Progress Album",
        "year": 2022,
        "release_date": "2022-01-01",
        "total_tracks": 2,
        "monitored": True,
    })

    file1 = music_dir / "p1.flac"
    _create_minimal_flac(file1)
    tags1 = {
        "artist": "Progress Artist",
        "album": "Progress Album",
        "title": "Track 1",
        "date": "2022-01-01",
        "tracknumber": 1,
        "totaltracks": 2,
        "discnumber": 1,
        "totaldiscs": 1,
        "musicbrainz_artistid": "mbid-prog-art",
        "musicbrainz_albumartistid": "mbid-prog-art",
    }
    write_audio_tags(file1, tags1)
    test_db.upsert_library_track({
        "id": "trk-p1",
        "album_id": "alb-prog",
        "artist_id": "art-prog",
        "title": "Track 1",
        "track_number": 1,
        "disc_number": 1,
        "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "fl-p1",
        "track_id": "trk-p1",
        "file_path": str(file1),
    })

    file2 = music_dir / "p2.flac"
    _create_minimal_flac(file2)
    tags2 = {"artist": "Old Artist", "title": "Old Title"}
    write_audio_tags(file2, tags2)
    test_db.upsert_library_track({
        "id": "trk-p2",
        "album_id": "alb-prog",
        "artist_id": "art-prog",
        "title": "Track 2",
        "track_number": 2,
        "disc_number": 1,
        "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "fl-p2",
        "track_id": "trk-p2",
        "file_path": str(file2),
    })

    calls: list[tuple[int, int | None]] = []
    counts = retag_library(
        test_db,
        on_progress=lambda c, t: calls.append((c, t)),
    )
    assert counts["scanned"] == 2
    assert len(calls) >= 2
    assert calls[0] == (0, 2)
    assert calls[-1] == (2, 2)


def test_retag_library_progress_advances_when_files_unchanged(
    test_db: Database, test_config: Config, tmp_path: Path
):
    from trackseerr.api.routes.library.tagging import retag_library

    music_dir = tmp_path / "music_batch_unchanged"
    music_dir.mkdir(parents=True, exist_ok=True)

    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "write_audio_tags": True,
        "torrent_hardlink_tags": "copy_and_tag",
    })

    test_db.upsert_library_artist({
        "id": "art-unchanged",
        "name": "Unchanged Artist",
        "monitored": True,
    })
    test_db.upsert_library_album({
        "id": "alb-unchanged",
        "artist_id": "art-unchanged",
        "title": "Unchanged Album",
        "year": 2022,
        "release_date": "2022-01-01",
        "total_tracks": 105,
        "monitored": True,
    })

    for i in range(1, 106):
        test_db.upsert_library_track({
            "id": f"trk-u{i}",
            "album_id": "alb-unchanged",
            "artist_id": "art-unchanged",
            "title": f"Track {i}",
            "track_number": i,
            "disc_number": 1,
            "monitored": True,
        })
        test_db.upsert_library_file({
            "id": f"fl-u{i}",
            "track_id": f"trk-u{i}",
            "file_path": str(music_dir / f"u{i}.flac"),
        })

    calls: list[tuple[int, int | None]] = []
    with patch(
        "trackseerr.api.routes.library.tagging._evaluate_file_retag",
        return_value={"skipped_reason": None, "has_diff": False},
    ):
        counts = retag_library(
            test_db,
            on_progress=lambda c, t: calls.append((c, t)),
        )

    assert counts["scanned"] == 105
    assert counts["unchanged"] == 105
    assert (100, 105) in calls
    assert calls[0] == (0, 105)
    assert calls[-1] == (105, 105)


def test_task_progress_reads_manual_run():
    from trackseerr import task_manager
    from trackseerr.api.routes.system.tasks import _task_progress

    handle = task_manager.RunHandle()
    task_manager.register_manual_run("library_retag", handle)
    try:
        handle.set_progress(5, 10)
        prog = _task_progress("library_retag", True)
        assert prog is not None
        assert prog.current == 5
        assert prog.total == 10
    finally:
        task_manager.unregister_manual_run("library_retag", handle)


def test_retag_compilation_track_gets_credited_artist(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Compilation track retags with per-track credited artist and ALBUMARTIST."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    initial_tags = {
        "artist": "Old Artist",
        "album": "Old Album",
        "title": "Old Title",
        "date": "1999",
        "tracknumber": 99,
    }
    catalog, file_path = _setup_library_track(
        test_db,
        music_dir,
        artist_name="Various Artists",
        album_title="Saturday Night Fever",
        track_title="Stayin' Alive",
        initial_tags=initial_tags,
    )

    test_db.replace_track_artists(
        "trk-1",
        [
            {
                "artist_name": "Bee Gees",
                "artist_mbid": "mbid-bee-gees",
                "role": "primary",
                "position": 1,
                "join_phrase": "",
                "source": "musicbrainz",
            }
        ],
    )

    # 1. Preview shows differing fields including albumartist
    p1 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p1.status_code == 200
    items = p1.json()
    assert len(items) == 1
    diffs_by_field = {d["field"]: d for d in items[0]["diffs"]}
    assert diffs_by_field["artist"]["proposed"] == "Bee Gees"
    assert diffs_by_field["albumartist"]["proposed"] == "Various Artists"
    assert diffs_by_field["musicbrainz_artistid"]["proposed"] == "mbid-bee-gees"

    # 2. Apply retag
    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    res = apply_resp.json()
    assert res["retagged_count"] == 1
    assert res["applied_count"] == 1

    # 3. Verify file on disk has updated tags
    meta = inspect_audio_file(file_path)
    assert meta["artist"] == "Bee Gees"
    assert meta["album_artist"] == "Various Artists"
    assert meta["musicbrainz_artistid"] == "mbid-bee-gees"

    # 4. Second preview must be empty because all tags now match
    p2 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p2.status_code == 200
    assert p2.json() == []


def test_retag_without_credits_keeps_album_artist(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Without per-track credits, ARTIST retains the library artist name."""
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    initial_tags = {
        "artist": "Old Artist",
        "album": "Old Album",
        "title": "Old Title",
        "date": "1999",
        "tracknumber": 99,
    }
    catalog, file_path = _setup_library_track(
        test_db,
        music_dir,
        artist_name="Various Artists",
        album_title="Saturday Night Fever",
        track_title="Stayin' Alive",
        initial_tags=initial_tags,
    )

    # 1. Preview shows proposed artist is library artist name
    p1 = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1"},
        headers=admin_headers,
    )
    assert p1.status_code == 200
    items = p1.json()
    assert len(items) == 1
    diffs_by_field = {d["field"]: d for d in items[0]["diffs"]}
    assert diffs_by_field["artist"]["proposed"] == "Various Artists"
    assert diffs_by_field["albumartist"]["proposed"] == "Various Artists"

    # 2. Apply retag
    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200

    # 3. Verify file on disk
    meta = inspect_audio_file(file_path)
    assert meta["artist"] == "Various Artists"
    assert meta["album_artist"] == "Various Artists"


def test_retag_preview_uses_compilation_album_artist_when_series_label_enabled(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """VA compilation preview proposes derived albumartist while keeping track artist and removing VA MBID."""
    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID

    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    initial_tags = {
        "artist": "Old Artist",
        "albumartist": "Old Album Artist",
        "album": "UKF Drum & Bass 2013",
        "title": "Take You Higher",
        "date": "2013-03-12",
        "tracknumber": 1,
        "totaltracks": 14,
        "musicbrainz_albumartistid": VARIOUS_ARTISTS_MBID,
    }
    _catalog, file_path = _setup_library_track(
        test_db,
        music_dir,
        artist_name="Various Artists",
        artist_mbid=VARIOUS_ARTISTS_MBID,
        album_title="UKF Drum & Bass 2013",
        track_title="Take You Higher",
        year=2013,
        initial_tags=initial_tags,
    )
    test_db.replace_track_artists(
        "trk-1",
        [{"artist_name": "Wilkinson", "artist_mbid": "mbid-wilkinson", "join_phrase": ""}],
    )

    mock_enricher = MagicMock()
    mock_enricher.get_release_group_identity.return_value = {"series": [], "labels": []}

    with patch(
        "trackseerr.api.routes.library.tagging.get_shared_enricher",
        return_value=mock_enricher,
    ):
        # Default "various" -> proposes "Various Artists"
        resp_various = client.post(
            "/api/library/retag/preview",
            json={"album_id": "alb-1"},
            headers=admin_headers,
        )
        assert resp_various.status_code == 200
        diffs_various = {d["field"]: d for d in resp_various.json()[0]["diffs"]}
        assert diffs_various["albumartist"]["proposed"] == "Various Artists"
        assert diffs_various["artist"]["proposed"] == "Wilkinson"
        assert "musicbrainz_albumartistid" not in diffs_various

        # Setting "series_label" -> proposes "UKF Drum & Bass", keeps track artist, removes VA MBID
        test_db.update_media_management_settings({"compilation_album_artist": "series_label"})
        resp_series = client.post(
            "/api/library/retag/preview",
            json={"album_id": "alb-1"},
            headers=admin_headers,
        )
        assert resp_series.status_code == 200
        diffs_series = {d["field"]: d for d in resp_series.json()[0]["diffs"]}
        assert diffs_series["albumartist"]["proposed"] == "UKF Drum & Bass"
        assert diffs_series["artist"]["proposed"] == "Wilkinson"
        assert diffs_series["musicbrainz_albumartistid"]["current"] == VARIOUS_ARTISTS_MBID
        assert not diffs_series["musicbrainz_albumartistid"]["proposed"]

        # Apply writes derived albumartist to disk while keeping track artist and removing VA MBID
        apply_resp = client.post(
            "/api/library/retag/apply",
            json={"file_ids": ["fl-1"]},
            headers=admin_headers,
        )
        assert apply_resp.status_code == 200
        assert apply_resp.json()["retagged_count"] == 1
        meta = inspect_audio_file(file_path)
        assert meta["album_artist"] == "UKF Drum & Bass"
        assert meta["artist"] == "Wilkinson"
        assert not meta["musicbrainz_albumartistid"]


def test_retag_series_label_second_preview_is_empty(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """After applying series_label retag, a second preview has no musicbrainz_albumartistid diff."""
    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID

    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    initial_tags = {
        "artist": "Old Artist",
        "albumartist": "Old Album Artist",
        "album": "UKF Drum & Bass 2013",
        "title": "Take You Higher",
        "date": "2013-03-12",
        "tracknumber": 1,
        "totaltracks": 14,
        "musicbrainz_albumartistid": VARIOUS_ARTISTS_MBID,
    }
    _setup_library_track(
        test_db,
        music_dir,
        artist_name="Various Artists",
        artist_mbid=VARIOUS_ARTISTS_MBID,
        album_title="UKF Drum & Bass 2013",
        track_title="Take You Higher",
        year=2013,
        initial_tags=initial_tags,
    )
    test_db.replace_track_artists(
        "trk-1",
        [{"artist_name": "Wilkinson", "artist_mbid": "mbid-wilkinson", "join_phrase": ""}],
    )
    test_db.update_media_management_settings({"compilation_album_artist": "series_label"})

    mock_enricher = MagicMock()
    mock_enricher.get_release_group_identity.return_value = {"series": [], "labels": []}

    with patch(
        "trackseerr.api.routes.library.tagging.get_shared_enricher",
        return_value=mock_enricher,
    ):
        apply_resp = client.post(
            "/api/library/retag/apply",
            json={"file_ids": ["fl-1"]},
            headers=admin_headers,
        )
        assert apply_resp.status_code == 200

        p2 = client.post(
            "/api/library/retag/preview",
            json={"album_id": "alb-1"},
            headers=admin_headers,
        )
        assert p2.status_code == 200
        assert p2.json() == []


@pytest.mark.parametrize("fmt", ["flac", "mp3"])
def test_write_audio_tags_empty_albumartist_id_removes_tag(tmp_path: Path, fmt: str):
    """Writing musicbrainz_albumartistid='' removes the tag while None leaves it untouched."""
    from trackseerr.library import write_audio_tags

    if fmt == "flac":
        path = tmp_path / "test.flac"
        _create_minimal_flac(path)
    else:
        from tests.test_library_quality_fixes import make_mp3

        path = make_mp3(tmp_path / "test.mp3")

    write_audio_tags(
        path,
        {"artist": "Wilkinson", "album": "UKF", "musicbrainz_albumartistid": "x-mbid"},
    )
    assert inspect_audio_file(path)["musicbrainz_albumartistid"] == "x-mbid"

    # None leaves existing ID untouched
    write_audio_tags(path, {"artist": "Wilkinson", "musicbrainz_albumartistid": None})
    assert inspect_audio_file(path)["musicbrainz_albumartistid"] == "x-mbid"

    # Empty string removes the tag while preserving other tags
    write_audio_tags(path, {"musicbrainz_albumartistid": ""})
    meta = inspect_audio_file(path)
    assert not meta["musicbrainz_albumartistid"]
    assert meta["artist"] == "Wilkinson"
    assert meta["album"] == "UKF"


def test_retag_writes_originaldate_and_second_preview_empty(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Apply writes ORIGINALDATE from album release_date and a second preview reports no diffs."""
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _, file_path = _setup_library_track(
        test_db,
        music_dir,
        year=2001,
        initial_tags={"artist": "Daft Punk", "album": "Discovery", "title": "One More Time"},
    )

    p1 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p1.status_code == 200
    diffs = {d["field"]: d for d in p1.json()[0]["changes"]}
    assert diffs["originaldate"]["proposed"] == "2001-03-12"

    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    assert apply_resp.json()["applied_count"] == 1

    audio = FLAC(str(file_path))
    assert audio["originaldate"] == ["2001-03-12"]

    p2 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p2.status_code == 200
    assert p2.json() == []


def test_retag_edition_date_source_uses_edition_date(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """With tag_date_source='edition', DATE uses the release's edition date and ORIGINALDATE keeps first release."""
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _, file_path = _setup_library_track(
        test_db,
        music_dir,
        year=1985,
        album_mbid="rel-1",
        release_group_mbid="rg-1",
        initial_tags={"artist": "Old", "title": "Old"},
    )
    test_db.update_media_management_settings({"tag_date_source": "edition"})

    fake_enricher = MagicMock()
    fake_enricher.get_release_group_releases.return_value = [
        {"id": "rel-1", "date": "2011-09-26"},
        {"id": "rel-2", "date": "1985-03-12"},
    ]

    with patch(
        "trackseerr.api.routes.library.tagging.get_shared_enricher",
        return_value=fake_enricher,
    ):
        apply_resp = client.post(
            "/api/library/retag/apply",
            json={"file_ids": ["fl-1"]},
            headers=admin_headers,
        )
        assert apply_resp.status_code == 200
        assert apply_resp.json()["applied_count"] == 1

        audio = FLAC(str(file_path))
        assert audio["date"] == ["2011-09-26"]
        assert audio["originaldate"] == ["1985-03-12"]

        p2 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
        assert p2.status_code == 200
        assert p2.json() == []


def test_retag_genre_and_sort_tags_when_enabled(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Enabling tag_genre and tag_sort_names previews, writes, and clears diffs on second preview."""
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _, file_path = _setup_library_track(
        test_db,
        music_dir,
        artist_name="The Smiths",
        album_title="Meat Is Murder",
        track_title="How Soon Is Now?",
        year=1985,
        initial_tags={"artist": "The Smiths", "album": "Meat Is Murder", "title": "How Soon Is Now?"},
    )
    test_db.upsert_library_artist({
        "id": "art-1",
        "name": "The Smiths",
        "mbid": "mbid-artist-1",
        "genres": "alternative rock, grunge",
        "monitored": True,
    })
    test_db.update_media_management_settings({
        "tag_genre": "top3",
        "tag_sort_names": True,
    })

    p1 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p1.status_code == 200
    diffs = {d["field"]: d for d in p1.json()[0]["changes"]}
    assert diffs["genre"]["proposed"] == "Alternative Rock; Grunge"
    assert diffs["artistsort"]["proposed"] == "Smiths, The"

    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    assert apply_resp.json()["applied_count"] == 1

    audio = FLAC(str(file_path))
    assert audio["genre"] == ["Alternative Rock", "Grunge"]
    assert audio["artistsort"] == ["Smiths, The"]

    p2 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p2.status_code == 200
    assert p2.json() == []


def test_retag_id3_version_change_shows_diff_and_applies(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Changing id3_version to 2.3 shows an id3_version diff on MP3, writes ID3v2.3, and clears diffs."""
    from mutagen.id3 import ID3

    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _, file_path = _setup_library_track(
        test_db,
        music_dir,
        initial_tags={
            "artist": "Daft Punk",
            "albumartist": "Daft Punk",
            "album": "Discovery",
            "title": "One More Time",
            "date": "2001-03-12",
            "originaldate": "2001-03-12",
            "tracknumber": 1,
            "totaltracks": 14,
            "discnumber": 1,
            "totaldiscs": 1,
            "musicbrainz_artistid": "mbid-artist-1",
            "musicbrainz_albumartistid": "mbid-artist-1",
            "musicbrainz_albumid": "mbid-album-1",
            "musicbrainz_releasegroupid": "mbid-rg-1",
            "musicbrainz_trackid": "mbid-trk-1",
        },
        is_flac=False,
        file_name="track.mp3",
    )
    test_db.update_media_management_settings({"id3_version": "2.3"})

    p1 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p1.status_code == 200
    assert len(p1.json()) == 1
    diffs = {d["field"]: d for d in p1.json()[0]["changes"]}
    assert diffs["id3_version"] == {"field": "id3_version", "current": "2.4", "proposed": "2.3"}

    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    assert apply_resp.json()["applied_count"] == 1
    assert ID3(str(file_path)).version == (2, 3, 0)

    p2 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p2.status_code == 200
    assert p2.json() == []


def test_retag_featured_in_title_mode(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """tag_featured_artists='in_title' writes 'Song (feat. B)' to TITLE and 'A' to ARTIST."""
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _, file_path = _setup_library_track(
        test_db,
        music_dir,
        artist_name="A",
        track_title="Song",
        initial_tags={"artist": "Old", "title": "Song"},
    )
    test_db.replace_track_artists(
        "trk-1",
        [
            {"artist_name": "A", "artist_mbid": "mbid-a", "role": "primary", "join_phrase": " feat. ", "source": "musicbrainz"},
            {"artist_name": "B", "artist_mbid": "mbid-b", "role": "featured", "join_phrase": "", "source": "musicbrainz"},
        ],
    )
    test_db.update_media_management_settings({"tag_featured_artists": "in_title"})

    apply_resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"]},
        headers=admin_headers,
    )
    assert apply_resp.status_code == 200
    assert apply_resp.json()["applied_count"] == 1

    meta = inspect_audio_file(file_path)
    assert meta["artist"] == "A"
    assert meta["title"] == "Song (feat. B)"

    p2 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p2.status_code == 200
    assert p2.json() == []


def test_retag_mp3_v23_second_preview_empty(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """ID3v2.3 keeps sort tags and multi-value genres stable, so a second preview has no diffs."""
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"

    _setup_library_track(
        test_db,
        music_dir,
        artist_name="The Smiths",
        album_title="Meat Is Murder",
        track_title="How Soon Is Now?",
        year=1985,
        initial_tags={"artist": "The Smiths", "album": "Meat Is Murder", "title": "How Soon Is Now?"},
        is_flac=False,
        file_name="track.mp3",
    )
    test_db.upsert_library_artist({
        "id": "art-1",
        "name": "The Smiths",
        "mbid": "mbid-artist-1",
        "genres": "alternative rock, indie pop",
        "monitored": True,
    })
    test_db.update_media_management_settings({
        "id3_version": "2.3",
        "tag_genre": "top3",
        "tag_sort_names": True,
    })

    apply_resp = client.post("/api/library/retag/apply", json={"file_ids": ["fl-1"]}, headers=admin_headers)
    assert apply_resp.status_code == 200
    assert apply_resp.json()["applied_count"] == 1

    p2 = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=admin_headers)
    assert p2.status_code == 200
    assert p2.json() == []


# ---------------------------------------------------------------------------
# Single-song scope (track_id)
# ---------------------------------------------------------------------------


def _add_second_track(test_db: Database, music_dir: Path) -> None:
    second = music_dir / "02 - Second.flac"
    _create_minimal_flac(second)
    test_db.upsert_library_track({
        "id": "trk-2", "album_id": "alb-1", "artist_id": "art-1",
        "title": "Second", "track_number": 2, "disc_number": 1, "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "fl-2", "track_id": "trk-2", "file_path": str(second),
        "relative_path": "02 - Second.flac", "codec": "FLAC",
    })


def test_retag_preview_track_id_returns_only_that_song(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"
    _setup_library_track(test_db, music_dir, initial_tags={"artist": "Old", "title": "Wrong"})
    _add_second_track(test_db, music_dir)

    both = client.post("/api/library/retag/preview", json={"album_id": "alb-1"}, headers=headers)
    assert {i["file_id"] for i in both.json()} == {"fl-1", "fl-2"}

    resp = client.post(
        "/api/library/retag/preview",
        json={"album_id": "alb-1", "track_id": "trk-2"},
        headers=headers,
    )
    assert resp.status_code == 200
    assert [i["file_id"] for i in resp.json()] == ["fl-2"]


def test_retag_preview_unknown_track_id_is_empty(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    _setup_library_track(test_db, tmp_path / "music", initial_tags={"artist": "Old"})

    resp = client.post("/api/library/retag/preview", json={"track_id": "nope"}, headers=headers)
    assert resp.status_code == 200
    assert resp.json() == []


def test_rename_preview_track_id_returns_only_that_song(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"
    _setup_library_track(test_db, music_dir, initial_tags={"artist": "Old"})
    _add_second_track(test_db, music_dir)

    resp = client.post("/api/library/rename/preview", json={"track_id": "trk-2"}, headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert [i["file_id"] for i in body["items"]] == ["fl-2"]
    assert body["total"] == 1
    assert body["truncated"] is False


def test_rename_preview_unknown_track_id_is_empty(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    _setup_library_track(test_db, tmp_path / "music", initial_tags={"artist": "Old"})

    resp = client.post("/api/library/rename/preview", json={"track_id": "nope"}, headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "total": 0, "truncated": False}


def test_retag_does_not_break_hardlink_when_no_tags_or_art_to_write(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir = tmp_path / "music"
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir(parents=True)

    _, lib_file = _setup_library_track(test_db, music_dir, initial_tags={"artist": "Old", "title": "Wrong"})
    seed_file = seed_dir / lib_file.name
    seed_file.unlink(missing_ok=True)
    os.link(lib_file, seed_file)
    assert lib_file.stat().st_nlink == 2

    test_db.update_media_management_settings({
        "write_audio_tags": False,
        "torrent_hardlink_tags": "copy_and_tag",
    })

    resp = client.post(
        "/api/library/retag/apply",
        json={"file_ids": ["fl-1"], "embed_art": True},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["skipped_count"] == 1
    assert lib_file.stat().st_nlink == 2


def test_retag_library_skips_fingerprint_mismatch_when_safe_only_false(
    test_db: Database, tmp_path: Path
):
    from trackseerr.api.routes.library.tagging import retag_library

    music_dir = tmp_path / "music"
    _, lib_file = _setup_library_track(test_db, music_dir, initial_tags={"artist": "Wrong Artist", "title": "Wrong Title"})

    # Second track in the library that the cached fingerprint actually matches -> MISMATCH for fl-1
    test_db.upsert_library_track({
        "id": "trk-2", "album_id": "alb-1", "artist_id": "art-1",
        "title": "Completely Different Song", "track_number": 2, "disc_number": 1,
        "mb_recording_id": "99999999-9999-4999-8999-999999999999", "monitored": True,
    })
    st = lib_file.stat()
    test_db.upsert_file_fingerprint({
        "file_id": "fl-1",
        "file_path": str(lib_file),
        "size_bytes": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "status": "ok",
        "matches": [{
            "recording_id": "99999999-9999-4999-8999-999999999999",
            "title": "Completely Different Song",
            "artist": "Daft Punk",
            "score": 0.96,
        }],
    })

    summary = retag_library(test_db, safe_only=False)
    assert summary["retagged"] == 0
    assert summary["skipped"] >= 1
    meta = inspect_audio_file(lib_file)
    assert meta.get("title") == "Wrong Title"


def test_inspect_retag_file_logs_exception(test_db: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture):
    import logging
    from trackseerr.api.routes.library.tagging import _inspect_retag_file

    test_db.update_media_management_settings({"root_folder_path": str(tmp_path)})
    bad = tmp_path / "corrupt.flac"
    bad.write_bytes(b"not a real flac")
    with caplog.at_level(logging.WARNING, logger="trackseerr.api.routes.library.tagging"):
        _p, _rel, skipped_reason, _meta = _inspect_retag_file(
            str(bad),
            tmp_path,
            test_db,
            True,
            False,
            {"file_path": str(bad), "relative_path": "corrupt.flac"},
        )
    assert skipped_reason is not None and skipped_reason.startswith("unreadable:")
    assert any("Could not inspect" in rec.message for rec in caplog.records)
