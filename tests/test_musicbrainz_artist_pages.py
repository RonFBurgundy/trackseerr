"""Artist pages from ``musicbrainz:artist:`` ids (keyless; Discover cards no longer need Deezer/iTunes)."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import similar_artists as sa
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client, get_lidarr_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.config import Config
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.storage import Database

MBID = "11111111-2222-3333-4444-555555555555"
PIC = "https://coverartarchive.org/release/r/1-250.jpg"


@pytest.fixture
def db():
    database = Database(":memory:")
    yield database
    database.close()


@pytest.fixture
def config(tmp_path):
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _enricher():
    enricher = MagicMock()
    enricher.get_artist_details.return_value = {"name": "Mb Band", "disambiguation": "uk"}
    enricher.get_artist_discography.return_value = [
        {"id": "rg1", "title": "First LP", "album_type": "album", "first_release_date": "1999-03-01"},
        {"id": "rg2", "title": "A Single", "album_type": "single", "first_release_date": "2001"},
        {"id": "rg3", "title": "An EP", "album_type": "ep", "first_release_date": "2002-05-05"},
        {"id": "rg4", "title": "Best Of", "album_type": "compilation", "first_release_date": "2010"},
        {"id": "rg5", "title": "Live Night", "album_type": "live", "first_release_date": "2011"},
    ]
    return enricher


def _client(db) -> DiscoveryClient:
    return DiscoveryClient(store=MbMetadataStore(db))


def test_musicbrainz_artist_details_shape(db):
    enricher = _enricher()
    client = _client(db)
    with patch("trackseerr.mb_metadata_store.get_shared_enricher", return_value=enricher), patch.object(
        sa, "artist_picture", return_value=PIC
    ):
        out = client.get_artist_details(f"musicbrainz:artist:{MBID}")
        again = client.get_artist_details(f"musicbrainz:artist:{MBID}")
    assert out["id"] == f"musicbrainz:artist:{MBID}"
    assert out["name"] == "Mb Band" and out["image_url"] == PIC
    assert [a["title"] for a in out["albums"]] == ["First LP", "Live Night"]
    assert [a["title"] for a in out["singles_eps"]] == ["A Single", "An EP"]
    assert [a["title"] for a in out["compilations"]] == ["Best Of"]
    first = out["albums"][0]
    assert first["id"] == "musicbrainz:release-group:rg1"
    assert first["cover_url"] == "https://coverartarchive.org/release-group/rg1/front-250"
    assert first["release_date"] == "1999-03-01" and first["artist"] == "Mb Band"
    assert out["nb_album"] == 5
    assert again == out
    enricher.get_artist_details.assert_called_once()  # second call served from cache


def test_musicbrainz_artist_details_unknown_artist_is_none(db):
    enricher = MagicMock()
    enricher.get_artist_details.return_value = None
    with patch("trackseerr.mb_metadata_store.get_shared_enricher", return_value=enricher):
        assert _client(db).get_artist_details(f"musicbrainz:artist:{MBID}") is None


@pytest.fixture
def api(db, config):
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_lidarr_client] = lambda: None
    user = db.upsert_user("root", "root", "root@x.tv", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(user_id=user["id"], username="root", is_admin=True, secret_key=secret)
    db.create_session(token, user["id"], {"auth": "test"})
    app.dependency_overrides[get_discovery_client] = lambda: _client(db)
    return TestClient(app), {"Authorization": f"Bearer {token}"}


def test_artist_route_accepts_musicbrainz_prefix(api):
    client, headers = api
    with patch("trackseerr.mb_metadata_store.get_shared_enricher", return_value=_enricher()), patch.object(
        sa, "artist_picture", return_value=None
    ):
        resp = client.get(f"/api/discovery/artist/musicbrainz:artist:{MBID}", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "Mb Band" and len(body["albums"]) == 2
    assert body["albums"][0]["status"] == "none"


def test_artist_profile_accepts_musicbrainz_id(api):
    client, headers = api
    top = [sa.TopTrack("Hit", "Mb Band", "First LP", "rec1", PIC)]
    with patch("trackseerr.mb_metadata_store.get_shared_enricher", return_value=_enricher()), patch.object(
        sa, "artist_picture", return_value=PIC
    ), patch.object(sa, "artist_top_tracks", return_value=top):
        resp = client.get(f"/api/discovery/artist-profile?discovery_id=musicbrainz:artist:{MBID}", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["artist"]["name"] == "Mb Band"
    assert body["artist"]["discovery_id"] == f"musicbrainz:artist:{MBID}"
    assert [t["title"] for t in body["top_tracks"]] == ["Hit"]
    assert [a["title"] for a in body["discography"]["albums"]] == ["First LP", "Live Night"]


RG = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _album_enricher():
    enricher = MagicMock()
    enricher.get_release_group_summary.return_value = {
        "id": RG,
        "title": "First LP",
        "artist": "Mb Band",
        "artist_mbid": MBID,
        "first_release_date": "1999-03-01",
        "primary_type": "album",
    }
    enricher.get_release_group_tracks.return_value = [
        {"track_number": 1, "disc_number": 1, "title": "Opener", "duration_seconds": 120.5, "mb_recording_id": "rec1"},
        {"track_number": 2, "disc_number": 1, "title": "Closer", "duration_seconds": None, "mb_recording_id": None},
    ]
    return enricher


def test_musicbrainz_album_details_shape(db):
    enricher = _album_enricher()
    client = _client(db)
    with patch("trackseerr.mb_metadata_store.get_shared_enricher", return_value=enricher):
        out = client.get_album_details(f"musicbrainz:release-group:{RG}")
        again = client.get_album_details(f"musicbrainz:release-group:{RG}")
    assert out["id"] == f"musicbrainz:release-group:{RG}"
    assert out["title"] == "First LP" and out["artist"] == "Mb Band"
    assert out["artist_id"] == f"musicbrainz:artist:{MBID}"
    assert out["cover_url"] == f"https://coverartarchive.org/release-group/{RG}/front-250"
    assert out["release_date"] == "1999-03-01" and out["record_type"] == "album"
    assert out["track_count"] == 2 and out["duration_seconds"] == 120
    t0, t1 = out["tracks"]
    assert t0["id"] == "musicbrainz:recording:rec1" and t0["preview_url"] is None
    assert t0["album_discovery_id"] == out["id"] and t0["track_number"] == 1
    assert t1["id"].startswith(out["id"]) and t1["duration_seconds"] == 0
    assert again == out
    enricher.get_release_group_summary.assert_called_once()


def test_album_route_accepts_release_group_id(api):
    client, headers = api
    with patch("trackseerr.mb_metadata_store.get_shared_enricher", return_value=_album_enricher()):
        resp = client.get(f"/api/discovery/album/musicbrainz:release-group:{RG}", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["title"] == "First LP" and body["artist"] == "Mb Band"
    assert [t["title"] for t in body["tracks"]] == ["Opener", "Closer"]
    assert body["tracks"][0]["status"] == "none"


def test_unknown_release_group_returns_none(db):
    enricher = MagicMock()
    enricher.get_release_group_summary.return_value = None
    with patch("trackseerr.mb_metadata_store.get_shared_enricher", return_value=enricher):
        assert _client(db).get_album_details(f"musicbrainz:release-group:{RG}") is None
    enricher.get_release_group_tracks.assert_not_called()


def test_audit_8_musicbrainz_discovery_id_yields_mbid(db):
    from trackseerr import artist_links

    assert artist_links._lookup_mbid_for_discovery(db, f"musicbrainz:artist:{MBID}", None) == MBID
    assert artist_links._lookup_mbid_for_discovery(db, "deezer:artist:abc", None) is None


def test_audit_20_top_tracks_skip_details_when_listenbrainz_answers(db):
    from trackseerr import artist_profile

    discovery = MagicMock()
    top = [sa.TopTrack("Hit", "Mb Band", "LP", "rec1")]
    with patch.object(sa, "_cached_listenbrainz_top", return_value=top):
        out = artist_profile._musicbrainz_top_tracks(db, discovery, f"musicbrainz:artist:{MBID}")
    assert [t["title"] for t in out] == ["Hit"]
    discovery.get_artist_details.assert_not_called()


def test_mb_artist_page_picture_falls_back_to_album_cover(db):
    with patch("trackseerr.mb_metadata_store.get_shared_enricher", return_value=_enricher()), patch.object(
        sa, "artist_picture", return_value=None
    ):
        out = _client(db).get_artist_details(f"musicbrainz:artist:{MBID}")
    assert out["image_url"] == "https://coverartarchive.org/release-group/rg1/front-250"
