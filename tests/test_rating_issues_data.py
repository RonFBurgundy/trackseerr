"""Tests for low-rating issue storage, server settings, validation, and registry role."""

from __future__ import annotations

from pathlib import Path

import pytest

from trackseerr.config import Config
from trackseerr.media_servers import registry, server_settings
from trackseerr.media_servers.server_settings import ServerSettingsError
from trackseerr.models import IssueType
from trackseerr.storage import SCHEMA_VERSION, Database


def _plex_payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "kind": "plex",
        "name": "Home Plex",
        "url": "http://plex:32400",
        "api_key": "plex-token",
    }
    base.update(overrides)
    return base


def test_new_server_columns_default_off() -> None:
    db = Database(":memory:")
    try:
        row = db.insert_media_server_row(
            {"kind": "plex", "name": "Home Plex", "url": "http://plex:32400", "api_key": "tok"}
        )
        presented = server_settings.present(row)
        assert presented["use_rating_issues"] is False
        assert presented["rating_issue_max_stars"] == 1
        assert presented["rating_issue_existing"] is True
    finally:
        db.close()


def test_validate_threshold_bounds() -> None:
    for bad in (0, 6):
        with pytest.raises(ServerSettingsError, match="between 1 and 5"):
            server_settings.validate(_plex_payload(rating_issue_max_stars=bad))

    for good in (1, 5):
        clean = server_settings.validate(_plex_payload(rating_issue_max_stars=good))
        assert clean["rating_issue_max_stars"] == good


def test_validate_rejects_jellyfin() -> None:
    with pytest.raises(ServerSettingsError, match="Plex and Navidrome"):
        server_settings.validate(
            {
                "kind": "jellyfin",
                "name": "Jellyfin",
                "url": "http://jellyfin:8096",
                "api_key": "key",
                "use_rating_issues": True,
            }
        )

    clean = server_settings.validate(
        {
            "kind": "subsonic",
            "name": "Navidrome",
            "url": "http://navidrome:4533",
            "username": "alice",
            "password": "pw",
            "use_rating_issues": False,
        }
    )
    assert clean["use_rating_issues"] is False


def test_validate_accepts_subsonic() -> None:
    clean = server_settings.validate(
        {
            "kind": "subsonic",
            "name": "Navidrome",
            "url": "http://navidrome:4533",
            "username": "alice",
            "password": "pw",
            "use_rating_issues": True,
        }
    )
    assert clean["use_rating_issues"] is True


def test_role_on_only_when_flag_set() -> None:
    db = Database(":memory:")
    try:
        off_row = db.insert_media_server_row(
            {"kind": "plex", "name": "Plex Off", "url": "http://plex1:32400", "api_key": "t1"}
        )
        on_row = db.insert_media_server_row(
            {
                "kind": "plex",
                "name": "Plex On",
                "url": "http://plex2:32400",
                "api_key": "t2",
                "use_rating_issues": True,
                "rating_issue_max_stars": 3,
                "rating_issue_existing": False,
            }
        )
        recs = {r.id: r for r in registry.load_records(Config(plex_url="", plex_token=""), db)}
        assert registry.ROLE_RATING_ISSUES not in recs[off_row["id"]].roles
        assert registry.ROLE_RATING_ISSUES in recs[on_row["id"]].roles
        assert recs[on_row["id"]].rating_issue_max_stars == 3
        assert recs[on_row["id"]].rating_issue_existing is False
    finally:
        db.close()


def test_upsert_rating_flag_keeps_issue_id() -> None:
    db = Database(":memory:")
    try:
        db.upsert_user("u1", "alice", "a@example.com")
        db.upsert_rating_flag("s1", "u1", "item-1", stars=1.0, track_id="t1", issue_id="i1")
        db.upsert_rating_flag("s1", "u1", "item-1", stars=2.0, track_id=None, issue_id=None)

        flag = db.get_rating_flag("s1", "u1", "item-1")
        assert flag is not None
        assert flag["stars"] == 2.0
        assert flag["track_id"] == "t1"
        assert flag["issue_id"] == "i1"
    finally:
        db.close()


