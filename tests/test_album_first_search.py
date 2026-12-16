"""Album-first search: a fully missing monitored album is searched as one album before its songs."""

from unittest.mock import MagicMock, patch

import pytest

from trackseerr.acquisition_coordinator import _set_soulseek_offline, acquisition_coordinator
from trackseerr.backlog_worker import ALBUM_FIRST_TRIES, WantedBacklogWorker
from trackseerr.models import ActiveDownload, DownloadStatus
from trackseerr.storage import Database


@pytest.fixture
def db():
    d = Database(":memory:")
    d.create_indexer(
        {"id": "idx-1", "name": "Prowlarr", "indexer_type": "torznab", "host_url": "http://127.0.0.1:9696/1", "api_key": "k", "enabled": True}
    )
    d.create_download_client(
        {"id": "c-1", "name": "qBit", "driver_type": "qbittorrent", "host_url": "http://127.0.0.1:8080", "enabled": True}
    )
    _set_soulseek_offline(False)
    yield d
    d.close()


@pytest.fixture
def worker():
    w = WantedBacklogWorker()
    w.pace_delay = 0.0
    return w


def _seed_album(db, album_id="alb-1", tracks=3, owned=(), artist_id="art-1", title="Big Album", monitored=True):
    db.upsert_library_artist({"id": artist_id, "name": "Some Artist", "monitored": True})
    db.upsert_library_album({"id": album_id, "artist_id": artist_id, "title": title, "monitored": monitored})
    ids = []
    for n in range(1, tracks + 1):
        tid = f"{album_id}-t{n}"
        db.upsert_library_track(
            {"id": tid, "album_id": album_id, "artist_id": artist_id, "title": f"{album_id} Song {n}", "track_number": n, "monitored": True}
        )
        if n in owned:
            db.upsert_library_file({"track_id": tid, "file_path": f"/m/{tid}.flac", "cutoff_met": True})
        ids.append(tid)
    return ids


def _record_album_searches(db, album_id, count, error=None):
    """``count`` separate album searches (each an hour apart, so each is its own attempt)."""
    for i in range(count):
        db.record_search(
            source_name="slskd", source_type="slskd", query_artist="Some Artist", query_title="Big Album", rung=1,
            album_id=album_id, error=error,
        )
        db.conn.execute(
            "UPDATE search_log SET created_at = datetime('now', ?) WHERE id = last_insert_rowid()", (f"-{(i + 1) * 60} minutes",)
        )
    db.conn.commit()


def _grab(success=True):
    return MagicMock(return_value={"success": success})


def _calls(mock):
    return [(c.kwargs["item_type"], c.kwargs["title"]) for c in mock.call_args_list]


def test_fully_missing_album_searches_album_once_and_skips_tracks_on_grab(db, worker):
    _seed_album(db)
    grab = _grab(True)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        stats = worker._sweep(db)
    assert _calls(grab) == [("album", "Big Album")]
    kw = grab.call_args.kwargs
    assert kw["album_id"] == "alb-1" and kw["album"] == "Big Album" and kw["track_id"] is None
    assert stats["items_grabbed"] == 1
    # the album's songs are stamped searched so Wanted shows them as searched
    rows = db.conn.execute("SELECT last_searched_at FROM library_tracks WHERE album_id = 'alb-1'").fetchall()
    assert all(r[0] is not None for r in rows)


def test_album_search_without_grab_holds_tracks_until_tries_reached(db, worker):
    _seed_album(db)
    _record_album_searches(db, "alb-1", ALBUM_FIRST_TRIES - 1)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert _calls(grab) == [("album", "Big Album")]


def test_album_after_two_failed_album_searches_falls_back_to_tracks(db, worker):
    _seed_album(db)
    _record_album_searches(db, "alb-1", ALBUM_FIRST_TRIES)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    calls = _calls(grab)
    assert calls[0] == ("album", "Big Album")
    assert sorted(t for k, t in calls[1:]) == ["alb-1 Song 1", "alb-1 Song 2", "alb-1 Song 3"]
    assert all(k == "track" for k, _ in calls[1:])


def test_fallback_skips_tracks_when_album_grab_succeeds(db, worker):
    _seed_album(db)
    _record_album_searches(db, "alb-1", ALBUM_FIRST_TRIES)
    grab = _grab(True)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert _calls(grab) == [("album", "Big Album")]


