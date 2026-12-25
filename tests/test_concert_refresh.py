"""Tests for the daily concert refresh: areas, matching, dedupe, provider failures, pruning."""

from collections.abc import Generator
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from trackseerr import concert_refresh as cr
from trackseerr.concert_providers import ConcertProviderError, ProviderAuthError, ProviderRateLimited
from trackseerr.storage import Database

TODAY = date(2026, 12, 11)


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "refresh.db"))
    try:
        yield database
    finally:
        database.close()


def _artist(db: Database, artist_id: str, name: str, mbid: str | None = None, tracks: int = 0) -> None:
    payload: dict[str, Any] = {"id": artist_id, "name": name, "monitored": True}
    if mbid:
        payload["foreign_artist_id"] = mbid
    db.upsert_library_artist(payload)
    if tracks:
        db.upsert_library_album({"id": f"alb-{artist_id}", "artist_id": artist_id, "title": "A", "monitored": True})
        for i in range(tracks):
            db.upsert_library_track(
                {"id": f"t-{artist_id}-{i}", "album_id": f"alb-{artist_id}", "artist_id": artist_id,
                 "title": f"T{i}", "track_number": i + 1, "disc_number": 1, "monitored": True}
            )


def _loc(db: Database, user_id: str = "u1", lat: float = 51.0, lng: float = -114.0, radius: int = 50) -> None:
    db.conn.execute("INSERT OR IGNORE INTO users (id, username) VALUES (?, ?)", (user_id, user_id))
    db.conn.commit()
    db.set_concert_location(user_id, "Home", lat, lng, "CA", radius)


def _ev(provider: str, eid: str, name: str, performers: list[dict[str, Any]], *, date_: str = "2027-01-10",
        venue: str = "The Hall", lat: float | None = 51.0, lng: float | None = -114.0,
        ticket_url: str | None = "http://t") -> dict[str, Any]:
    return {
        "id": f"{provider}:{eid}", "provider": provider, "provider_event_id": eid, "name": name,
        "starts_at": None, "local_date": date_, "venue_name": venue, "city": "X", "region": None,
        "country_code": "CA", "latitude": lat, "longitude": lng, "ticket_url": ticket_url,
        "image_url": None, "performers": performers,
    }


def _perf(name: str, mbid: str | None = None, role: str = "headliner") -> dict[str, Any]:
    return {"name": name, "mbid": mbid, "role": role}


def _fetchers(tm: Any = None, sp: Any = None, mb: Any = None, sg: Any = None, ed: Any = None) -> dict[str, Any]:
    def boom(*a: Any, **k: Any) -> list[dict[str, Any]]:
        raise AssertionError("unexpected provider call")

    return {"ticketmaster": tm or boom, "seatgeek": sg or boom, "edmtrain": ed or boom, "showpass": sp or (lambda *a, **k: []), "musicbrainz": mb or (lambda *a, **k: [])}


def _set_key(db: Database, key: str) -> None:
    db.get_media_management_settings()
    db.conn.execute("UPDATE media_management_settings SET ticketmaster_api_key = ? WHERE id = 1", (key,))
    db.conn.commit()


def test_no_locations_makes_no_calls(db: Database) -> None:
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers())
    assert result.summary() == "No one has set a location for concerts yet"


def test_pull_areas_merges_nearby_users() -> None:
    areas = cr.pull_areas([
        {"latitude": 51.0, "longitude": -114.0, "radius_km": 50},
        {"latitude": 51.1, "longitude": -114.0, "radius_km": 30},
        {"latitude": 45.0, "longitude": -75.0, "radius_km": 40},
    ])
    assert len(areas) == 2
    assert areas[0][2] >= 50 and areas[0][2] == round(30 + 11.1) or areas[0][2] == 50
    assert areas[1] == (45.0, -75.0, 40)


def test_match_by_mbid_then_name(db: Database) -> None:
    _artist(db, "a1", "Hedex", mbid="mb-1")
    _artist(db, "a2", "Sub Focus")
    idx = cr.build_artist_index(db)
    ev = _ev("ticketmaster", "1", "Show", [_perf("Totally Different", "mb-1"), _perf("sub focus", None, "support")])
    assert cr.match_event(ev, idx) == [("a1", "Totally Different", "headliner"), ("a2", "sub focus", "support")]


