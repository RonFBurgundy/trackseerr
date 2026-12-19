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


class StubGovernor:
    def __init__(self, paused=False):
        self._paused = paused
        self.slots = 0
        self.records = 0
        self.pauses = []

    def paused(self):
        return self._paused

    def pause_remaining(self):
        return 12.0

    def acquire_slot(self):
        self.slots += 1

    def record_request(self):
        self.records += 1

    def pause_for(self, seconds):
        self.pauses.append(seconds)


@pytest.fixture(autouse=True)
def _stub_mb_governor(monkeypatch):
    gov = StubGovernor()
    monkeypatch.setattr(cp, "_mb_governor", lambda: gov)
    return gov


def _tm_event(i, **kw):
    ev = {
        "id": f"E{i}",
        "name": f"Show {i}",
        "url": f"https://tm/{i}",
        "dates": {"start": {"localDate": "2026-12-20", "dateTime": "2026-12-21T03:00:00Z"}},
        "images": [{"url": "https://tm/img/small", "width": 100}, {"url": "https://tm/img/big", "width": 1000}],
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
    assert e["image_url"] == "https://tm/img/big" and e["ticket_url"] == "https://tm/1"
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


@pytest.fixture(autouse=True)
def _reset_mb_state():
    cp.reset_mb_run_state()
    yield
    cp.reset_mb_run_state()


def test_mb_503_backs_off_then_rate_limited():
    s = FakeSession([FakeResp(503), FakeResp(503), FakeResp(503)])
    sleeps = []
    with pytest.raises(cp.ProviderRateLimited):
        cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=sleeps.append)
    assert sleeps == [5.0, 15.0] and len(s.calls) == 3


def test_mb_503_honours_retry_after():
    s = FakeSession([FakeResp(503, headers={"Retry-After": "7"}), FakeResp(body={"events": []})])
    sleeps = []
    assert cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=sleeps.append) == []
    assert sleeps == [7.0]


def test_mb_calls_spaced(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(cp.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cp, "_mb_last_call", 0.0)
    waits = []

    def fake_sleep(sec):
        waits.append(sec)
        clock[0] += sec

    s = FakeSession([FakeResp(body={"events": [_mb_event(1)]}), FakeResp(body=PLACE)])
    cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, sleep=fake_sleep)
    assert cp.MB_MIN_INTERVAL >= 1.1
    assert len(waits) == 1 and waits[0] == pytest.approx(cp.MB_MIN_INTERVAL)


def test_mb_skips_request_when_governor_paused(monkeypatch):
    gov = StubGovernor(paused=True)
    monkeypatch.setattr(cp, "_mb_governor", lambda: gov)
    s = FakeSession([FakeResp(body={"events": []})])
    with pytest.raises(cp.ProviderRateLimited):
        cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=_noop)
    assert s.calls == []


def test_mb_rate_limited_pauses_shared_governor(_stub_mb_governor):
    s = FakeSession([FakeResp(503), FakeResp(503), FakeResp(503)])
    with pytest.raises(cp.ProviderRateLimited):
        cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=_noop)
    assert _stub_mb_governor.pauses == [30.0]


def test_mb_uses_shared_governor_slot(_stub_mb_governor):
    s = FakeSession([FakeResp(body={"events": []})])
    cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=_noop)
    assert _stub_mb_governor.slots == 1 and _stub_mb_governor.records == 1


def test_mb_failed_place_not_repeated_within_run():
    s = FakeSession([FakeResp(body={"events": [_mb_event(1), _mb_event(2)]}), FakeResp(500)])
    out = cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=_noop)
    assert len(out) == 2 and len(s.calls) == 2  # one search + one failed place lookup, no repeat


def test_mb_no_place_relation_skips_place_lookup():
    ev = _mb_event(1)
    ev["relations"] = [r for r in ev["relations"] if "place" not in r]
    s = FakeSession([FakeResp(body={"events": [ev]})])
    [e] = cp.fetch_musicbrainz_artist_events("a1", START, END, session=s, min_interval=0, sleep=_noop)
    assert len(s.calls) == 1 and e["venue_name"] is None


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


