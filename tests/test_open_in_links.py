"""Open-in links: schema v131 link_url, album/artist id remembering, URL building, on-demand lookups, routes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.jellyfin_fake import API_KEY, FakeJellyfin, default_state as jf_state
from tests.subsonic_fake import FakeSubsonic, default_state as ss_state
from trackseerr import open_in_links
from trackseerr.album_track_hydration import clear_negative_cache
from trackseerr.api.dependencies import get_config, get_db, require_user
from trackseerr.api.routes.library import router as library_router
from trackseerr.clients.plex import PlexClient
from trackseerr.config import Config
from trackseerr.media_servers import registry, server_settings
from trackseerr.media_servers.base import MediaServerError
from trackseerr.media_servers.jellyfin import JellyfinMediaServer
from trackseerr.media_servers.subsonic import SubsonicMediaServer
from trackseerr.playlist_identity import LibraryHit
from trackseerr.storage import SCHEMA_VERSION, Database

SONGS = [("Song A", "Artist 1", "Album X")]
CFG = Config(plex_url="", plex_token="")
FILE = "/music/Artist 1/Album X/01 - Song A.flac"


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "links.db"))
    clear_negative_cache()
    yield database
    database.close()


def _seed(db: Database) -> None:
    db.upsert_library_artist({"id": "art-1", "name": "Artist 1"})
    db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album X"})
    db.upsert_library_track(
        {"id": "trk-1", "album_id": "alb-1", "artist_id": "art-1", "title": "Song A", "track_number": 1, "disc_number": 1}
    )
    db.upsert_library_file(
        {"id": "file-1", "track_id": "trk-1", "file_path": FILE, "relative_path": "01 - Song A.flac",
         "codec": "flac", "quality_name": "FLAC", "size_bytes": 10}
    )


def _hit() -> LibraryHit:
    return LibraryHit(
        track_id="trk-1", title="Song A", artist="Artist 1", album="Album X", file_path=FILE, via="musicbrainz"
    )


def _jf():
    fake = FakeJellyfin(jf_state(SONGS))
    for s in fake.state.songs:
        s.path = f"/music/{s.artist}/{s.album}/01 - {s.title}.flac"
    server = JellyfinMediaServer("http://srv/", API_KEY, "admin", transport=fake.transport(), sleep=lambda _s: None)
    server.server_id = "jf-1"
    return server, fake


def _ss():
    fake = FakeSubsonic(ss_state(SONGS))
    for s in fake.state.songs:
        s.path = f"{s.artist}/{s.album}/01 - {s.title}.flac"
    server = SubsonicMediaServer("http://srv/", "admin", "pw", transport=fake.transport(), sleep=lambda _s: None)
    server.server_id = "ss-1"
    return server, fake


def _plex(machine_id: str = "machine-1") -> PlexClient:
    with patch("trackseerr.clients.plex.PlexServer"):
        client = PlexClient("http://localhost:32400", "token")
    client.server.machineIdentifier = machine_id
    client.server_id = "plex-1"
    return client


def _plex_item(rating_key: int = 77) -> SimpleNamespace:
    return SimpleNamespace(
        ratingKey=rating_key,
        parentRatingKey=88,
        grandparentRatingKey=99,
        title="Song A",
        media=[SimpleNamespace(parts=[SimpleNamespace(file="/plex/Artist 1/Album X/01 - Song A.flac")])],
    )


def _rows(db: Database) -> dict[tuple[str, str], str]:
    return {
        (r[0], r[1]): r[2]
        for r in db.conn.execute("SELECT entity, library_id, item_id FROM server_item_ids").fetchall()
    }


def _rec(kind: str, sid: str, url: str = "http://srv:8096", link_url: str = "", enabled: bool = True):
    return registry.ServerRecord(
        id=sid, kind=kind, name=f"{kind}-name", source="settings", url=url, link_url=link_url, enabled=enabled
    )


class _Wiring:
    """Install fake records/adapters into the registry for server_links."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.records: list[registry.ServerRecord] = []
        self.adapters: dict[str, Any] = {}
        monkeypatch.setattr(registry, "records", lambda config=None: tuple(self.records))
        monkeypatch.setattr(registry, "build_adapter", lambda rec: self.adapters.get(rec.id))
        monkeypatch.setattr(registry, "client_for", lambda pair: pair[1])

    def add(self, rec: registry.ServerRecord, adapter: Any) -> None:
        self.records.append(rec)
        self.adapters[rec.id] = adapter


# ---- schema and settings ----------------------------------------------------------------------------------------


