"""Tests for Plex ``media.rate`` webhook handling in ``trackseerr.api.routes.scrobbles``."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from plexapi.exceptions import NotFound

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.config import Config
from trackseerr.storage import Database
from trackseerr.media_servers import registry


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "test.db")
    yield d
    d.close()


@pytest.fixture()
def config(tmp_path):
    cfg = Config(plex_url="http://plex.local:32400", plex_token="test-token")
    cfg.db_path = str(tmp_path / "test.db")
    return cfg


@pytest.fixture()
def users(db):
    db.upsert_user("u-admin", "ronadmin", "admin", is_admin=True)
    db.upsert_user("1001", "Alice", "plex", is_admin=False)
    return db


def make_client(db, config) -> TestClient:
    app = create_app(config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    return TestClient(app)


def webhook_url(db) -> str:
    return f"/api/scrobbles/plex?token={db.get_plex_webhook_secret()}"


def multipart_body(payload: dict, boundary: str = "XBOUNDARYX") -> tuple[bytes, str]:
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="payload"\r\n\r\n'
        f"{json.dumps(payload)}\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="thumb"; filename="a.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode() + b"\xff\xd8\x00\x01binary\r\n" + f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def rate_payload(
    rating: object = 2,
    account_id: int = 1001,
    title: str = "Alice",
    server_uuid: str = "plex-uuid-1",
    **meta,
) -> dict:
    metadata = {
        "type": "track",
        "title": "Bad Song",
        "grandparentTitle": "Some Artist",
        "parentTitle": "Some Album",
        "ratingKey": "555",
    }
    metadata.update(meta)
    payload: dict = {
        "event": "media.rate",
        "Account": {"id": account_id, "title": title},
        "Server": {"uuid": server_uuid, "title": "MyPlex"},
        "Metadata": metadata,
    }
    if rating is not None:
        payload["rating"] = rating
    return payload


def make_plex_record(
    *,
    roles: tuple[str, ...] = (registry.ROLE_SCROBBLES, registry.ROLE_RATING_ISSUES),
    rating_issue_max_stars: int = 1,
    server_uuid: str = "plex-uuid-1",
) -> registry.ServerRecord:
    return registry.ServerRecord(
        id="srv-plex-1",
        kind="plex",
        name="MyPlex",
        enabled=True,
        roles=roles,
        is_login=True,
        url="http://plex.local:32400",
        source="db",
        rating_issue_max_stars=rating_issue_max_stars,
    )


def make_mock_adapter(
    rec: registry.ServerRecord,
    *,
    file_path: str = "/music/artist/track.flac",
    fetch_exc: Exception | None = None,
    server_uuid: str = "plex-uuid-1",
):
    server = MagicMock()
    if fetch_exc is not None:
        server.fetchItem.side_effect = fetch_exc
    else:
        part = SimpleNamespace(file=file_path)
        media = SimpleNamespace(parts=[part])
        server.fetchItem.return_value = SimpleNamespace(media=[media])
    adapter = MagicMock()
    adapter.record = rec
    adapter.plex_extras.return_value = SimpleNamespace(server=server, machine_identifier=server_uuid)
    return adapter


def _post_rate(tc: TestClient, db: Database, payload: dict):
    body, ctype = multipart_body(payload)
    return tc.post(webhook_url(db), content=body, headers={"content-type": ctype})


def test_rate_event_creates_issue(db, config, users):
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
        patch.object(registry, "media_servers", return_value=[(rec, adapter)]),
    ):
        r = _post_rate(tc, db, rate_payload(rating=2))
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "flagged"
    assert data["issue_id"]
    issues = db.list_issues(status="open")
    assert len(issues) == 1
    assert issues[0]["issue_type"] == "low_rating"
    assert issues[0]["user_id"] == "1001"


def test_rate_above_threshold_ignored(db, config, users):
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
    ):
        r = _post_rate(tc, db, rate_payload(rating=6))
    assert r.status_code == 200
    assert r.json() == {"status": "ignored"}
    assert db.list_issues(status="open") == []


def test_rate_cleared_ignored(db, config, users):
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
    ):
        r_zero = _post_rate(tc, db, rate_payload(rating=0))
        r_missing = _post_rate(tc, db, rate_payload(rating=None))
    assert r_zero.status_code == 200 and r_zero.json() == {"status": "ignored"}
    assert r_missing.status_code == 200 and r_missing.json() == {"status": "ignored"}
    assert db.list_issues(status="open") == []


def test_rate_role_off_ignored(db, config, users):
    rec = make_plex_record(roles=(registry.ROLE_SCROBBLES,))
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
    ):
        r = _post_rate(tc, db, rate_payload(rating=2))
    assert r.status_code == 200
    assert r.json() == {"status": "ignored"}
    assert db.list_issues(status="open") == []


def test_rate_repeat_is_known(db, config, users):
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
        patch.object(registry, "media_servers", return_value=[(rec, adapter)]),
    ):
        r1 = _post_rate(tc, db, rate_payload(rating=2))
        r2 = _post_rate(tc, db, rate_payload(rating=2))
    assert r1.status_code == 200 and r1.json()["status"] == "flagged"
    assert r2.status_code == 200 and r2.json() == {"status": "known"}
    assert len(db.list_issues(status="open")) == 1


def test_rate_works_without_scrobble_role(db, config, users):
    rec = make_plex_record(roles=(registry.ROLE_RATING_ISSUES,), rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
        patch.object(registry, "media_servers", return_value=[(rec, adapter)]),
    ):
        r = _post_rate(tc, db, rate_payload(rating=2))
    assert r.status_code == 200
    assert r.json()["status"] == "flagged"
    assert len(db.list_issues(status="open")) == 1


def test_rate_fetch_failure_still_flags(db, config, users):
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec, fetch_exc=NotFound("missing"))
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
        patch.object(registry, "media_servers", return_value=[(rec, adapter)]),
    ):
        r = _post_rate(tc, db, rate_payload(rating=2))
    assert r.status_code == 200
    assert r.json()["status"] == "flagged"
    issues = db.list_issues(status="open")
    assert len(issues) == 1
    assert issues[0].get("track_id") is None


def test_rate_path_lookup_uses_registry_pairs(db, config, users):
    from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryTrack

    db.upsert_library_artist(LibraryArtist(id="artist-1", name="Artist", monitored=True))
    db.upsert_library_album(LibraryAlbum(id="album-1", artist_id="artist-1", title="Album"))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="album-1",
            artist_id="artist-1",
            title="Track",
            track_number=1,
        )
    )
    db.upsert_library_file(
        {
            "track_id": "trk-1",
            "album_id": "album-1",
            "artist_id": "artist-1",
            "file_path": "/music/artist/track.flac",
        }
    )
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec, file_path="/music/artist/track.flac")
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
        patch.object(registry, "media_servers", return_value=[(rec, adapter)]),
    ):
        r = _post_rate(tc, db, rate_payload(rating=2))
    assert r.status_code == 200
    assert r.json()["status"] == "flagged"
    issues = db.list_issues(status="open")
    assert len(issues) == 1
    assert issues[0]["track_id"] == "trk-1"


def test_blank_rating_key_ignored(db, config, users):
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    missing_key_payload = rate_payload(rating=2)
    missing_key_payload["Metadata"].pop("ratingKey")
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
    ):
        r_empty = _post_rate(tc, db, rate_payload(rating=2, ratingKey=""))
        r_space = _post_rate(tc, db, rate_payload(rating=2, ratingKey="   "))
        r_missing = _post_rate(tc, db, missing_key_payload)
    assert r_empty.status_code == 200 and r_empty.json() == {"status": "ignored"}
    assert r_space.status_code == 200 and r_space.json() == {"status": "ignored"}
    assert r_missing.status_code == 200 and r_missing.json() == {"status": "ignored"}
    assert db.list_issues(status="open") == []


def test_linked_user_resolved_by_account_title(db, config, users):
    db.upsert_user("u-linked", "trackseerr_bob", "local", is_admin=False)
    rec = make_plex_record(rating_issue_max_stars=1)
    db.insert_media_server_row(
        {
            "id": rec.id,
            "kind": rec.kind,
            "name": rec.name,
            "url": rec.url,
            "api_key": "tok",
        }
    )
    db.link_server_user("u-linked", rec.id, "plex-999", "PlexBob", source="manual")
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
    ):
        r = _post_rate(tc, db, rate_payload(rating=2, account_id=9999, title="plexbob"))
    assert r.status_code == 200
    assert r.json()["status"] == "flagged"
    issues = db.list_issues(status="open")
    assert len(issues) == 1
    assert issues[0]["user_id"] == "u-linked"


def test_cleared_rating_forgets_flag(db, config, users):
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec)
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=adapter),
    ):
        r1 = _post_rate(tc, db, rate_payload(rating=2, ratingKey="555"))
        assert r1.status_code == 200 and r1.json()["status"] == "flagged"
        assert db.get_rating_flag(rec.id, "1001", "555") is not None

        # Clearing rating (0) removes unqueued flag.
        r2 = _post_rate(tc, db, rate_payload(rating=0, ratingKey="555"))
        assert r2.status_code == 200 and r2.json() == {"status": "ignored"}
        assert db.get_rating_flag(rec.id, "1001", "555") is None

        # Rating above limit also removes unqueued flag.
        r3 = _post_rate(tc, db, rate_payload(rating=2, ratingKey="555"))
        assert r3.status_code == 200 and r3.json()["status"] == "flagged"
        r4 = _post_rate(tc, db, rate_payload(rating=8, ratingKey="555"))
        assert r4.status_code == 200 and r4.json() == {"status": "ignored"}
        assert db.get_rating_flag(rec.id, "1001", "555") is None

        # Flag with clear_requested=1 is preserved.
        r5 = _post_rate(tc, db, rate_payload(rating=2, ratingKey="556"))
        issue_id = r5.json()["issue_id"]
        db.request_rating_clear(issue_id)
        r6 = _post_rate(tc, db, rate_payload(rating=0, ratingKey="556"))
        assert r6.status_code == 200 and r6.json() == {"status": "ignored"}
        pending = db.get_rating_flag(rec.id, "1001", "556")
        assert pending is not None and pending["clear_requested"] == 1


def test_uncached_adapter_still_fetches_path(db, config, users):
    from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryTrack

    db.upsert_library_artist(LibraryArtist(id="artist-1", name="Artist", monitored=True))
    db.upsert_library_album(LibraryAlbum(id="album-1", artist_id="artist-1", title="Album"))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-uncached",
            album_id="album-1",
            artist_id="artist-1",
            title="Track",
            track_number=1,
        )
    )
    db.upsert_library_file(
        {
            "track_id": "trk-uncached",
            "album_id": "album-1",
            "artist_id": "artist-1",
            "file_path": "/music/artist/uncached.flac",
        }
    )
    rec = make_plex_record(rating_issue_max_stars=1)
    adapter = make_mock_adapter(rec, file_path="/music/artist/uncached.flac")
    tc = make_client(db, config)
    with (
        patch.object(registry, "is_installed", return_value=True),
        patch.object(registry, "records", return_value=[rec]),
        patch.object(registry, "cached_adapter", return_value=None),
        patch.object(registry, "build_adapter", return_value=adapter) as build_mock,
    ):
        r = _post_rate(tc, db, rate_payload(rating=2))
    assert r.status_code == 200
    assert r.json()["status"] == "flagged"
    assert build_mock.call_count >= 1
    issues = db.list_issues(status="open")
    assert len(issues) == 1
    assert issues[0]["track_id"] == "trk-uncached"