def test_partly_owned_album_still_searches_song_by_song(db, worker):
    _seed_album(db, tracks=3, owned=(1,))
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert {k for k, _ in _calls(grab)} == {"track"}
    assert len(grab.call_args_list) == 2


def test_single_track_album_is_not_album_first(db, worker):
    _seed_album(db, tracks=1)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert _calls(grab) == [("track", "alb-1 Song 1")]


def test_upgrades_requests_and_playlist_missing_untouched(db, worker):
    _seed_album(db)
    track_item = ("A", "Song", "Big Album", "track", None, None, None, None, "t1", "alb-1")
    request_item = ("A", "Song", "Big Album", "track", "req-1", None, None, None, None, "alb-1")
    missing_item = ("A", "Song", "Big Album", "track", None, 7, None, None, None, "alb-1")
    upgrade_item = ("A", "Song", "Big Album", "track", None, None, None, 5, "t2", "alb-1")
    items = [request_item, missing_item, upgrade_item]
    out, only = worker._album_first(db, items)
    assert out == items and only == set()
    out, only = worker._album_first(db, [track_item])
    assert out[0][3] == "album" and out[1] == track_item and only == {"alb-1"}


def test_tracks_skipped_while_album_download_active(db, worker):
    _seed_album(db)
    db.create_download_client(
        {"id": "c-2", "name": "slskd", "driver_type": "slskd", "host_url": "http://127.0.0.1:5030", "enabled": True}
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1", client_id="c-2", download_hash="h", title="Big Album", artist="Some Artist",
            item_type="album", status=DownloadStatus.DOWNLOADING, album_id="alb-1",
        )
    )
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        items = worker._collect_sweep_items(db)
        assert items == []
        worker._sweep(db)
    assert grab.call_count == 0


def test_excluded_or_backed_off_album_item_is_skipped(db, worker):
    _seed_album(db, album_id="alb-ex", artist_id="art-ex", title="Excluded Album")
    _seed_album(db, album_id="alb-bo", artist_id="art-bo", title="Backed Off Album")
    db.add_exclusion("album", "Some Artist", "Excluded Album")
    for _ in range(15):
        db.record_search(source_name="slskd", source_type="slskd", query_artist="Some Artist", query_title="x", rung=1, album_id="alb-bo")
    db.conn.execute("UPDATE search_log SET created_at = datetime('now', '-2 hours') WHERE album_id = 'alb-bo'")
    for _ in range(15):
        db.record_search(source_name="slskd", source_type="slskd", query_artist="Some Artist", query_title="x", rung=1, album_id="alb-bo")
    db.conn.execute(
        "UPDATE search_log SET created_at = datetime('now', '-1 hour') WHERE album_id = 'alb-bo' AND created_at > datetime('now', '-10 minutes')"
    )
    db.conn.commit()
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        stats = worker._sweep(db)
    assert stats["items_excluded"] >= 1
    assert ("album", "Excluded Album") not in _calls(grab)
    assert ("album", "Backed Off Album") not in _calls(grab)
    assert stats["items_backed_off"] >= 1


def _wanted_targets(db, album_id, track_ids):
    return [
        {
            "artist": "Some Artist", "title": f"{album_id} Song {i}", "album": "Big Album",
            "track_id": tid, "album_id": album_id, "quality_profile_id": None,
        }
        for i, tid in enumerate(track_ids, 1)
    ]


def _run_wanted(worker, db, targets):
    queued = worker.search_wanted_tracks(db, targets)
    if worker.last_search_thread:
        worker.last_search_thread.join(timeout=5.0)
    return queued


def test_wanted_search_selected_full_album_searches_album_first(db, worker):
    ids = _seed_album(db)
    grab = _grab(True)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        queued = _run_wanted(worker, db, _wanted_targets(db, "alb-1", ids))
    assert queued == 3
    assert _calls(grab) == [("album", "Big Album")]
    assert grab.call_args.kwargs["album_id"] == "alb-1"
    assert grab.call_args.kwargs["trigger"].label == "Wanted search"


def test_wanted_search_selected_partial_selection_stays_per_track(db, worker):
    ids = _seed_album(db)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        _run_wanted(worker, db, _wanted_targets(db, "alb-1", ids[:2]))
    assert _calls(grab) == [("track", "alb-1 Song 1"), ("track", "alb-1 Song 2")]


