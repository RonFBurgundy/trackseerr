"""Regression tests for seeding catalog on auto-approved native requests."""

import logging
from unittest.mock import patch

import pytest

from trackseerr.config import Config
from trackseerr.models import RequestStatus, UserPermission
from trackseerr.request_submission import run_submission_followups, submit_track_request
from trackseerr.storage import Database


@pytest.fixture
def db():
    d = Database(":memory:")
    d.upsert_user("admin-1", "root", "a@x.tv", is_admin=True)
    d.upsert_user("1001", "alice", "al@x.tv", is_admin=False)
    yield d
    d.close()


@pytest.fixture
def cfg(tmp_path):
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="t",
        data_dir=str(tmp_path),
        auto_approve_requests=False,
    )


def test_auto_approved_request_seeds_catalog_before_search(db: Database, cfg: Config) -> None:
    user = db.get_user("1001")
    assert user is not None
    user = {**user, "permissions": int(UserPermission.REQUEST | UserPermission.AUTO_APPROVE_ALBUM)}

    call_order: list[str] = []

    def fake_seed(database, req, *, discovery_client=None, enricher=None):
        call_order.append("seed")
        assert database is db
        assert req["artist"] == "Atmosphere"

    def fake_search(**kwargs):
        call_order.append("search")
        return {"success": True}

    with (
        patch("trackseerr.request_submission.native_is_configured", return_value=True),
        patch("trackseerr.request_submission.get_shared_discovery_client", return_value=object()),
        patch("trackseerr.request_submission.get_shared_enricher", return_value=object()),
        patch("trackseerr.request_submission.seed_request_catalog", side_effect=fake_seed) as mock_seed,
        patch("trackseerr.request_submission.acquisition_coordinator.search_and_grab", side_effect=fake_search) as mock_search,
    ):
        result = submit_track_request(
            db,
            cfg,
            user=user,
            artist="Atmosphere",
            title="God Loves Ugly",
            album="God Loves Ugly",
            item_type="album",
        )

    assert result.request["status"] == RequestStatus.PROCESSING.value
    assert result.grabbed is True
    assert mock_seed.call_count == 1
    assert mock_search.call_count == 1
    assert call_order == ["seed", "search"]


def test_pending_request_does_not_seed(db: Database, cfg: Config) -> None:
    user = db.get_user("1001")
    assert user is not None
    user = {**user, "permissions": int(UserPermission.REQUEST)}

    with (
        patch("trackseerr.request_submission.native_is_configured", return_value=True),
        patch("trackseerr.request_submission.seed_request_catalog") as mock_seed,
        patch("trackseerr.request_submission.acquisition_coordinator.search_and_grab") as mock_search,
    ):
        result = submit_track_request(
            db,
            cfg,
            user=user,
            artist="Atmosphere",
            title="God Loves Ugly",
            album="God Loves Ugly",
            item_type="album",
        )

    assert result.request["status"] == RequestStatus.PENDING.value
    assert result.grabbed is False
    mock_seed.assert_not_called()
    mock_search.assert_not_called()


def test_seed_error_still_searches(db: Database, cfg: Config, caplog: pytest.LogCaptureFixture) -> None:
    user = db.get_user("1001")
    assert user is not None
    user = {**user, "permissions": int(UserPermission.REQUEST | UserPermission.AUTO_APPROVE)}

    with (
        caplog.at_level(logging.ERROR, logger="trackseerr.request_submission"),
        patch("trackseerr.request_submission.native_is_configured", return_value=True),
        patch("trackseerr.request_submission.get_shared_discovery_client", return_value=object()),
        patch("trackseerr.request_submission.get_shared_enricher", return_value=object()),
        patch("trackseerr.request_submission.seed_request_catalog", side_effect=RuntimeError("boom")),
        patch("trackseerr.request_submission.acquisition_coordinator.search_and_grab", return_value={"success": True}) as mock_search,
    ):
        result = submit_track_request(
            db,
            cfg,
            user=user,
            artist="Atmosphere",
            title="Trying To Find A Balance",
            album="Seven's Travels",
            item_type="track",
        )

    assert result.request["status"] == RequestStatus.PROCESSING.value
    assert result.grabbed is True
    assert mock_search.call_count == 1
    assert any(
        result.request["id"] in rec.message and "RuntimeError" in rec.message
        for rec in caplog.records
    )


def test_bug4_batch_request_seeds_catalog_and_respects_unreleased_date(db: Database, cfg: Config) -> None:
    """BUG-4: POST /api/requests/batch uses _native_dispatch_one (seed -> unreleased check -> search)."""
    from datetime import datetime, timedelta, timezone
    from fastapi.testclient import TestClient

    from trackseerr.api.app import create_app
    from trackseerr.api.dependencies import get_config, get_db, get_lidarr_client, require_user

    admin = db.get_user("admin-1")
    assert admin is not None
    today = datetime.now(timezone.utc).date()
    past_day = (today - timedelta(days=30)).isoformat()
    future_day = (today + timedelta(days=45)).isoformat()

    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_lidarr_client] = lambda: None
    app.dependency_overrides[require_user] = lambda: admin
    client = TestClient(app)

    events: list[tuple[str, str]] = []

    def fake_seed(database, req, *, discovery_client=None, enricher=None):
        events.append(("seed", req["title"]))
        return "seeded"

    def fake_search(**kwargs):
        events.append(("search", kwargs["title"]))
        return {"success": True}

    with (
        patch("trackseerr.api.routes.requests.native_is_configured", return_value=True),
        patch("trackseerr.api.routes.requests.get_shared_discovery_client", return_value=object()),
        patch("trackseerr.api.routes.requests.get_shared_enricher", return_value=object()),
        patch("trackseerr.api.routes.requests.seed_request_catalog", side_effect=fake_seed),
        patch("trackseerr.api.routes.requests.acquisition_coordinator.search_and_grab", side_effect=fake_search),
    ):
        resp = client.post(
            "/api/requests/batch",
            json={
                "kind": "discography",
                "artist": "Daft Punk",
                "requests": [
                    {
                        "item_type": "album",
                        "artist": "Daft Punk",
                        "title": "Discovery",
                        "album": "Discovery",
                        "foreign_id": "deezer:album:302127",
                        "release_date": past_day,
                    },
                    {
                        "item_type": "album",
                        "artist": "Daft Punk",
                        "title": "Future Alive",
                        "album": "Future Alive",
                        "foreign_id": "deezer:album:999001",
                        "release_date": f"{future_day}T00:00:00Z",
                    },
                ],
            },
        )

    assert resp.status_code == 201
    created = {r["title"]: r for r in resp.json()["created"]}
    assert set(created) == {"Discovery", "Future Alive"}
    assert events == [
        ("seed", "Discovery"),
        ("search", "Discovery"),
        ("seed", "Future Alive"),
    ]
    unreleased_row = db.get_request(created["Future Alive"]["id"])
    assert unreleased_row is not None
    assert unreleased_row["status_reason"] == "unreleased"
    assert unreleased_row["status_message"] == f"Waiting for release on {future_day}"
    assert unreleased_row["next_attempt_at"] is None

