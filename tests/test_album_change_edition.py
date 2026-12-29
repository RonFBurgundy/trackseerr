"""Tests for listing, previewing, and applying MusicBrainz album editions."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

from trackseerr import album_editions
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import (
    get_config,
    get_db,
    get_discovery_client,
    get_mbid_enricher,
)
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryFile, LibraryTrack
from trackseerr.storage import Database


class FakeEnricher:
    """Canned MusicBrainz enricher returning pre-parsed compact releases."""

    def __init__(self, releases_by_rg: Optional[dict[str, list[dict[str, Any]]]] = None) -> None:
        self.releases_by_rg = releases_by_rg or {}

    def get_release_group_releases(self, release_group_id: str, force: bool = False) -> list[dict[str, Any]]:
        return list(self.releases_by_rg.get(release_group_id, []))


class FakeDiscoveryClient:
    """Minimal discovery client stub."""

    def get_artist_details(self, foreign_artist_id: str) -> Optional[dict[str, Any]]:
        return None


@pytest.fixture
def db(tmp_path: Path):
    d = Database(str(tmp_path / "change_edition.db"))
    d.update_media_management_settings(
        {
            "root_folder_path": str(tmp_path / "music"),
            "staging_folder_path": str(tmp_path / "staging"),
            "library_mode": "native",
            "enrich_mbids": False,
        }
    )
    yield d
    d.close()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


@pytest.fixture
def headers(db: Database, config: Config) -> dict[str, str]:
    admin = db.upsert_user("admin-1", "admin_user", "admin@example.com", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=admin["id"], username="admin_user", is_admin=True, secret_key=secret
    )
    db.create_session(token, admin["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _make_client(db: Database, config: Config, enricher: FakeEnricher) -> TestClient:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_mbid_enricher] = lambda: enricher
    app.dependency_overrides[get_discovery_client] = lambda: FakeDiscoveryClient()
    return TestClient(app)


def _std_tracks(count: int = 12) -> list[dict[str, Any]]:
    return [
        {
            "position": i,
            "title": f"Song {i}",
            "length": 180000,
            "recording_id": f"rec-std-{i}",
        }
        for i in range(1, count + 1)
    ]


def _deluxe_bonus_tracks(count: int = 4) -> list[dict[str, Any]]:
    return [
        {
            "position": i,
            "title": f"Bonus {i}",
            "length": 200000,
            "recording_id": f"rec-bonus-{i}",
        }
        for i in range(1, count + 1)
    ]


def _make_release(
    release_id: str,
    *,
    title: str = "Album",
    date: Optional[str] = "2012-10-22",
    country: Optional[str] = "US",
    status: str = "Official",
    fmt: str = "CD",
    discs: list[list[dict[str, Any]]],
) -> dict[str, Any]:
    return {
        "id": release_id,
        "title": title,
        "date": date,
        "country": country,
        "status": status,
        "track_count": sum(len(d) for d in discs),
        "media": [
            {"position": idx + 1, "format": fmt, "tracks": tracks}
            for idx, tracks in enumerate(discs)
        ],
    }


def _seed_album(
    db: Database,
    *,
    album_id: str = "alb-1",
    artist_id: str = "art-1",
    rg_id: Optional[str] = "rg-1",
    release_id: Optional[str] = "rel-std-us",
    monitored: bool = True,
) -> None:
    db.upsert_library_artist(
        LibraryArtist(id=artist_id, name="Kendrick Lamar", mbid="mbid-kl", monitored=True, monitor_option="all")
    )
    db.upsert_library_album(
        LibraryAlbum(
            id=album_id,
            artist_id=artist_id,
            title="good kid, m.A.A.d city",
            mb_release_group_id=rg_id,
            mb_release_id=release_id,
            monitored=monitored,
        )
    )


def _attach_file(db: Database, track_id: str, album_id: str, artist_id: str) -> None:
    db.upsert_library_file(
        LibraryFile(
            id=f"file-{track_id}",
            track_id=track_id,
            file_path=f"/music/{track_id}.flac",
            relative_path=f"{track_id}.flac",
            codec="FLAC",
            size_bytes=1024,
        )
    )


def test_editions_grouped_by_tracklist(db: Database) -> None:
    _seed_album(db, release_id="rel-std-us")
    std_disc = _std_tracks(12)
    bonus_disc = _deluxe_bonus_tracks(4)
    releases = [
        _make_release("rel-std-gb", date="2012-10-23", country="GB", discs=[std_disc]),
        _make_release("rel-std-us", date="2012-10-22", country="US", discs=[std_disc]),
        _make_release("rel-std-jp", date="2012-10-24", country="JP", discs=[std_disc]),
        _make_release("rel-dlx-us", date="2012-10-22", country="US", discs=[std_disc, bonus_disc]),
        _make_release("rel-dlx-de", date="2012-11-01", country="DE", discs=[std_disc, bonus_disc]),
    ]
    enricher = FakeEnricher({"rg-1": releases})

    res = album_editions.list_editions(db, enricher, "alb-1")
    assert res["musicbrainz_unavailable"] is False
    assert len(res["editions"]) == 2

    first, second = res["editions"]
    assert first["is_current"] is True
    assert first["release_id"] == "rel-std-us"
    assert first["release_count"] == 3
    assert first["countries"] == ["GB", "JP", "US"]
    assert first["disc_track_counts"] == [12]

    assert second["is_current"] is False
    assert second["release_id"] == "rel-dlx-us"
    assert second["release_count"] == 2
    assert second["countries"] == ["DE", "US"]
    assert second["disc_track_counts"] == [12, 4]


def test_editions_sorted_current_then_files_matched(db: Database) -> None:
    _seed_album(db, release_id="rel-std")
    for i in range(1, 13):
        tid = f"trk-s-{i}"
        db.upsert_library_track(
            LibraryTrack(
                id=tid,
                album_id="alb-1",
                artist_id="art-1",
                title=f"Song {i}",
                track_number=i,
                disc_number=1,
                duration_seconds=180.0,
                mb_recording_id=f"rec-std-{i}",
            )
        )
        _attach_file(db, tid, "alb-1", "art-1")
    for i in range(1, 5):
        tid = f"trk-b-{i}"
        db.upsert_library_track(
            LibraryTrack(
                id=tid,
                album_id="alb-1",
                artist_id="art-1",
                title=f"Bonus {i}",
                track_number=i,
                disc_number=2,
                duration_seconds=200.0,
                mb_recording_id=f"rec-bonus-{i}",
            )
        )
        _attach_file(db, tid, "alb-1", "art-1")

    releases = [
        _make_release("rel-other", date="2012-10-20", discs=[_std_tracks(10)]),
        _make_release("rel-dlx", date="2012-10-25", discs=[_std_tracks(12), _deluxe_bonus_tracks(4)]),
        _make_release("rel-std", date="2012-10-22", discs=[_std_tracks(12)]),
    ]
    enricher = FakeEnricher({"rg-1": releases})

    res = album_editions.list_editions(db, enricher, "alb-1")
    ids = [ed["release_id"] for ed in res["editions"]]
    assert ids == ["rel-std", "rel-dlx", "rel-other"]
    assert res["editions"][0]["files_total"] == 16
    assert res["editions"][0]["files_matched"] == 12
    assert res["editions"][1]["files_matched"] == 16
    assert res["editions"][2]["files_matched"] == 10


def test_preview_updates_adds_removes_and_keeps(db: Database) -> None:
    _seed_album(db, release_id="rel-std")
    for i in range(1, 13):
        num = 2 if i == 1 else (1 if i == 2 else i)
        db.upsert_library_track(
            LibraryTrack(
                id=f"trk-{i}",
                album_id="alb-1",
                artist_id="art-1",
                title=f"Song {i}",
                track_number=num,
                disc_number=1,
                duration_seconds=180.0,
                mb_recording_id=f"rec-std-{i}",
            )
        )

    db.upsert_library_track(
        LibraryTrack(
            id="trk-extra-remove",
            album_id="alb-1",
            artist_id="art-1",
            title="Fileless Extra",
            track_number=99,
            disc_number=1,
            duration_seconds=150.0,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-extra-file",
            album_id="alb-1",
            artist_id="art-1",
            title="Filed Extra",
            track_number=98,
            disc_number=1,
            duration_seconds=150.0,
        )
    )
    _attach_file(db, "trk-extra-file", "alb-1", "art-1")

    db.upsert_library_track(
        LibraryTrack(
            id="trk-extra-req",
            album_id="alb-1",
            artist_id="art-1",
            title="Requested Extra",
            track_number=97,
            disc_number=1,
            duration_seconds=150.0,
        )
    )
    db.upsert_user("u-1", "requester", "req@example.com", is_admin=False)
    with db._lock:
        db.conn.execute(
            "INSERT INTO music_requests (id, user_id, item_type, title, artist, catalog_track_id, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("req-1", "u-1", "track", "Requested Extra", "Kendrick Lamar", "trk-extra-req", "pending"),
        )
        db.conn.commit()

    dlx = _make_release("rel-dlx", discs=[_std_tracks(12), _deluxe_bonus_tracks(4)])
    enricher = FakeEnricher({"rg-1": [dlx]})

    preview = album_editions.preview_edition(db, enricher, "alb-1", "rel-dlx")
    assert preview["summary"] == {"same": 10, "update": 2, "add": 4, "keep": 2, "remove": 1}

    keeps = {r["track_id"]: r["reason"] for r in preview["rows"] if r["action"] == "keep"}
    assert keeps == {"trk-extra-file": "has a file", "trk-extra-req": "requested"}
    removes = [r["track_id"] for r in preview["rows"] if r["action"] == "remove"]
    assert removes == ["trk-extra-remove"]


def test_apply_edition_rewrites_tracklist_and_pins(db: Database) -> None:
    _seed_album(db, release_id="rel-std", monitored=True)
    for i in range(1, 13):
        num = 2 if i == 1 else (1 if i == 2 else i)
        db.upsert_library_track(
            LibraryTrack(
                id=f"trk-{i}",
                album_id="alb-1",
                artist_id="art-1",
                title=f"Song {i}",
                track_number=num,
                disc_number=1,
                duration_seconds=180.0,
                mb_recording_id=f"rec-std-{i}",
            )
        )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-extra-remove",
            album_id="alb-1",
            artist_id="art-1",
            title="Fileless Extra",
            track_number=99,
            disc_number=1,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-extra-file",
            album_id="alb-1",
            artist_id="art-1",
            title="Filed Extra",
            track_number=98,
            disc_number=1,
        )
    )
    _attach_file(db, "trk-extra-file", "alb-1", "art-1")

    dlx = _make_release("rel-dlx", date="2012-10-22", country="US", discs=[_std_tracks(12), _deluxe_bonus_tracks(4)])
    enricher = FakeEnricher({"rg-1": [dlx]})

    res = album_editions.apply_edition(db, enricher, "alb-1", "rel-dlx", actor_user_id="admin-1")
    assert res["album_id"] == "alb-1"
    assert res["release_id"] == "rel-dlx"
    assert res["summary"] == {"same": 10, "update": 2, "add": 4, "keep": 1, "remove": 1}

    album = db.get_library_album("alb-1")
    assert album is not None
    assert album["mb_release_id"] == "rel-dlx"
    assert album["edition_pinned"] is True
    assert album["total_tracks"] == 16

    tracks = db.list_library_tracks(album_id="alb-1", limit=100)
    by_id = {t["id"]: t for t in tracks}
    assert by_id["trk-1"]["track_number"] == 1
    assert by_id["trk-2"]["track_number"] == 2
    assert "trk-extra-remove" not in by_id
    assert "trk-extra-file" in by_id
    bonus = [t for t in tracks if t["disc_number"] == 2]
    assert len(bonus) == 4
    assert all(t["monitored"] is True for t in bonus)

    events = db.list_item_events("album", "alb-1")
    edition_events = [e for e in events if e["event"] == "edition_changed"]
    assert len(edition_events) == 1
    assert "2012 US" in edition_events[0]["message"]
    assert "16 songs" in edition_events[0]["message"]


def test_apply_twice_is_safe(db: Database) -> None:
    _seed_album(db, release_id="rel-std")
    for i in range(1, 13):
        db.upsert_library_track(
            LibraryTrack(
                id=f"trk-{i}",
                album_id="alb-1",
                artist_id="art-1",
                title=f"Song {i}",
                track_number=i,
                disc_number=1,
                duration_seconds=180.0,
                mb_recording_id=f"rec-std-{i}",
            )
        )
    dlx = _make_release("rel-dlx", discs=[_std_tracks(12), _deluxe_bonus_tracks(4)])
    enricher = FakeEnricher({"rg-1": [dlx]})

    first = album_editions.apply_edition(db, enricher, "alb-1", "rel-dlx")
    assert first["summary"]["add"] == 4

    second = album_editions.apply_edition(db, enricher, "alb-1", "rel-dlx")
    assert second["summary"] == {"same": 16, "update": 0, "add": 0, "keep": 0, "remove": 0}


def test_preview_rejects_release_from_other_group(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_album(db, rg_id="rg-1", release_id="rel-std")
    enricher = FakeEnricher({"rg-1": [_make_release("rel-std", discs=[_std_tracks(12)])]})
    client = _make_client(db, config, enricher)

    resp = client.get("/api/library/albums/alb-1/editions/rel-other-group/preview", headers=headers)
    assert resp.status_code == 422
    assert "isn't part of this album" in resp.json()["detail"]


def test_editions_unlinked_album_422(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_album(db, rg_id=None, release_id=None)
    enricher = FakeEnricher({})
    client = _make_client(db, config, enricher)

    resp = client.get("/api/library/albums/alb-1/editions", headers=headers)
    assert resp.status_code == 422
    assert "Find match" in resp.json()["detail"]


def test_album_record_exposes_edition_pinned(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_album(db, rg_id="rg-1", release_id="rel-std")
    db.set_album_edition("alb-1", "rel-std", pinned=True)
    enricher = FakeEnricher({})
    client = _make_client(db, config, enricher)

    detail = client.get("/api/library/albums/alb-1", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["edition_pinned"] is True

    listing = client.get("/api/library/albums", headers=headers)
    assert listing.status_code == 200
    items = listing.json()
    assert any(a["id"] == "alb-1" and a["edition_pinned"] is True for a in items)


def test_routes_list_preview_apply_and_404(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_album(db, rg_id="rg-1", release_id="rel-std")
    std = _make_release("rel-std", discs=[_std_tracks(12)])
    dlx = _make_release("rel-dlx", discs=[_std_tracks(12), _deluxe_bonus_tracks(4)])
    enricher = FakeEnricher({"rg-1": [std, dlx]})
    client = _make_client(db, config, enricher)

    assert client.get("/api/library/albums/missing/editions", headers=headers).status_code == 404

    listed = client.get("/api/library/albums/alb-1/editions", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()["editions"]) == 2

    prev = client.get("/api/library/albums/alb-1/editions/rel-dlx/preview", headers=headers)
    assert prev.status_code == 200
    assert prev.json()["summary"]["add"] == 16

    applied = client.post("/api/library/albums/alb-1/edition", json={"release_id": "rel-dlx"}, headers=headers)
    assert applied.status_code == 200
    assert applied.json()["release_id"] == "rel-dlx"
    assert db.get_library_album("alb-1")["edition_pinned"] is True


def test_change_edition_starts_background_retag(
    db: Database, config: Config, headers: dict[str, str], monkeypatch
) -> None:
    _seed_album(db, rg_id="rg-1", release_id="rel-std")
    std = _make_release("rel-std", discs=[_std_tracks(12)])
    dlx = _make_release("rel-dlx", discs=[_std_tracks(12), _deluxe_bonus_tracks(4)])
    enricher = FakeEnricher({"rg-1": [std, dlx]})
    client = _make_client(db, config, enricher)

    calls: list[str] = []
    monkeypatch.setattr(
        "trackseerr.api.routes.library.albums.retag_album_files_in_background",
        lambda _db, aid, **_kw: calls.append(aid),
    )

    resp = client.post("/api/library/albums/alb-1/edition", json={"release_id": "rel-dlx"}, headers=headers)
    assert resp.status_code == 200
    assert calls == ["alb-1"]

    calls.clear()
    bad = client.post("/api/library/albums/missing/edition", json={"release_id": "rel-dlx"}, headers=headers)
    assert bad.status_code == 404
    assert calls == []


def test_apply_edition_respects_artist_monitor_option_existing(db: Database) -> None:
    db.upsert_library_artist(
        LibraryArtist(id="art-1", name="Kendrick Lamar", mbid="mbid-kl", monitored=True, monitor_option="existing")
    )
    db.upsert_library_album(
        LibraryAlbum(
            id="alb-1",
            artist_id="art-1",
            title="good kid, m.A.A.d city",
            mb_release_group_id="rg-1",
            mb_release_id="rel-std",
            monitored=True,
        )
    )
    for i in range(1, 13):
        db.upsert_library_track(
            LibraryTrack(
                id=f"trk-{i}",
                album_id="alb-1",
                artist_id="art-1",
                title=f"Song {i}",
                track_number=i,
                disc_number=1,
                duration_seconds=180.0,
                mb_recording_id=f"rec-std-{i}",
                monitored=True,
            )
        )
    dlx = _make_release("rel-dlx", discs=[_std_tracks(12), _deluxe_bonus_tracks(4)])
    enricher = FakeEnricher({"rg-1": [dlx]})

    res = album_editions.apply_edition(db, enricher, "alb-1", "rel-dlx")
    assert res["summary"]["add"] == 4

    tracks = db.list_library_tracks(album_id="alb-1", limit=100)
    bonus = [t for t in tracks if t["disc_number"] == 2]
    assert len(bonus) == 4
    assert all(t["monitored"] is False for t in bonus)


def test_preview_and_apply_keep_active_download_and_pending_release(db: Database) -> None:
    _seed_album(db, release_id="rel-std")
    for tid, title, num in [
        ("trk-dl", "Downloading Extra", 97),
        ("trk-pr", "Pending Extra", 98),
        ("trk-done", "Imported Extra", 99),
    ]:
        db.upsert_library_track(
            LibraryTrack(
                id=tid,
                album_id="alb-1",
                artist_id="art-1",
                title=title,
                track_number=num,
                disc_number=1,
                duration_seconds=180.0,
            )
        )
    with db._lock:
        db.conn.execute(
            "INSERT INTO download_clients (id, name, driver_type, host_url) VALUES (?, ?, ?, ?)",
            ("cli-1", "qBit", "qbittorrent", "http://localhost:8080"),
        )
        db.conn.execute(
            "INSERT INTO active_downloads (id, client_id, title, artist, status, track_id, album_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("dl-1", "cli-1", "Downloading Extra", "Kendrick Lamar", "downloading", "trk-dl", "alb-1"),
        )
        db.conn.execute(
            "INSERT INTO active_downloads (id, client_id, title, artist, status, track_id, album_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("dl-2", "cli-1", "Imported Extra", "Kendrick Lamar", "imported", "trk-done", "alb-1"),
        )
        db.conn.execute(
            "INSERT INTO pending_releases (item_key, title, artist_name, album_id, track_id, added_at, release_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("key-pr-1", "Pending Extra", "Kendrick Lamar", "alb-1", "trk-pr", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z"),
        )
        db.conn.commit()

    std = _make_release("rel-std", discs=[_std_tracks(2)])
    enricher = FakeEnricher({"rg-1": [std]})

    preview = album_editions.preview_edition(db, enricher, "alb-1", "rel-std")
    keeps = {r["track_id"]: r["reason"] for r in preview["rows"] if r["action"] == "keep"}
    assert keeps == {"trk-dl": "downloading", "trk-pr": "waiting to download"}
    removes = [r["track_id"] for r in preview["rows"] if r["action"] == "remove"]
    assert removes == ["trk-done"]

    album_editions.apply_edition(db, enricher, "alb-1", "rel-std")
    remaining_ids = {t["id"] for t in db.list_library_tracks(album_id="alb-1", limit=100)}
    assert "trk-dl" in remaining_ids
    assert "trk-pr" in remaining_ids
    assert "trk-done" not in remaining_ids


def test_keep_slot_collision_flagged_and_moved_to_end(db: Database) -> None:
    _seed_album(db, release_id="rel-std")
    db.upsert_library_track(
        LibraryTrack(
            id="trk-keep-collide",
            album_id="alb-1",
            artist_id="art-1",
            title="Live Intro (Unlisted)",
            track_number=1,
            disc_number=1,
            duration_seconds=180.0,
        )
    )
    _attach_file(db, "trk-keep-collide", "alb-1", "art-1")

    std = _make_release("rel-std", discs=[_std_tracks(3)])
    enricher = FakeEnricher({"rg-1": [std]})

    preview = album_editions.preview_edition(db, enricher, "alb-1", "rel-std")
    keep_rows = [r for r in preview["rows"] if r["action"] == "keep"]
    assert len(keep_rows) == 1
    assert keep_rows[0]["conflict"] is True
    assert keep_rows[0]["reason"] == "has a file; moved to the end of disc 1"

    album_editions.apply_edition(db, enricher, "alb-1", "rel-std")
    tracks = db.list_library_tracks(album_id="alb-1", limit=100)
    by_id = {t["id"]: t for t in tracks}
    assert by_id["trk-keep-collide"]["disc_number"] == 1
    assert by_id["trk-keep-collide"]["track_number"] == 4
    slot_1_tracks = [t for t in tracks if t["disc_number"] == 1 and t["track_number"] == 1]
    assert len(slot_1_tracks) == 1
    assert slot_1_tracks[0]["id"] != "trk-keep-collide"
    assert slot_1_tracks[0]["title"] == "Song 1"


def test_parse_release_media_preserves_format_for_edition_row() -> None:
    from trackseerr.clients.mbid_enricher import _parse_release_media

    media = _parse_release_media(
        [
            {"position": 1, "format": "CD", "tracks": [{"position": 1, "title": "A"}]},
            {"position": 2, "format": "DVD-Video", "tracks": [{"position": 1, "title": "B"}]},
        ]
    )
    row = album_editions.edition_row({"id": "rel-1", "media": media})
    assert row["formats"] == ["CD", "DVD-Video"]


def test_audit_21_relink_adds_unmonitored_tracks(db: Database) -> None:
    _seed_album(db, release_id="rel-std", monitored=True)
    for i in range(1, 13):
        db.upsert_library_track(
            LibraryTrack(
                id=f"trk-{i}", album_id="alb-1", artist_id="art-1", title=f"Song {i}",
                track_number=i, disc_number=1, duration_seconds=180.0, mb_recording_id=f"rec-std-{i}",
            )
        )
    dlx = _make_release("rel-dlx", date="2012-10-22", country="US", discs=[_std_tracks(12), _deluxe_bonus_tracks(4)])
    album_editions.apply_edition(db, FakeEnricher({"rg-1": [dlx]}), "alb-1", "rel-dlx", monitor_added=False)
    bonus = [t for t in db.list_library_tracks(album_id="alb-1", limit=100) if t["disc_number"] == 2]
    assert len(bonus) == 4
    assert all(t["monitored"] is False for t in bonus)


class _InlineThread:
    def __init__(self, target, daemon: bool = False, name: Optional[str] = None) -> None:
        self._target = target

    def start(self) -> None:
        self._target()


def test_change_edition_retag_skips_keep_tracks(
    db: Database, config: Config, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from trackseerr.api.routes.library import tagging

    _seed_album(db, rg_id="rg-1", release_id="rel-std")
    for i in (1, 2):
        tid = f"trk-{i}"
        db.upsert_library_track(
            LibraryTrack(
                id=tid, album_id="alb-1", artist_id="art-1", title=f"Song {i}",
                track_number=i, disc_number=1, duration_seconds=180.0, mb_recording_id=f"rec-std-{i}",
            )
        )
        _attach_file(db, tid, "alb-1", "art-1")
    db.upsert_library_track(
        LibraryTrack(
            id="trk-keep", album_id="alb-1", artist_id="art-1", title="Unmatched Local Track",
            track_number=99, disc_number=1, duration_seconds=150.0,
        )
    )
    _attach_file(db, "trk-keep", "alb-1", "art-1")

    dlx = _make_release("rel-dlx", discs=[_std_tracks(2)])
    client = _make_client(db, config, FakeEnricher({"rg-1": [dlx]}))

    seen: list[list[str]] = []
    monkeypatch.setattr(tagging.threading, "Thread", _InlineThread)
    monkeypatch.setattr(
        tagging,
        "retag_file_ids",
        lambda _db, _plex, fids: seen.append(sorted(fids)) or {"retagged": len(fids), "errors": 0, "skipped": 0},
    )

    resp = client.post("/api/library/albums/alb-1/edition", json={"release_id": "rel-dlx"}, headers=headers)
    assert resp.status_code == 200
    assert "matched_track_ids" not in resp.json()
    assert seen == [["file-trk-1", "file-trk-2"]]


def test_change_edition_retag_db_error_returns_ok(
    db: Database, config: Config, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import sqlite3
    from trackseerr.api.routes.library import tagging

    _seed_album(db, rg_id="rg-1", release_id="rel-std")
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1", album_id="alb-1", artist_id="art-1", title="Song 1",
            track_number=1, disc_number=1, duration_seconds=180.0, mb_recording_id="rec-std-1",
        )
    )
    _attach_file(db, "trk-1", "alb-1", "art-1")
    dlx = _make_release("rel-dlx", discs=[_std_tracks(2)])
    client = _make_client(db, config, FakeEnricher({"rg-1": [dlx]}))

    def _boom(_db: Any, _aid: str, _tids: Any = None) -> list[str]:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(tagging.threading, "Thread", _InlineThread)
    monkeypatch.setattr(tagging, "_collect_album_retag_file_ids", _boom)

    with caplog.at_level("WARNING"):
        resp = client.post("/api/library/albums/alb-1/edition", json={"release_id": "rel-dlx"}, headers=headers)

    assert resp.status_code == 200
    assert "Background retag for album alb-1 failed" in caplog.text


def test_background_retag_passes_media_client(
    db: Database, config: Config, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from trackseerr.api.dependencies import get_media_client
    from trackseerr.api.routes.library import tagging

    _seed_album(db, rg_id="rg-1", release_id="rel-std")
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1", album_id="alb-1", artist_id="art-1", title="Song 1",
            track_number=1, disc_number=1, duration_seconds=180.0, mb_recording_id="rec-std-1",
        )
    )
    _attach_file(db, "trk-1", "alb-1", "art-1")
    dlx = _make_release("rel-dlx", discs=[_std_tracks(2)])

    fake_media_client = object()
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_mbid_enricher] = lambda: FakeEnricher({"rg-1": [dlx]})
    app.dependency_overrides[get_discovery_client] = lambda: FakeDiscoveryClient()
    app.dependency_overrides[get_media_client] = lambda: fake_media_client
    client = TestClient(app)

    seen_clients: list[Any] = []
    monkeypatch.setattr(tagging.threading, "Thread", _InlineThread)
    monkeypatch.setattr(
        tagging,
        "retag_file_ids",
        lambda _db, plex, fids: seen_clients.append((plex, list(fids))) or {"retagged": len(fids), "errors": 0, "skipped": 0},
    )

    resp = client.post("/api/library/albums/alb-1/edition", json={"release_id": "rel-dlx"}, headers=headers)
    assert resp.status_code == 200
    assert seen_clients == [(fake_media_client, ["file-trk-1"])]

    seen_clients.clear()
    tagging.retag_files_in_background(db, ["file-trk-1"], plex_client=fake_media_client)
    assert seen_clients == [(fake_media_client, ["file-trk-1"])]