def test_wanted_search_album_no_grab_falls_back_to_tracks(db, worker):
    ids = _seed_album(db)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        _run_wanted(worker, db, _wanted_targets(db, "alb-1", ids))
    calls = _calls(grab)
    assert calls[0] == ("album", "Big Album")
    assert [k for k, _ in calls[1:]] == ["track"] * 3


def test_one_album_search_across_two_sources_counts_once(db, worker):
    _seed_album(db)
    for src in ("slskd", "Prowlarr"):
        db.record_search(source_name=src, source_type="slskd", query_artist="Some Artist", query_title="Big Album", rung=1, album_id="alb-1")
    assert db.album_search_attempts(["alb-1"])["alb-1"][0] == 1
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert _calls(grab) == [("album", "Big Album")]


def test_errored_album_searches_count_toward_fallback(db, worker):
    _seed_album(db)
    _record_album_searches(db, "alb-1", ALBUM_FIRST_TRIES, error="timeout")
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    calls = _calls(grab)
    assert calls[0] == ("album", "Big Album")
    assert len(calls) == 4 and {k for k, _ in calls[1:]} == {"track"}


def test_album_held_more_than_three_days_falls_back(db, worker):
    _seed_album(db)
    _record_album_searches(db, "alb-1", 1)
    db.conn.execute("UPDATE search_log SET created_at = datetime('now', '-4 days') WHERE album_id = 'alb-1'")
    db.conn.commit()
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert len(_calls(grab)) == 4


def test_album_search_attempts_clusters_by_thirty_minute_gaps(db):
    from datetime import datetime, timedelta, timezone

    base = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=10)

    def add(album_id, when, track_id=None, rung=1, error=None):
        db.record_search(
            source_name="s", source_type="slskd", query_artist="a", query_title="t", rung=rung,
            album_id=album_id, track_id=track_id, error=error,
        )
        db.conn.execute(
            "UPDATE search_log SET created_at = ? WHERE id = last_insert_rowid()", (when.strftime("%Y-%m-%d %H:%M:%S"),)
        )

    add("a1", base)
    add("a1", base + timedelta(minutes=29), error="boom")  # within 30 min of the previous row: same attempt
    add("a1", base + timedelta(minutes=58))  # 29 min after the previous row: still the same attempt (chained)
    add("a1", base + timedelta(minutes=89))  # 31 min gap: new attempt
    add("a1", base + timedelta(hours=5), track_id="t1")  # a song search is not an album attempt
    add("a1", base + timedelta(hours=5), rung=2)
    add("a1", base - timedelta(days=20))  # outside the window
    add("a2", base)
    db.conn.commit()
    res = db.album_search_attempts(["a1", "a2", "none"])
    assert set(res) == {"a1", "a2"}
    assert res["a1"] == (2, base.strftime("%Y-%m-%d %H:%M:%S"))
    assert res["a2"][0] == 1


# ------------------------------------------------------------------------------- delay holds


def _park(db, key, **ids):
    db.upsert_pending_release(
        {"item_key": key, "added_at": "2026-01-01T12:00:00Z", "release_at": "2026-01-01T13:00:00Z", "title": "t", **ids}
    )


def test_parked_album_release_survives_song_search(db):
    from trackseerr import delay_gate

    _park(db, "album:alb-1", album_id="alb-1", request_id="req-1")
    _park(db, "track:alb-1-t1", album_id="alb-1", track_id="alb-1-t1")
    assert [r["item_key"] for r in db.find_pending_releases(None, "alb-1", "alb-1-t1")] == ["track:alb-1-t1"]
    assert [r["item_key"] for r in db.find_pending_releases(None, "alb-1", None)] == ["album:alb-1"]
    assert [r["item_key"] for r in db.find_pending_releases("req-1", None, None)] == ["album:alb-1"]
    # a song and its album no longer share a parked-row key
    assert delay_gate.item_key(None, "alb-1", "alb-1-t1", "a", "t", "al") == "track:alb-1-t1"
    assert delay_gate.item_key(None, "alb-1", None, "a", "t", "al") == "album:alb-1"


def test_song_grab_does_not_clear_album_hold(db):
    _park(db, "album:alb-1", album_id="alb-1", request_id="req-1")
    _park(db, "track:alb-1-t1", album_id="alb-1", track_id="alb-1-t1")
    assert db.clear_pending_for_item(None, "alb-1", "alb-1-t1") == 1
    assert [r["item_key"] for r in db.list_pending_releases()] == ["album:alb-1"]