# --------------------------------------------------------------------------- SeatGeek


def _sg_event(i, **kw):
    ev = {
        "id": 1000 + i,
        "title": f"SG Show {i}",
        "url": f"https://sg/{i}",
        "datetime_local": "2026-12-20T20:00:00",
        "datetime_utc": "2026-12-21T03:00:00",
        "datetime_tbd": False,
        "time_tbd": False,
        "venue": {
            "name": "Saddledome",
            "city": "Calgary",
            "state": "AB",
            "country": "ca",
            "location": {"lat": 51.03, "lon": -114.05},
        },
        "performers": [
            {"name": "Opener", "image": "https://sg/img/opener.jpg"},
            {"name": "Headliner", "primary": True, "image": "https://sg/img/head.jpg"},
        ],
    }
    ev.update(kw)
    return ev


def test_seatgeek_maps_event_fields():
    s = FakeSession([FakeResp(body={"events": [_sg_event(1), _sg_event(2, time_tbd=True)], "meta": {"total": 2}})])
    a, b = cp.fetch_seatgeek("CID", 51.05, -114.07, 80, START, END, session=s, sleep=_noop)
    assert a["id"] == "seatgeek:1001" and a["local_date"] == "2026-12-20"
    assert a["starts_at"] == "2026-12-21T03:00:00Z" and b["starts_at"] is None
    assert a["country_code"] == "CA" and a["region"] == "AB" and a["city"] == "Calgary"
    assert a["latitude"] == 51.03 and isinstance(a["longitude"], float)
    assert [(p["name"], p["role"], p["mbid"]) for p in a["performers"]] == [
        ("Headliner", "headliner", None),
        ("Opener", "support", None),
    ]
    assert a["image_url"] == "https://sg/img/opener.jpg" and a["ticket_url"] == "https://sg/1"
    params = s.calls[0][1]
    assert s.calls[0][0] == cp.SEATGEEK_URL
    assert params["client_id"] == "CID" and params["range"] == "80km" and params["page"] == 1
    assert params["taxonomies.name"] == "concert" and params["datetime_utc.gte"] == "2026-12-01T00:00:00"


def test_seatgeek_paginates_and_stops_on_short_page():
    full = [_sg_event(i) for i in range(100)]
    s = FakeSession([
        FakeResp(body={"events": full, "meta": {"total": 150}}),
        FakeResp(body={"events": [_sg_event(500)], "meta": {"total": 150}}),
    ])
    out = cp.fetch_seatgeek("CID", 1, 1, 50, START, END, session=s, sleep=_noop)
    assert len(out) == 101 and [c[1]["page"] for c in s.calls] == [1, 2]
    capped = FakeSession([FakeResp(body={"events": full, "meta": {"total": 9999}}) for _ in range(3)])
    assert len(cp.fetch_seatgeek("CID", 1, 1, 50, START, END, max_pages=3, session=capped, sleep=_noop)) == 300
    assert len(capped.calls) == 3


def test_seatgeek_missing_client_id_raises_auth_error():
    s = FakeSession([])
    with pytest.raises(cp.ProviderAuthError):
        cp.fetch_seatgeek("", 1, 1, 50, START, END, session=s, sleep=_noop)
    assert s.calls == []


def test_seatgeek_client_id_never_logged(caplog):
    class Leaky:
        def get(self, url, params=None, headers=None, timeout=None):
            raise requests.ConnectionError("failed url /2/events?client_id=SECRET&lat=1")

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(cp.ConcertProviderError) as ei:
            cp.fetch_seatgeek("SECRET", 1, 1, 50, START, END, session=Leaky(), sleep=_noop)
    assert "SECRET" not in str(ei.value) and "SECRET" not in caplog.text
    assert cp._redact({"client_id": "SECRET"}) == {"client_id": "***"}


