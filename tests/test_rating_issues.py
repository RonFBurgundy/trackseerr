"""Tests for scheduled Plex low-rating issue sweep."""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import httpx
import requests
from plexapi.exceptions import NotFound

from trackseerr import rating_issues as ri
from trackseerr import task_manager
from trackseerr.config import Config
from trackseerr.media_servers import registry
from trackseerr.media_servers.base import MediaServerError
from trackseerr.media_servers.subsonic import SubsonicMediaServer, _Song
from trackseerr.scrobbling import PLEX_ADMIN_USERNAME_KEY
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "rating_issues.db"))
    try:
        yield database
    finally:
        database.close()


def _cfg() -> Config:
    return Config(plex_url="http://plex:32400", plex_token="tok")


def _make_record(
    server_id: str = "plex-1",
    *,
    kind: str = "plex",
    name: str = "Home Plex",
    max_stars: int = 1,
    existing: bool = True,
    clear_on_fix: bool = True,
    is_login: bool = True,
    music_section: str = "",
    path_mapping: dict[str, Any] | None = None,
    albums: bool = False,
) -> registry.ServerRecord:
    return registry.ServerRecord(
        id=server_id,
        kind=kind,
        name=name,
        source="settings",
        url="http://plex:32400",
        api_key="tok",
        music_section=music_section,
        roles=frozenset({registry.ROLE_RATING_ISSUES}),
        is_login=is_login,
        rating_issue_max_stars=max_stars,
        rating_issue_existing=existing,
        rating_issue_clear_on_fix=clear_on_fix,
        path_mapping=path_mapping,
        rating_issue_albums=albums,
    )


def _plex_track(
    rating_key: str,
    user_rating: Any,
    *,
    title: str = "Bad Song",
    artist: str = "Some Artist",
    original_title: str | None = None,
    album: str = "Some Album",
    file_path: str | None = "/data/music/Artist/Album/01.flac",
) -> SimpleNamespace:
    media = (
        [SimpleNamespace(parts=[SimpleNamespace(file=file_path)])]
        if file_path is not None
        else []
    )
    return SimpleNamespace(
        ratingKey=rating_key,
        userRating=user_rating,
        title=title,
        grandparentTitle=artist,
        originalTitle=original_title,
        parentTitle=album,
        media=media,
    )


def _plex_server(tracks_by_call: list[list[Any]]) -> SimpleNamespace:
    calls: list[dict[str, Any]] = []

    def _search(**kwargs: Any) -> list[Any]:
        idx = len(calls)
        calls.append(kwargs)
        return tracks_by_call[idx] if idx < len(tracks_by_call) else []

    section = SimpleNamespace(type="artist", title="Music", search=_search)
    server = SimpleNamespace(library=SimpleNamespace(sections=lambda: [section]))
    server.search_calls = calls
    return server


def _seed_library_file(db: Database, *, track_id: str = "trk-1", file_path: str = "/music/Artist/Album/01.flac") -> None:
    with db._lock:
        db.conn.execute(
            "INSERT OR IGNORE INTO library_artists (id, name, clean_name) VALUES ('art-1', 'Some Artist', 'some artist')"
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO library_albums (id, artist_id, title, clean_title) "
            "VALUES ('alb-1', 'art-1', 'Some Album', 'some album')"
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO library_tracks (id, album_id, artist_id, title, clean_title, track_number) "
            "VALUES (?, 'alb-1', 'art-1', 'Bad Song', 'bad song', 1)",
            (track_id,),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO library_files (id, track_id, file_path, relative_path, codec, quality_name) "
            "VALUES (?, ?, ?, 'Artist/Album/01.flac', 'FLAC', 'Lossless')",
            (f"file-{track_id}", track_id, file_path),
        )
        db.conn.commit()


def _make_plex_adapter(handles_by_user: dict[str, Any], *, admin_username: str = "admin") -> MagicMock:
    client = MagicMock()
    client._get_admin_username.return_value = admin_username

    def _get_user_server(username: str, _admin: str | None = None) -> Any:
        val = handles_by_user[username]
        if isinstance(val, BaseException):
            raise val
        return val

    client.get_user_server.side_effect = _get_user_server
    adapter = MagicMock()
    adapter.plex_extras.return_value = client
    return adapter


def test_read_low_ratings_rechecks_threshold() -> None:
    server = _plex_server(
        [
            [
                _plex_track("1", 2.0),
                _plex_track("2", 4.0),
                _plex_track("3", 0),
                _plex_track("4", None),
            ]
        ]
    )

    rated = ri.read_low_ratings(server, "", max_stars=1)

    assert len(rated) == 1
    assert rated[0].item_id == "1"
    assert rated[0].stars == 1.0


def test_read_low_ratings_filter_includes_limit() -> None:
    server = _plex_server([[_plex_track("1", 2.0)]])

    rated = ri.read_low_ratings(server, "", max_stars=1)

    assert len(rated) == 1
    assert server.search_calls[0]["filters"] == {"userRating>>=": 0, "userRating<<=": 3}


def test_read_low_ratings_pages() -> None:
    page1 = [_plex_track(f"p1-{i}", 2.0) for i in range(500)]
    page2 = [_plex_track(f"p2-{i}", 2.0) for i in range(3)]
    server = _plex_server([page1, page2])

    rated = ri.read_low_ratings(server, "", max_stars=1)

    assert len(rated) == 503
    assert len(server.search_calls) == 2
    assert server.search_calls[0]["container_start"] == 0
    assert server.search_calls[1]["container_start"] == 500


