"""Tests for live cover fetching and caching on GET /api/playlists/featured."""

from unittest.mock import patch

import pytest
import requests

from trackseerr.api.routes import playlists as playlists_routes
from tests.test_features_expansion import api_test_env  # noqa: F401


@pytest.fixture(autouse=True)
def clear_featured_cover_cache():
    """Ensure the featured cover cache is empty before and after each test."""
    with playlists_routes._FEATURED_COVER_LOCK:
        playlists_routes._FEATURED_COVER_CACHE.clear()
    yield
    with playlists_routes._FEATURED_COVER_LOCK:
        playlists_routes._FEATURED_COVER_CACHE.clear()


@pytest.mark.real_featured_covers
def test_featured_uses_live_cover(api_test_env):
    client = api_test_env["client"]
    original_posters = {c["id"]: c["poster_url"] for c in playlists_routes.FEATURED_CHARTS}
    new_url = "https://i.scdn.co/image/new"

    with patch(
        "trackseerr.api.routes.playlists._fetch_playlist_metadata",
        return_value=("x", "", new_url),
    ):
        resp = client.get("/api/playlists/featured")

    assert resp.status_code == 200
    charts = resp.json()
    spotify_charts = [c for c in charts if c["service"] == "spotify"]
    assert spotify_charts
    assert all(c["poster_url"] == new_url for c in spotify_charts)

    # Curated constant must not be mutated
    for chart in playlists_routes.FEATURED_CHARTS:
        assert chart["poster_url"] == original_posters[chart["id"]]


@pytest.mark.real_featured_covers
def test_featured_keeps_static_cover_on_failure(api_test_env):
    client = api_test_env["client"]
    expected_posters = {c["id"]: c["poster_url"] for c in playlists_routes.FEATURED_CHARTS}

    with patch(
        "trackseerr.api.routes.playlists._fetch_playlist_metadata",
        side_effect=requests.RequestException("network down"),
    ):
        resp = client.get("/api/playlists/featured")

    assert resp.status_code == 200
    for chart in resp.json():
        assert chart["poster_url"] == expected_posters[chart["id"]]

    with patch(
        "trackseerr.api.routes.playlists._fetch_playlist_metadata",
        return_value=("x", "", ""),
    ):
        resp2 = client.get("/api/playlists/featured")

    assert resp2.status_code == 200
    for chart in resp2.json():
        assert chart["poster_url"] == expected_posters[chart["id"]]


@pytest.mark.real_featured_covers
def test_featured_cover_cached(api_test_env):
    client = api_test_env["client"]
    new_url = "https://i.scdn.co/image/cached"

    with patch(
        "trackseerr.api.routes.playlists._fetch_playlist_metadata",
        return_value=("x", "", new_url),
    ) as mock_fetch:
        resp1 = client.get("/api/playlists/featured")
        assert resp1.status_code == 200
        first_call_count = mock_fetch.call_count
        assert first_call_count == len(playlists_routes.FEATURED_CHARTS)

        resp2 = client.get("/api/playlists/featured")
        assert resp2.status_code == 200
        assert mock_fetch.call_count == first_call_count
