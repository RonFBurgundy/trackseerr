"""Tests for automatic issue resolution on replacement import and fix-started notes."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr.acquisition_import import record_import_events
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.backlog_worker import backlog_worker
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    MediaIssue,
    MusicRequest,
    RequestStatus,
)
from trackseerr.storage import Database
from tests.test_governance_and_issues import (  # noqa: F401  (fixtures)
    _auth_headers,
    seeded_users,
    test_config,
    test_db,
)


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


@pytest.fixture
def client(test_db, test_config, seeded_users):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return TestClient(app)


@pytest.fixture
def hdr(test_db, test_config, seeded_users):
    return {name: _auth_headers(user, test_db, test_config) for name, user in seeded_users.items()}


def _seed_library_track(db: Database, *, with_download: bool = False) -> None:
    db.upsert_user("user-1", "bob", "b@example.com")
    db.upsert_library_artist({"id": "ar-1", "name": "Daft Punk", "clean_name": "daft punk", "monitored": True})
    db.upsert_library_album(
        {
            "id": "al-1",
            "artist_id": "ar-1",
            "title": "Random Access Memories",
            "clean_title": "random access memories",
            "year": 2013,
            "monitored": True,
        }
    )
    db.upsert_library_track(
        {
            "id": "t-1",
            "album_id": "al-1",
            "artist_id": "ar-1",
            "title": "Get Lucky",
            "clean_title": "get lucky",
            "track_number": 3,
            "disc_number": 1,
            "monitored": True,
        }
    )
    db.upsert_library_file(
        {
            "id": "f-old",
            "track_id": "t-1",
            "file_path": "/music/Daft Punk/Random Access Memories/03 - Get Lucky.mp3",
            "relative_path": "03 - Get Lucky.mp3",
            "codec": "MP3",
            "quality_name": "MP3 320",
            "size_bytes": 1000,
            "cutoff_met": True,
        }
    )
    if with_download:
        db.create_download_client(
            DownloadClientConfig(
                id="c1",
                name="SAB",
                driver_type=DownloadDriverType.SABNZBD,
                host_url="http://s:8080",
                api_key="k",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-1",
                user_id="user-1",
                item_type="track",
                title="Get Lucky",
                artist="Daft Punk",
                album="Random Access Memories",
                status=RequestStatus.PROCESSING,
            )
        )
        db.create_active_download(
            ActiveDownload(
                id="dl-1",
                title="Get Lucky",
                artist="Daft Punk",
                client_id="c1",
                download_hash="h",
                status=DownloadStatus.DOWNLOADING.value,
                request_id="req-1",
                track_id="t-1",
                album_id="al-1",
            )
        )


def _create_issue(
    db: Database,
    issue_id: str,
    *,
    user_id: str = "user-1",
    issue_type: str = "corrupted_file",
    status: str = "open",
    track_id: str | None = None,
    album_id: str | None = None,
    media_title: str = "Get Lucky",
) -> dict:
    payload = MediaIssue(
        id=issue_id,
        user_id=user_id,
        media_title=media_title,
        artist="Daft Punk",
        issue_type=issue_type,
        problem_details="details",
        status=status,
    ).to_dict()
    payload["track_id"] = track_id
    payload["album_id"] = album_id
    return db.create_issue(payload)


def _import_replacement(db: Database, *, replaced_rows: list[dict], download_id: str | None = None) -> None:
    item = {"title": "Get Lucky [FLAC]", "request_id": "req-1" if download_id else None}
    if download_id:
        item["id"] = download_id
    record_import_events(
        db,
        item=item,
        track_id="t-1",
        placed=Path("/music/Daft Punk/Random Access Memories/03 - Get Lucky.flac"),
        quality="FLAC",
        meta={"codec": "FLAC"},
        replaced_rows=replaced_rows,
    )


def test_replacement_resolves_track_issue(db):
    _seed_library_track(db)
    _create_issue(db, "iss-1", track_id="t-1", album_id="al-1", issue_type="corrupted_file")

    _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])

    issue = db.get_issue("iss-1")
    assert issue["status"] == "resolved"
    assert issue["resolved_at"] is not None
    comments = db.list_issue_comments("iss-1")
    assert len(comments) == 1
    assert comments[0]["is_system"] == 1
    assert "Closed automatically" in comments[0]["body"]
    assert "MP3 320 -> FLAC" in comments[0]["body"]


def test_first_import_without_replacement_leaves_issue(db):
    _seed_library_track(db)
    _create_issue(db, "iss-1", track_id="t-1", album_id="al-1", issue_type="corrupted_file")

    _import_replacement(db, replaced_rows=[])

    issue = db.get_issue("iss-1")
    assert issue["status"] == "open"
    assert db.list_issue_comments("iss-1") == []


def test_low_rating_issue_resolved(db):
    _seed_library_track(db)
    _create_issue(db, "iss-1", track_id="t-1", issue_type="low_rating")

    _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])

    assert db.get_issue("iss-1")["status"] == "resolved"


def test_unrelated_types_untouched(db):
    _seed_library_track(db)
    for idx, issue_type in enumerate(("request_stuck", "playlist_match", "other"), start=1):
        _create_issue(db, f"iss-{idx}", track_id="t-1", issue_type=issue_type)

    _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])

    for idx in (1, 2, 3):
        issue = db.get_issue(f"iss-{idx}")
        assert issue["status"] == "open"
        assert db.list_issue_comments(f"iss-{idx}") == []


def test_album_issue_comment_only(db):
    _seed_library_track(db)
    _create_issue(
        db,
        "iss-alb",
        album_id="al-1",
        track_id=None,
        issue_type="audio_quality",
        media_title="Random Access Memories",
    )

    _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])

    issue = db.get_issue("iss-alb")
    assert issue["status"] == "in_progress"
    assert issue["resolved_at"] is None
    comments = db.list_issue_comments("iss-alb")
    assert len(comments) == 1
    assert "Replaced Get Lucky: MP3 320 -> FLAC." in comments[0]["body"]


def test_replacement_issue_from_download_resolved(db):
    _seed_library_track(db, with_download=True)
    _create_issue(db, "iss-unlinked", track_id=None, album_id=None, issue_type="other")
    db.record_download_grab("dl-1", replacement_issue_id="iss-unlinked")

    _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}], download_id="dl-1")

    issue = db.get_issue("iss-unlinked")
    assert issue["status"] == "resolved"
    comments = db.list_issue_comments("iss-unlinked")
    assert any("Closed automatically" in c["body"] for c in comments)


def test_resolved_issue_not_touched(db):
    _seed_library_track(db)
    _create_issue(db, "iss-res", track_id="t-1", issue_type="corrupted_file", status="resolved")
    _create_issue(db, "iss-wf", track_id="t-1", issue_type="wrong_release", status="wont_fix")

    _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])

    assert db.list_issue_comments("iss-res") == []
    assert db.list_issue_comments("iss-wf") == []


def test_db_error_never_raises(db):
    _seed_library_track(db)
    with patch.object(db, "list_open_issues_for_items", side_effect=sqlite3.OperationalError("db locked")):
        _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])


def test_reject_current_marks_issue_in_progress(client, hdr, test_db, seeded_users):
    test_db.upsert_library_artist({"id": "ar-1", "name": "Daft Punk"})
    test_db.upsert_library_album({"id": "al-1", "artist_id": "ar-1", "title": "Random Access Memories"})
    test_db.upsert_library_track(
        {"id": "t-1", "album_id": "al-1", "artist_id": "ar-1", "title": "Get Lucky", "track_number": 3}
    )
    test_db.upsert_library_file(
        {
            "id": "f-1",
            "track_id": "t-1",
            "file_path": "/music/t-1.flac",
            "relative_path": "t-1.flac",
            "codec": "flac",
            "quality_name": "FLAC",
            "size_bytes": 1000,
        }
    )
    test_db.record_download_event(
        "imported",
        track_id="t-1",
        release_title="Bad.Release.FLAC",
        info_hash="ABCDEF",
        artist="Daft Punk",
    )
    _create_issue(db=test_db, issue_id="iss-1", user_id=seeded_users["alice"]["id"], track_id="t-1", album_id="al-1")

    with patch.object(backlog_worker, "queue_wanted_search", return_value={"queued": 1}):
        res = client.post("/api/library/track/t-1/reject-current", headers=hdr["admin"])

    assert res.status_code == 200, res.text
    issue = test_db.get_issue("iss-1")
    assert issue["status"] == "in_progress"
    comments = test_db.list_issue_comments("iss-1")
    assert any("blocklisted the current release" in c["body"] for c in comments)


def test_album_search_marks_album_issues(client, hdr, test_db, seeded_users):
    test_db.upsert_library_artist({"id": "ar-1", "name": "Daft Punk"})
    test_db.upsert_library_album({"id": "al-1", "artist_id": "ar-1", "title": "Random Access Memories"})
    test_db.upsert_library_track(
        {"id": "t-1", "album_id": "al-1", "artist_id": "ar-1", "title": "Get Lucky", "track_number": 3}
    )
    _create_issue(db=test_db, issue_id="iss-alb", user_id=seeded_users["alice"]["id"], album_id="al-1", track_id=None)
    _create_issue(db=test_db, issue_id="iss-trk", user_id=seeded_users["alice"]["id"], album_id="al-1", track_id="t-1")

    with patch(
        "trackseerr.api.routes.library.albums._search_wanted_for_albums",
        return_value={"success": True, "message": "Search queued"},
    ):
        res = client.post("/api/library/albums/al-1/search", headers=hdr["admin"])

    assert res.status_code == 200, res.text
    assert test_db.get_issue("iss-alb")["status"] == "in_progress"
    assert test_db.get_issue("iss-trk")["status"] == "in_progress"
    assert any("searched for a replacement" in c["body"] for c in test_db.list_issue_comments("iss-alb"))
    assert any("searched for a replacement" in c["body"] for c in test_db.list_issue_comments("iss-trk"))


def test_list_issues_filters_by_track_and_album(client, hdr, test_db, seeded_users):
    regular_id = seeded_users["alice"]["id"]
    admin_id = seeded_users["admin"]["id"]
    _create_issue(db=test_db, issue_id="iss-t1-reg", user_id=regular_id, track_id="t-1", album_id="al-1")
    _create_issue(db=test_db, issue_id="iss-t1-adm", user_id=admin_id, track_id="t-1", album_id="al-1")
    _create_issue(db=test_db, issue_id="iss-t2-reg", user_id=regular_id, track_id="t-2", album_id="al-2")

    res_admin = client.get("/api/issues?status=open&track_id=t-1", headers=hdr["admin"])
    assert res_admin.status_code == 200, res_admin.text
    assert {r["id"] for r in res_admin.json()} == {"iss-t1-reg", "iss-t1-adm"}

    res_reg = client.get("/api/issues?status=open&track_id=t-1", headers=hdr["alice"])
    assert res_reg.status_code == 200, res_reg.text
    assert [r["id"] for r in res_reg.json()] == ["iss-t1-reg"]

    res_album = client.get("/api/issues?album_id=al-2", headers=hdr["admin"])
    assert res_album.status_code == 200, res_album.text
    assert [r["id"] for r in res_album.json()] == ["iss-t2-reg"]


def test_cutoff_upgrade_keeps_wrong_release_open(db):
    _seed_library_track(db)
    _create_issue(db, "iss-wrong", track_id="t-1", album_id="al-1", issue_type="wrong_release")
    _create_issue(db, "iss-tags", track_id="t-1", album_id="al-1", issue_type="incorrect_tags")
    _create_issue(db, "iss-qual", track_id="t-1", album_id="al-1", issue_type="audio_quality")

    _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])

    assert db.get_issue("iss-wrong")["status"] == "open"
    assert db.list_issue_comments("iss-wrong") == []
    assert db.get_issue("iss-tags")["status"] == "open"
    assert db.list_issue_comments("iss-tags") == []
    assert db.get_issue("iss-qual")["status"] == "resolved"


def test_issue_driven_replacement_resolves_wrong_release(db):
    from trackseerr.item_history import GrabTrigger, TRIGGER_ISSUE

    _seed_library_track(db, with_download=True)
    _create_issue(db, "iss-wrong", track_id="t-1", album_id="al-1", issue_type="wrong_release")
    db.record_download_grab("dl-1", trigger=GrabTrigger(kind=TRIGGER_ISSUE, ref="iss-wrong"))

    _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}], download_id="dl-1")

    assert db.get_issue("iss-wrong")["status"] == "resolved"
    assert any("Closed automatically" in c["body"] for c in db.list_issue_comments("iss-wrong"))


def test_manual_import_resolves_wrong_release(db):
    _seed_library_track(db)
    _create_issue(db, "iss-wrong", track_id="t-1", album_id="al-1", issue_type="wrong_release")

    record_import_events(
        db,
        item={"title": "Get Lucky [FLAC]", "request_id": None},
        track_id="t-1",
        placed=Path("/music/Daft Punk/Random Access Memories/03 - Get Lucky.flac"),
        quality="FLAC",
        meta={"codec": "FLAC"},
        replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}],
        issue_driven=True,
    )

    assert db.get_issue("iss-wrong")["status"] == "resolved"


def test_auto_resolve_sends_resolved_notification(db):
    _seed_library_track(db)
    _create_issue(db, "iss-1", track_id="t-1", album_id="al-1", issue_type="corrupted_file")

    with patch("trackseerr.issue_autoclose.notification_dispatcher") as disp:
        _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])

    assert disp.dispatch.call_count == 1
    event_arg, payload_arg, _db_arg = disp.dispatch.call_args.args
    assert event_arg.value == "issue_resolved"
    assert payload_arg["issue_id"] == "iss-1"
    assert payload_arg["status"] == "resolved"
    events = db.list_item_events("track", "t-1")
    assert any(e["event"] == "issue_resolved" for e in events)


def test_cas_failure_writes_no_comment(db):
    _seed_library_track(db)
    _create_issue(db, "iss-1", track_id="t-1", album_id="al-1", issue_type="corrupted_file")

    with patch.object(db, "set_issue_status", return_value=False):
        _import_replacement(db, replaced_rows=[{"id": "f-old", "quality_name": "MP3 320"}])

    assert db.get_issue("iss-1")["status"] == "open"
    assert db.list_issue_comments("iss-1") == []


def test_note_fix_started_skips_playlist_match(db):
    from trackseerr.issue_autoclose import note_fix_started

    _seed_library_track(db)
    _create_issue(db, "iss-pm", track_id="t-1", album_id="al-1", issue_type="playlist_match")
    _create_issue(db, "iss-cf", track_id="t-1", album_id="al-1", issue_type="corrupted_file")

    touched = note_fix_started(db, "user-1", track_ids=["t-1"], text="Admin searched for a replacement.")

    assert touched == 1
    assert db.get_issue("iss-pm")["status"] == "open"
    assert db.list_issue_comments("iss-pm") == []
    assert db.get_issue("iss-cf")["status"] == "in_progress"
    assert len(db.list_issue_comments("iss-cf")) == 1
