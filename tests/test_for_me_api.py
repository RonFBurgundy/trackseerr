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


def _feed_rows(resp) -> list[dict]:
    """Feed rows without the empty 'shows' placeholder (its content comes from the concerts API)."""
    return [r for r in resp.json()["rows"] if r["kind"] != "shows"]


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
    rows = _feed_rows(resp)
    assert len(rows) == 1
    assert len(rows[0]["items"]) == 10
    assert rows[0]["total"] == 25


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
    row = _feed_rows(resp)[0]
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
    assert "library_artist_id" not in _feed_rows(user_resp)[0]["items"][0]
    assert admin_resp.status_code == 200
    assert _feed_rows(admin_resp)[0]["items"][0]["library_artist_id"] == "lib-42"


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
    keys = [r["key"] for r in _feed_rows(resp)]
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
        patch("trackseerr.for_me._start_background_build") as mock_start,
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    assert resp.json()["stale"] is True
    assert mock_get_or_build.call_count == 1
    assert mock_start.call_count == 1  # single-flight guard, not an uncoalesced add_task
    assert mock_start.call_args.kwargs.get("force") is True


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
    rows = _feed_rows(resp)
    assert [r["key"] for r in rows] == ["soon", "new", "trending", "new_releases", "because:0"]
    assert len(rows[2]["items"]) == 10
    assert rows[2]["total"] == 15
    assert len(rows[3]["items"]) == 10
    assert rows[3]["total"] == 12


def test_feed_includes_shows_placeholder_after_release_rows(app_and_client, seeded_user, test_db, test_config):
    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = _make_items(3, prefix="trend")
    mock_discovery.get_new_releases.return_value = []
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery

    snap = {
        "rows": [
            {"key": "soon", "title": "Coming Soon", "kind": "album", "items": _make_items(2, prefix="soon")},
            {"key": "new", "title": "New For You", "kind": "album", "items": _make_items(2, prefix="new")},
        ],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }
    patches = (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    )
    with patches[0], patches[1], patches[2]:
        resp = client.get("/api/discovery/for-me", headers=headers)
        row_resp = client.get("/api/discovery/for-me/rows/shows", headers=headers)

    assert resp.status_code == 200
    rows = resp.json()["rows"]
    keys = [r["key"] for r in rows]
    assert keys.index("shows") == keys.index("new") + 1
    shows = rows[keys.index("shows")]
    assert shows["kind"] == "shows"
    assert shows["items"] == []
    assert shows["total"] == 0
    assert row_resp.status_code == 404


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
    rows = _feed_rows(resp)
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
    rows = _feed_rows(resp)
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
    feed_rows = _feed_rows(resp)
    assert [r["key"] for r in feed_rows] == [
        "new",
        "trending",
        "lb_recordings",
        "lb_release_groups",
        "lb_artists",
        "new_releases",
    ]
    assert len(feed_rows[2]["items"]) == 10
    assert feed_rows[2]["total"] == 12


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
    keys = [row["key"] for row in _feed_rows(resp)]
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
    keys = [row["key"] for row in _feed_rows(resp)]
    assert keys == ["trending", "spotlight:0", "spotlight:1", "picks"]


