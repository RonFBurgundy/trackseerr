"""Tests for manual import MusicBrainz search, editions, edition tracks, and ensure-track."""

from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

from trackseerr import manual_import_catalog
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import (
    get_config,
    get_db,
    get_discovery_client,
    get_mbid_enricher,
)
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryTrack
from trackseerr.storage import Database


class FakeEnricher:
    """Canned MusicBrainz enricher returning pre-parsed shapes."""

    def __init__(
        self,
        *,
        recordings: Optional[list[dict[str, Any]]] = None,
        release_groups: Optional[list[dict[str, Any]]] = None,
        releases_by_rg: Optional[dict[str, list[dict[str, Any]]]] = None,
    ) -> None:
        self.recordings = recordings
        self.release_groups = release_groups
        self.releases_by_rg = releases_by_rg or {}
        self.recording_calls: list[tuple[str, str, int]] = []
        self.release_group_calls: list[tuple[Optional[str], str, int]] = []

    def search_recordings(
        self, artist: str, title: str, limit: int = 10
    ) -> Optional[list[dict[str, Any]]]:
        self.recording_calls.append((artist, title, limit))
        return self.recordings

    def search_release_groups(
        self, artist: Optional[str], title: str, limit: int = 10
    ) -> Optional[list[dict[str, Any]]]:
        self.release_group_calls.append((artist, title, limit))
        return self.release_groups

    def get_release_group_releases(
        self, release_group_id: str, force: bool = False
    ) -> list[dict[str, Any]]:
        return list(self.releases_by_rg.get(release_group_id, []))

    def get_release_group_tracks(self, release_group_id: str) -> list[dict[str, Any]]:
        return []


class FakeDiscoveryClient:
    """Minimal discovery client stub."""

    def get_artist_details(self, foreign_artist_id: str) -> Optional[dict[str, Any]]:
        return None


@pytest.fixture
def db(tmp_path: Path):
    d = Database(str(tmp_path / "mb_search.db"))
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


def _make_client(
    db: Database,
    config: Config,
    enricher: FakeEnricher,
    discovery: Optional[FakeDiscoveryClient] = None,
) -> TestClient:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_mbid_enricher] = lambda: enricher
    app.dependency_overrides[get_discovery_client] = lambda: (discovery or FakeDiscoveryClient())
    return TestClient(app)


def _seed_artist_and_album(
    db: Database,
    *,
    artist_id: str = "art-1",
    artist_name: str = "Kendrick Lamar",
    artist_mbid: str = "mbid-kl",
    album_id: str = "alb-1",
    album_title: str = "good kid, m.A.A.d city",
    rg_id: str = "rg-x",
    release_id: Optional[str] = "rel-std",
) -> tuple[dict[str, Any], dict[str, Any]]:
    artist = db.upsert_library_artist(
        LibraryArtist(
            id=artist_id,
            name=artist_name,
            mbid=artist_mbid,
            foreign_artist_id=artist_mbid,
            path=f"/music/{artist_name}",
        )
    )
    album = db.upsert_library_album(
        LibraryAlbum(
            id=album_id,
            artist_id=artist_id,
            title=album_title,
            year=2012,
            mb_release_group_id=rg_id,
            mb_release_id=release_id,
        )
    )
    return artist, album