def test_sweep_creates_issue_with_track_link(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    user = db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    _seed_library_file(db, track_id="trk-1", file_path="/music/Artist/Album/01.flac")
    rec = _make_record(path_mapping={"server_prefix": "/data/music", "local_prefix": "/music"})
    handle = _plex_server([[_plex_track("rk-1", 2.0, file_path="/data/music/Artist/Album/01.flac")]])
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res == {"servers": 1, "users": 1, "rated": 1, "issues": 1, "cleared": 0, "errors": 0}
    issues = db.list_issues()
    assert len(issues) == 1
    issue = issues[0]
    assert issue["issue_type"] == "low_rating"
    assert issue["track_id"] == "trk-1"
    assert issue["album_id"] == "alb-1"
    assert issue["user_id"] == user["id"]
    assert issue["problem_details"] == "Rated 1 star in Home Plex."


def test_sweep_unmatched_file_still_creates_issue(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    rec = _make_record()
    handle = _plex_server([[_plex_track("rk-1", 2.0, file_path="/unknown/path/song.flac")]])
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["issues"] == 1
    issue = db.list_issues()[0]
    assert issue["track_id"] is None
    assert "Server file: /unknown/path/song.flac" in issue["problem_details"]


def test_second_sweep_does_not_duplicate(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    rec = _make_record()
    adapter = _make_plex_adapter(
        {"alice": SimpleNamespace(library=SimpleNamespace(sections=lambda: [
            SimpleNamespace(type="artist", title="Music", search=lambda **_k: [_plex_track("rk-1", 2.0)])
        ]))}
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    first = ri.run_rating_issue_sweep(db, _cfg())
    second = ri.run_rating_issue_sweep(db, _cfg())

    assert first["issues"] == 1
    assert second["issues"] == 0
    assert len(db.list_issues()) == 1


def test_resolved_issue_not_reopened(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    rec = _make_record(clear_on_fix=False)
    adapter = _make_plex_adapter(
        {"alice": SimpleNamespace(library=SimpleNamespace(sections=lambda: [
            SimpleNamespace(type="artist", title="Music", search=lambda **_k: [_plex_track("rk-1", 2.0)])
        ]))}
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    ri.run_rating_issue_sweep(db, _cfg())
    issue_id = db.list_issues()[0]["id"]
    db.set_issue_status(issue_id, "resolved", "u1", True)

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["issues"] == 0
    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["status"] == "resolved"


def test_owner_winner_stays_with_previously_swept_user(db: Database) -> None:
    db.upsert_user("u1", "admin", "admin@x.test", is_admin=True)
    u2 = db.upsert_user("u2", "plex_owner", "owner@x.test", is_admin=True)
    rec = _make_record()
    owner_handle = _plex_server([[_plex_track("rk-1", 2.0)]])
    db.mark_rating_sweep(rec.id, "u1", "2026-01-01T12:00:00+00:00")
    db.mark_rating_sweep(rec.id, "u2", "2026-01-01T13:44:00+00:00")

    adapter = _make_plex_adapter(
        {"admin": owner_handle, "plex_owner": owner_handle},
        admin_username="admin",
    )
    adapter.plex_extras().server = owner_handle

    handles, owner_aliases, errors = ri.user_server_handles(db, adapter.plex_extras(), rec)

    assert errors == 0
    assert [u["username"] for u, _ in handles] == ["plex_owner"]
    assert owner_aliases == {"u1", "u2"}


def test_owner_switch_adopts_flags_no_duplicate_issues(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_user("u1", "admin", "admin@x.test", is_admin=True)
    u2 = db.upsert_user("u2", "plex_owner", "owner@x.test", is_admin=True)
    rec = _make_record(clear_on_fix=True)
    db.insert_media_server_row(
        {
            "id": rec.id,
            "kind": rec.kind,
            "name": rec.name,
            "url": rec.url,
            "api_key": rec.api_key,
            "rating_issue_clear_on_fix": True,
        }
    )

    tracks: list[Any] = [_plex_track("101", 2.0)]
    seen_during_clear: list[dict[str, Any] | None] = []

    def _clear_rate(val: Any) -> None:
        assert val is None
        seen_during_clear.append(db.get_rating_flag(rec.id, "u2", "101"))
        tracks.clear()

    rate_mock = MagicMock(side_effect=_clear_rate)
    plex_item = SimpleNamespace(userRating=2.0, rate=rate_mock)
    section = SimpleNamespace(type="artist", title="Music", search=lambda **_k: list(tracks))
    owner_handle = SimpleNamespace(
        library=SimpleNamespace(sections=lambda: [section]),
        fetchItem=lambda rk: plex_item if rk == 101 else (_ for _ in ()).throw(NotFound("missing")),
    )

    # First sweep assigns owner handle to admin (u1).
    adapter1 = _make_plex_adapter(
        {"admin": owner_handle, "plex_owner": NotFound("not linked")},
        admin_username="admin",
    )
    adapter1.plex_extras().server = owner_handle
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter1)])
    res1 = ri.run_rating_issue_sweep(db, _cfg())
    assert res1["issues"] == 1
    issue_id = db.list_issues()[0]["id"]

    # Admin resolves the issue, setting clear_requested=1 on u1's flag.
    assert db.set_issue_status(issue_id, "resolved", "u1", True) is True

    # Second sweep assigns owner handle to plex_owner (u2) while both resolve to owner_handle.
    db.mark_rating_sweep(rec.id, "u2", "2099-01-01T00:00:00+00:00")
    adapter2 = _make_plex_adapter(
        {"admin": owner_handle, "plex_owner": owner_handle},
        admin_username="plex_owner",
    )
    adapter2.plex_extras().server = owner_handle
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter2)])

    res2 = ri.run_rating_issue_sweep(db, _cfg())

    assert res2["issues"] == 0
    assert res2["cleared"] == 1
    assert len(db.list_issues()) == 1
    rate_mock.assert_called_once_with(None)
    assert len(seen_during_clear) == 1
    assert seen_during_clear[0] is not None
    assert seen_during_clear[0]["user_id"] == "u2"
    assert seen_during_clear[0]["clear_requested"] == 1
    assert db.get_rating_flag(rec.id, "u1", "101") is None


def test_carried_star_after_resolve_does_not_reopen(db: Database) -> None:
    db.upsert_user("u1", "admin", "admin@x.test", is_admin=True)
    u2 = db.upsert_user("u2", "plex_owner", "owner@x.test", is_admin=True)
    rec = _make_record(clear_on_fix=True)
    db.insert_media_server_row(
        {
            "id": rec.id,
            "kind": rec.kind,
            "name": rec.name,
            "url": rec.url,
            "api_key": rec.api_key,
            "rating_issue_clear_on_fix": True,
        }
    )
    db.create_issue(
        {
            "id": "iss-resolved-1",
            "user_id": "u1",
            "media_title": "Bad Song",
            "artist": "Some Artist",
            "issue_type": "low_rating",
            "problem_details": "Rated 1 star in Home Plex.",
        }
    )
    db.upsert_rating_flag(rec.id, "u1", "101", 1.0, None, "iss-resolved-1")
    assert db.set_issue_status("iss-resolved-1", "resolved", "u1", True) is True

    rt = ri.RatedTrack(
        item_id="101",
        stars=1.0,
        title="Bad Song",
        artist="Some Artist",
        album="Some Album",
        path="/data/music/Artist/Album/01.flac",
    )
    created = ri.flag_rating(db, rec, u2, rt, create_issue=True, alias_user_ids={"u1", "u2"})

    assert created is None
    assert len(db.list_issues()) == 1
    u2_flag = db.get_rating_flag(rec.id, "u2", "101")
    assert u2_flag is not None
    assert u2_flag["issue_id"] == "iss-resolved-1"
    assert u2_flag["clear_requested"] == 1


def test_owner_switch_merges_when_new_user_already_flagged(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_user("u1", "admin", "admin@x.test", is_admin=True)
    u2 = db.upsert_user("u2", "plex_owner", "owner@x.test", is_admin=True)
    rec = _make_record(clear_on_fix=True)
    db.insert_media_server_row(
        {
            "id": rec.id,
            "kind": rec.kind,
            "name": rec.name,
            "url": rec.url,
            "api_key": rec.api_key,
            "rating_issue_clear_on_fix": True,
        }
    )
    db.create_issue(
        {
            "id": "iss-old",
            "user_id": "u1",
            "media_title": "Bad Song",
            "artist": "Some Artist",
            "issue_type": "low_rating",
            "problem_details": "Rated 1 star in Home Plex.",
        }
    )
    db.upsert_rating_flag(rec.id, "u1", "101", 1.0, None, "iss-old")
    assert db.set_issue_status("iss-old", "resolved", "u1", True) is True

    db.create_issue(
        {
            "id": "iss-dup",
            "user_id": "u2",
            "media_title": "Bad Song",
            "artist": "Some Artist",
            "issue_type": "low_rating",
            "problem_details": "Rated 1 star in Home Plex.",
        }
    )
    db.upsert_rating_flag(rec.id, "u2", "101", 1.0, None, "iss-dup")

    rate_mock = MagicMock()
    plex_item = SimpleNamespace(userRating=2.0, rate=rate_mock)
    section = SimpleNamespace(
        type="artist",
        title="Music",
        search=lambda **_k: [_plex_track("101", 2.0)],
    )
    owner_handle = SimpleNamespace(
        library=SimpleNamespace(sections=lambda: [section]),
        fetchItem=lambda rk: plex_item if rk == 101 else (_ for _ in ()).throw(NotFound("missing")),
    )
    adapter = _make_plex_adapter(
        {"admin": owner_handle, "plex_owner": owner_handle},
        admin_username="plex_owner",
    )
    adapter.plex_extras().server = owner_handle
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["issues"] == 0
    flags = db.list_rating_flags_for_server(rec.id)
    assert len(flags) == 1
    assert flags[0]["user_id"] == "u2"
    assert flags[0]["clear_requested"] == 1
    assert flags[0]["issue_id"] == "iss-old"
    assert db.get_rating_flag(rec.id, "u1", "101") is None


def test_owner_switch_inherits_sweep_when_existing_off(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_user("u1", "admin", "admin@x.test", is_admin=True)
    u2 = db.upsert_user("u2", "plex_owner", "owner@x.test", is_admin=True)
    rec = _make_record(existing=False, clear_on_fix=False)
    tracks: list[Any] = [_plex_track("101", 2.0)]
    section = SimpleNamespace(type="artist", title="Music", search=lambda **_k: list(tracks))
    owner_handle = SimpleNamespace(library=SimpleNamespace(sections=lambda: [section]))

    adapter1 = _make_plex_adapter(
        {"admin": owner_handle, "plex_owner": NotFound("not linked")},
        admin_username="admin",
    )
    adapter1.plex_extras().server = owner_handle
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter1)])
    first = ri.run_rating_issue_sweep(db, _cfg())
    assert first["issues"] == 0

    tracks.append(_plex_track("102", 2.0, title="New Bad Song"))
    second = ri.sweep_user(
        db,
        rec,
        u2,
        owner_handle,
        "2026-01-02T00:00:00+00:00",
        is_owner=True,
        owner_alias_ids={"u1", "u2"},
    )

    assert second["issues"] == 1
    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["media_title"] == "New Bad Song"
    assert db.get_rating_sweep(rec.id, "u2") is not None