def test_for_me_loads_requests_once_preserves_statuses_and_preslices_charts(
    app_and_client, seeded_user, test_db, test_config
):
    from trackseerr.api.routes.discovery import annotate_item_statuses as real_annotate
    from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryFile, LibraryTrack, MusicRequest

    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    test_db.update_media_management_settings({"library_mode": "native"})

    # Seed mixed library + request state
    art = test_db.upsert_library_artist(
        LibraryArtist(id="art-mix", name="Mix Artist", foreign_artist_id="deezer:artist:mix", monitored=True)
    )
    # Owned (complete) album
    alb_owned = test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-owned",
            artist_id=art["id"],
            title="Owned Album",
            foreign_album_id="deezer:album:owned",
            total_tracks=1,
            monitored=True,
        )
    )
    trk_owned = test_db.upsert_library_track(
        LibraryTrack(
            id="trk-owned",
            album_id=alb_owned["id"],
            artist_id=art["id"],
            title="Owned Track",
            track_number=1,
            monitored=True,
        )
    )
    test_db.upsert_library_file(
        LibraryFile(
            id="file-owned",
            track_id=trk_owned["id"],
            file_path="/music/Mix Artist/Owned Album/01.flac",
            relative_path="01.flac",
            codec="FLAC",
            quality_name="FLAC 16bit",
            cutoff_met=True,
        )
    )
    # Partial album (1 of 2 tracks filed)
    alb_partial = test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-partial",
            artist_id=art["id"],
            title="Partial Album",
            foreign_album_id="deezer:album:partial",
            total_tracks=2,
            monitored=True,
        )
    )
    trk_p1 = test_db.upsert_library_track(
        LibraryTrack(id="trk-p1", album_id=alb_partial["id"], artist_id=art["id"], title="P1", track_number=1)
    )
    test_db.upsert_library_track(
        LibraryTrack(id="trk-p2", album_id=alb_partial["id"], artist_id=art["id"], title="P2", track_number=2)
    )
    test_db.upsert_library_file(
        LibraryFile(
            id="file-p1",
            track_id=trk_p1["id"],
            file_path="/music/Mix Artist/Partial Album/01.flac",
            relative_path="01.flac",
            codec="FLAC",
            quality_name="FLAC 16bit",
            cutoff_met=True,
        )
    )
    # Monitored empty album
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-mon",
            artist_id=art["id"],
            title="Monitored Album",
            foreign_album_id="deezer:album:monitored",
            total_tracks=5,
            monitored=True,
        )
    )
    # Requests: pending, processing, rejected
    test_db.create_request(
        MusicRequest(
            id="req-pend",
            user_id=seeded_user["id"],
            item_type="album",
            title="Pending Album",
            artist="Mix Artist",
            foreign_id="deezer:album:pending",
            status="pending",
        )
    )
    test_db.create_request(
        MusicRequest(
            id="req-proc",
            user_id=seeded_user["id"],
            item_type="album",
            title="Processing Album",
            artist="Mix Artist",
            foreign_id="deezer:album:processing",
            status="processing",
        )
    )
    test_db.create_request(
        MusicRequest(
            id="req-rej",
            user_id=seeded_user["id"],
            item_type="album",
            title="Rejected Album",
            artist="Mix Artist",
            foreign_id="deezer:album:rejected",
            status="rejected",
        )
    )

    mixed_items = [
        {"id": "deezer:album:owned", "item_type": "album", "title": "Owned Album", "artist": "Mix Artist 1"},
        {"id": "deezer:album:partial", "item_type": "album", "title": "Partial Album", "artist": "Mix Artist 2"},
        {"id": "deezer:album:monitored", "item_type": "album", "title": "Monitored Album", "artist": "Mix Artist 3"},
        {"id": "deezer:album:pending", "item_type": "album", "title": "Pending Album", "artist": "Mix Artist 4"},
        {"id": "deezer:album:processing", "item_type": "album", "title": "Processing Album", "artist": "Mix Artist 5"},
        {"id": "deezer:album:rejected", "item_type": "album", "title": "Rejected Album", "artist": "Mix Artist 6"},
        {"id": "deezer:album:none", "item_type": "album", "title": "Unowned Album", "artist": "Mix Artist 7"},
    ]
    # Baseline statuses computed without shared context
    baseline_statuses = {
        it["id"]: it["status"]
        for it in real_annotate(mixed_items, db=test_db, config=test_config, user=seeded_user)
    }

    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = mixed_items + _make_items(18, prefix="trend")
    mock_discovery.get_new_releases.return_value = _make_items(20, prefix="newrel")
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery

    now_row = {"key": "now", "title": "Right Now", "kind": "albums", "items": list(mixed_items)}
    snap = {
        "rows": [
            {"key": "soon", "title": "Coming Soon", "kind": "albums", "items": list(mixed_items)},
            {"key": "new", "title": "New For You", "kind": "albums", "items": _make_items(12, prefix="new")},
            {"key": "because:0", "title": "Because", "kind": "albums", "items": _make_items(12, prefix="bec")},
        ],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }
    lb_rows = [
        {"key": "lb_recordings", "title": "Top songs", "kind": "albums", "items": _make_items(25, prefix="lbrec")}
    ]

    annotated_batch_sizes: list[int] = []

    def _spy_annotate(items, *args, **kwargs):
        annotated_batch_sizes.append(len(items))
        return real_annotate(items, *args, **kwargs)

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=now_row),
        patch("trackseerr.discover_charts.get_rows", return_value=(lb_rows, False)),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=_spy_annotate),
        patch.object(test_db, "list_requests", wraps=test_db.list_requests) as spy_list_requests,
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    assert spy_list_requests.call_count == 1

    rows_by_key = {row["key"]: row for row in resp.json()["rows"]}
    # Snapshot row drops owned item and preserves identical statuses for the rest
    soon_statuses = {it["id"]: it["status"] for it in rows_by_key["soon"]["items"]}
    assert "deezer:album:owned" not in soon_statuses
    for item_id, status_val in soon_statuses.items():
        assert status_val == baseline_statuses[item_id]
    assert soon_statuses == {
        "deezer:album:partial": "partial",
        "deezer:album:monitored": "monitored",
        "deezer:album:pending": "requested",
        "deezer:album:processing": "processing",
        "deezer:album:rejected": "rejected",
        "deezer:album:none": "none",
    }

    # Chart row keeps owned item, preserves full total, and only annotated 10 items
    trending_row = rows_by_key["trending"]
    assert trending_row["total"] == 25
    assert len(trending_row["items"]) == 10
    for it in trending_row["items"][: len(mixed_items)]:
        assert it["status"] == baseline_statuses[it["id"]]
    assert rows_by_key["new_releases"]["total"] == 20
    assert rows_by_key["lb_recordings"]["total"] == 25
    # No chart batch exceeded 10 items (25, 20, 25 were all pre-sliced to 10)
    assert max(annotated_batch_sizes) <= 12

    # Paginated chart row route also pre-slices before annotating and calls list_requests once
    annotated_batch_sizes.clear()
    with (
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=_spy_annotate),
        patch.object(test_db, "list_requests", wraps=test_db.list_requests) as spy_row_reqs,
    ):
        page_resp = client.get("/api/discovery/for-me/rows/trending?offset=10&limit=5", headers=headers)
    assert page_resp.status_code == 200
    assert spy_row_reqs.call_count == 1
    assert annotated_batch_sizes == [5]
    assert page_resp.json()["total"] == 25
    assert len(page_resp.json()["items"]) == 5