def test_ambiguous_name_not_matched(db: Database) -> None:
    _artist(db, "a1", "Nirvana")
    _artist(db, "a2", "Nirvana")
    idx = cr.build_artist_index(db)
    assert cr.match_event(_ev("ticketmaster", "1", "x", [_perf("Nirvana")]), idx) == []


def test_title_match_whole_words_only(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _artist(db, "a2", "Low")
    _artist(db, "a3", "Lowel Ltd")
    idx = cr.build_artist_index(db)
    assert [m[0] for m in cr.match_event(_ev("showpass", "1", "Hedex - Nu Era Tour", []), idx)] == ["a1"]
    assert cr.match_event(_ev("showpass", "2", "Lowell", []), idx) == []
    assert cr.match_event(_ev("showpass", "3", "Low live tonight", []), idx) == []


def test_unmatched_events_not_stored(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    ev = [_ev("showpass", "1", "Nobody Known", [_perf("Nobody")])]
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=lambda *a, **k: ev))
    assert result.stored == 0
    assert db.list_concert_events_near(51.0, -114.0, 100, "2026-12-11") == []


def test_dedupe_prefers_ticketmaster(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    _set_key(db, "k")
    tm = [_ev("ticketmaster", "t1", "Hedex", [_perf("Hedex")], venue="The  Hall!")]
    sp = [_ev("showpass", "s1", "Hedex", [_perf("Hedex")])]
    result = cr.run_concert_refresh(
        db, today=TODAY, fetchers=_fetchers(tm=lambda *a, **k: tm, sp=lambda *a, **k: sp)
    )
    assert result.stored == 1
    rows = db.list_concert_events_for_artist("a1", "2026-12-11")
    assert [r["provider"] for r in rows] == ["ticketmaster"]


def test_ticketmaster_skipped_without_key(db: Database) -> None:
    _loc(db)
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers())
    assert result.skipped == {"ticketmaster": "no key", "seatgeek": "no key", "edmtrain": "no key"}
    assert "Ticketmaster: no key" in result.summary()


def _set_sg(db: Database, key: str) -> None:
    db.get_media_management_settings()
    db.conn.execute("UPDATE media_management_settings SET seatgeek_client_id = ? WHERE id = 1", (key,))
    db.conn.commit()


def test_seatgeek_skipped_without_key(db: Database) -> None:
    _loc(db)
    _set_key(db, "k")
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(tm=lambda *a, **k: []))
    assert result.skipped == {"seatgeek": "no key", "edmtrain": "no key"}
    assert "SeatGeek: no key" in result.summary()


def test_dedupe_prefers_ticketmaster_over_seatgeek(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    _set_key(db, "k")
    _set_sg(db, "sg")
    tm = [_ev("ticketmaster", "t1", "Hedex", [_perf("Hedex")], venue="The  Hall!")]
    sg = [_ev("seatgeek", "g1", "Hedex", [_perf("Hedex")])]
    result = cr.run_concert_refresh(
        db, today=TODAY, fetchers=_fetchers(tm=lambda *a, **k: tm, sg=lambda *a, **k: sg)
    )
    assert result.stored == 1
    rows = db.list_concert_events_for_artist("a1", "2026-12-11")
    assert [r["provider"] for r in rows] == ["ticketmaster"]


def _set_ed(db: Database, key: str) -> None:
    db.get_media_management_settings()
    db.conn.execute("UPDATE media_management_settings SET edmtrain_api_key = ? WHERE id = 1", (key,))
    db.conn.commit()


def test_edmtrain_skipped_without_key(db: Database) -> None:
    _loc(db)
    _set_key(db, "k")
    _set_sg(db, "sg")
    result = cr.run_concert_refresh(
        db, today=TODAY, fetchers=_fetchers(tm=lambda *a, **k: [], sg=lambda *a, **k: [])
    )
    assert result.skipped == {"edmtrain": "no key"}
    assert "Edmtrain: no key" in result.summary()


def test_edmtrain_called_with_state_from_label(db: Database) -> None:
    _loc(db)
    db.set_concert_location("u1", "Calgary, Alberta, Canada", 51.0, -114.0, "CA", 50)
    _set_key(db, "k")
    _set_sg(db, "sg")
    _set_ed(db, "ed")
    seen: list[tuple[Any, ...]] = []

    def ed(*a: Any, **k: Any) -> list[dict[str, Any]]:
        seen.append(a)
        return []

    cr.run_concert_refresh(
        db, today=TODAY, fetchers=_fetchers(tm=lambda *a, **k: [], sg=lambda *a, **k: [], ed=ed)
    )
    assert len(seen) == 1 and seen[0][0] == "ed" and seen[0][-1] == "Alberta"


def test_stale_edmtrain_events_pruned_after_24h(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    db.upsert_concert_events([
        _ev("edmtrain", "old", "Hedex", []),
        _ev("edmtrain", "fresh", "Hedex", []),
        _ev("showpass", "sp", "Hedex", []),
    ])
    db.conn.execute(
        "UPDATE concert_events SET fetched_at = datetime('now', '-25 hours') WHERE id IN ('edmtrain:old', 'showpass:sp')"
    )
    db.conn.commit()
    sp = [_ev("showpass", "sp", "Hedex", [])]
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=lambda *a, **k: sp))
    ids = {r[0] for r in db.conn.execute("SELECT id FROM concert_events")}
    assert ids == {"edmtrain:fresh", "showpass:sp"}
    assert result.pruned == 1


