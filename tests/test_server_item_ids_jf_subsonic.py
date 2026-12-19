"""Remembered item ids for Jellyfin and Navidrome/Subsonic playlist matching (mirrors the Plex tests)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tests.jellyfin_fake import API_KEY, FakeJellyfin, default_state as jf_state
from tests.subsonic_fake import FakeSubsonic, default_state as ss_state
from trackseerr.album_track_hydration import clear_negative_cache
from trackseerr.media_servers.jellyfin import JellyfinMediaServer
from trackseerr.media_servers.song_scoring import tail_two_components
from trackseerr.media_servers.subsonic import SubsonicMediaServer
from trackseerr.models import Track
from trackseerr.playlist_identity import LibraryHit
from trackseerr.server_item_store import tail_key
from trackseerr.storage import Database

SONGS = [("Song A", "Artist 1", "Album X"), ("Song B", "Artist 1", "Album X")]
TAIL = "Album X/01 - Song A.flac"


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "ids.db"))
    clear_negative_cache()
    yield database
    database.close()


def _hit(track_id: str = "trk-1", title: str = "Song A", name: str = "01 - Song A.flac") -> LibraryHit:
    return LibraryHit(
        track_id=track_id,
        title=title,
        artist="Artist 1",
        album="Album X",
        file_path=f"/data/Artist 1/Album X/{name}",
        via="musicbrainz",
    )


def _rows(db: Database) -> list[tuple]:
    return [
        tuple(r)
        for r in db.conn.execute(
            "SELECT server_key, entity, library_id, item_id, file_tail FROM server_item_ids ORDER BY library_id"
        ).fetchall()
    ]


def _jf(songs=SONGS, server_id: str | None = "jf-1"):
    fake = FakeJellyfin(jf_state(songs))
    for s in fake.state.songs:
        s.path = f"/music/{s.artist}/{s.album}/01 - {s.title}.flac"
    server = JellyfinMediaServer("http://srv/", API_KEY, "admin", transport=fake.transport(), sleep=lambda _s: None)
    server.server_id = server_id
    return server, fake


def _ss(songs=SONGS, server_id: str | None = "ss-1", transport=None):
    fake = FakeSubsonic(ss_state(songs))
    for s in fake.state.songs:
        s.path = f"{s.artist}/{s.album}/01 - {s.title}.flac"
    server = SubsonicMediaServer(
        "http://srv/", "admin", "pw", transport=transport or fake.transport(), sleep=lambda _s: None
    )
    server.server_id = server_id
    return server, fake


def _sync(server, db: Database, titles: list[str], hits: dict[int, LibraryHit]):
    tracks = [Track(t, "Artist 1", "Album X") for t in titles]
    return server.match_playlist_tracks(tracks, 0.9, db, library_hits=hits)


def _jf_search_calls(fake: FakeJellyfin) -> int:
    return sum(1 for _m, p, q in fake.state.calls if p == "/Items" and "Ids" not in q and "SearchTerm" in q)


def _jf_id_calls(fake: FakeJellyfin) -> list[dict[str, str]]:
    return [q for _m, p, q in fake.state.calls if p == "/Items" and "Ids" in q]


# ----------------------------------------------------------------------------- shared helper


def test_tail_key_helper_matches_stored_format() -> None:
    assert tail_key(tail_two_components("/a/Album X/01 - Song A.flac")) == TAIL


# ----------------------------------------------------------------------------- Jellyfin


def test_jf_first_match_saves_id(db: Database) -> None:
    server, _fake = _jf()
    matched, missing = _sync(server, db, ["Song A"], {0: _hit()})
    assert [m.id for m in matched] == ["s1"] and not missing
    assert _rows(db) == [("jellyfin:jf-1", "track", "trk-1", "s1", TAIL)]


def test_jf_prefetch_skips_search(db: Database) -> None:
    server, fake = _jf()
    db.save_server_item_id("jellyfin:jf-1", "track", "trk-1", "s1", TAIL)
    matched, _missing = _sync(server, db, ["Song A"], {0: _hit()})
    assert [m.id for m in matched] == ["s1"]
    assert _jf_search_calls(fake) == 0
    assert len(_jf_id_calls(fake)) == 1
    assert server._prefetched_songs == {}  # cleared after the sync


def test_jf_stale_id_forgotten_and_researched(db: Database) -> None:
    server, fake = _jf()
    db.save_server_item_id("jellyfin:jf-1", "track", "trk-1", "s2", TAIL)  # s2's path ends elsewhere
    matched, _missing = _sync(server, db, ["Song A"], {0: _hit()})
    assert [m.id for m in matched] == ["s1"]
    assert _jf_search_calls(fake) > 0
    assert _rows(db) == [("jellyfin:jf-1", "track", "trk-1", "s1", TAIL)]


def test_jf_prefetch_one_request_per_100(db: Database) -> None:
    songs = [(f"Song {i}", "Artist 1", "Album X") for i in range(150)]
    server, fake = _jf(songs)
    hits: dict[int, LibraryHit] = {}
    for i, s in enumerate(fake.state.songs):
        name = f"01 - {s.title}.flac"
        hits[i] = _hit(f"trk-{i}", s.title, name)
        db.save_server_item_id("jellyfin:jf-1", "track", f"trk-{i}", s.id, f"Album X/{name}")
    matched, missing = _sync(server, db, [s[0] for s in songs], hits)
    assert len(matched) == 150 and not missing
    calls = _jf_id_calls(fake)
    assert [len(q["Ids"].split(",")) for q in calls] == [100, 50]
    assert _jf_search_calls(fake) == 0


def test_jf_no_server_id_disables_cache(db: Database) -> None:
    server, fake = _jf(server_id=None)
    assert server.server_key is None
    matched, _missing = _sync(server, db, ["Song A"], {0: _hit()})
    assert [m.id for m in matched] == ["s1"]
    assert _rows(db) == [] and _jf_id_calls(fake) == []


# ----------------------------------------------------------------------------- Subsonic


def test_ss_first_match_saves_id(db: Database) -> None:
    server, _fake = _ss()
    matched, missing = _sync(server, db, ["Song A"], {0: _hit()})
    assert [m.id for m in matched] == ["s1"] and not missing
    assert _rows(db) == [("subsonic:ss-1", "track", "trk-1", "s1", TAIL)]


def test_ss_prefetch_skips_search(db: Database) -> None:
    server, fake = _ss()
    db.save_server_item_id("subsonic:ss-1", "track", "trk-1", "s1", TAIL)
    matched, _missing = _sync(server, db, ["Song A"], {0: _hit()})
    assert [m.id for m in matched] == ["s1"]
    assert fake.state.request_counts.get("getSong") == 1
    assert fake.state.request_counts.get("search3", 0) == 0


def test_ss_not_found_forgotten(db: Database) -> None:
    server, fake = _ss()
    db.save_server_item_id("subsonic:ss-1", "track", "trk-1", "gone-id", TAIL)  # error code 70 from getSong
    matched, _missing = _sync(server, db, ["Song A"], {0: _hit()})
    assert [m.id for m in matched] == ["s1"]
    assert fake.state.request_counts.get("search3", 0) > 0
    assert _rows(db) == [("subsonic:ss-1", "track", "trk-1", "s1", TAIL)]


def test_ss_transport_error_stops_prefetch_and_searches(db: Database) -> None:
    fake = FakeSubsonic(ss_state(SONGS))
    for s in fake.state.songs:
        s.path = f"{s.artist}/{s.album}/01 - {s.title}.flac"
    attempts = {"getSong": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getSong.view") or request.url.path.endswith("/getSong"):
            attempts["getSong"] += 1
            raise httpx.ConnectError("down")
        return fake.handle(request)

    server = SubsonicMediaServer(
        "http://srv/", "admin", "pw", transport=httpx.MockTransport(handler), sleep=lambda _s: None
    )
    server.server_id = "ss-1"
    db.save_server_item_id("subsonic:ss-1", "track", "trk-1", "s1", TAIL)
    db.save_server_item_id("subsonic:ss-1", "track", "trk-2", "s2", "Album X/01 - Song B.flac")
    hits = {0: _hit(), 1: _hit("trk-2", "Song B", "01 - Song B.flac")}
    matched, missing = _sync(server, db, ["Song A", "Song B"], hits)
    assert sorted(m.id for m in matched) == ["s1", "s2"] and not missing  # found by searching
    assert 1 <= attempts["getSong"] <= 3  # one id's retries only: the prefetch stopped at the first failure
    assert fake.state.request_counts.get("search3", 0) > 0
    # Nothing was forgotten because of the outage.
    assert {r[2] for r in _rows(db)} == {"trk-1", "trk-2"}