def test_for_me_lidarr_outage_tried_once_per_request(app_and_client, seeded_user, test_db, test_config):
    """Audit3 #8: A Lidarr outage during /for-me is attempted once per request, not per row."""
    from trackseerr.clients.lidarr import LidarrApiError

    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    test_db.update_media_management_settings({"library_mode": "lidarr"})

    disc_mock = MagicMock()
    disc_mock.get_trending.return_value = _make_items(5, prefix="tr")
    disc_mock.get_new_releases.return_value = _make_items(5, prefix="nr")
    app.dependency_overrides[get_discovery_client] = lambda: disc_mock

    now_row = {"key": "now", "title": "Right Now", "kind": "albums", "items": _make_items(2, prefix="now")}
    snap = {
        "rows": [
            {"key": "soon", "title": "Coming Soon", "kind": "albums", "items": _make_items(2, prefix="soon")},
            {"key": "new", "title": "New For You", "kind": "albums", "items": _make_items(2, prefix="new")},
            {
                "key": "artists",
                "title": "Artists",
                "kind": "artists",
                "items": [{"id": "deezer:artist:1", "item_type": "artist", "title": "Artist 1", "artist": "Artist 1"}],
            },
        ],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=now_row),
        patch("trackseerr.api.routes.discovery.build_lidarr_client", return_value=MagicMock()),
        patch(
            "trackseerr.api.routes.discovery.lidarr_library.snapshot",
            side_effect=LidarrApiError("lidarr down"),
        ) as mock_snap,
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    assert mock_snap.call_count == 1
    assert len(resp.json()["rows"]) >= 4