def test_dedupe_prefers_seatgeek_over_edmtrain(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    _set_sg(db, "sg")
    _set_ed(db, "ed")
    sg = [_ev("seatgeek", "g1", "Hedex", [_perf("Hedex")])]
    ed = [_ev("edmtrain", "e1", "Hedex", [_perf("Hedex")])]
    result = cr.run_concert_refresh(
        db, today=TODAY, fetchers=_fetchers(sg=lambda *a, **k: sg, ed=lambda *a, **k: ed)
    )
    assert result.stored == 1
    rows = db.list_concert_events_for_artist("a1", "2026-12-11")
    assert [r["provider"] for r in rows] == ["seatgeek"]


def test_seatgeek_counts_in_summary(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    _set_sg(db, "sg")
    seen: list[str] = []

    def sg(client_id: str, *a: Any, **k: Any) -> list[dict[str, Any]]:
        seen.append(client_id)
        return [_ev("seatgeek", "g1", "Hedex", [_perf("Hedex")])]

    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sg=sg))
    assert seen == ["sg"]
    assert result.fetched["seatgeek"] == 1 and result.stored == 1
    assert "SeatGeek 1" in result.summary()


def test_auth_error_skips_provider_others_continue(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db, "u1", 51.0, -114.0)
    _loc(db, "u2", 45.0, -75.0)
    _set_key(db, "bad")
    calls: list[int] = []

    def tm(*a: Any, **k: Any) -> list[dict[str, Any]]:
        calls.append(1)
        raise ProviderAuthError("401")

    sp = [_ev("showpass", "s1", "Hedex", [_perf("Hedex")])]
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(tm=tm, sp=lambda *a, **k: sp))
    assert len(calls) == 1
    assert result.errors["ticketmaster"] == "key rejected"
    assert result.stored >= 1


def test_provider_error_continues(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)

    def sp(*a: Any, **k: Any) -> list[dict[str, Any]]:
        raise ConcertProviderError("boom")

    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=sp))
    assert result.errors["showpass"] == "boom"


def test_musicbrainz_events_outside_areas_dropped(db: Database) -> None:
    _artist(db, "a1", "Hedex", mbid="mb-1", tracks=2)
    _loc(db)
    near = _ev("musicbrainz", "m1", "Hedex", [_perf("Hedex", "mb-1")])
    far = _ev("musicbrainz", "m2", "Hedex", [_perf("Hedex", "mb-1")], date_="2027-02-01", lat=40.0, lng=-80.0)
    nocoord = _ev("musicbrainz", "m3", "Hedex", [_perf("Hedex", "mb-1")], date_="2027-03-01", lat=None, lng=None)
    result = cr.run_concert_refresh(
        db, today=TODAY, fetchers=_fetchers(mb=lambda mbid, s, e: [near, far, nocoord])
    )
    assert result.stored == 1
    assert result.fetched["musicbrainz"] == 3


