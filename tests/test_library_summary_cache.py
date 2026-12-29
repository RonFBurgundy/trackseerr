"""Tests for trackseerr.library_summary_cache and its integration with /api/library/stats and /facets."""

import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.api.routes.library import browse
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.library_summary_cache import cached_summary, clear_summary_cache
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_summary_cache()
    yield
    clear_summary_cache()


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


@pytest.fixture
def api(test_db, test_config):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return TestClient(app)


@pytest.fixture
def admin_h(test_db, test_config):
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    secret = get_or_create_secret_key(data_dir=test_config.data_dir)
    token = create_session_token(
        user_id=admin["id"], username=admin["username"], is_admin=admin["is_admin"], secret_key=secret
    )
    test_db.create_session(token, admin["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def test_returns_cached_value_until_library_changes(test_db):
    calls = 0

    def compute():
        nonlocal calls
        calls += 1
        return {"calls": calls}

    assert cached_summary("stats", test_db, compute, 60) == {"calls": 1}
    assert cached_summary("stats", test_db, compute, 60) == {"calls": 1}
    assert calls == 1

    test_db.upsert_library_artist({"id": "ar-1", "name": "Artist 1"})
    test_db.upsert_library_album({"id": "al-1", "artist_id": "ar-1", "title": "Album 1"})
    test_db.upsert_library_track({"id": "tr-1", "album_id": "al-1", "artist_id": "ar-1", "title": "Track 1"})

    assert cached_summary("stats", test_db, compute, 60) == {"calls": 2}
    assert calls == 2


def test_ttl_expiry_recomputes(test_db, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    calls = 0

    def compute():
        nonlocal calls
        calls += 1
        return {"calls": calls}

    assert cached_summary("stats", test_db, compute, 60) == {"calls": 1}
    now[0] = 159.0
    assert cached_summary("stats", test_db, compute, 60) == {"calls": 1}
    now[0] = 160.0
    assert cached_summary("stats", test_db, compute, 60) == {"calls": 2}
    assert calls == 2


def test_returned_value_is_a_copy(test_db):
    def compute():
        return {"nested": [1, 2], "count": 5}

    first = cached_summary("facets", test_db, compute, 60)
    first["nested"].append(99)
    first["count"] = 999

    second = cached_summary("facets", test_db, compute, 60)
    assert second == {"nested": [1, 2], "count": 5}


def test_stats_and_facets_routes_use_cache(api, admin_h, test_db):
    with (
        patch.object(test_db, "get_library_stats", wraps=test_db.get_library_stats) as stats_spy,
        patch.object(browse, "library_facets", wraps=browse.library_facets) as facets_spy,
    ):
        r1 = api.get("/api/library/stats", headers=admin_h)
        r2 = api.get("/api/library/stats", headers=admin_h)
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.json() == r2.json()
        assert stats_spy.call_count == 1

        f1 = api.get("/api/library/facets", headers=admin_h)
        f2 = api.get("/api/library/facets", headers=admin_h)
        assert f1.status_code == 200 and f2.status_code == 200
        assert f1.json() == f2.json()
        assert facets_spy.call_count == 1

        test_db.upsert_library_artist({"id": "ar-2", "name": "Artist 2"})
        assert api.get("/api/library/stats", headers=admin_h).status_code == 200
        assert api.get("/api/library/facets", headers=admin_h).status_code == 200
        assert stats_spy.call_count == 2
        assert facets_spy.call_count == 2