def test_migration_v131_adds_link_url_and_fresh_schema_has_it(db: Database) -> None:
    assert SCHEMA_VERSION >= 131
    cols = [r[1] for r in db.conn.execute("PRAGMA table_info(media_servers)").fetchall()]
    assert "link_url" in cols
    db.conn.execute("ALTER TABLE media_servers DROP COLUMN link_url")
    cur = db.conn.cursor()
    db._migration_v131(cur)
    db._migration_v131(cur)
    assert "link_url" in [r[1] for r in db.conn.execute("PRAGMA table_info(media_servers)").fetchall()]


def test_settings_roundtrip_link_url_and_reject_javascript(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_records", registry._records)
    monkeypatch.setattr(registry, "_installed", registry._installed)
    config = CFG
    base = {"kind": "jellyfin", "name": "JF", "url": "http://jf.local:8096", "api_key": "k"}
    saved = server_settings.save(db, config, {**base, "link_url": "https://jf.example.com/"})
    assert saved["link_url"] == "https://jf.example.com"
    assert db.get_media_server_row(saved["id"])["link_url"] == "https://jf.example.com"
    rec = next(r for r in registry.records(config) if r.id == saved["id"])
    assert rec.link_url == "https://jf.example.com"
    with pytest.raises(server_settings.ServerSettingsError):
        server_settings.save(db, config, {**base, "id": saved["id"], "api_key": saved["api_key"], "link_url": "javascript:alert(1)"})
    cleared = server_settings.save(db, config, {**base, "id": saved["id"], "api_key": saved["api_key"], "link_url": ""})
    assert cleared["link_url"] == ""


# ---- remembering album and artist ids ---------------------------------------------------------------------------


def test_plex_remember_item_saves_album_and_artist(db: Database) -> None:
    _seed(db)
    client = _plex()
    client._remember_item(db, _hit(), ("Album X", "01 - Song A.flac"), _plex_item())
    assert _rows(db) == {
        ("track", "trk-1"): "77",
        ("album", "alb-1"): "88",
        ("artist", "art-1"): "99",
    }


def test_jellyfin_remember_song_saves_album_and_artist(db: Database) -> None:
    _seed(db)
    server, _fake = _jf()
    assert server._song_for_hit(_hit(), db) is not None
    rows = _rows(db)
    assert rows[("album", "alb-1")] == "alb-Album X"
    assert rows[("artist", "art-1")] == "aa-Artist 1"
    assert ("track", "trk-1") in rows


def test_subsonic_remember_song_saves_album_and_artist(db: Database) -> None:
    _seed(db)
    server, _fake = _ss()
    assert server._song_for_hit(_hit(), db) is not None
    rows = _rows(db)
    assert rows[("album", "alb-1")] == "alb-Album X"
    assert rows[("artist", "art-1")] == "art-Artist 1"


def test_deleting_album_and_artist_forgets_their_ids(db: Database) -> None:
    _seed(db)
    for key in ("jellyfin:jf-1",):
        db.save_server_item_id(key, "album", "alb-1", "x")
        db.save_server_item_id(key, "artist", "art-1", "y")
        db.save_server_item_id(key, "track", "trk-1", "z")
    assert db.delete_library_album("alb-1")
    assert ("album", "alb-1") not in _rows(db) and ("track", "trk-1") not in _rows(db)
    assert ("artist", "art-1") in _rows(db)
    assert db.delete_library_artist("art-1")
    assert _rows(db) == {}


# ---- links ------------------------------------------------------------------------------------------------------


def test_plex_track_link_opens_the_album_page(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(db)
    client = _plex("abc123")
    db.save_server_item_id(client.server_key, "track", "trk-1", "77")
    db.save_server_item_id(client.server_key, "album", "alb-1", "88")
    wiring = _Wiring(monkeypatch)
    wiring.add(_rec("plex", "plex-1"), client)
    links = open_in_links.server_links(db, CFG, "track", "trk-1")
    assert links == [
        {
            "server_id": "plex-1",
            "server_name": "plex-name",
            "kind": "plex",
            "url": "https://app.plex.tv/desktop/#!/server/abc123/details?key=%2Flibrary%2Fmetadata%2F88",
        }
    ]


def test_jellyfin_uses_link_url_when_set_else_url_and_strips_credentials(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(db)
    server, _fake = _jf()
    db.save_server_item_id("jellyfin:jf-1", "album", "alb-1", "AL1")
    wiring = _Wiring(monkeypatch)
    wiring.add(_rec("jellyfin", "jf-1", link_url="https://media.example.com/"), server)
    assert open_in_links.server_links(db, CFG, "album", "alb-1")[0]["url"] == (
        "https://media.example.com/web/#/details?id=AL1"
    )
    wiring.records[0] = _rec("jellyfin", "jf-1", url="http://user:pw@srv:8096/")
    url = open_in_links.server_links(db, CFG, "album", "alb-1")[0]["url"]
    assert url == "http://srv:8096/web/#/details?id=AL1"
    assert "pw" not in url


def test_navidrome_song_links_to_album_and_plain_subsonic_is_skipped(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(db)
    server, fake = _ss()
    db.save_server_item_id("subsonic:ss-1", "album", "alb-1", "NAL")
    wiring = _Wiring(monkeypatch)
    wiring.add(_rec("subsonic", "ss-1", url="http://nav:4533"), server)
    server._is_navidrome = True
    assert open_in_links.server_links(db, CFG, "track", "trk-1")[0]["url"] == "http://nav:4533/app/#/album/NAL/show"
    db.save_server_item_id("subsonic:ss-1", "artist", "art-1", "NAR")
    assert open_in_links.server_links(db, CFG, "artist", "art-1")[0]["url"] == "http://nav:4533/app/#/artist/NAR/show"
    server._is_navidrome = False
    assert open_in_links.server_links(db, CFG, "track", "trk-1") == []


def test_missing_track_id_resolves_once_then_saved(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(db)
    server, fake = _jf()
    wiring = _Wiring(monkeypatch)
    wiring.add(_rec("jellyfin", "jf-1"), server)
    first = open_in_links.server_links(db, CFG, "track", "trk-1")
    assert len(first) == 1 and first[0]["url"].startswith("http://srv:8096/web/#/details?id=")
    calls = len(fake.state.calls)
    assert calls > 0
    assert open_in_links.server_links(db, CFG, "track", "trk-1") == first
    assert len(fake.state.calls) == calls


def test_album_and_artist_resolve_through_one_owned_track(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(db)
    server, fake = _jf()
    wiring = _Wiring(monkeypatch)
    wiring.add(_rec("jellyfin", "jf-1"), server)
    album = open_in_links.server_links(db, CFG, "album", "alb-1")
    assert album[0]["url"].endswith("id=alb-Album%20X")
    calls = len(fake.state.calls)
    artist = open_in_links.server_links(db, CFG, "artist", "art-1")  # saved by the same lookup
    assert artist[0]["url"].endswith("id=aa-Artist%201")
    assert len(fake.state.calls) == calls


def test_server_error_omits_that_server_and_disabled_is_skipped(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(db)
    good, _fake = _jf()
    bad = SimpleNamespace(server_key="jellyfin:bad")

    def boom(hit: LibraryHit, db_: Any = None) -> None:
        raise MediaServerError("down", safe_detail="down")

    bad._song_for_hit = boom
    off, _fake2 = _jf()
    wiring = _Wiring(monkeypatch)
    wiring.add(_rec("jellyfin", "bad"), bad)
    wiring.add(_rec("jellyfin", "jf-1"), good)
    wiring.add(_rec("jellyfin", "jf-off", enabled=False), off)
    links = open_in_links.server_links(db, CFG, "track", "trk-1")
    assert [link["server_id"] for link in links] == ["jf-1"]


def test_not_found_on_server_is_left_out(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(db)
    server, fake = _jf()
    fake.state.songs.clear()
    wiring = _Wiring(monkeypatch)
    wiring.add(_rec("jellyfin", "jf-1"), server)
    assert open_in_links.server_links(db, CFG, "track", "trk-1") == []


# ---- routes -----------------------------------------------------------------------------------------------------


def _client(db: Database, user: Optional[dict[str, Any]] = None) -> TestClient:
    app = FastAPI()
    app.include_router(library_router, prefix="/api/library")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: CFG
    app.dependency_overrides[require_user] = lambda: user or {"id": "u1", "is_admin": False, "permissions": 0}
    return TestClient(app)


def test_route_404_for_unknown_ids(db: Database) -> None:
    client = _client(db)
    for kind in ("tracks", "albums", "artists"):
        assert client.get(f"/api/library/{kind}/nope/server-links").status_code == 404


def test_route_non_admin_gets_links(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(db)
    server, _fake = _jf()
    db.save_server_item_id("jellyfin:jf-1", "artist", "art-1", "AR1")
    wiring = _Wiring(monkeypatch)
    wiring.add(_rec("jellyfin", "jf-1"), server)
    resp = _client(db).get("/api/library/artists/art-1/server-links")
    assert resp.status_code == 200, resp.text
    assert resp.json() == [
        {"server_id": "jf-1", "server_name": "jellyfin-name", "kind": "jellyfin", "url": "http://srv:8096/web/#/details?id=AR1"}
    ]