def test_prunes_past_events(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    db.upsert_concert_events([_ev("showpass", "old", "Hedex", [], date_="2026-01-01")])
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers())
    assert result.pruned == 1


def test_summary_line() -> None:
    r = cr.RefreshResult(areas=1, fetched={"ticketmaster": 120, "showpass": 18, "musicbrainz": 4}, stored=142,
                         skipped={"ticketmaster": "no key"})
    assert r.summary() == (
        "142 shows by your artists near 1 area (Ticketmaster 120, Showpass 18, MusicBrainz 4); Ticketmaster: no key"
    )


def test_provider_error_with_key_in_message_is_scrubbed(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)

    def sp(*a: Any, **k: Any) -> list[dict[str, Any]]:
        raise ConcertProviderError("failed url /events.json?apikey=SECRET123&latlong=1,2")

    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=sp))
    assert "SECRET123" not in result.errors["showpass"]
    assert "SECRET123" not in result.summary()


def _mb_setup(db: Database, n: int) -> None:
    _loc(db)
    for i in range(n):
        _artist(db, f"a{i}", f"Artist{i}", mbid=f"mb-{i}", tracks=n - i)


def test_mb_circuit_breaker_stops_after_three_busy(db: Database) -> None:
    _mb_setup(db, 6)
    calls: list[str] = []

    def mb(mbid: str, s: Any, e: Any) -> list[dict[str, Any]]:
        calls.append(mbid)
        raise ProviderRateLimited("busy")

    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(mb=mb))
    assert len(calls) == 3
    assert result.errors["musicbrainz"] == "MusicBrainz was busy; skipped the rest this run"


def test_mb_success_resets_busy_counter(db: Database) -> None:
    _mb_setup(db, 6)
    outcomes = iter([True, True, False, True, True, False])
    calls: list[str] = []

    def mb(mbid: str, s: Any, e: Any) -> list[dict[str, Any]]:
        calls.append(mbid)
        if next(outcomes):
            raise ProviderRateLimited("busy")
        return []

    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(mb=mb))
    assert len(calls) == 6
    assert "busy" in result.errors["musicbrainz"] and "skipped" not in result.errors["musicbrainz"]


def test_mb_breaker_trips_on_total_busy(db: Database) -> None:
    _mb_setup(db, 30)
    calls: list[str] = []

    def mb(mbid: str, s: Any, e: Any) -> list[dict[str, Any]]:
        calls.append(mbid)
        if len(calls) % 2 == 1:
            raise ProviderRateLimited("busy")
        return []

    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(mb=mb))
    assert len(calls) == 19
    assert result.errors["musicbrainz"] == cr.MB_BUSY_MESSAGE


def test_mb_events_cached_per_artist(db: Database) -> None:
    _mb_setup(db, 2)
    calls: list[str] = []

    def mb(mbid: str, s: Any, e: Any) -> list[dict[str, Any]]:
        calls.append(mbid)
        return [_ev("musicbrainz", f"e-{mbid}", "Gig", [_perf("Artist0", "mb-0")])] if mbid == "mb-0" else []

    cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(mb=mb))
    second = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(mb=mb))
    assert sorted(calls) == ["mb-0", "mb-1"]  # second refresh served both (hit and empty) from the cache
    assert second.stored == 1
    ttls = {
        r["cache_key"]: (datetime.fromisoformat(r["expires_at"]) - datetime.fromisoformat(r["fetched_at"])).days
        for r in db.conn.execute("SELECT cache_key, fetched_at, expires_at FROM mb_metadata_cache").fetchall()
    }
    assert ttls["concert_mb_events:v1:mb-0"] == 7 and ttls["concert_mb_events:v1:mb-1"] == 1


def test_mb_busy_failure_not_cached(db: Database) -> None:
    _mb_setup(db, 1)
    calls: list[str] = []

    def mb(mbid: str, s: Any, e: Any) -> list[dict[str, Any]]:
        calls.append(mbid)
        raise ProviderRateLimited("busy")

    cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(mb=mb))
    cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(mb=mb))
    assert calls == ["mb-0", "mb-0"]