def test_album_search_does_not_delete_song_holds(db):
    _park(db, "album:alb-1", album_id="alb-1", request_id="req-1")
    _park(db, "track:alb-1-t1", album_id="alb-1", track_id="alb-1-t1")
    assert db.clear_pending_for_item(None, "alb-1", None) == 1
    assert [r["item_key"] for r in db.list_pending_releases()] == ["track:alb-1-t1"]
    # an album request clears its own album-level row by request id
    _park(db, "album:alb-2", album_id="alb-2", request_id="req-2")
    assert db.clear_pending_for_item("req-2", "alb-2", None) == 1


# ------------------------------------------------------------------------------- active downloads


def _download(db, album_id, track_id=None, status=DownloadStatus.DOWNLOADING, dl_id="dl-1"):
    db.create_download_client(
        {"id": "c-2", "name": "slskd", "driver_type": "slskd", "host_url": "http://127.0.0.1:5030", "enabled": True}
    ) if not db.get_download_client("c-2") else None
    db.create_active_download(
        ActiveDownload(
            id=dl_id, client_id="c-2", download_hash="h", title="Big Album", artist="Some Artist",
            item_type="album" if not track_id else "track", status=status, album_id=album_id, track_id=track_id,
        )
    )


def test_no_album_first_while_a_song_of_it_is_downloading(db, worker):
    ids = _seed_album(db)
    _download(db, "alb-1", track_id=ids[0])
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    calls = _calls(grab)
    assert ("album", "Big Album") not in calls
    assert {k for k, _ in calls} == {"track"}


def test_manual_search_selected_skips_album_with_active_download(db, worker):
    ids = _seed_album(db)
    _download(db, "alb-1", track_id=ids[0])
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        _run_wanted(worker, db, _wanted_targets(db, "alb-1", ids))
    assert {k for k, _ in _calls(grab)} == {"track"}


def test_warned_album_download_with_nothing_placed_does_not_block_songs(db, worker):
    _seed_album(db)
    _download(db, "alb-1", status=DownloadStatus.WARNING)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        items = worker._collect_sweep_items(db)
        assert len([i for i in items if i[3] == "track"]) == 3  # songs are not blocked
        worker._sweep(db)
    calls = _calls(grab)
    assert ("album", "Big Album") not in calls  # the same release is not grabbed again
    assert len(calls) == 3


def test_warned_album_download_with_placed_files_still_blocks_songs(db, worker):
    _seed_album(db)
    _download(db, "alb-1", status=DownloadStatus.WARNING)
    db.add_download_placed_files("dl-1", ["/m/x.flac"], "copy")
    items = worker._collect_sweep_items(db)
    assert [i for i in items if i[3] == "track"] == []


# ------------------------------------------------------------------------------- stuck states


def test_attempts_lookup_failure_falls_back_to_songs(db, worker):
    import sqlite3

    _seed_album(db)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab), patch.object(
        type(db), "album_search_attempts", side_effect=sqlite3.OperationalError("boom")
    ):
        worker._sweep(db)
    calls = _calls(grab)
    assert calls[0] == ("album", "Big Album") and len(calls) == 4


def test_album_search_error_searches_songs_same_pass(db, worker):
    _seed_album(db)

    def fake(**kw):
        if kw["item_type"] == "album":
            raise RuntimeError("indexer down")
        return {"success": False}

    grab = MagicMock(side_effect=fake)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        stats = worker._sweep(db)
    calls = _calls(grab)
    assert calls[0] == ("album", "Big Album") and len(calls) == 4
    assert stats["errors"] == 1


def test_album_item_uses_album_artist_and_profile_for_various_artists(db, worker):
    db.upsert_library_artist({"id": "art-va", "name": "Various Artists", "monitored": True})
    db.upsert_library_artist({"id": "art-x", "name": "Guest Singer", "monitored": True})
    db.upsert_library_album({"id": "alb-va", "artist_id": "art-va", "title": "Now Hits", "monitored": True})
    for n in (1, 2):
        db.upsert_library_track(
            {"id": f"va-t{n}", "album_id": "alb-va", "artist_id": "art-x", "title": f"Hit {n}", "track_number": n, "monitored": True}
        )
    info = db.fully_missing_album_ids(["alb-va"])["alb-va"]
    assert info["artist"] == "Various Artists" and info["album_title"] == "Now Hits"
    grab = _grab(True)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert grab.call_count == 1
    assert grab.call_args.kwargs["artist"] == "Various Artists"
    assert grab.call_args.kwargs["title"] == "Now Hits"