def test_release_status_recomputed_at_serve_time(app_and_client, seeded_user, test_db, test_config):
    from datetime import datetime, timedelta, timezone

    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    today = datetime.now(timezone.utc).date()
    yesterday_iso = (today - timedelta(days=1)).isoformat()
    tomorrow_iso = (today + timedelta(days=1)).isoformat()

    snap = {
        "rows": [
            {
                "key": "soon",
                "title": "Out soon from your artists",
                "kind": "albums",
                "items": [
                    {
                        "id": "alb-passed",
                        "item_type": "album",
                        "title": "Just Dropped",
                        "artist": "Artist A",
                        "release_date": yesterday_iso,
                        "release_status": "upcoming",
                    },
                    {
                        "id": "alb-future",
                        "item_type": "album",
                        "title": "Still Future",
                        "artist": "Artist B",
                        "release_date": tomorrow_iso,
                        "release_status": "upcoming",
                    },
                ],
            },
            {
                "key": "new",
                "title": "New from your artists",
                "kind": "albums",
                "items": [
                    {
                        "id": "alb-partial",
                        "item_type": "album",
                        "title": "Half Downloaded",
                        "artist": "Artist C",
                        "release_date": yesterday_iso,
                        "release_status": "missing",
                    }
                ],
            },
        ],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }

    def _annotate(raw, **_kw):
        out = [dict(i) for i in raw]
        for it in out:
            it["status"] = "partial" if it["id"] == "alb-partial" else "monitored"
        return out

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=_annotate),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    rows_by_key = {r["key"]: r for r in resp.json()["rows"]}
    assert [i["release_status"] for i in rows_by_key["soon"]["items"]] == ["missing", "upcoming"]
    assert rows_by_key["new"]["items"][0]["release_status"] == "partial"


def test_total_reflects_post_filter_count_beyond_twenty(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    snap = {
        "rows": [{"key": "picks", "title": "Picks", "kind": "album", "items": _make_items(25)}],
        "built_at": "2026-12-10T00:00:00Z",
        "stale": False,
    }
    owned_ids = {"item-0", "item-5", "item-10", "item-20", "item-21", "item-22", "item-23"}

    def _annotate(raw, **_kw):
        out = [dict(i) for i in raw]
        for it in out:
            it["status"] = "in_library" if it["id"] in owned_ids else "none"
        return out

    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=_annotate),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    row = _feed_rows(resp)[0]
    assert len(row["items"]) == 10
    assert row["total"] == 18



def _get_setup(client, headers) -> dict:
    snap = {"rows": [], "built_at": "2026-12-10T00:00:00Z", "stale": False}
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)
    assert resp.status_code == 200
    return resp.json()["setup"]