def test_delete_rating_flags_except() -> None:
    db = Database(":memory:")
    try:
        db.upsert_user("u1", "alice", "a@example.com")
        db.upsert_user("u2", "bob", "b@example.com")
        for item in ("item-1", "item-2", "item-3"):
            db.upsert_rating_flag("s1", "u1", item, stars=1.0, track_id=None, issue_id=None)
        db.upsert_rating_flag("s1", "u2", "item-1", stars=1.0, track_id=None, issue_id=None)
        db.upsert_rating_flag("s2", "u1", "item-1", stars=1.0, track_id=None, issue_id=None)

        deleted = db.delete_rating_flags_except("s1", "u1", ["item-2"])
        assert deleted == 2
        assert db.get_rating_flag("s1", "u1", "item-1") is None
        assert db.get_rating_flag("s1", "u1", "item-2") is not None
        assert db.get_rating_flag("s1", "u1", "item-3") is None
        assert db.get_rating_flag("s1", "u2", "item-1") is not None
        assert db.get_rating_flag("s2", "u1", "item-1") is not None

        deleted_all = db.delete_rating_flags_except("s1", "u1", [])
        assert deleted_all == 1
        assert db.get_rating_flag("s1", "u1", "item-2") is None
        assert db.get_rating_flag("s1", "u2", "item-1") is not None
    finally:
        db.close()


def test_mark_rating_sweep_keeps_seeded_at() -> None:
    db = Database(":memory:")
    try:
        db.upsert_user("u1", "alice", "a@example.com")
        assert db.get_rating_sweep("s1", "u1") is None

        db.mark_rating_sweep("s1", "u1", "2026-01-01T00:00:00Z")
        first = db.get_rating_sweep("s1", "u1")
        assert first is not None
        assert first["seeded_at"] == "2026-01-01T00:00:00Z"
        assert first["last_swept_at"] == "2026-01-01T00:00:00Z"

        db.mark_rating_sweep("s1", "u1", "2026-01-02T00:00:00Z")
        second = db.get_rating_sweep("s1", "u1")
        assert second is not None
        assert second["seeded_at"] == "2026-01-01T00:00:00Z"
        assert second["last_swept_at"] == "2026-01-02T00:00:00Z"
    finally:
        db.close()


def test_find_open_rating_issue_for_track() -> None:
    db = Database(":memory:")
    try:
        db.upsert_user("u1", "alice", "a@example.com")
        db.create_issue(
            {
                "id": "iss-resolved",
                "user_id": "u1",
                "media_title": "Song",
                "artist": "Artist",
                "issue_type": IssueType.LOW_RATING,
                "problem_details": "1 star",
                "status": "resolved",
                "track_id": "track-1",
            }
        )
        db.create_issue(
            {
                "id": "iss-other",
                "user_id": "u1",
                "media_title": "Song",
                "artist": "Artist",
                "issue_type": IssueType.AUDIO_QUALITY,
                "problem_details": "crackles",
                "status": "open",
                "track_id": "track-1",
            }
        )
        assert db.find_open_rating_issue_for_track("track-1") is None

        db.create_issue(
            {
                "id": "iss-open",
                "user_id": "u1",
                "media_title": "Song",
                "artist": "Artist",
                "issue_type": IssueType.LOW_RATING,
                "problem_details": "1 star",
                "status": "open",
                "track_id": "track-1",
            }
        )
        found = db.find_open_rating_issue_for_track("track-1")
        assert found is not None
        assert found["id"] == "iss-open"
    finally:
        db.close()


def test_rating_issue_albums_defaults_off() -> None:
    db = Database(":memory:")
    try:
        row = db.insert_media_server_row(
            {"kind": "plex", "name": "Home Plex", "url": "http://plex:32400", "api_key": "tok"}
        )
        assert server_settings.present(row)["rating_issue_albums"] is False
        assert server_settings.validate(_plex_payload())["rating_issue_albums"] is False
    finally:
        db.close()


def test_rating_issue_albums_round_trip() -> None:
    db = Database(":memory:")
    try:
        row = db.insert_media_server_row(
            {
                "kind": "plex",
                "name": "Plex Albums",
                "url": "http://plex:32400",
                "api_key": "t1",
                "use_rating_issues": True,
                "rating_issue_albums": True,
            }
        )
        recs = {r.id: r for r in registry.load_records(Config(plex_url="", plex_token=""), db)}
        assert recs[row["id"]].rating_issue_albums is True
        assert server_settings.present(row)["rating_issue_albums"] is True
        clean = server_settings.validate(_plex_payload(rating_issue_albums=True))
        assert clean["rating_issue_albums"] is True
    finally:
        db.close()