def test_stamp_failure_does_not_turn_grab_into_not_handled(db, worker):
    import sqlite3

    _seed_album(db)
    grab = _grab(True)
    with patch.object(acquisition_coordinator, "search_and_grab", grab), patch.object(
        type(db), "mark_album_tracks_searched", side_effect=sqlite3.OperationalError("locked")
    ):
        stats = worker._sweep(db)
    assert _calls(grab) == [("album", "Big Album")]  # songs still skipped
    assert stats["items_grabbed"] == 1 and stats["errors"] == 0


def test_wanted_album_handled_stamps_tracks_searched(db, worker):
    ids = _seed_album(db)
    db.conn.execute("UPDATE library_tracks SET last_searched_at = NULL")
    db.conn.commit()
    grab = _grab(True)
    with patch.object(acquisition_coordinator, "search_and_grab", grab), patch.object(type(db), "mark_tracks_searched", return_value=0):
        _run_wanted(worker, db, _wanted_targets(db, "alb-1", ids))
    rows = db.conn.execute("SELECT last_searched_at FROM library_tracks WHERE album_id = 'alb-1'").fetchall()
    assert all(r[0] is not None for r in rows)


# ------------------------------------------------------------------------------- gaps: held songs vs album download

_TS = {"added_at": "2026-01-01T12:00:00Z", "release_at": "2026-01-01T13:00:00Z", "title": "t"}


def test_album_grab_clears_held_song_releases_of_that_album(db):
    from tests.test_pending_hardening import cand, grab

    db.create_download_client(
        {"id": "c-qbit", "name": "qBit", "driver_type": "qbittorrent", "host_url": "http://q:8080", "enabled": True}
    )
    _seed_album(db)
    _park(db, "track:alb-1-t1", album_id="alb-1", track_id="alb-1-t1")
    _park(db, "track:alb-2-t1", album_id="alb-2", track_id="alb-2-t1")
    res, _ = grab(db, [cand()], album_id="alb-1")
    assert res["success"] is True
    assert [r["item_key"] for r in db.list_pending_releases()] == ["track:alb-2-t1"]


def test_album_grab_keeps_request_song_holds(db):
    _park(db, "track:a", album_id="alb-1", track_id="alb-1-t1", request_id="req-1")
    _park(db, "track:b", album_id="alb-1", track_id="alb-1-t2")
    _park(db, "album:alb-1", album_id="alb-1")
    assert db.clear_track_pending_for_album("alb-1") == 1
    assert sorted(r["item_key"] for r in db.list_pending_releases()) == ["album:alb-1", "track:a"]


def test_held_song_release_dropped_while_album_downloads(db):
    from datetime import datetime, timezone

    from trackseerr import pending_worker

    _seed_album(db)
    _park(db, "track:alb-1-t1", album_id="alb-1", track_id="alb-1-t1")
    row = db.find_pending_releases(None, "alb-1", "alb-1-t1")[0]
    now = datetime(2026, 1, 1, 12, 30, tzinfo=timezone.utc)
    assert pending_worker.stale_reason(db, row, now) is None
    _download(db, "alb-1")
    assert pending_worker.stale_reason(db, row, now) == "its album is downloading as one release"


def test_pin_skipped_while_its_album_downloads_as_one_release(db):
    from tests.test_reaudit_fix_pinned import _pin, _run_retry, _seed_slskd_client, _seed_track

    _seed_slskd_client(db)
    _seed_track(db, track_id="trk-1", album_id="alb-1", title="Track One")
    _pin(db, release_id="alice::Music%2FTrack%20One.flac", track_id="trk-1", album_id="alb-1", title="Track One")
    db.create_active_download(
        ActiveDownload(
            id="dl-alb", client_id="cl-slskd", download_hash="hh", title="Rare Album", artist="Rare Artist",
            item_type="album", status=DownloadStatus.DOWNLOADING, album_id="alb-1",
        )
    )
    counts, _drv, grab_mock = _run_retry(db)
    grab_mock.assert_not_called()
    assert counts["grabbed"] == 0 and counts["tried"] == 0