def test_setup_nothing_set_up(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    assert _get_setup(client, headers) == {
        "has_picks": False,
        "has_listens": False,
        "listenbrainz_connected": False,
    }


def test_setup_picks_only(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    test_db.replace_favorite_artists(seeded_user["id"], [{"name": "Massive Attack"}])
    setup = _get_setup(client, headers)
    assert setup["has_picks"] is True
    assert setup["has_listens"] is False
    assert setup["listenbrainz_connected"] is False


def test_setup_listens_only(app_and_client, seeded_user, test_db, test_config):
    from datetime import datetime, timezone

    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    test_db.insert_listen(
        seeded_user["id"],
        artist="Portishead",
        title="Roads",
        played_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    setup = _get_setup(client, headers)
    assert setup["has_picks"] is False
    assert setup["has_listens"] is True


def test_setup_listenbrainz_connected(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    test_db.upsert_scrobble_config(seeded_user["id"], listenbrainz_token="lb-secret")
    setup = _get_setup(client, headers)
    assert setup["listenbrainz_connected"] is True
    assert "lb-secret" not in str(setup)


def test_cold_feed_returns_immediately_and_builds_in_background(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    started: list[object] = []

    class _FakeThread:
        def __init__(self, target, **_kw):
            self.target = target

        def start(self):
            started.append(self.target)

    with (
        patch("trackseerr.for_me.threading.Thread", _FakeThread),
        patch("trackseerr.for_me.build_rows_with_meta", side_effect=AssertionError("must not build inline")),
        patch("trackseerr.for_me.build_now_row", return_value=None),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)
        again = client.get("/api/discovery/for-me", headers=headers)

    assert resp.status_code == 200
    assert resp.json()["stale"] is True
    assert again.status_code == 200
    assert len(started) == 1  # single flight per user
    from trackseerr import for_me

    for_me._BUILDING.clear()


def test_audit_2_row_page_never_blocks_on_cold_snapshot(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    with patch(
        "trackseerr.for_me.get_or_build", return_value={"rows": [], "built_at": None, "stale": True}
    ) as mock_get:
        resp = client.get("/api/discovery/for-me/rows/because:0", headers=headers)
    assert resp.status_code == 404
    assert mock_get.call_args.kwargs.get("blocking") is False


def test_audit_14_chart_rows_respect_hidden_artists(app_and_client, seeded_user, test_db, test_config):
    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = _make_items(3, prefix="trend")
    mock_discovery.get_new_releases.return_value = []
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery
    test_db.add_discovery_feedback(seeded_user["id"], "hide_artist", "Artist 1")
    snap = {"rows": [], "built_at": "2026-12-10T00:00:00Z", "stale": False}
    annotate = patch(
        "trackseerr.api.routes.discovery.annotate_item_statuses",
        side_effect=lambda items, **_kw: [dict(i) for i in items],
    )
    with patch("trackseerr.for_me.get_or_build", return_value=snap), patch(
        "trackseerr.for_me.build_now_row", return_value=None
    ), annotate:
        feed = client.get("/api/discovery/for-me", headers=headers)
        page = client.get("/api/discovery/for-me/rows/trending", headers=headers)
    assert [i["artist"] for i in _feed_rows(feed)[0]["items"]] == ["Artist 0", "Artist 2"]
    assert [i["artist"] for i in page.json()["items"]] == ["Artist 0", "Artist 2"]


def test_audit_15_bare_key_refused_on_for_me(app_and_client, seeded_user, seeded_admin, test_db, test_config):
    _, client = app_and_client
    bare = {"X-Api-Key": test_db.get_api_key()}
    paths = ("/api/discovery/for-me", "/api/discovery/for-me/layout", "/api/concerts/near-me", "/api/concerts/saved")
    for path in paths:
        assert client.get(path, headers=bare).status_code == 403, path
    assert client.post("/api/discovery/for-me/refresh", headers=bare).status_code == 403
    named = {**bare, "X-Api-User": seeded_user["id"]}
    assert client.get("/api/discovery/for-me/layout", headers=named).status_code == 200
    assert client.get("/api/concerts/saved", headers=named).status_code == 200


def test_artist_and_album_detail_fetch_run_in_the_interactive_lane(app_and_client, seeded_user, test_db, test_config):
    from trackseerr.clients.mbid_enricher import _INTERACTIVE

    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    seen: dict[str, bool] = {}
    mock_discovery = MagicMock()

    def _artist(_id):
        seen["artist"] = _INTERACTIVE.get()
        return None

    def _album(_id):
        seen["album"] = _INTERACTIVE.get()
        return None

    mock_discovery.get_artist_details.side_effect = _artist
    mock_discovery.get_album_details.side_effect = _album
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery
    assert client.get("/api/discovery/artist/deezer:artist:1", headers=headers).status_code == 404
    assert client.get("/api/discovery/album/deezer:album:1", headers=headers).status_code == 404
    assert seen == {"artist": True, "album": True}
    assert _INTERACTIVE.get() is False


def test_hot_row_present(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    hot = {"key": "hot", "title": "What's hot", "kind": "albums", "items": _make_items(12, "apple")}
    snap = {"rows": [], "built_at": "2026-12-10T00:00:00Z", "stale": False}
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
        patch("trackseerr.apple_charts.rows_for_user", return_value=[hot]),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)
        page = client.get("/api/discovery/for-me/rows/hot?offset=10&limit=10", headers=headers)
    assert resp.status_code == 200
    row = next(r for r in resp.json()["rows"] if r["key"] == "hot")
    assert row["title"] == "What's hot"
    assert [i["id"] for i in row["items"]] == [f"apple-{i}" for i in range(10)]
    assert row["total"] == 12
    assert page.status_code == 200 and len(page.json()["items"]) == 2


def _get_feed(client, headers) -> dict:
    snap = {"rows": [], "built_at": "2026-12-10T00:00:00Z", "stale": False}
    with (
        patch("trackseerr.for_me.get_or_build", return_value=snap),
        patch("trackseerr.for_me.build_now_row", return_value=None),
    ):
        resp = client.get("/api/discovery/for-me", headers=headers)
    assert resp.status_code == 200
    return resp.json()


def test_feed_reports_profile_source(app_and_client, seeded_user, test_db, test_config):
    from datetime import datetime, timezone

    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    with patch("trackseerr.for_me._similar_library_seeds", return_value=["Portishead"]):
        assert _get_feed(client, headers)["profile_source"] == "library"
        test_db.insert_listen(
            seeded_user["id"],
            artist="Portishead",
            title="Roads",
            played_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        assert _get_feed(client, headers)["profile_source"] == "personal"


def _add_media_server(db, server_id: str = "srv1") -> None:
    with db._lock:
        db.conn.execute("INSERT INTO media_servers (id, kind, name) VALUES (?, 'plex', 'Plex')", (server_id,))
        db.conn.commit()


def test_account_reports_unlinked_media_account(app_and_client, seeded_user, test_db, test_config):
    from datetime import datetime, timezone

    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    body = client.get("/api/account", headers=headers).json()
    assert body["plays_recorded"] is False
    assert body["media_account_linked"] is False
    assert body["listenbrainz_connected"] is False

    test_db.upsert_scrobble_config(seeded_user["id"], listenbrainz_username="lb_user")
    assert client.get("/api/account", headers=headers).json()["listenbrainz_connected"] is True

    _add_media_server(test_db)
    test_db.link_server_user(seeded_user["id"], "srv1", "42", "testuser")
    assert client.get("/api/account", headers=headers).json()["media_account_linked"] is True

    test_db.insert_listen(
        seeded_user["id"], artist="Portishead", title="Roads", played_at=datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    assert client.get("/api/account", headers=headers).json()["plays_recorded"] is True


def test_finding_3_lb_row_page_runs_shape_chart(app_and_client, seeded_user, test_db, test_config):
    _, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    lb_row = {
        "key": "lb_recordings",
        "title": "Top songs on ListenBrainz",
        "kind": "tracks",
        "items": [
            {"id": f"lbrec-{i}", "item_type": "track", "title": f"Track {i}", "artist": "Same Artist"}
            for i in range(4)
        ] + [{"id": "lbrec-other", "item_type": "track", "title": "Other", "artist": "Other Artist"}],
    }

    with (
        patch("trackseerr.discover_charts.get_row", return_value=lb_row),
        patch("trackseerr.api.routes.discovery.annotate_item_statuses", side_effect=lambda items, **_kw: [dict(i) for i in items]),
    ):
        resp = client.get("/api/discovery/for-me/rows/lb_recordings?offset=1&limit=5", headers=headers)

    assert resp.status_code == 200
    data = resp.json()
    # shape_chart caps Same Artist at 2 items, so total is 3 (not 5) and offset=1 returns 2 items
    assert data["total"] == 3
    assert [i["id"] for i in data["items"]] == ["lbrec-1", "lbrec-other"]


def test_finding_3_chart_row_filters_hidden_before_slicing(app_and_client, seeded_user, test_db, test_config):
    app, client = app_and_client
    headers = _auth_headers(seeded_user, test_db, test_config)
    mock_discovery = MagicMock()
    mock_discovery.get_trending.return_value = _make_items(5, prefix="trend")
    app.dependency_overrides[get_discovery_client] = lambda: mock_discovery
    test_db.add_discovery_feedback(seeded_user["id"], "hide_artist", "Artist 0")
    test_db.add_discovery_feedback(seeded_user["id"], "hide_artist", "Artist 1")

    with patch(
        "trackseerr.api.routes.discovery.annotate_item_statuses",
        side_effect=lambda items, **_kw: [dict(i) for i in items],
    ):
        resp = client.get("/api/discovery/for-me/rows/trending?offset=0&limit=2", headers=headers)

    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    assert [i["artist"] for i in data["items"]] == ["Artist 2", "Artist 3"]
