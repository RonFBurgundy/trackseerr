"""Tests for the Open-Meteo city search wrapper."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from trackseerr import geocode


@pytest.fixture(autouse=True)
def _clear_cache():
    geocode._cache.clear()
    yield
    geocode._cache.clear()


def _resp(payload):
    r = MagicMock()
    r.json.return_value = payload
    r.raise_for_status.return_value = None
    return r


def test_search_maps_results_and_label():
    payload = {
        "results": [
            {"name": "Calgary", "admin1": "Alberta", "country": "Canada", "country_code": "CA",
             "latitude": 51.05, "longitude": -114.07},
            {"name": "Singapore", "admin1": "Singapore", "country": "Singapore", "country_code": "SG",
             "latitude": 1.29, "longitude": 103.85},
        ]
    }
    with patch("requests.get", return_value=_resp(payload)) as get:
        out = geocode.search_places("Calgary")
    assert out[0] == {
        "label": "Calgary, Alberta, Canada", "name": "Calgary", "admin1": "Alberta", "country": "Canada",
        "country_code": "CA", "latitude": 51.05, "longitude": -114.07,
    }
    assert out[1]["label"] == "Singapore"
    assert get.call_args.kwargs["headers"] == {"User-Agent": "TrackSeerr"}
    assert get.call_args.kwargs["params"]["name"] == "Calgary"


def test_short_query_makes_no_call():
    with patch("requests.get") as get:
        assert geocode.search_places(" a ") == []
    get.assert_not_called()


def test_no_results_key_returns_empty():
    with patch("requests.get", return_value=_resp({"generationtime_ms": 0.3})):
        assert geocode.search_places("Nowhereville") == []


def test_request_error_raises_geocode_error():
    with patch("requests.get", side_effect=requests.ConnectionError("down")):
        with pytest.raises(geocode.GeocodeError):
            geocode.search_places("Calgary")


def test_cache_hits_skip_second_call():
    payload = {"results": [{"name": "Paris", "country": "France", "latitude": 48.8, "longitude": 2.3}]}
    with patch("requests.get", return_value=_resp(payload)) as get:
        first = geocode.search_places("Paris")
        second = geocode.search_places("PARIS")
    assert first == second
    assert get.call_count == 1