def test_failed_album_research_does_not_fan_out_to_songs(db, worker):
    from trackseerr.acquisition_worker import _research_after_failure
    from trackseerr.backlog_worker import backlog_worker

    _seed_album(db)
    backlog_worker.pace_delay = 0.0
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        _research_after_failure(db, {"id": "dl-x", "album_id": "alb-1"}, "failed")
        if backlog_worker.last_search_thread:
            backlog_worker.last_search_thread.join(timeout=5.0)
    assert _calls(grab) == [("album", "Big Album")]  # the sweep's tries/age rule decides about the songs


def test_manual_wanted_album_search_still_falls_back_to_songs(db, worker):
    ids = _seed_album(db)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        _run_wanted(worker, db, _wanted_targets(db, "alb-1", ids))
    assert len(_calls(grab)) == 4


def test_album_served_window_does_not_skip_song_delay(db):
    db.mark_delay_window_served("album:alb-1", "torrent", "2026-01-01T12:00:00Z", album_id="alb-1")
    since = "2025-12-31T00:00:00Z"
    assert db.delay_window_served_since("torrent", since, "track:alb-1-t1", "alb-1", "alb-1-t1") is None
    assert db.delay_window_served_since("torrent", since, "album:alb-1", "alb-1", None) is not None


def test_song_served_window_does_not_skip_album_delay(db):
    db.mark_delay_window_served("track:alb-1-t1", "torrent", "2026-01-01T12:00:00Z", album_id="alb-1", track_id="alb-1-t1")
    since = "2025-12-31T00:00:00Z"
    assert db.delay_window_served_since("torrent", since, "album:alb-1", "alb-1", None) is None
    assert db.delay_window_served_since("torrent", since, "track:alb-1-t1", "alb-1", "alb-1-t1") is not None
    db.mark_delay_window_served("req:r1", "torrent", "2026-01-01T12:00:00Z", request_id="r1")
    assert db.delay_window_served_since("torrent", since, "x", None, None, "r1") is not None


def test_bug4_failed_album_research_ignores_recent_stamp_and_skips_unmonitored(db, worker):
    from trackseerr.acquisition_worker import _research_after_failure
    from trackseerr.backlog_worker import _stamp_album_searched, backlog_worker

    _seed_album(db, tracks=3)
    db.set_track_monitored("alb-1-t3", False)
    _stamp_album_searched(db, "alb-1")
    backlog_worker.pace_delay = 0.0
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        _research_after_failure(db, {"id": "dl-x", "album_id": "alb-1"}, "failed")
        if backlog_worker.last_search_thread:
            backlog_worker.last_search_thread.join(timeout=5.0)
    assert _calls(grab) == [("album", "Big Album")]

    # A failed download on an unmonitored track does not queue a re-search.
    grab.reset_mock()
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        _research_after_failure(db, {"id": "dl-unmon", "track_id": "alb-1-t3", "album_id": "alb-1"}, "failed")
        if backlog_worker.last_search_thread:
            backlog_worker.last_search_thread.join(timeout=5.0)
    assert grab.call_count == 0


def test_inconsistency2_album_only_not_throttled_by_raw_row_backoff(db, worker):
    _seed_album(db)
    # 10 rows in one attempt (< 30 min gap) -> still in album_only (1 attempt < ALBUM_FIRST_TRIES)
    for i in range(10):
        db.record_search(
            source_name=f"idx-{i}", source_type="torznab", query_artist="Some Artist",
            query_title="Big Album", rung=1, album_id="alb-1",
        )
    db.conn.execute("UPDATE search_log SET created_at = datetime('now', '-1 hour') WHERE album_id = 'alb-1'")
    db.conn.commit()
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        stats = worker._sweep(db)
    assert stats["items_backed_off"] == 0
    assert _calls(grab) == [("album", "Big Album")]


def test_inconsistency2_count_attempts_normalizes_naive_and_aware_timestamps():
    from trackseerr.search_log_store import _count_attempts

    assert _count_attempts([
        "2026-01-01 12:00:00",
        "2026-01-01T12:10:00Z",
        "2026-01-01 13:00:00",
    ]) == 2