def test_seatgeek_tolerates_missing_fields():
    s = FakeSession([FakeResp(body={"events": [
        {"id": 1, "datetime_local": "2026-12-20T20:00:00"},
        {"id": 2, "title": "No date"},
        {"datetime_local": "2026-12-20T20:00:00"},
        {"id": 3, "datetime_local": "2026-12-22T20:00:00", "venue": None, "performers": None, "short_title": "Short"},
    ]})])
    out = cp.fetch_seatgeek("CID", 1, 1, 50, START, END, session=s, sleep=_noop)
    assert [e["provider_event_id"] for e in out] == ["1", "3"]
    assert out[0]["name"] is None and out[0]["performers"] == [] and out[0]["latitude"] is None
    assert out[1]["name"] == "Short" and out[1]["starts_at"] is None


def _ed_event(i, **kw):
    ev = {
        "id": 500 + i,
        "link": f"https://edmtrain.com/e/{i}",
        "name": None,
        "date": "2026-12-20",
        "startTime": None,
        "festivalInd": False,
        "livestreamInd": False,
        "venue": {
            "name": "Grey Eagle",
            "location": "Calgary, AB",
            "address": "1 Main",
            "state": "Alberta",
            "latitude": 51.03,
            "longitude": -114.05,
        },
        "artistList": [{"id": 1, "name": "Hedex", "b2bInd": False}, {"id": 2, "name": "Chimpo"}],
    }
    ev.update(kw)
    return ev


def _ed(session, **kw):
    return cp.fetch_edmtrain("KEY", 51.05, -114.07, 80, START, END, session=session, sleep=_noop, **kw)


def test_edmtrain_maps_event_fields():
    s = FakeSession([FakeResp(body={"success": True, "data": [
        _ed_event(1),
        _ed_event(2, name="Named Show", ticketLink="https://tix"),
        _ed_event(3, livestreamInd=True),
    ]})])
    a, b = _ed(s)
    assert a["id"] == "edmtrain:501" and a["provider"] == "edmtrain"
    assert a["ticket_url"] == "https://edmtrain.com/e/1" and a["image_url"] is None
    assert a["name"] == "Hedex, Chimpo" and b["name"] == "Named Show" and b["ticket_url"] == "https://edmtrain.com/e/2"
    assert a["city"] == "Calgary" and a["region"] == "Alberta" and a["venue_name"] == "Grey Eagle"
    assert a["local_date"] == "2026-12-20" and a["starts_at"] is None and a["country_code"] is None
    assert [(p["name"], p["role"], p["mbid"]) for p in a["performers"]] == [
        ("Hedex", "headliner", None),
        ("Chimpo", "support", None),
    ]
    url, params, _ = s.calls[0]
    assert url == cp.EDMTRAIN_URL and params["client"] == "KEY" and params["livestreamInd"] == "false"
    assert params["includeElectronicGenreInd"] == "true" and "radius" not in params


def test_edmtrain_filters_by_distance_and_window():
    far = {"latitude": 53.5, "longitude": -113.5}
    s = FakeSession([FakeResp(body={"data": [
        _ed_event(1),
        _ed_event(2, venue={"name": "Far", "location": "Edmonton, AB", **far}),
        _ed_event(3, date="2025-01-01"),
        _ed_event(4, date="2027-06-01"),
    ]})])
    assert [e["provider_event_id"] for e in _ed(s)] == ["501"]


def test_edmtrain_state_passed_only_with_three_part_label():
    assert cp._edm_state("Calgary, Alberta, Canada") == "Alberta"
    assert cp._edm_state("Calgary, Canada") is None and cp._edm_state("Calgary") is None and cp._edm_state(None) is None
    s = FakeSession([FakeResp(body={"data": []}), FakeResp(body={"data": []})])
    _ed(s, state="Alberta")
    _ed(s)
    assert s.calls[0][1]["state"] == "Alberta" and "state" not in s.calls[1][1]