def test_rerated_above_then_low_again_is_new_report(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    rec = _make_record()
    tracks: list[Any] = [_plex_track("rk-1", 2.0)]
    adapter = _make_plex_adapter(
        {"alice": SimpleNamespace(library=SimpleNamespace(sections=lambda: [
            SimpleNamespace(type="artist", title="Music", search=lambda **_k: list(tracks))
        ]))}
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    assert ri.run_rating_issue_sweep(db, _cfg())["issues"] == 1
    tracks.clear()
    assert ri.run_rating_issue_sweep(db, _cfg())["issues"] == 0
    tracks.append(_plex_track("rk-1", 2.0))
    assert ri.run_rating_issue_sweep(db, _cfg())["issues"] == 1
    assert len(db.list_issues()) == 2


def test_existing_off_seeds_without_issues(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    rec = _make_record(existing=False)
    tracks: list[Any] = [_plex_track("rk-1", 2.0)]
    adapter = _make_plex_adapter(
        {"alice": SimpleNamespace(library=SimpleNamespace(sections=lambda: [
            SimpleNamespace(type="artist", title="Music", search=lambda **_k: list(tracks))
        ]))}
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    first = ri.run_rating_issue_sweep(db, _cfg())
    assert first["rated"] == 1
    assert first["issues"] == 0
    assert len(db.list_issues()) == 0

    tracks.append(_plex_track("rk-2", 2.0, title="Second Bad Song"))
    second = ri.run_rating_issue_sweep(db, _cfg())
    assert second["rated"] == 2
    assert second["issues"] == 1
    assert len(db.list_issues()) == 1


def test_two_users_same_track_attach_comment(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    _seed_library_file(db, track_id="trk-1", file_path="/music/Artist/Album/01.flac")
    rec = _make_record(path_mapping={"server_prefix": "/data/music", "local_prefix": "/music"})
    track = _plex_track("rk-1", 2.0, file_path="/data/music/Artist/Album/01.flac")
    adapter = _make_plex_adapter(
        {
            "alice": _plex_server([[track]]),
            "bob": _plex_server([[track]]),
        }
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["issues"] == 2
    issues = db.list_issues()
    assert len(issues) == 1
    comments = db.list_issue_comments(issues[0]["id"])
    assert len(comments) == 1
    assert bool(comments[0]["is_system"]) is True
    assert "Also rated 1 star by bob in Home Plex." == comments[0]["body"]


def test_failed_read_keeps_flags(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    user = db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    rec = _make_record()
    good_handle = _plex_server([[_plex_track("rk-1", 2.0)]])
    adapter = _make_plex_adapter({"alice": good_handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    ri.run_rating_issue_sweep(db, _cfg())
    assert db.get_rating_flag(rec.id, user["id"], "rk-1") is not None

    def _fail_search(**_kwargs: Any) -> list[Any]:
        raise requests.ConnectionError("plex down")

    bad_handle = SimpleNamespace(
        library=SimpleNamespace(sections=lambda: [SimpleNamespace(type="artist", title="Music", search=_fail_search)])
    )
    adapter_bad = _make_plex_adapter({"alice": bad_handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter_bad)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["errors"] == 1
    assert db.get_rating_flag(rec.id, user["id"], "rk-1") is not None


def test_user_without_plex_account_skipped(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    rec = _make_record()
    adapter = _make_plex_adapter(
        {
            "alice": NotFound("no such user"),
            "bob": _plex_server([[_plex_track("rk-1", 2.0)]]),
        }
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res == {"servers": 1, "users": 1, "rated": 1, "issues": 1, "cleared": 0, "errors": 0}


def test_jellyfin_server_skipped(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    rec = _make_record(server_id="jf-1", kind="jellyfin", name="Jellyfin")
    adapter = MagicMock()
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res == {"servers": 0, "users": 0, "rated": 0, "issues": 0, "cleared": 0, "errors": 0}
    adapter.plex_extras.assert_not_called()


def test_task_registered() -> None:
    spec = task_manager.TASKS.get("rating_issue_sweep")
    assert spec is not None
    assert spec.kind == task_manager.KIND_INTERVAL
    assert task_manager.WORKER_THREAD_TASKS["RatingIssueWorkerThread"] == "rating_issue_sweep"
    assert task_manager.WORKER_THREAD_TASKS["ManualRatingIssueTask"] == "rating_issue_sweep"
    assert "rating_issue_sweep" in task_manager.PAUSABLE_TASKS


def _seed_server_row(db: Database, rec: registry.ServerRecord) -> None:
    db.insert_media_server_row(
        {
            "id": rec.id,
            "kind": rec.kind,
            "name": rec.name,
            "url": rec.url,
            "api_key": rec.api_key,
        }
    )


def test_linked_user_swept_by_server_username(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "local_alice", "alice@x.test", is_admin=False)
    rec = _make_record(is_login=False)
    _seed_server_row(db, rec)
    db.link_server_user("u1", rec.id, "plex-uid-1", "plex_alice", source="manual")
    handle = _plex_server([[_plex_track("rk-1", 2.0)]])
    adapter = _make_plex_adapter({"plex_alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res == {"servers": 1, "users": 1, "rated": 1, "issues": 1, "cleared": 0, "errors": 0}
    adapter.plex_extras().get_user_server.assert_called_once_with("plex_alice", "admin")
    assert db.list_issues()[0]["user_id"] == "u1"


def test_disabled_user_skipped(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    with db._lock:
        db.conn.execute("UPDATE users SET disabled = 1 WHERE id = 'u1'")
        db.conn.commit()
    rec = _make_record()
    adapter = _make_plex_adapter(
        {
            "alice": _plex_server([[_plex_track("rk-1", 2.0)]]),
            "bob": _plex_server([[_plex_track("rk-2", 2.0)]]),
        }
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res == {"servers": 1, "users": 1, "rated": 1, "issues": 1, "cleared": 0, "errors": 0}
    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["user_id"] == "u2"


def test_two_users_same_plex_account_deduped(
    db: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    rec = _make_record()
    _seed_server_row(db, rec)
    db.link_server_user("u1", rec.id, "plex-1", "SharedPlex", source="manual")
    db.link_server_user("u2", rec.id, "plex-1", "sharedplex", source="manual")
    adapter = _make_plex_adapter({"SharedPlex": _plex_server([[_plex_track("rk-1", 2.0)]])})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    with caplog.at_level("INFO"):
        res = ri.run_rating_issue_sweep(db, _cfg())

    assert res == {"servers": 1, "users": 1, "rated": 1, "issues": 1, "cleared": 0, "errors": 0}
    assert adapter.plex_extras().get_user_server.call_count == 1
    assert db.list_issues()[0]["user_id"] == "u1"
    assert any("duplicate Plex account" in msg for msg in caplog.messages)


def test_owner_handle_only_once(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=True)
    db.upsert_user("u3", "carol", "carol@x.test", is_admin=True)
    rec = _make_record()
    owner_handle = _plex_server([[_plex_track("rk-1", 2.0)]])

    # Prefers the user matching admin_username.
    adapter = _make_plex_adapter(
        {"alice": owner_handle, "bob": owner_handle, "carol": owner_handle},
        admin_username="carol",
    )
    adapter.plex_extras().server = owner_handle
    handles, owner_aliases, errors = ri.user_server_handles(db, adapter.plex_extras(), rec)
    assert errors == 0
    assert [u["username"] for u, _ in handles] == ["carol"]
    assert owner_aliases == {"u1", "u2", "u3"}

    # Without an admin_username match, prefers the first admin.
    adapter_no_match = _make_plex_adapter(
        {"alice": owner_handle, "bob": owner_handle, "carol": owner_handle},
        admin_username="",
    )
    adapter_no_match.plex_extras().server = owner_handle
    handles2, owner_aliases2, errors2 = ri.user_server_handles(db, adapter_no_match.plex_extras(), rec)
    assert errors2 == 0
    assert [u["username"] for u, _ in handles2] == ["bob"]
    assert owner_aliases2 == {"u1", "u2", "u3"}

    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])
    res = ri.run_rating_issue_sweep(db, _cfg())
    assert res["users"] == 1
    assert res["issues"] == 1
    assert db.list_issues()[0]["user_id"] == "u3"


def test_non_login_server_needs_link(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    db.set_scrobble_state(PLEX_ADMIN_USERNAME_KEY, "cached_owner")
    rec = _make_record(is_login=False)
    _seed_server_row(db, rec)
    db.link_server_user("u2", rec.id, "plex-bob-id", "plex_bob", source="manual")
    adapter = _make_plex_adapter(
        {"plex_bob": _plex_server([[_plex_track("rk-1", 2.0)]])},
        admin_username="",
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res == {"servers": 1, "users": 1, "rated": 1, "issues": 1, "cleared": 0, "errors": 0}
    adapter.plex_extras().get_user_server.assert_called_once_with("plex_bob", None)
    assert db.list_issues()[0]["user_id"] == "u2"


def test_music_section_limits_scan() -> None:
    music_calls: list[dict[str, Any]] = []
    audio_calls: list[dict[str, Any]] = []

    def _music_search(**kwargs: Any) -> list[Any]:
        music_calls.append(kwargs)
        return [_plex_track("rk-music", 2.0)]

    def _audio_search(**kwargs: Any) -> list[Any]:
        audio_calls.append(kwargs)
        return [_plex_track("rk-audio", 2.0)]

    sec_music = SimpleNamespace(type="artist", title="Music", search=_music_search)
    sec_audio = SimpleNamespace(type="artist", title="Audiobooks", search=_audio_search)
    server = SimpleNamespace(library=SimpleNamespace(sections=lambda: [sec_music, sec_audio]))

    rated = ri.read_low_ratings(server, "music", max_stars=1)
    assert [r.item_id for r in rated] == ["rk-music"]
    assert len(music_calls) == 1
    assert len(audio_calls) == 0

    # Non-matching section falls back to the first music section only.
    rated_fallback = ri.read_low_ratings(server, "Does Not Exist", max_stars=1)
    assert [r.item_id for r in rated_fallback] == ["rk-music"]
    assert len(audio_calls) == 0

    # Blank section scans all music sections.
    rated_all = ri.read_low_ratings(server, "", max_stars=1)
    assert [r.item_id for r in rated_all] == ["rk-music", "rk-audio"]
    assert len(audio_calls) == 1


def test_sqlite_error_one_user_continues(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    rec = _make_record()
    adapter = _make_plex_adapter(
        {
            "alice": _plex_server([[_plex_track("rk-1", 2.0)]]),
            "bob": _plex_server([[_plex_track("rk-2", 2.0)]]),
        }
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])
    real_sweep = ri.sweep_user

    def _flaky_sweep(
        database: Database,
        record: registry.ServerRecord,
        user: dict[str, Any],
        handle: Any,
        now_iso: str,
        **kwargs: Any,
    ) -> dict[str, int]:
        if user["username"] == "alice":
            raise sqlite3.OperationalError("database is locked")
        return real_sweep(database, record, user, handle, now_iso, **kwargs)

    monkeypatch.setattr(ri, "sweep_user", _flaky_sweep)

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["errors"] == 1
    assert res["users"] == 2
    assert res["issues"] == 1
    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["user_id"] == "u2"


def test_handle_network_error_counted(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    db.upsert_user("u3", "carol", "carol@x.test", is_admin=False)
    rec = _make_record()
    adapter = _make_plex_adapter(
        {
            "alice": requests.ConnectionError("plex unreachable"),
            "bob": _plex_server([[_plex_track("rk-1", 2.0)]]),
            "carol": NotFound("no plex account"),
        }
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res == {"servers": 1, "users": 1, "rated": 1, "issues": 1, "cleared": 0, "errors": 1}


def test_unmatched_second_user_attaches(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    rec = _make_record()
    track = _plex_track("rk-unmatched", 2.0, file_path="/unmatched/song.flac")
    adapter = _make_plex_adapter(
        {
            "alice": _plex_server([[track]]),
            "bob": _plex_server([[track]]),
        }
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["issues"] == 2
    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["track_id"] is None
    assert issues[0]["user_id"] == "u1"
    comments = db.list_issue_comments(issues[0]["id"])
    assert len(comments) == 1
    assert comments[0]["body"] == "Also rated 1 star by bob in Home Plex."
    bob_flag = db.get_rating_flag(rec.id, "u2", "rk-unmatched")
    assert bob_flag is not None
    assert bob_flag["issue_id"] == issues[0]["id"]


def test_also_rated_comment_keeps_reporter_unread(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    _seed_library_file(db, track_id="trk-1", file_path="/music/Artist/Album/01.flac")
    rec = _make_record(path_mapping={"server_prefix": "/data/music", "local_prefix": "/music"})
    track = _plex_track("rk-1", 2.0, file_path="/data/music/Artist/Album/01.flac")
    adapter = _make_plex_adapter(
        {
            "alice": _plex_server([[track]]),
            "bob": _plex_server([[track]]),
        }
    )
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    ri.run_rating_issue_sweep(db, _cfg())

    issue = db.list_issues()[0]
    assert issue["reporter_seen_at"] is None
    assert issue["last_staff_activity_at"] is not None


def test_non_owner_skipped_user_flags_not_adopted(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_user("u1", "owner", "owner@x.test", is_admin=True)
    db.upsert_user("u2", "friend", "friend@x.test", is_admin=False)
    rec = _make_record()
    db.create_issue(
        {
            "id": "iss-friend",
            "user_id": "u2",
            "media_title": "Friend Song",
            "artist": "Some Artist",
            "issue_type": "low_rating",
            "problem_details": "Rated 1 star in Home Plex.",
        }
    )
    db.upsert_rating_flag(rec.id, "u2", "202", 1.0, None, "iss-friend")

    owner_handle = _plex_server([])
    adapter = _make_plex_adapter(
        {
            "owner": owner_handle,
            "friend": requests.RequestException("plex timeout"),
        },
        admin_username="owner",
    )
    adapter.plex_extras().server = owner_handle
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["errors"] == 1
    friend_flag = db.get_rating_flag(rec.id, "u2", "202")
    assert friend_flag is not None
    assert friend_flag["issue_id"] == "iss-friend"
    assert db.get_rating_flag(rec.id, "u1", "202") is None


def test_friend_cleared_flag_does_not_suppress_owner_rating(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_user("u1", "owner", "owner@x.test", is_admin=True)
    db.upsert_user("u2", "friend", "friend@x.test", is_admin=False)
    rec = _make_record(clear_on_fix=True)
    db.insert_media_server_row(
        {
            "id": rec.id,
            "kind": rec.kind,
            "name": rec.name,
            "url": rec.url,
            "api_key": rec.api_key,
            "rating_issue_clear_on_fix": True,
        }
    )
    db.create_issue(
        {
            "id": "iss-friend-resolved",
            "user_id": "u2",
            "media_title": "Shared Song",
            "artist": "Some Artist",
            "issue_type": "low_rating",
            "problem_details": "Rated 1 star in Home Plex.",
        }
    )
    db.upsert_rating_flag(rec.id, "u2", "303", 1.0, None, "iss-friend-resolved")
    assert db.set_issue_status("iss-friend-resolved", "resolved", "u1", True) is True

    owner_handle = _plex_server([[_plex_track("303", 1.0, title="Shared Song")]])
    friend_handle = _plex_server([])
    friend_handle.fetchItem = lambda _rk: (_ for _ in ()).throw(NotFound("missing"))
    adapter = _make_plex_adapter(
        {"owner": owner_handle, "friend": friend_handle},
        admin_username="owner",
    )
    adapter.plex_extras().server = owner_handle
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["issues"] == 1
    assert len(db.list_issues()) == 2
    owner_flag = db.get_rating_flag(rec.id, "u1", "303")
    assert owner_flag is not None
    assert owner_flag["issue_id"] != "iss-friend-resolved"
    assert owner_flag["clear_requested"] == 0


def _rated_song(song_id: str = "s1", rating: int = 1, path: str = "/data/music/Artist/Album/01.flac") -> dict[str, Any]:
    return {
        "id": song_id,
        "userRating": rating,
        "title": "Bad Song",
        "artist": "Some Artist",
        "album": "Some Album",
        "path": path,
    }


def _user_adapter(songs: list[dict[str, Any]]) -> MagicMock:
    user_adapter = MagicMock()
    user_adapter.iter_rated_songs.side_effect = lambda _max: iter(list(songs))
    return user_adapter


def _subsonic_setup(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    user_adapter: MagicMock,
    **record_kwargs: Any,
) -> tuple[registry.ServerRecord, MagicMock, Config]:
    monkeypatch.setattr(ri, "unseal", lambda _sealed, **_kw: "pw")
    rec = _make_record(server_id="sub-1", kind="subsonic", name="Navidrome", **record_kwargs)
    db.insert_media_server_row({"id": rec.id, "kind": rec.kind, "name": rec.name, "url": rec.url})
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.set_server_account("u1", rec.id, "alice_nd", "sealed-pw")
    adapter = MagicMock()
    adapter.with_login.return_value = user_adapter
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])
    return rec, adapter, _cfg()


def _subsonic_server(handler: Any) -> SubsonicMediaServer:
    return SubsonicMediaServer("http://srv", "alice", "pw", transport=httpx.MockTransport(handler))


def test_subsonic_iter_rated_songs_filters_and_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    page1: list[dict[str, Any]] = [{"id": f"p1-{i}"} for i in range(500)]
    page1[0]["userRating"] = 1
    page1[1]["userRating"] = 3
    page2 = [{"id": "p2-0", "userRating": 1}, {"id": "p2-1", "userRating": 0}]
    calls: list[tuple[str, dict[str, Any]]] = []

    def _request(endpoint: str, extra: Any = (), **_kw: Any) -> dict[str, Any]:
        params = dict(extra)
        calls.append((endpoint, params))
        return {"searchResult3": {"song": page1 if params["songOffset"] == 0 else page2}}

    server = _subsonic_server(lambda _r: httpx.Response(500))
    monkeypatch.setattr(server, "_request", _request)

    rated = list(server.iter_rated_songs(1))

    assert [s["id"] for s in rated] == ["p1-0", "p2-0"]
    assert [(e, p["songOffset"]) for e, p in calls] == [("search3", 0), ("search3", 500)]


def test_subsonic_set_rating_zero_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []
    server = _subsonic_server(lambda _r: httpx.Response(500))
    monkeypatch.setattr(server, "_request", lambda e, extra=(), **_kw: sent.append((e, dict(extra))) or {})

    server.set_rating("s1", 0)
    with pytest.raises(ValueError):
        server.set_rating("s1", 6)

    assert sent == [("setRating", {"id": "s1", "rating": 0})]


def test_subsonic_sweep_creates_issue(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_library_file(db, track_id="trk-1", file_path="/music/Artist/Album/01.flac")
    user_adapter = _user_adapter([_rated_song()])
    _rec, adapter, cfg = _subsonic_setup(
        db,
        monkeypatch,
        user_adapter,
        path_mapping={"server_prefix": "/data/music", "local_prefix": "/music"},
    )

    res = ri.run_rating_issue_sweep(db, cfg)

    assert res == {"servers": 1, "users": 1, "rated": 1, "issues": 1, "cleared": 0, "errors": 0}
    issue = db.list_issues()[0]
    assert issue["issue_type"] == "low_rating"
    assert issue["track_id"] == "trk-1"
    assert issue["album_id"] == "alb-1"
    assert issue["problem_details"] == "Rated 1 star in Navidrome."
    adapter.with_login.assert_called_once_with("alice_nd", "pw")
    user_adapter.close.assert_called_once_with()


def test_subsonic_relative_path_uses_root_folder(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.update_media_management_settings({"root_folder_path": "/library"})
    _seed_library_file(db, track_id="trk-1", file_path="/library/Artist/Album/01.flac")
    user_adapter = _user_adapter([_rated_song(path="Artist/Album/01.flac")])
    _rec, _adapter, cfg = _subsonic_setup(db, monkeypatch, user_adapter)

    ri.run_rating_issue_sweep(db, cfg)

    assert db.list_issues()[0]["track_id"] == "trk-1"


def test_subsonic_user_without_login_skipped(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_user("u2", "bob", "bob@x.test", is_admin=False)
    _rec, adapter, cfg = _subsonic_setup(db, monkeypatch, _user_adapter([]))

    res = ri.run_rating_issue_sweep(db, cfg)

    assert res["users"] == 1
    adapter.with_login.assert_called_once_with("alice_nd", "pw")


def test_subsonic_second_sweep_no_duplicate(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _rec, _adapter, cfg = _subsonic_setup(db, monkeypatch, _user_adapter([_rated_song()]))

    assert ri.run_rating_issue_sweep(db, cfg)["issues"] == 1
    assert ri.run_rating_issue_sweep(db, cfg)["issues"] == 0
    assert len(db.list_issues()) == 1


def test_subsonic_failed_read_keeps_flags(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_adapter = _user_adapter([_rated_song()])
    rec, _adapter, cfg = _subsonic_setup(db, monkeypatch, user_adapter)
    ri.run_rating_issue_sweep(db, cfg)
    user_adapter.iter_rated_songs.side_effect = MediaServerError("boom")

    res = ri.run_rating_issue_sweep(db, cfg)

    assert res["errors"] == 1
    assert db.get_rating_flag(rec.id, "u1", "s1") is not None
    assert user_adapter.close.call_count == 2


@pytest.mark.parametrize(("current_rating", "clears"), [(1, True), (4, False)])
def test_subsonic_clear_on_fix(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    current_rating: int,
    clears: bool,
) -> None:
    songs = [_rated_song()]
    user_adapter = _user_adapter(songs)
    rec, _adapter, cfg = _subsonic_setup(db, monkeypatch, user_adapter)
    ri.run_rating_issue_sweep(db, cfg)
    assert db.set_issue_status(db.list_issues()[0]["id"], "resolved", "u1", True) is True
    assert db.get_rating_flag(rec.id, "u1", "s1")["clear_requested"] == 1
    songs.clear()
    user_adapter._get_song.return_value = _Song.from_api(_rated_song(rating=current_rating))

    res = ri.run_rating_issue_sweep(db, cfg)

    if clears:
        user_adapter.set_rating.assert_called_once_with("s1", 0)
    else:
        user_adapter.set_rating.assert_not_called()
    assert res["cleared"] == 1
    assert res["issues"] == 0
    assert db.get_rating_flag(rec.id, "u1", "s1") is None


def _rated_album(album_id: str = "al1", rating: int = 1) -> dict[str, Any]:
    return {"id": album_id, "userRating": rating, "name": "Some Album", "artist": "Some Artist"}


def _album_adapter(songs: list[dict[str, Any]], albums: list[dict[str, Any]]) -> MagicMock:
    user_adapter = _user_adapter(songs)
    user_adapter.iter_rated_albums.side_effect = lambda _max: iter(list(albums))
    user_adapter.get_album.return_value = {**_rated_album(), "song": [{"id": "x"}, _rated_song()]}
    return user_adapter


def test_subsonic_iter_rated_albums_filters_and_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    page1: list[dict[str, Any]] = [{"id": f"p1-{i}"} for i in range(500)]
    page1[0]["userRating"] = 1
    page1[1]["userRating"] = 3
    page2 = [{"id": "p2-0", "userRating": 1}, {"id": "p2-1", "userRating": 0}]
    calls: list[tuple[str, int]] = []

    def _request(endpoint: str, extra: Any = (), **_kw: Any) -> dict[str, Any]:
        params = dict(extra)
        calls.append((endpoint, params["offset"]))
        return {"albumList2": {"album": page1 if params["offset"] == 0 else page2}}

    server = _subsonic_server(lambda _r: httpx.Response(500))
    monkeypatch.setattr(server, "_request", _request)

    rated = list(server.iter_rated_albums(1))

    assert [a["id"] for a in rated] == ["p1-0", "p2-0"]
    assert calls == [("getAlbumList2", 0), ("getAlbumList2", 500)]


def test_subsonic_get_album_not_found_returns_none() -> None:
    body = {"subsonic-response": {"status": "failed", "error": {"code": 70, "message": "not found"}}}
    server = _subsonic_server(lambda _r: httpx.Response(200, json=body))

    assert server.get_album("gone") is None


def test_album_rating_creates_album_issue_subsonic(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_library_file(db, track_id="trk-1", file_path="/music/Artist/Album/01.flac")
    user_adapter = _album_adapter([], [_rated_album()])
    rec, _adapter, cfg = _subsonic_setup(
        db,
        monkeypatch,
        user_adapter,
        albums=True,
        path_mapping={"server_prefix": "/data/music", "local_prefix": "/music"},
    )

    res = ri.run_rating_issue_sweep(db, cfg)

    assert res["issues"] == 1
    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["album_id"] == "alb-1"
    assert issues[0]["track_id"] is None
    assert issues[0]["item_type"] == "album"
    assert issues[0]["media_title"] == "Some Album"
    assert issues[0]["problem_details"] == "Album rated 1 star in Navidrome."
    flag = db.get_rating_flag(rec.id, "u1", "album:al1")
    assert flag is not None
    assert flag["issue_id"] == issues[0]["id"]
    assert ri.run_rating_issue_sweep(db, cfg)["issues"] == 0


def test_album_rating_ignored_when_switch_off(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    user_adapter = _album_adapter([], [_rated_album()])
    _rec, _adapter, cfg = _subsonic_setup(db, monkeypatch, user_adapter)

    res = ri.run_rating_issue_sweep(db, cfg)

    assert res["issues"] == 0
    assert db.list_issues() == []
    user_adapter.iter_rated_albums.assert_not_called()


def test_song_rating_attaches_to_open_album_issue(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_library_file(db, track_id="trk-1", file_path="/music/Artist/Album/01.flac")
    user_adapter = _album_adapter([_rated_song()], [_rated_album()])
    rec, _adapter, cfg = _subsonic_setup(
        db,
        monkeypatch,
        user_adapter,
        albums=True,
        path_mapping={"server_prefix": "/data/music", "local_prefix": "/music"},
    )

    ri.run_rating_issue_sweep(db, cfg)

    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["track_id"] is None
    comments = db.list_issue_comments(issues[0]["id"])
    assert [c["body"] for c in comments] == ['Also rated "Bad Song" 1 star by alice in Navidrome.']
    assert db.get_rating_flag(rec.id, "u1", "s1")["issue_id"] == issues[0]["id"]


def test_album_rating_plex_creates_album_issue(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    _seed_library_file(db, track_id="trk-1", file_path="/music/Artist/Album/01.flac")
    rec = _make_record(albums=True)
    album = SimpleNamespace(
        ratingKey=55,
        userRating=2.0,
        title="Some Album",
        parentTitle="Some Artist",
        tracks=lambda: [_plex_track("1", None, file_path="/music/Artist/Album/01.flac")],
    )
    section = SimpleNamespace(
        type="artist", title="Music", search=lambda **kw: [album] if kw["libtype"] == "album" else []
    )
    handle = SimpleNamespace(library=SimpleNamespace(sections=lambda: [section]))
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["issues"] == 1
    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["album_id"] == "alb-1"
    assert issues[0]["track_id"] is None
    assert issues[0]["artist"] == "Some Artist"
    assert db.get_rating_flag(rec.id, "u1", "album:55") is not None


@pytest.mark.parametrize(("current_rating", "clears"), [(1, True), (4, False)])
def test_subsonic_album_clear_on_fix(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    current_rating: int,
    clears: bool,
) -> None:
    albums = [_rated_album()]
    user_adapter = _album_adapter([], albums)
    rec, _adapter, cfg = _subsonic_setup(db, monkeypatch, user_adapter, albums=True)
    ri.run_rating_issue_sweep(db, cfg)
    assert db.set_issue_status(db.list_issues()[0]["id"], "resolved", "u1", True) is True
    assert db.get_rating_flag(rec.id, "u1", "album:al1")["clear_requested"] == 1
    albums.clear()
    user_adapter.get_album.return_value = _rated_album(rating=current_rating)

    res = ri.run_rating_issue_sweep(db, cfg)

    if clears:
        user_adapter.set_rating.assert_called_once_with("al1", 0)
    else:
        user_adapter.set_rating.assert_not_called()
    assert res["cleared"] == 1
    assert db.get_rating_flag(rec.id, "u1", "album:al1") is None


def test_plex_album_clear_strips_prefix(db: Database) -> None:
    rec = _make_record()
    user = db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.insert_media_server_row({"id": rec.id, "kind": rec.kind, "name": rec.name, "url": rec.url})
    db.upsert_rating_flag(rec.id, "u1", "album:55", 1.0, None, None, clear_requested=1)
    item = SimpleNamespace(userRating=2.0, rate=MagicMock())
    handle = MagicMock()
    handle.fetchItem.return_value = item

    handled = ri.clear_fixed_ratings(db, rec, user, handle)

    handle.fetchItem.assert_called_once_with(55)
    item.rate.assert_called_once_with(None)
    assert handled == {"album:55"}


@pytest.mark.parametrize("kind", ["plex", "subsonic"])
def test_album_matches_via_later_track(db: Database, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    _seed_library_file(db, track_id="trk-1", file_path="/music/Artist/Album/01.flac")
    paths = ["/music/Unknown/00.flac", "/music/Artist/Album/01.flac"]
    if kind == "plex":
        db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
        tracks = [_plex_track(str(i), None, file_path=p) for i, p in enumerate(paths)]
        album = SimpleNamespace(
            ratingKey=55, userRating=2.0, title="Some Album", parentTitle="Some Artist", tracks=lambda: tracks
        )
        section = SimpleNamespace(
            type="artist", title="Music", search=lambda **kw: [album] if kw["libtype"] == "album" else []
        )
        handle = SimpleNamespace(library=SimpleNamespace(sections=lambda: [section]))
        rec = _make_record(albums=True)
        adapter = _make_plex_adapter({"alice": handle})
        monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])
        cfg = _cfg()
    else:
        user_adapter = _album_adapter([], [_rated_album()])
        user_adapter.get_album.return_value = {
            **_rated_album(),
            "song": [_rated_song(song_id=f"s{i}", path=p) for i, p in enumerate(paths)],
        }
        _rec, _adapter, cfg = _subsonic_setup(db, monkeypatch, user_adapter, albums=True)

    ri.run_rating_issue_sweep(db, cfg)

    assert db.list_issues()[0]["album_id"] == "alb-1"


def test_plex_album_tracks_error_keeps_flags(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    rec = _make_record(albums=True)
    tracks = MagicMock(return_value=[_plex_track("1", None)])
    album = SimpleNamespace(
        ratingKey=55, userRating=2.0, title="Some Album", parentTitle="Some Artist", tracks=tracks
    )
    section = SimpleNamespace(
        type="artist", title="Music", search=lambda **kw: [album] if kw["libtype"] == "album" else []
    )
    handle = SimpleNamespace(library=SimpleNamespace(sections=lambda: [section]))
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])
    ri.run_rating_issue_sweep(db, _cfg())
    tracks.side_effect = requests.ConnectionError("boom")

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["errors"] == 1
    assert res["issues"] == 0
    assert db.get_rating_flag(rec.id, "u1", "album:55") is not None
    assert len(db.list_issues()) == 1


def test_album_flags_survive_switch_off(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    user_adapter = _album_adapter([], [_rated_album()])
    rec, adapter, cfg = _subsonic_setup(db, monkeypatch, user_adapter, albums=True, clear_on_fix=False)
    db.update_media_server_row(rec.id, {"rating_issue_clear_on_fix": False})
    ri.run_rating_issue_sweep(db, cfg)
    assert db.set_issue_status(db.list_issues()[0]["id"], "resolved", "u1", True) is True
    assert db.get_rating_flag(rec.id, "u1", "album:al1")["clear_requested"] == 0

    for albums_on in (False, True):
        current = dataclasses.replace(rec, rating_issue_albums=albums_on)
        monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None, r=current: [(r, adapter)])
        ri.run_rating_issue_sweep(db, cfg)

    issues = db.list_issues()
    assert len(issues) == 1
    assert issues[0]["status"] == "resolved"


@pytest.mark.parametrize("kind", ["plex", "subsonic"])
def test_clear_cancelled_when_switch_off(db: Database, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    if kind == "plex":
        db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
        rec = _make_record(clear_on_fix=False)
        db.insert_media_server_row({"id": rec.id, "kind": rec.kind, "name": rec.name, "url": rec.url})
        handle = _plex_server([[_plex_track("77", 2.0)]])
        handle.fetchItem = MagicMock()
        adapter = _make_plex_adapter({"alice": handle})
        monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])
        cfg, item_id = _cfg(), "77"
        server_calls = [handle.fetchItem]
    else:
        user_adapter = _user_adapter([_rated_song()])
        rec, _adapter, cfg = _subsonic_setup(db, monkeypatch, user_adapter, clear_on_fix=False)
        item_id = "s1"
        server_calls = [user_adapter.set_rating, user_adapter._get_song]
    db.upsert_rating_flag(rec.id, "u1", item_id, 1.0, None, None, clear_requested=1)

    res = ri.run_rating_issue_sweep(db, cfg)

    flag = db.get_rating_flag(rec.id, "u1", item_id)
    assert flag is not None
    assert flag["clear_requested"] == 0
    for call in server_calls:
        call.assert_not_called()
    assert res["issues"] == 0
    assert db.list_issues() == []
