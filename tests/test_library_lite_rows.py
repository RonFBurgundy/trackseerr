"""Tests for GET /api/library/{artists,albums,tracks}/lite and library_paging.lite_library."""

import pytest
from fastapi.testclient import TestClient

from trackseerr import library_paging
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.api.routes.library._shared import NATIVE_ONLY_DETAIL
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.library_manager import MODE_LIDARR
from trackseerr.storage import Database


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


@pytest.fixture
def users(test_db):
    return {
        "admin": test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True),
        "alice": test_db.upsert_user("user-alice", "alice", "alice@plex.tv", is_admin=False),
    }


@pytest.fixture
def api(test_db, test_config):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return TestClient(app)


def _headers(user, db, config):
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=user["id"], username=user["username"], is_admin=user["is_admin"], secret_key=secret
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_h(test_db, test_config, users):
    return _headers(users["admin"], test_db, test_config)


@pytest.fixture
def user_h(test_db, test_config, users):
    return _headers(users["alice"], test_db, test_config)


ARTIST_NAMES = [
    "The Beatles", "Beatles Tribute", "A Tribe Called Quest", "An Horse", "Éric Clapton",
    "123 Band", "Zebra", "Muse", "Metallica", "Radiohead",
]
ALBUM_TITLES = ["The Wall", "A Night", "An Album", "Éclat", "OK Computer", "9", "Zen", "Abbey Road"]


def _seed(db: Database) -> None:
    n_albums = 0
    n_tracks = 0
    for i, name in enumerate(ARTIST_NAMES):
        artist = db.upsert_library_artist(
            {
                "id": f"ar-{i:02d}",
                "name": name,
                "monitored": i % 2 == 0,
                "genres": "Rock" if i % 2 == 0 else "Jazz",
                "fame": 80 - i * 5 if i % 3 != 0 else None,
                "begin_year": 1970 + i * 3 if i % 2 == 0 else None,
                "created_at": f"20{20 + i % 6}-0{1 + i % 9}-1{i % 10} 10:00:00",
            }
        )
        for j in range(1 + i % 3):
            idx = n_albums
            n_albums += 1
            year = 1990 + (idx * 7) % 35
            release = [f"{year}-0{1 + idx % 9}-15", f"{year}-0{1 + idx % 9}", str(year), None, ""][idx % 5]
            album = db.upsert_library_album(
                {
                    "id": f"al-{idx:03d}",
                    "artist_id": artist["id"],
                    "title": ALBUM_TITLES[idx % len(ALBUM_TITLES)],
                    "release_date": release,
                    "year": None if idx % 7 == 0 else year,
                    "monitored": idx % 3 != 0,
                    "created_at": f"2023-0{1 + idx % 9}-0{1 + idx % 9} 08:00:00",
                }
            )
            for k in range(2):
                tid = f"tr-{n_tracks:03d}"
                track = db.upsert_library_track(
                    {
                        "id": tid,
                        "album_id": album["id"],
                        "artist_id": artist["id"],
                        "title": ["Intro", "The Song", "Ünder", "9 Lives", "Zed", "An End"][n_tracks % 6],
                        "track_number": k + 1,
                        "monitored": n_tracks % 4 != 0,
                        "duration_seconds": 180 + n_tracks * 7,
                        "created_at": f"2022-0{1 + n_tracks % 9}-2{n_tracks % 9} 09:00:00",
                    }
                )
                if n_tracks % 3 != 0:
                    db.upsert_library_file(
                        {
                            "id": f"f-{tid}",
                            "track_id": track["id"],
                            "file_path": f"/m/{tid}.flac",
                            "relative_path": f"{tid}.flac",
                            "codec": "FLAC",
                            "quality_name": "FLAC",
                            "size_bytes": (n_tracks + 1) * 1_000_000,
                        }
                    )
                n_tracks += 1


