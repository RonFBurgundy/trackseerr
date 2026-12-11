"""Concert provider clients with a fake session (no network)."""

from datetime import date

import logging

import pytest
import requests

from trackseerr import concert_providers as cp

START, END = date(2026, 12, 1), date(2027, 3, 1)


class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {}

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, dict(params or {}), headers))
        return self.responses.pop(0)


def _noop(_s):
    return None


def _tm_event(i, **kw):
    ev = {
        "id": f"E{i}",
        "name": f"Show {i}",
        "url": f"https://tm/{i}",
        "dates": {"start": {"localDate": "2026-12-20", "dateTime": "2026-12-21T03:00:00Z"}},
        "images": [{"url": "small", "width": 100}, {"url": "big", "width": 1000}],
        "_embedded": {
            "venues": [
                {
                    "name": "Saddledome",
                    "city": {"name": "Calgary"},
                    "state": {"stateCode": "AB"},
                    "country": {"countryCode": "ca"},
                    "location": {"latitude": "51.03", "longitude": "-114.05"},
                }
            ],
            "attractions": [
                {"name": "Headliner", "externalLinks": {"musicbrainz": [{"id": "mbid-1"}]}},
                {"name": "Opener"},
            ],
        },
    }
    ev.update(kw)
    return ev


def test_ticketmaster_maps_event_fields():
    s = FakeSession([FakeResp(body={"_embedded": {"events": [_tm_event(1)]}, "page": {"totalPages": 1}})])
    [e] = cp.fetch_ticketmaster("KEY", 51.05, -114.07, 80, START, END, session=s, sleep=_noop)
    assert e["id"] == "ticketmaster:E1" and e["local_date"] == "2026-12-20"
    assert e["venue_name"] == "Saddledome" and e["city"] == "Calgary" and e["region"] == "AB"
    assert e["country_code"] == "CA" and e["latitude"] == 51.03 and e["longitude"] == -114.05
    assert e["image_url"] == "big" and e["ticket_url"] == "https://tm/1"
    assert e["performers"] == [
        {"name": "Headliner", "mbid": "mbid-1", "role": "headliner"},
        {"name": "Opener", "mbid": None, "role": "support"},
    ]
    params = s.calls[0][1]
    assert params["latlong"] == "51.05,-114.07" and params["radius"] == 80 and params["unit"] == "km"


def test_ticketmaster_paginates_and_caps():
    pages = [FakeResp(body={"_embedded": {"events": [_tm_event(i)]}, "page": {"totalPages": 9}}) for i in range(9)]
    s = FakeSession(pages)
    out = cp.fetch_ticketmaster("KEY", 1, 1, 50, START, END, max_pages=3, session=s, sleep=_noop)
    assert len(out) == 3 and [c[1]["page"] for c in s.calls] == [0, 1, 2]
    s2 = FakeSession([FakeResp(body={"_embedded": {"events": [_tm_event(1)]}, "page": {"totalPages": 2}})] * 2)
    assert len(cp.fetch_ticketmaster("KEY", 1, 1, 50, START, END, session=s2, sleep=_noop)) == 2


def test_ticketmaster_empty_embedded():
    s = FakeSession([FakeResp(body={"page": {"totalPages": 0}})])
    assert cp.fetch_ticketmaster("KEY", 1, 1, 50, START, END, session=s, sleep=_noop) == []


def test_ticketmaster_401_raises_auth_error():
    s = FakeSession([FakeResp(status=401)])
    with pytest.raises(cp.ProviderAuthError):
        cp.fetch_ticketmaster("BAD", 1, 1, 50, START, END, session=s, sleep=_noop)


def test_retry_then_success_on_503():
    slept = []
    s = FakeSession([FakeResp(status=503), FakeResp(body={"ok": 1})])
    assert cp._get_json(s, "u", {}, None, sleep=slept.append) == {"ok": 1}
    assert slept == [1.0] and len(s.calls) == 2


def test_429_exhausted_raises_rate_limited():
    slept = []
    s = FakeSession([FakeResp(status=429, headers={"Retry-After": "7"})] * 3)
    with pytest.raises(cp.ProviderRateLimited) as ei:
        cp._get_json(s, "u", {"apikey": "SECRET"}, None, sleep=slept.append)
    assert slept == [7.0, 7.0] and ei.value.retry_after == 7.0 and "SECRET" not in str(ei.value)


def _sp(i, pos, **kw):
    ev = {
        "id": i,
        "name": f"SP {i}",
        "starts_on": "2026-12-20T03:00:00Z",
        "timezone": "America/Edmonton",
        "venue": {"name": "Venue"},
        "location": {"city": "Calgary", "province": "AB", "country": "CA", "position": pos},
        "frontend_details_url": f"https://sp/{i}",
        "image": "img",
        "artists": [{"name": "A"}, {"name": "B"}],
    }
    ev.update(kw)
    return ev