def test_edmtrain_success_false_raises():
    s = FakeSession([FakeResp(body={"success": False, "message": "Something broke"})])
    with pytest.raises(cp.ConcertProviderError) as ei:
        _ed(s)
    assert not isinstance(ei.value, cp.ProviderAuthError) and "Something broke" in str(ei.value)
    s = FakeSession([FakeResp(body={"success": False, "message": "Invalid client key"})])
    with pytest.raises(cp.ProviderAuthError):
        _ed(s)


def test_edmtrain_missing_key_raises_auth_error():
    with pytest.raises(cp.ProviderAuthError):
        cp.fetch_edmtrain("", 1, 1, 50, START, END, session=FakeSession([]), sleep=_noop)


def test_edmtrain_key_never_logged(caplog):
    class Leaky:
        def get(self, url, params=None, headers=None, timeout=None):
            raise requests.ConnectionError("failed url /api/events?client=SECRET&latitude=1")

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(cp.ConcertProviderError) as ei:
            cp.fetch_edmtrain("SECRET", 1, 1, 50, START, END, session=Leaky(), sleep=_noop)
    assert "SECRET" not in str(ei.value) and "SECRET" not in caplog.text
    assert cp._redact({"client": "SECRET", "client_id": "X"}) == {"client": "***", "client_id": "***"}


def test_edmtrain_tolerates_missing_fields(caplog):
    s = FakeSession([FakeResp(body={"data": [
        {"id": 1, "date": "2026-12-20", "venue": {"latitude": 51.0, "longitude": -114.0}},
        {"id": 2, "name": "No date"},
        {"date": "2026-12-20"},
        {"id": 3, "date": "2026-12-22", "name": "X", "venue": None, "artistList": None},
        {"id": 4, "date": "2026-12-22", "name": "Ok", "venue": {"latitude": 51.0, "longitude": -114.0}, "artistList": None},
    ]})])
    out = _ed(s)
    assert [e["provider_event_id"] for e in out] == ["4"]  # id 1 has no name or artists, id 3 no coordinates
    assert out[0]["performers"] == [] and out[0]["ticket_url"] is None and out[0]["city"] is None
    s = FakeSession([FakeResp(body={"success": True})])
    with caplog.at_level(logging.DEBUG):
        assert _ed(s) == []
    assert "top-level keys" in caplog.text


def test_provider_ingest_sanitizes_unsafe_urls():
    """Regression (#4): unsafe schemes are dropped and CR/LF/NUL stripped on provider ingest."""
    raw = _tm_event(
        99,
        url="javascript:alert(1)",
        images=[{"url": "https://cdn.example/a.jpg\r\nX-Test: 1\x00", "width": 800}],
    )
    mapped = cp._map_ticketmaster_event(raw)
    assert mapped is not None
    assert mapped["ticket_url"] is None
    assert mapped["image_url"] == "https://cdn.example/a.jpgX-Test: 1"


def test_redaction_covers_client_id_and_seatgeek_client_id(caplog):
    """Regression (#5): central redaction scrubs client_id and seatgeek_client_id in URLs and logs."""
    from trackseerr.redaction import RedactLogFilter, redact_log_text, redact_text

    assert "SG_SECRET" not in redact_text("https://api.seatgeek.com/2/events?client_id=SG_SECRET&lat=1")
    assert "SG_SECRET" not in redact_text("https://x.test/cb?seatgeek_client_id=SG_SECRET")
    assert "SG_SECRET" not in redact_log_text("{'seatgeek_client_id': 'SG_SECRET', 'client_id': 'SG_SECRET'}")

    log = logging.getLogger("test.redaction.seatgeek")
    handler = logging.StreamHandler()
    handler.addFilter(RedactLogFilter())
    with caplog.at_level(logging.WARNING):
        caplog.handler.addFilter(RedactLogFilter())
        try:
            log.warning("GET /2/events?client_id=SG_SECRET seatgeek_client_id=SG_SECRET2")
        finally:
            caplog.handler.filters = [f for f in caplog.handler.filters if not isinstance(f, RedactLogFilter)]
    assert "SG_SECRET" not in caplog.text and "SG_SECRET2" not in caplog.text