def test_search_merges_library_and_musicbrainz(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_artist_and_album(db, rg_id="rg-x", album_title="good kid, m.A.A.d city")
    enricher = FakeEnricher(
        recordings=[
            {
                "id": "rec-1",
                "title": "The Recipe (Black Hippy remix)",
                "score": 98,
                "length_ms": 261000,
                "artist_credit": "Kendrick Lamar",
                "artist_names": ["Kendrick Lamar"],
                "artist_ids": ["mbid-kl"],
                "release_groups": [
                    {
                        "id": "rg-va",
                        "title": "Various Compilation",
                        "primary_type": "Album",
                        "secondary_types": ["Compilation"],
                        "is_various": True,
                    },
                    {
                        "id": "rg-x",
                        "title": "good kid, m.A.A.d city",
                        "primary_type": "Album",
                        "secondary_types": [],
                        "is_various": False,
                    },
                ],
            }
        ],
        release_groups=[
            {
                "id": "rg-x",
                "title": "good kid, m.A.A.d city",
                "score": 100,
                "primary_type": "Album",
                "secondary_types": [],
                "first_release_date": "2012-10-22",
                "artist_credit": "Kendrick Lamar",
                "artist_ids": ["mbid-kl"],
                "is_various": False,
            },
            {
                "id": "rg-y",
                "title": "good kid, m.A.A.d city (Deluxe)",
                "score": 90,
                "primary_type": "Album",
                "secondary_types": [],
                "first_release_date": "2013-01-01",
                "artist_credit": "Kendrick Lamar",
                "artist_ids": ["mbid-kl"],
                "is_various": False,
            },
        ],
    )
    client = _make_client(db, config, enricher)
    resp = client.get(
        "/api/library/manual-import/search",
        params={"q": "good kid", "artist": "Kendrick Lamar"},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["musicbrainz_unavailable"] is False
    hits = body["hits"]
    assert [h["kind"] for h in hits] == ["library_album", "mb_song", "mb_album"]
    assert hits[0]["album_id"] == "alb-1"
    assert hits[0]["release_group_id"] == "rg-x"
    assert hits[1]["recording_id"] == "rec-1"
    assert hits[1]["release_group_id"] == "rg-x"
    assert hits[1]["album_id"] == "alb-1"
    assert hits[1]["is_various"] is False
    assert hits[1]["length_seconds"] == pytest.approx(261.0)
    assert hits[2]["release_group_id"] == "rg-y"
    assert hits[2]["year"] == 2013


def test_search_musicbrainz_down_returns_library_only(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_artist_and_album(db, rg_id="rg-x", album_title="good kid, m.A.A.d city")
    enricher = FakeEnricher(recordings=None, release_groups=None)
    client = _make_client(db, config, enricher)
    resp = client.get(
        "/api/library/manual-import/search",
        params={"q": "good kid", "artist": "Kendrick Lamar"},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["musicbrainz_unavailable"] is True
    assert len(body["hits"]) == 1
    assert body["hits"][0]["kind"] == "library_album"
    assert body["hits"][0]["album_id"] == "alb-1"


def test_search_without_artist_skips_song_search(db: Database) -> None:
    enricher = FakeEnricher(
        recordings=[
            {
                "id": "rec-should-not-appear",
                "title": "Some Song",
                "length_ms": 180000,
                "artist_credit": "Someone",
                "artist_ids": [],
                "release_groups": [{"id": "rg-1", "title": "Alb", "is_various": False}],
            }
        ],
        release_groups=[],
    )
    res = manual_import_catalog.search_targets(db, enricher, "Some Song", None)
    assert enricher.recording_calls == []
    assert res["hits"] == []
    assert res["musicbrainz_unavailable"] is False


def test_editions_current_first_then_official_by_date(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_artist_and_album(db, rg_id="rg-x", release_id="rel-current")
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-x": [
                {
                    "id": "rel-boot",
                    "title": "Bootleg",
                    "status": "Bootleg",
                    "date": "2012-01-01",
                    "country": "US",
                    "track_count": 12,
                    "media": [{"position": 1, "format": "CD", "tracks": []}],
                },
                {
                    "id": "rel-nodate",
                    "title": "Official No Date",
                    "status": "Official",
                    "date": None,
                    "country": "XW",
                    "track_count": 12,
                    "media": [{"position": 1, "format": "Digital Media", "tracks": []}],
                },
                {
                    "id": "rel-later",
                    "title": "Deluxe 2013",
                    "status": "Official",
                    "date": "2013-02-01",
                    "country": "GB",
                    "track_count": 16,
                    "media": [
                        {"position": 1, "format": "CD", "tracks": []},
                        {"position": 2, "format": "CD", "tracks": []},
                    ],
                },
                {
                    "id": "rel-early",
                    "title": "Original 2012",
                    "status": "Official",
                    "date": "2012-10-22",
                    "country": "US",
                    "track_count": 12,
                    "media": [{"position": 1, "format": "Vinyl", "tracks": []}],
                },
                {
                    "id": "rel-current",
                    "title": "Current Edition",
                    "status": "Official",
                    "date": "2014-05-01",
                    "country": "US",
                    "track_count": 12,
                    "media": [{"position": 1, "format": "CD", "tracks": []}],
                },
            ]
        }
    )
    client = _make_client(db, config, enricher)
    resp = client.get(
        "/api/library/manual-import/editions",
        params={"release_group_id": "rg-x", "album_id": "alb-1"},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["current_release_id"] == "rel-current"
    assert [e["release_id"] for e in body["editions"]] == [
        "rel-current",
        "rel-early",
        "rel-later",
        "rel-nodate",
        "rel-boot",
    ]
    assert body["editions"][2]["formats"] == ["CD"]


def test_edition_tracks_merges_library_and_missing_songs(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_artist_and_album(db, rg_id="rg-x")
    for idx in range(1, 13):
        db.upsert_library_track(
            LibraryTrack(
                id=f"trk-{idx}",
                album_id="alb-1",
                artist_id="art-1",
                title=f"Track {idx}",
                track_number=idx,
                disc_number=1,
                mb_recording_id=f"rec-{idx}",
            )
        )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-orphan",
            album_id="alb-1",
            artist_id="art-1",
            title="Exclusive Old Bonus",
            track_number=13,
            disc_number=1,
            mb_recording_id="rec-orphan",
        )
    )

    deluxe_tracks = [
        {
            "position": idx,
            "number": str(idx),
            "title": f"Track {idx}",
            "recording_id": f"rec-{idx}",
            "length": 200000,
        }
        for idx in range(1, 13)
    ] + [
        {
            "position": idx,
            "number": str(idx),
            "title": f"Bonus {idx}",
            "recording_id": f"rec-bonus-{idx}",
            "length": 210000,
        }
        for idx in range(13, 17)
    ]

    enricher = FakeEnricher(
        releases_by_rg={
            "rg-x": [
                {
                    "id": "rel-deluxe",
                    "title": "Deluxe",
                    "status": "Official",
                    "date": "2012-10-22",
                    "track_count": 16,
                    "media": [{"position": 1, "tracks": deluxe_tracks}],
                }
            ]
        }
    )
    client = _make_client(db, config, enricher)
    resp = client.get(
        "/api/library/manual-import/edition-tracks",
        params={"release_group_id": "rg-x", "release_id": "rel-deluxe", "album_id": "alb-1"},
        headers=headers,
    )
    assert resp.status_code == 200
    tracks = resp.json()
    assert len(tracks) == 17  # 12 matched + 4 missing + 1 unmatched library track
    in_lib = [t for t in tracks if t["in_library"]]
    missing = [t for t in tracks if not t["in_library"]]
    assert len(in_lib) == 13
    assert len(missing) == 4
    assert all(t["id"].startswith("mb:rel-deluxe:") for t in missing)
    assert tracks[-1]["id"] == "trk-orphan"


def test_edition_tracks_matches_by_title_when_no_recording_id(db: Database) -> None:
    _seed_artist_and_album(db, rg_id="rg-x")
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Money Trees",
            track_number=5,
            disc_number=1,
            mb_recording_id=None,
        )
    )
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-x": [
                {
                    "id": "rel-1",
                    "title": "Standard",
                    "media": [
                        {
                            "position": 1,
                            "tracks": [
                                {
                                    "position": 5,
                                    "number": "5",
                                    "title": "Money Trees",
                                    "recording_id": "rec-mt",
                                    "length": 386000,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    tracks = manual_import_catalog.edition_tracks(db, enricher, "rg-x", "rel-1", "alb-1")
    assert len(tracks) == 1
    assert tracks[0]["id"] == "trk-1"
    assert tracks[0]["in_library"] is True


def test_ensure_track_adds_missing_song_to_existing_album(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_artist_and_album(db, rg_id="rg-x")
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-x": [
                {
                    "id": "rel-deluxe",
                    "title": "Deluxe",
                    "media": [
                        {
                            "position": 2,
                            "tracks": [
                                {
                                    "position": 4,
                                    "number": "4",
                                    "title": "The Recipe (Black Hippy remix)",
                                    "recording_id": "rec-recipe",
                                    "length": 261000,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    client = _make_client(db, config, enricher)
    payload = {
        "release_group": {
            "id": "rg-x",
            "title": "good kid, m.A.A.d city",
            "primary_type": "Album",
            "secondary_types": [],
            "first_release_date": "2012-10-22",
        },
        "release_id": "rel-deluxe",
        "recording_id": "rec-recipe",
        "artist_mbid": "mbid-kl",
        "artist_name": "Kendrick Lamar",
    }
    r1 = client.post("/api/library/manual-import/ensure-track", json=payload, headers=headers)
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["album_id"] == "alb-1"
    assert d1["track"]["disc_number"] == 2
    assert d1["track"]["track_number"] == 4
    assert d1["track"]["mb_recording_id"] == "rec-recipe"
    assert d1["track"]["in_library"] is True

    r2 = client.post("/api/library/manual-import/ensure-track", json=payload, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["track"]["id"] == d1["track"]["id"]
    assert len(db.list_library_tracks(album_id="alb-1", limit=100)) == 1


def test_ensure_track_creates_album_for_new_release_group(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_library_artist(
        LibraryArtist(
            id="art-1",
            name="Kendrick Lamar",
            mbid="mbid-kl",
            foreign_artist_id="mbid-kl",
            path="/music/Kendrick Lamar",
        )
    )
    monkeypatch.setattr("trackseerr.album_track_hydration.hydrate_album_tracks", lambda *_a, **_kw: None)
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-new": [
                {
                    "id": "rel-new",
                    "title": "untitled unmastered.",
                    "media": [
                        {
                            "position": 1,
                            "tracks": [
                                {
                                    "position": 2,
                                    "number": "2",
                                    "title": "untitled 02 | 06.23.2014.",
                                    "recording_id": "rec-u02",
                                    "length": 258000,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    res = manual_import_catalog.ensure_track(
        db,
        enricher,
        release_group={
            "id": "rg-new",
            "title": "untitled unmastered.",
            "primary_type": "Album",
            "secondary_types": ["Compilation"],
            "first_release_date": "2016-03-04",
        },
        release_id="rel-new",
        recording_id="rec-u02",
        artist_mbid="mbid-kl",
        artist_name="Kendrick Lamar",
    )
    album = db.get_library_album(res["album_id"])
    assert album is not None
    assert album["mb_release_group_id"] == "rg-new"
    assert res["track"]["mb_recording_id"] == "rec-u02"
    assert res["track"]["track_number"] == 2


def test_ensure_track_unknown_recording_is_422(db: Database, config: Config, headers: dict[str, str]) -> None:
    _seed_artist_and_album(db, rg_id="rg-x")
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-x": [{"id": "rel-1", "title": "Std", "media": [{"position": 1, "tracks": []}]}]
        }
    )
    client = _make_client(db, config, enricher)
    resp = client.post(
        "/api/library/manual-import/ensure-track",
        json={
            "release_group": {"id": "rg-x", "title": "good kid, m.A.A.d city"},
            "release_id": "rel-1",
            "recording_id": "rec-missing",
            "artist_mbid": "mbid-kl",
            "artist_name": "Kendrick Lamar",
        },
        headers=headers,
    )
    assert resp.status_code == 422
    assert "release" in resp.json()["detail"].lower()


def test_ensure_track_creates_unmonitored_mbid_artist_without_ingest(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_ingest(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise AssertionError("ingest_artist_native must not be called")

    monkeypatch.setattr("trackseerr.artist_ingest.ingest_artist_native", fail_ingest)
    monkeypatch.setattr("trackseerr.album_track_hydration.hydrate_album_tracks", lambda *_a, **_kw: None)

    enricher = FakeEnricher(
        releases_by_rg={
            "rg-new": [
                {
                    "id": "rel-new",
                    "title": "New Album",
                    "media": [
                        {
                            "position": 1,
                            "tracks": [
                                {
                                    "position": 1,
                                    "number": "1",
                                    "title": "Intro",
                                    "recording_id": "rec-intro",
                                    "length": 120000,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    res = manual_import_catalog.ensure_track(
        db,
        enricher,
        release_group={"id": "rg-new", "title": "New Album", "primary_type": "Album"},
        release_id="rel-new",
        recording_id="rec-intro",
        artist_mbid="mbid-new",
        artist_name="New Artist",
    )
    artist = db.get_library_artist_by_mbid("mbid-new")
    assert artist is not None
    assert artist["name"] == "New Artist"
    assert artist["mbid"] == "mbid-new"
    assert not artist.get("foreign_artist_id")
    assert bool(artist["monitored"]) is False
    assert artist["monitor_option"] == "none"
    assert res["track"]["artist_id"] == artist["id"]
    assert res["track"]["mb_recording_id"] == "rec-intro"
    track_row = db.get_library_track(res["track"]["id"])
    assert track_row is not None
    assert bool(track_row["monitored"]) is False


def test_ensure_track_same_name_different_mbid_creates_new_artist(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.upsert_library_artist(
        LibraryArtist(
            id="art-uk",
            name="Genesis",
            mbid="mbid-uk-prog",
            path="/music/Genesis",
            monitored=True,
        )
    )
    monkeypatch.setattr("trackseerr.album_track_hydration.hydrate_album_tracks", lambda *_a, **_kw: None)
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-us": [
                {
                    "id": "rel-us",
                    "title": "In the Beginning",
                    "media": [
                        {
                            "position": 1,
                            "tracks": [
                                {
                                    "position": 1,
                                    "number": "1",
                                    "title": "Angeline",
                                    "recording_id": "rec-ang",
                                    "length": 180000,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    res = manual_import_catalog.ensure_track(
        db,
        enricher,
        release_group={"id": "rg-us", "title": "In the Beginning", "primary_type": "Album"},
        release_id="rel-us",
        recording_id="rec-ang",
        artist_mbid="mbid-us-psych",
        artist_name="Genesis",
    )
    assert res["track"]["artist_id"] != "art-uk"
    us_artist = db.get_library_artist_by_mbid("mbid-us-psych")
    assert us_artist is not None
    assert us_artist["id"] == res["track"]["artist_id"]
    assert bool(us_artist["monitored"]) is False


def test_ensure_track_various_artists_files_under_va_with_performer_credit(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("trackseerr.album_track_hydration.hydrate_album_tracks", lambda *_a, **_kw: None)
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-va": [
                {
                    "id": "rel-va",
                    "title": "Now That's What I Call Music",
                    "media": [
                        {
                            "position": 1,
                            "tracks": [
                                {
                                    "position": 3,
                                    "number": "3",
                                    "title": "Club Banger",
                                    "recording_id": "rec-va-3",
                                    "length": 210000,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    res = manual_import_catalog.ensure_track(
        db,
        enricher,
        release_group={
            "id": "rg-va",
            "title": "Now That's What I Call Music",
            "primary_type": "Album",
            "secondary_types": ["Compilation"],
            "is_various": True,
        },
        release_id="rel-va",
        recording_id="rec-va-3",
        artist_mbid="mbid-perf",
        artist_name="Solo Performer",
    )
    album = db.get_library_album(res["album_id"])
    assert album is not None
    va_artist = db.get_library_artist(album["artist_id"])
    assert va_artist is not None
    assert va_artist["name"] == "Various Artists"
    assert res["track"]["artist_id"] == va_artist["id"]
    credits = db.list_track_artists(res["track"]["id"])
    assert len(credits) == 1
    assert credits[0]["artist_name"] == "Solo Performer"
    assert credits[0]["artist_mbid"] == "mbid-perf"
    assert credits[0]["role"] == "primary"


def test_ensure_track_reuses_existing_album_for_release_group(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_artist_and_album(db, artist_id="art-va", artist_name="Various Artists", album_id="alb-va", rg_id="rg-shared")
    monkeypatch.setattr("trackseerr.album_track_hydration.hydrate_album_tracks", lambda *_a, **_kw: None)
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-shared": [
                {
                    "id": "rel-shared",
                    "title": "Shared Comp",
                    "media": [
                        {
                            "position": 1,
                            "tracks": [
                                {
                                    "position": 1,
                                    "number": "1",
                                    "title": "Shared Track",
                                    "recording_id": "rec-shared",
                                    "length": 190000,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    res = manual_import_catalog.ensure_track(
        db,
        enricher,
        release_group={"id": "rg-shared", "title": "Shared Comp", "is_various": True},
        release_id="rel-shared",
        recording_id="rec-shared",
        artist_mbid="mbid-guest",
        artist_name="Guest Artist",
    )
    assert res["album_id"] == "alb-va"
    assert len(db.list_library_albums(limit=50)) == 1


def test_editions_groups_identical_tracklists(db: Database) -> None:
    _seed_artist_and_album(db, rg_id="rg-grp", release_id="rel-gb")
    std_tracks = [
        {"position": 1, "number": "1", "title": "Track One", "recording_id": "rec-1", "length": 180000},
        {"position": 2, "number": "2", "title": "Track Two", "recording_id": "rec-2", "length": 200000},
    ]
    dlx_tracks = std_tracks + [
        {"position": 3, "number": "3", "title": "Bonus Track", "recording_id": "rec-3", "length": 210000},
    ]
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-grp": [
                {
                    "id": "rel-us",
                    "title": "Standard US",
                    "status": "Official",
                    "date": "2020-01-01",
                    "country": "US",
                    "track_count": 2,
                    "media": [{"position": 1, "format": "CD", "tracks": std_tracks}],
                },
                {
                    "id": "rel-gb",
                    "title": "Standard UK",
                    "status": "Official",
                    "date": "2020-02-01",
                    "country": "GB",
                    "track_count": 2,
                    "media": [{"position": 1, "format": "CD", "tracks": std_tracks}],
                },
                {
                    "id": "rel-dlx",
                    "title": "Deluxe",
                    "status": "Official",
                    "date": "2020-06-01",
                    "country": "XW",
                    "track_count": 3,
                    "media": [{"position": 1, "format": "Digital Media", "tracks": dlx_tracks}],
                },
            ]
        }
    )
    res = manual_import_catalog.album_editions(db, enricher, "rg-grp", "alb-1")
    assert [e["release_id"] for e in res["editions"]] == ["rel-gb", "rel-dlx"]


def test_ensure_track_reuses_title_matched_track_without_recording_id(db: Database) -> None:
    _seed_artist_and_album(db, rg_id="rg-x")
    db.upsert_library_track(
        LibraryTrack(
            id="trk-no-rec",
            album_id="alb-1",
            artist_id="art-1",
            title="Money Trees",
            track_number=5,
            disc_number=1,
            mb_recording_id=None,
            monitored=True,
        )
    )
    enricher = FakeEnricher(
        releases_by_rg={
            "rg-x": [
                {
                    "id": "rel-std",
                    "title": "Standard",
                    "media": [
                        {
                            "position": 1,
                            "tracks": [
                                {
                                    "position": 5,
                                    "number": "5",
                                    "title": "Money Trees",
                                    "recording_id": "rec-mt",
                                    "length": 386000,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    res = manual_import_catalog.ensure_track(
        db,
        enricher,
        release_group={"id": "rg-x", "title": "good kid, m.A.A.d city"},
        release_id="rel-std",
        recording_id="rec-mt",
        artist_mbid="mbid-kl",
        artist_name="Kendrick Lamar",
    )
    assert res["track"]["id"] == "trk-no-rec"
    assert res["track"]["mb_recording_id"] == "rec-mt"
    assert len(db.list_library_tracks(album_id="alb-1", limit=100)) == 1
    refetched = db.get_library_track("trk-no-rec")
    assert refetched is not None
    assert refetched["mb_recording_id"] == "rec-mt"


def test_commit_rejects_mb_track_id(
    tmp_path: Path, db: Database, config: Config, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    music = tmp_path / "music"
    staging = tmp_path / "staging"
    music.mkdir(parents=True, exist_ok=True)
    staging.mkdir(parents=True, exist_ok=True)
    db.update_media_management_settings(
        {"root_folder_path": str(music), "staging_folder_path": str(staging)}
    )
    src = staging / "song.flac"
    src.write_bytes(b"fake-flac")

    monkeypatch.setattr(
        "trackseerr.api.routes.library.manual_import.inspect_audio_file",
        lambda _p: {"title": "Song", "codec": "FLAC", "file_path": str(src)},
    )
    client = _make_client(db, config, FakeEnricher())
    resp = client.post(
        "/api/library/manual-import/commit",
        json={
            "items": [
                {
                    "source_path": str(src),
                    "track_id": "mb:rel-1:rec-1",
                    "artist_name": "Phantom Artist",
                    "album_title": "Phantom Album",
                    "track_title": "Phantom Song",
                }
            ]
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["imported_count"] == 0
    assert body["failed_count"] == 1
    assert body["results"][0]["status"] == "failed"
    assert body["results"][0]["error"] == "Add this song to the library first"
    assert db.list_library_artists(limit=50) == []
    assert db.list_library_albums(limit=50) == []
    assert db.list_library_tracks(limit=50) == []