def test_showpass_filters_by_distance_and_window():
    cal = _sp(1, "51.04,-114.06")
    van = _sp(2, "49.28,-123.12")
    nopos = _sp(3, None)
    late = _sp(4, "51.04,-114.06", starts_on="2028-01-01T03:00:00Z")
    s = FakeSession([FakeResp(body={"results": [cal, van, nopos, late], "next": None})])
    out = cp.fetch_showpass(51.05, -114.07, 80, START, END, session=s, sleep=_noop)
    assert [e["provider_event_id"] for e in out] == ["1"]
    assert out[0]["performers"][0] == {"name": "A", "mbid": None, "role": "headliner"}
    assert out[0]["country_code"] == "CA" and out[0]["ticket_url"] == "https://sp/1"


def test_showpass_local_date_uses_event_timezone():
    ev = _sp(1, "51.04,-114.06", starts_on="2026-12-12T05:00:00Z")
    s = FakeSession([FakeResp(body={"results": [ev], "next": None})])
    [e] = cp.fetch_showpass(51.05, -114.07, 80, START, END, session=s, sleep=_noop)
    assert e["local_date"] == "2026-12-11"
    assert cp._showpass_local_date("2026-12-12T05:00:00Z", "Not/AZone") == "2026-12-12"


def test_showpass_follows_next_pages():
    s = FakeSession(
        [
            FakeResp(body={"results": [_sp(1, "51.04,-114.06")], "next": "http://n"}),
            FakeResp(body={"results": [_sp(2, "51.04,-114.06")], "next": None}),
        ]
    )
    out = cp.fetch_showpass(51.05, -114.07, 80, START, END, session=s, sleep=_noop)
    assert [e["provider_event_id"] for e in out] == ["1", "2"]
    assert [c[1]["page"] for c in s.calls] == [1, 2]


def test_showpass_no_artists_gives_empty_performers():
    s = FakeSession([FakeResp(body={"results": [_sp(1, "51.04,-114.06", artists=None)], "next": None})])
    [e] = cp.fetch_showpass(51.05, -114.07, 80, START, END, session=s, sleep=_noop)
    assert e["performers"] == []


def _mb_event(i, begin="2026-12-20", **kw):
    ev = {
        "id": f"ev{i}",
        "name": f"MB {i}",
        "life-span": {"begin": begin},
        "relations": [
            {"type": "main performer", "artist": {"id": "a1", "name": "Main"}},
            {"type": "support act", "artist": {"id": "a2", "name": "Sup"}},
            {"type": "held at", "place": {"id": "p1", "name": "Hall"}},
        ],
    }
    ev.update(kw)
    return ev


PLACE = {"name": "Hall", "coordinates": {"latitude": "51.0", "longitude": "-114.0"}, "area": {"name": "Calgary"}}


@pytest.fixture(autouse=True)
def _clear_mb_cache():
    cp._mb_place_cache.clear()
    yield
    cp._mb_place_cache.clear()


def test_musicbrainz_maps_performers_and_place_coords():
    s = FakeSession([FakeResp(body={"events": [_mb_event(1)]}), FakeResp(body=PLACE)])
    [e] = cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=_noop)
    assert e["id"] == "musicbrainz:ev1" and e["local_date"] == "2026-12-20"
    assert e["venue_name"] == "Hall" and e["city"] == "Calgary"
    assert e["latitude"] == 51.0 and e["longitude"] == -114.0
    assert e["ticket_url"] == "https://musicbrainz.org/event/ev1" and e["country_code"] is None
    assert e["performers"] == [
        {"name": "Main", "mbid": "a1", "role": "headliner"},
        {"name": "Sup", "mbid": "a2", "role": "support"},
    ]
    assert s.calls[0][1]["query"] == "arid:a1" and "User-Agent" in s.calls[0][2]


def test_musicbrainz_skips_cancelled_and_out_of_window():
    evs = [_mb_event(1, cancelled=True), _mb_event(2, begin="2030-01-01"), _mb_event(3, begin="2026-12")]
    s = FakeSession([FakeResp(body={"events": evs})])
    assert cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=_noop) == []
    assert len(s.calls) == 1


def test_musicbrainz_place_lookup_cached():
    s = FakeSession([FakeResp(body={"events": [_mb_event(1), _mb_event(2)]}), FakeResp(body=PLACE)])
    out = cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=_noop)
    assert len(out) == 2 and len(s.calls) == 2


_LEAKY = (
    "HTTPSConnectionPool(host='app.ticketmaster.com', port=443): Max retries exceeded with url: "
    "/discovery/v2/events.json?apikey=SECRET123&latlong=1,2"
)


class _RaisingSession:
    def get(self, url, params=None, headers=None, timeout=None):
        raise requests.ConnectionError(_LEAKY)


def test_scrub_masks_secret_params():
    out = cp._scrub("u?apikey=ABC&x=1 (client_id=DEF) 'API_KEY=GHI' key=JKL")
    assert "ABC" not in out and "DEF" not in out and "GHI" not in out and "JKL" not in out
    assert "apikey=***&x=1" in out and "client_id=***)" in out
    assert cp._scrub("no secrets here") == "no secrets here"


def test_connection_error_message_hides_api_key(caplog):
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(cp.ConcertProviderError) as ei:
            cp.fetch_ticketmaster("SECRET123", 1, 1, 50, START, END, session=_RaisingSession(), sleep=_noop)
    assert "SECRET123" not in str(ei.value)
    assert "SECRET123" not in caplog.text
    assert "apikey=***" in str(ei.value)