def test_inconsistency4_missed_album_first_stamps_tracks_when_soulseek_online(db, worker):
    _seed_album(db)
    db.conn.execute("UPDATE library_tracks SET last_searched_at = NULL WHERE album_id = 'alb-1'")
    db.conn.commit()
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    rows = db.conn.execute("SELECT last_searched_at FROM library_tracks WHERE album_id = 'alb-1'").fetchall()
    assert all(r[0] is not None for r in rows)

    # When Soulseek goes offline during the sweep, tracks are not stamped searched.
    db.conn.execute("UPDATE library_tracks SET last_searched_at = NULL WHERE album_id = 'alb-1'")
    db.conn.commit()

    def _offline_grab(**_kwargs):
        _set_soulseek_offline(True)
        return {"success": False}

    with patch.object(acquisition_coordinator, "search_and_grab", side_effect=_offline_grab):
        worker._sweep(db)
    rows_offline = db.conn.execute("SELECT last_searched_at FROM library_tracks WHERE album_id = 'alb-1'").fetchall()
    assert all(r[0] is None for r in rows_offline)
    _set_soulseek_offline(False)
def test_inconsistency1_drop_previously_held_batches_into_single_query(db):
    from trackseerr.acquisition_coordinator import _drop_previously_held
    from trackseerr.models import AcquisitionSearchResult

    cands = [
        AcquisitionSearchResult(
            download_id=f"id-{i}",
            title=f"Artist - Track {i} [FLAC]",
            artist="Artist",
            item_type="track",
            source="torznab",
            protocol="torrent",
            extra={"info_hash": f"{i:040x}"},
        )
        for i in range(10)
    ]
    db.record_download_event("held", None, request_id="req-batch", release_title=cands[2].title)
    db.record_download_event("held", None, request_id="req-batch", info_hash=f"{7:040x}".upper())

    with patch.object(db, "release_held_for_request", side_effect=AssertionError("per-candidate query used")), \
         patch.object(db, "held_releases_for_request", wraps=db.held_releases_for_request) as batch_mock:
        kept = _drop_previously_held(db, "req-batch", cands)

    batch_mock.assert_called_once_with("req-batch")
    assert [c.download_id for c in kept] == [f"id-{i}" for i in range(10) if i not in (2, 7)]


def test_inconsistency1_album_search_attempts_uses_reader(db):
    _record_album_searches(db, "alb-1", 2)
    with patch.object(db, "reader", wraps=db.reader) as reader_spy:
        attempts = db.album_search_attempts(["alb-1"])
    reader_spy.assert_called_once()
    assert attempts["alb-1"][0] == 2


def test_album_request_and_album_first_search_the_album_once(db, worker):
    from trackseerr.models import MusicRequest, RequestStatus

    _seed_album(db)
    user = db.upsert_user("u-1", "alice", "alice@example.com", is_admin=False)
    db.create_request(
        MusicRequest(
            id="req-alb", user_id=user["id"], item_type="album", title="Big Album", artist="Some Artist",
            album="Big Album", status=RequestStatus.PROCESSING,
        )
    )
    db.set_request_catalog("req-alb", status="matched", album_id="alb-1")
    grab = _grab(True)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert [c for c in _calls(grab) if c[0] == "album"] == [("album", "Big Album")]
    assert not [c for c in _calls(grab) if c[0] == "track"]


def test_album_first_skips_placeholder_album(db, worker):
    _seed_album(db, album_id="alb-un", title="Unknown Album", tracks=2)
    grab = _grab(False)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    calls = _calls(grab)
    assert not [c for c in calls if c[0] == "album"]
    assert sorted(calls) == [("track", "alb-un Song 1"), ("track", "alb-un Song 2")]


def test_wanted_album_first_skips_placeholder_album(db, worker):
    ids = _seed_album(db, album_id="alb-un", title="Unknown Album")
    runnable = _wanted_targets(db, "alb-un", ids)
    assert worker._wanted_album_candidates(db, runnable) == {}
    ids2 = _seed_album(db, album_id="alb-gold", artist_id="art-2", title="Gold")
    assert list(worker._wanted_album_candidates(db, _wanted_targets(db, "alb-gold", ids2))) == ["alb-gold"]


def test_search_and_grab_refuses_placeholder_album(db):
    from trackseerr.item_history import GrabTrigger

    with patch.object(acquisition_coordinator, "_search_and_grab") as inner:
        result = acquisition_coordinator.search_and_grab(
            artist="Some Artist", title="Unknown Album", item_type="album", db=db,
            trigger=GrabTrigger(kind="wanted", label="Wanted search"),
        )
    assert inner.call_count == 0
    assert result["success"] is False


def test_real_album_still_searched_first(db, worker):
    _seed_album(db, album_id="alb-gold", title="Gold")
    grab = _grab(True)
    with patch.object(acquisition_coordinator, "search_and_grab", grab):
        worker._sweep(db)
    assert _calls(grab) == [("album", "Gold")]