def test_busy_logged_once_per_refresh(db: Database, caplog: pytest.LogCaptureFixture) -> None:
    _mb_setup(db, 6)

    def mb(mbid: str, s: Any, e: Any) -> list[dict[str, Any]]:
        raise ProviderRateLimited("busy")

    with caplog.at_level("DEBUG", logger="trackseerr.concert_refresh"):
        cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(mb=mb))
    busy = [r for r in caplog.records if "MusicBrainz is busy" in r.getMessage()]
    assert len(busy) == 1 and busy[0].levelname == "INFO"
    assert not [r for r in caplog.records if r.levelname == "WARNING" and "musicbrainz" in r.getMessage()]


def test_already_running_run_is_discarded(db: Database) -> None:
    class Run:
        discard = False

    run = Run()
    assert cr._run_lock.acquire(blocking=False)
    try:
        result = cr._run_locked(db, None, run)
    finally:
        cr._run_lock.release()
    assert result.message == "A concert refresh is already running"
    assert run.discard is True


def test_already_running_leaves_no_history_row(db: Database) -> None:
    assert cr._run_lock.acquire(blocking=False)
    try:
        cr._run_recorded(db, "manual")
    finally:
        cr._run_lock.release()
    assert db.conn.execute("SELECT COUNT(*) FROM task_runs WHERE task_id = 'concert_refresh'").fetchone()[0] == 0


def test_progress_callback_reports_stages(db: Database) -> None:
    _mb_setup(db, 2)
    seen: list[tuple[int, int, str, int, Any]] = []
    cr.run_concert_refresh(
        db, today=TODAY, fetchers=_fetchers(), progress=lambda *a: seen.append(a)
    )
    assert seen[0] == (1, 3, "Listing sources", 0, 1)
    assert (2, 3, "MusicBrainz artists", 0, 2) in seen
    assert (2, 3, "MusicBrainz artists", 2, 2) in seen
    assert seen[-1] == (3, 3, "Saving", 0, None)


def test_cancel_stops_between_artists(db: Database) -> None:
    _mb_setup(db, 5)
    calls: list[str] = []

    def mb(mbid: str, s: Any, e: Any) -> list[dict[str, Any]]:
        calls.append(mbid)
        return []

    result = cr.run_concert_refresh(
        db, today=TODAY, fetchers=_fetchers(mb=mb), should_stop=lambda: len(calls) >= 2
    )
    assert len(calls) == 2
    assert result.stored == 0 and "Cancelled" in result.message