def _collect_paged_ids(api: TestClient, admin_h: dict[str, str], kind: str, **params) -> tuple[int, list[str]]:
    ids: list[str] = []
    page = 1
    total = 0
    while True:
        res = api.get(f"/api/library/{kind}/paged", params={**params, "page": page, "page_size": 7}, headers=admin_h)
        assert res.status_code == 200, res.text
        body = res.json()
        total = body["total"]
        records = body["records"]
        if not records:
            break
        ids.extend(r["id"] for r in records)
        if len(ids) >= total:
            break
        page += 1
    return total, ids


@pytest.mark.parametrize("kind", ["artists", "albums", "tracks"])
@pytest.mark.parametrize("sort_dir", ["asc", "desc"])
@pytest.mark.parametrize("has_file", [None, True])
def test_lite_order_matches_paged_for_every_sort(api, test_db, admin_h, kind, sort_dir, has_file):
    _seed(test_db)
    for sort_key in library_paging.sort_keys(kind):
        params = {"sort_key": sort_key, "sort_dir": sort_dir}
        if has_file is not None:
            params["has_file"] = has_file

        paged_total, paged_ids = _collect_paged_ids(api, admin_h, kind, **params)
        res = api.get(f"/api/library/{kind}/lite", params=params, headers=admin_h)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["total"] == paged_total
        assert body["capped"] is False
        rows = body["rows"]
        assert [row[0] for row in rows] == paged_ids
        assert all(isinstance(row, list) and len(row) == 3 and all(isinstance(col, str) for col in row) for row in rows)
        if kind == "tracks" and rows:
            assert any(" · " in row[2] for row in rows)
        if kind == "albums" and rows:
            assert any(row[2] != "" for row in rows)


def test_lite_respects_filters_and_search(api, test_db, admin_h):
    _seed(test_db)
    cases = [
        ("artists", {"q": "beatles"}),
        ("artists", {"genre": "Rock", "monitored_only": True}),
        ("artists", {"has_file": True, "status": "monitored"}),
        ("albums", {"q": "wall", "artist_id": "ar-00"}),
        ("albums", {"artist_id": "ar-01", "has_file": False}),
        ("albums", {"genre": "Jazz"}),
        ("tracks", {"q": "song"}),
        ("tracks", {"artist_id": "ar-02", "has_file": True}),
        ("tracks", {"album_id": "al-000"}),
        ("tracks", {"genre": "Rock", "monitored_only": True}),
    ]
    for kind, params in cases:
        paged_total, paged_ids = _collect_paged_ids(api, admin_h, kind, **params)
        res = api.get(f"/api/library/{kind}/lite", params=params, headers=admin_h)
        assert res.status_code == 200, f"{kind} {params}: {res.text}"
        body = res.json()
        assert body["total"] == paged_total
        assert [row[0] for row in body["rows"]] == paged_ids


def test_lite_capped(test_db):
    for i in range(5):
        test_db.upsert_library_artist({"id": f"ar-{i}", "name": f"Artist {i}", "monitored": True})
        test_db.upsert_library_album({"id": f"al-{i}", "artist_id": f"ar-{i}", "title": f"Album {i}", "monitored": True})

    total, rows, capped = library_paging.lite_library(test_db, "artists", "name", "asc", cap=3)
    assert total == 5
    assert capped is True
    assert len(rows) == 3
    assert [r[0] for r in rows] == ["ar-0", "ar-1", "ar-2"]

    total2, rows2, capped2 = library_paging.lite_library(test_db, "artists", "name", "asc", cap=5)
    assert total2 == 5
    assert capped2 is False
    assert len(rows2) == 5


def test_lite_lidarr_mode_409(api, test_db, admin_h, user_h):
    _seed(test_db)
    for kind in ("artists", "albums", "tracks"):
        assert api.get(f"/api/library/{kind}/lite", headers=user_h).status_code == 403

    test_db.update_media_management_settings({"library_mode": MODE_LIDARR})
    for kind in ("artists", "albums", "tracks"):
        res = api.get(f"/api/library/{kind}/lite", headers=admin_h)
        assert res.status_code == 409
        assert res.json()["detail"] == NATIVE_ONLY_DETAIL
