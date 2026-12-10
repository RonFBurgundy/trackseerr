"""API tests for the Discover 'For Me' feed endpoints."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client, get_media_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _mock_lb_charts_default():
    """Keep existing For Me API tests isolated from live ListenBrainz chart warming."""
    with patch("trackseerr.discover_charts.get_rows", return_value=([], False)):
        yield


@pytest.fixture
def test_db():
    """Provides an isolated in-memory Database instance."""
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    """Provides a test Config pointing to tmp_path."""
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="test-plex-token",
        data_dir=str(tmp_path),
    )


@pytest.fixture
def seeded_user(test_db):
    """Seeds a regular non-admin user."""
    return test_db.upsert_user("user-test", "testuser", "test@plex.tv", is_admin=False)


@pytest.fixture
def seeded_admin(test_db):
    """Seeds an admin user."""
    return test_db.upsert_user("admin-test", "adminuser", "admin@plex.tv", is_admin=True)


@pytest.fixture
def app_and_client(test_db, test_config):
    """Creates a FastAPI test client with injected test database, config, and mocked clients."""
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    app.dependency_overrides[get_discovery_client] = lambda: MagicMock()
    app.dependency_overrides[get_media_client] = lambda: None

    client = TestClient(app)
    return app, client


def _auth_headers(user: dict, test_db: Database, config: Config) -> dict[str, str]:
    """Generates an authenticated Bearer header for a given user."""
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=secret,
    )
    test_db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _make_items(count: int, prefix: str = "item") -> list[dict]:
    return [
        {
            "id": f"{prefix}-{i}",
            "item_type": "album",
            "title": f"Album {i}",
            "artist": f"Artist {i}",
        }
        for i in range(count)
    ]


def test_for_me_requires_sign_in(app_and_client):
    _, client = app_and_client
    resp = client.get("/api/discovery/for-me")
    assert resp.status_code == 401


def test_regular_user_gets_feed_rows_capped_at_ten(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    snap = {
        "rows": [{"key": "new", "title": "New For You", "kind": "album", "items": _make_items(25)}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["rows"]) == 1
    assert len(data["rows"][0]["items"]) == 10
    assert data["rows"][0]["total"] == 25


def test_owned_items_filtered_at_serve_time(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    items = _make_items(3)
    snap = {
        "rows": [{"key": "picks", "title": "Picks", "kind": "album", "items": items}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }

    def _annotate(raw, **_kw):
        out = [dict(i) for i in raw]
        out[1]["status"] = "in_library"
        return out

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=_annotate),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    row = resp.json()["rows"][0]
    ids = [i["id"] for i in row["items"]]
    assert ids == ["item-0", "item-2"]
    assert row["total"] == 2


def test_library_artist_id_hidden_from_non_admin_kept_for_admin(
    app_and_client, seeded_user, seeded_admin, test_db, test_config
):
    _, client = app_and_client
    user_headers = _auth_headers(seeded_user, test_db, test_config)
    admin_headers = _auth_headers(seeded_admin, test_db, test_config)
    snap = {
        "rows": [{"key": "picks", "title": "Picks", "kind": "album", "items": _make_items(1)}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }

    def _annotate(raw, **_kw):
        out = [dict(i) for i in raw]
        out[0]["library_artist_id"] = "lib-42"
        return out

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=_annotate),
    ):
        user_resp = client.get("/api/discovery/for-me", headers=user_headers)
        admin_resp = client.get("/api/discovery/for-me", headers=admin_headers)

    assert user_resp.status_code == 200
    assert "library_artist_id" not in user_resp.json()["rows"][0]["items"][0]
    assert admin_resp.status_code == 200
    assert admin_resp.json()["rows"][0]["items"][0]["library_artist_id"] == "lib-42"


def test_now_row_comes_first(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    now_row = {"key": "now", "title": "Right Now", "kind": "track", "items": _make_items(2, prefix="now")}
    snap = {
        "rows": [{"key": "picks", "title": "Picks", "kind": "album", "items": _make_items(2, prefix="pick")}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=now_row),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    keys = [r["key"] for r in resp.json()["rows"]]
    assert keys == ["now", "picks"]


def test_stale_snapshot_schedules_background_rebuild(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    snap = {
        "rows": [{"key": "picks", "title": "Picks", "kind": "album", "items": _make_items(2)}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": True,
    }

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap) as mock_get_or_build,
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    assert resp.json()["stale"] is True
    assert mock_get_or_build.call_count == 2
    assert mock_get_or_build.call_args_list[1].kwargs.get("force") is True


def test_row_page_offset_and_limit(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    snap = {
        "rows": [{"key": "picks", "title": "Picks", "kind": "album", "items": _make_items(15)}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me/rows/picks?offset=5&limit=4", headers=headers)

    assert resp.status_code == 200
    data = resp.json()
    assert data["offset"] == 5
    assert data["total"] == 15
    assert [i["id"] for i in data["items"]] == ["item-5", "item-6", "item-7", "item-8"]


def test_unknown_row_404(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    snap = {"rows": [], "built_at": "2026-12-10T00:00:00Z", "stale": False}

    with patch("trackseerr.for_me.get_or_build", return_value=snap):
        resp = client.get("/api/discovery/for-me/rows/nonexistent", headers=headers)

    assert resp.status_code == 404
    assert resp.json()["detail"] == "No such row"


def test_refresh_forces_rebuild(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    snap = {
        "rows": [{"key": "picks", "title": "Picks", "kind": "album", "items": _make_items(2)}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap) as mock_get_or_build,
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.post("/api/discovery/for-me/refresh", headers=headers)

    assert resp.status_code == 200
    assert mock_get_or_build.call_count == 1
    assert mock_get_or_build.call_args.kwargs.get("force") is True


def test_feed_includes_chart_rows_after_release_rows(app_and_client, seeded_user, test_db, test_config):
    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = _make_items(15, prefix="trend")
    mock_discovery.get_new_releases.return_value = _make_items(12, prefix="rel")
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery

    snap = {
        "rows": [
            {"key": "soon", "title": "Coming Soon", "kind": "album", "items": _make_items(2, prefix="soon")},
            {"key": "new", "title": "New For You", "kind": "album", "items": _make_items(2, prefix="new")},
            {"key": "because:0", "title": "Because You Listen", "kind": "album", "items": _make_items(2, prefix="bec")},
        ],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    rows = resp.json()["rows"]
    assert [r["key"] for r in rows] == ["soon", "new", "trending", "new_releases", "because:0"]
    assert len(rows[2]["items"]) == 10
    assert rows[2]["total"] == 15
    assert len(rows[3]["items"]) == 10
    assert rows[3]["total"] == 12


def test_chart_rows_keep_in_library_items(app_and_client, seeded_user, test_db, test_config):
    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = _make_items(2, prefix="trend")
    mock_discovery.get_new_releases.return_value = []
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery

    def _annotate(items, **_kw):
        out = [dict(i) for i in items]
        out[0]["status"] = "in_library"
        out[0]["library_artist_id"] = "plex-123"
        return out

    snap = {"rows": [], "built_at": "2026-12-10T00:00:00Z", "stale": False}
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=_annotate),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    rows = resp.json()["rows"]
    assert len(rows) == 1
    assert rows[0]["key"] == "trending"
    assert len(rows[0]["items"]) == 2
    assert rows[0]["items"][0]["status"] == "in_library"
    assert "library_artist_id" not in rows[0]["items"][0]


def test_chart_row_page(app_and_client, seeded_user, test_db, test_config):
    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = _make_items(25, prefix="trend")
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery

    with patch(
        "trackseerr.api.routes.discovery.annotate_item_statuses",
        side_effect=lambda items, **_kw: [dict(i) for i in items],
    ):
        resp = client.get("/api/discovery/for-me/rows/trending?offset=10&limit=10", headers=headers)

    assert resp.status_code == 200
    data = resp.json()
    assert data["key"] == "trending"
    assert data["offset"] == 10
    assert data["total"] == 25
    assert len(data["items"]) == 10
    assert data["items"][0]["id"] == "trend-10"
    assert data["items"][-1]["id"] == "trend-19"


def test_chart_row_upstream_error_skipped(app_and_client, seeded_user, test_db, test_config):
    from trackseerr.clients.discovery import DiscoveryUpstreamError

    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.side_effect = DiscoveryUpstreamError("upstream down")
    mock_discovery.get_new_releases.return_value = _make_items(3, prefix="rel")
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery

    snap = {"rows": [], "built_at": "2026-12-10T00:00:00Z", "stale": False}
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    rows = resp.json()["rows"]
    assert [r["key"] for r in rows] == ["new_releases"]


def test_feed_places_lb_rows_between_trending_and_new_releases(app_and_client, seeded_user, test_db, test_config):
    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = _make_items(2, prefix="trend")
    mock_discovery.get_new_releases.return_value = _make_items(2, prefix="rel")
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery

    lb_rows = [
        {"key": "lb_recordings", "title": "Top songs on ListenBrainz", "kind": "tracks", "items": _make_items(12, prefix="lbrec")},
        {"key": "lb_release_groups", "title": "Top albums on ListenBrainz", "kind": "albums", "items": _make_items(3, prefix="lbrg")},
        {"key": "lb_artists", "title": "Top artists on ListenBrainz", "kind": "artists", "items": _make_items(3, prefix="lbart")},
    ]
    snap = {
        "rows": [{"key": "new", "title": "New For You", "kind": "album", "items": _make_items(2, prefix="new")}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.discover_charts.get_rows", return_value=(lb_rows, False)),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    data = resp.json()
    assert data["stale"] is False
    assert [r["key"] for r in data["rows"]] == [
        "new",
        "trending",
        "lb_recordings",
        "lb_release_groups",
        "lb_artists",
        "new_releases",
    ]
    assert len(data["rows"][2]["items"]) == 10
    assert data["rows"][2]["total"] == 12


def test_feed_marks_stale_while_lb_rows_warm(app_and_client, seeded_user, test_db, test_config):
    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = []
    mock_discovery.get_new_releases.return_value = []
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery

    snap = {"rows": [], "built_at": "2026-12-10T00:00:00Z", "stale": False}
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.discover_charts.get_rows", return_value=([], True)),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    assert resp.json()["stale"] is True


def test_lb_row_page(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    lb_row = {
        "key": "lb_recordings",
        "title": "Top songs on ListenBrainz",
        "kind": "tracks",
        "items": _make_items(25, prefix="lbrec"),
    }

    with (
        patch("trackseerr.discover_charts.get_row", return_value=lb_row),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me/rows/lb_recordings?offset=5&limit=5", headers=headers)

    assert resp.status_code == 200
    data = resp.json()
    assert data["key"] == "lb_recordings"
    assert data["offset"] == 5
    assert data["total"] == 25
    assert [i["id"] for i in data["items"]] == ["lbrec-5", "lbrec-6", "lbrec-7", "lbrec-8", "lbrec-9"]

    with patch("trackseerr.discover_charts.get_row", return_value=None):
        resp_missing = client.get("/api/discovery/for-me/rows/lb_artists", headers=headers)

    assert resp_missing.status_code == 404
    assert resp_missing.json()["detail"] == "No such row"


def test_layout_get_put_roundtrip(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)

    get_resp = client.get("/api/discovery/for-me/layout", headers=headers)
    assert get_resp.status_code == 200
    initial_rows = get_resp.json()["rows"]
    assert initial_rows[0]["key"] == "now"
    assert all(row["hidden"] is False for row in initial_rows)

    payload = {
        "rows": [
            {"key": "similar", "hidden": False},
            {"key": "now", "hidden": True},
            {"key": "because", "hidden": False},
        ]
    }
    put_resp = client.put("/api/discovery/for-me/layout", json=payload, headers=headers)
    assert put_resp.status_code == 200
    saved_rows = put_resp.json()["rows"]
    assert [row["key"] for row in saved_rows[:3]] == ["similar", "now", "because"]
    assert saved_rows[1]["hidden"] is True

    get_after = client.get("/api/discovery/for-me/layout", headers=headers)
    assert get_after.status_code == 200
    assert get_after.json() == put_resp.json()


def test_layout_put_unknown_key_400(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)

    resp = client.put(
        "/api/discovery/for-me/layout",
        json={"rows": [{"key": "bogus_key", "hidden": False}]},
        headers=headers,
    )
    assert resp.status_code == 400


def test_layout_is_per_user(app_and_client, seeded_user, seeded_admin, test_db, test_config):
    _, client = app_and_client
    user_headers = _auth_headers(seeded_user, test_db, test_config)
    admin_headers = _auth_headers(seeded_admin, test_db, test_config)

    resp = client.put(
        "/api/discovery/for-me/layout",
        json={"rows": [{"key": "similar", "hidden": False}, {"key": "now", "hidden": True}]},
        headers=user_headers,
    )
    assert resp.status_code == 200

    admin_layout = client.get("/api/discovery/for-me/layout", headers=admin_headers)
    assert admin_layout.status_code == 200
    admin_rows = admin_layout.json()["rows"]
    assert admin_rows[0]["key"] == "now"
    assert admin_rows[0]["hidden"] is False


def test_feed_respects_hidden_and_order(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)

    put_resp = client.put(
        "/api/discovery/for-me/layout",
        json={
            "rows": [
                {"key": "because", "hidden": False},
                {"key": "picks", "hidden": False},
                {"key": "new", "hidden": True},
            ]
        },
        headers=headers,
    )
    assert put_resp.status_code == 200

    snap = {
        "rows": [
            {"key": "new", "title": "New For You", "kind": "album", "items": _make_items(2, "new")},
            {"key": "picks", "title": "Picks", "kind": "album", "items": _make_items(2, "picks")},
            {"key": "because:0", "title": "Because A", "kind": "album", "items": _make_items(2, "b0")},
            {"key": "because:1", "title": "Because B", "kind": "album", "items": _make_items(2, "b1")},
        ],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch(
            "trackseerr.api.routes.discovery.annotate_item_statuses",
            side_effect=lambda items, **_kw: [dict(i) for i in items],
        ),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    keys = [row["key"] for row in resp.json()["rows"]]
    assert keys == ["because:0", "because:1", "picks"]


def test_feed_places_spotlight_after_trending_by_default(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)

    snap = {
        "rows": [
            {"key": "picks", "title": "Picks", "kind": "tracks", "items": _make_items(2, "picks")},
            {"key": "spotlight:0", "title": "You like Artist A — check these out", "kind": "artists", "items": _make_items(2, "sp0")},
            {"key": "spotlight:1", "title": "You like Artist B — check these out", "kind": "artists", "items": _make_items(2, "sp1")},
        ],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }
    trending_row = {"key": "trending", "title": "Trending", "kind": "albums", "items": _make_items(2, "trend")}
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery._build_chart_row", side_effect=lambda key, *_a, **_kw: trending_row if key == "trending" else None),
        patch(
            "trackseerr.api.routes.discovery.annotate_item_statuses",
            side_effect=lambda items, **_kw: [dict(i) for i in items],
        ),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    keys = [row["key"] for row in resp.json()["rows"]]
    assert keys == ["trending", "spotlight:0", "spotlight:1", "picks"]