def test_find_open_rating_issue_for_album() -> None:
    db = Database(":memory:")
    try:
        db.upsert_user("u1", "alice", "a@example.com")

        def make(issue_id: str, status: str, track_id: str | None, issue_type: IssueType) -> None:
            db.create_issue(
                {
                    "id": issue_id,
                    "user_id": "u1",
                    "media_title": "Record",
                    "artist": "Artist",
                    "issue_type": issue_type,
                    "problem_details": "1 star",
                    "status": status,
                    "album_id": "alb-1",
                    "track_id": track_id,
                }
            )

        make("iss-resolved", "resolved", None, IssueType.LOW_RATING)
        make("iss-track", "open", "track-1", IssueType.LOW_RATING)
        make("iss-other", "open", None, IssueType.AUDIO_QUALITY)
        assert db.find_open_rating_issue_for_album("alb-1") is None

        make("iss-open", "open", None, IssueType.LOW_RATING)
        found = db.find_open_rating_issue_for_album("alb-1")
        assert found is not None
        assert found["id"] == "iss-open"
        assert db.find_open_rating_issue_for_album("alb-2") is None
    finally:
        db.close()


def test_migration_v151_adds_column(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v151.db"))
    try:
        assert SCHEMA_VERSION >= 151
        with db._lock:
            cur = db.conn.cursor()
            cur.execute("ALTER TABLE media_servers DROP COLUMN rating_issue_albums")
            db._migration_v151(cur)
            db._migration_v151(cur)
            db.conn.commit()
        cols = {r[1]: r for r in db.conn.execute("PRAGMA table_info(media_servers)").fetchall()}
        assert cols["rating_issue_albums"][4] == "0"
        assert cols["rating_issue_albums"][3] == 1
    finally:
        db.close()


def test_migration_v147_idempotent() -> None:
    db = Database(":memory:")
    try:
        with db._lock:
            cur = db.conn.cursor()
            db._migration_v147(cur)
            db._migration_v147(cur)
            db.conn.commit()
    finally:
        db.close()


def test_pending_clear_survives_delete_except() -> None:
    db = Database(":memory:")
    try:
        db.upsert_user("u1", "alice", "a@example.com")
        db.upsert_rating_flag("s1", "u1", "item-1", stars=1.0, track_id=None, issue_id=None)
        db.upsert_rating_flag("s1", "u1", "item-2", stars=1.0, track_id=None, issue_id="iss-2")
        db.upsert_rating_flag("s1", "u1", "item-3", stars=1.0, track_id=None, issue_id=None)
        db.request_rating_clear("iss-2")

        # Non-empty keep set (<= 500 branch)
        deleted = db.delete_rating_flags_except("s1", "u1", ["item-3"])
        assert deleted == 1
        assert db.get_rating_flag("s1", "u1", "item-1") is None
        assert db.get_rating_flag("s1", "u1", "item-2") is not None
        assert db.get_rating_flag("s1", "u1", "item-3") is not None

        # Empty keep set branch
        deleted_empty = db.delete_rating_flags_except("s1", "u1", [])
        assert deleted_empty == 1
        assert db.get_rating_flag("s1", "u1", "item-3") is None
        assert db.get_rating_flag("s1", "u1", "item-2") is not None

        # Large keep set (> 500 chunked branch)
        db.upsert_rating_flag("s1", "u1", "item-4", stars=1.0, track_id=None, issue_id=None)
        deleted_large = db.delete_rating_flags_except("s1", "u1", [f"keep-{i}" for i in range(505)])
        assert deleted_large == 1
        assert db.get_rating_flag("s1", "u1", "item-4") is None
        pending = db.get_rating_flag("s1", "u1", "item-2")
        assert pending is not None
        assert pending["clear_requested"] == 1
    finally:
        db.close()


def test_server_delete_removes_flags() -> None:
    db = Database(":memory:")
    try:
        db.upsert_user("u1", "alice", "a@example.com")
        s1 = db.insert_media_server_row(
            {"kind": "plex", "name": "Plex 1", "url": "http://plex1:32400", "api_key": "t1"}
        )
        s2 = db.insert_media_server_row(
            {"kind": "plex", "name": "Plex 2", "url": "http://plex2:32400", "api_key": "t2"}
        )
        db.upsert_rating_flag(s1["id"], "u1", "item-1", stars=1.0, track_id=None, issue_id=None)
        db.mark_rating_sweep(s1["id"], "u1", "2026-01-01T00:00:00Z")
        db.upsert_rating_flag(s2["id"], "u1", "item-1", stars=1.0, track_id=None, issue_id=None)
        db.mark_rating_sweep(s2["id"], "u1", "2026-01-01T00:00:00Z")

        assert db.delete_media_server_row(s1["id"]) is True
        assert db.get_rating_flag(s1["id"], "u1", "item-1") is None
        assert db.get_rating_sweep(s1["id"], "u1") is None
        assert db.get_rating_flag(s2["id"], "u1", "item-1") is not None
        assert db.get_rating_sweep(s2["id"], "u1") is not None
    finally:
        db.close()