def test_manual_run_is_cancellable_while_running(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from trackseerr import task_manager

    _mb_setup(db, 3)
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def mb(mbid: str, s: Any, e: Any) -> list[dict[str, Any]]:
        calls.append(mbid)
        entered.set()
        assert release.wait(timeout=5)
        return [_ev("musicbrainz", "e1", "Show", [_perf("Artist0", "mb-0")])]

    monkeypatch.setattr(cr, "_default_fetchers", lambda: _fetchers(mb=mb))
    assert cr.start_concert_refresh_async(db)
    assert entered.wait(timeout=5)
    assert task_manager.is_cancellable("concert_refresh")
    assert task_manager.request_cancel("concert_refresh")
    release.set()
    for _ in range(100):
        if not cr._running:
            break
        threading.Event().wait(0.05)
    assert not cr._running
    assert not task_manager.is_cancellable("concert_refresh")
    assert len(calls) == 1
    row = db.conn.execute("SELECT * FROM task_runs WHERE task_id = 'concert_refresh'").fetchone()
    assert row is not None and "cancel" in str(dict(row)).lower()
    assert db.conn.execute("SELECT COUNT(*) FROM concert_events").fetchone()[0] == 0


def test_title_venue_after_at_is_ignored(db: Database) -> None:
    _artist(db, "a1", "Common")
    _artist(db, "a2", "Joluca")
    idx = cr.build_artist_index(db)
    title = "TONY H + JOLUCA @ THE COMMON PRESENTED BY NIGHT VISION"
    assert [m[0] for m in cr.match_event(_ev("showpass", "1", title, []), idx)] == ["a2"]
    idx2 = cr.build_artist_index(db)
    assert cr.match_event(_ev("showpass", "2", "TONY H @ THE COMMON", []), idx2) == []


def test_title_partial_name_not_matched(db: Database) -> None:
    _artist(db, "a1", "Campbell")
    idx = cr.build_artist_index(db)
    title = "Daniel James MacFayden w. Kieran Campbell @ The Aviary!"
    assert cr.match_event(_ev("showpass", "1", title, []), idx) == []


def test_title_acts_split() -> None:
    assert cr.title_acts("Revera w. Sakes, Aviator, Live A Life & Pioneers @ The Aviary!") == [
        "Revera", "Sakes", "Aviator", "Live A Life", "Pioneers",
    ]
    assert cr.title_acts("TONY H + JOLUCA @ THE COMMON PRESENTED BY NIGHT VISION") == ["TONY H", "JOLUCA"]
    assert cr.title_acts("Hedex - Nu Era Tour - Calgary") == ["Hedex", "Nu Era Tour", "Calgary"]


def test_hedex_still_matches(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _artist(db, "a2", "Sakes!")
    _artist(db, "a3", "Pioneers")
    _artist(db, "a4", "Aviator")
    idx = cr.build_artist_index(db)
    assert [m[0] for m in cr.match_event(_ev("showpass", "1", "Hedex - Nu Era Tour - Calgary", []), idx)] == ["a1"]
    got = cr.match_event(_ev("showpass", "2", "Revera w. Sakes!, Aviator, Live A Life & Pioneers @ The Aviary!", []), idx)
    assert sorted(m[0] for m in got) == ["a2", "a3", "a4"]


def test_stale_provider_rows_removed_after_successful_run(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    first = [_ev("showpass", "s1", "Hedex", [_perf("Hedex")]), _ev("showpass", "s2", "Hedex", [_perf("Hedex")], date_="2027-02-01")]
    cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=lambda *a, **k: first))
    assert len(db.list_concert_events_for_artist("a1", "2026-12-11")) == 2
    second = [first[0]]
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=lambda *a, **k: second))
    assert result.pruned == 1
    assert [r["id"] for r in db.list_concert_events_for_artist("a1", "2026-12-11")] == ["showpass:s1"]


def test_errored_provider_rows_kept(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    first = [_ev("showpass", "s1", "Hedex", [_perf("Hedex")])]
    cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=lambda *a, **k: first))

    def boom(*a: Any, **k: Any) -> list[dict[str, Any]]:
        raise ConcertProviderError("down")

    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=boom))
    assert result.pruned == 0
    assert len(db.list_concert_events_for_artist("a1", "2026-12-11")) == 1


def test_same_provider_duplicates_merged(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    evs = [
        _ev("showpass", "s1", "Hedex", [_perf("Hedex")], ticket_url=None),
        _ev("showpass", "s2", "Hedex", [_perf("Hedex")]),
    ]
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=lambda *a, **k: evs))
    assert result.stored == 1
    assert [r["id"] for r in db.list_concert_events_for_artist("a1", "2026-12-11")] == ["showpass:s2"]


def test_title_bullet_separator(db: Database) -> None:
    _artist(db, "a1", "Tony Romera")
    idx = cr.build_artist_index(db)
    assert cr.title_acts("TONY ROMERA • SAT JANUARY 30")[0] == "TONY ROMERA"
    assert [m[0] for m in cr.match_event(_ev("showpass", "1", "TONY ROMERA • SAT JANUARY 30", []), idx)] == ["a1"]
    assert cr.title_acts("A · B") == ["A", "B"]


def test_saved_show_survives_stale_prune(db: Database) -> None:
    _artist(db, "a1", "Hedex")
    _loc(db)
    first = [_ev("showpass", "s1", "Hedex", [_perf("Hedex")]), _ev("showpass", "s2", "Hedex", [_perf("Hedex")], date_="2027-02-01")]
    cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=lambda *a, **k: first))
    db.upsert_user("u1", "alice", "a@example.com")
    assert db.save_concert_show("u1", "showpass:s2") is True
    result = cr.run_concert_refresh(db, today=TODAY, fetchers=_fetchers(sp=lambda *a, **k: [first[0]]))
    assert result.pruned == 0
    assert len(db.list_concert_events_for_artist("a1", "2026-12-11")) == 2
