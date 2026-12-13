"""``POST /api/library/{entity}/{id}/reject-current``: blocklist the release behind the files and search again."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import library_manager as lm
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.backlog_worker import ReplacementSpec, backlog_worker
from tests.test_governance_and_issues import (  # noqa: F401  (fixtures)
    _auth_headers,
    seeded_users,
    test_config,
    test_db,
)


@pytest.fixture(autouse=True)
def _restore_search_thread():
    """The album replacement tests stub the worker thread; never leave the stub on the shared worker."""
    saved = backlog_worker.last_search_thread
    yield
    backlog_worker.last_search_thread = saved


@pytest.fixture
def client(test_db, test_config, seeded_users):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return TestClient(app)


@pytest.fixture
def hdr(test_db, test_config, seeded_users):
    return {name: _auth_headers(user, test_db, test_config) for name, user in seeded_users.items()}


def _add_file(db, track_id: str) -> None:
    db.upsert_library_file(
        {
            "id": f"f-{track_id}", "track_id": track_id, "file_path": f"/music/{track_id}.flac",
            "relative_path": f"{track_id}.flac", "codec": "flac", "quality_name": "FLAC", "size_bytes": 1000,
        }
    )


@pytest.fixture
def library(test_db):
    test_db.upsert_library_artist({"id": "ar-1", "name": "The Beatles"})
    test_db.upsert_library_album({"id": "alb-1", "artist_id": "ar-1", "title": "Abbey Road"})
    for n in (1, 2):
        test_db.upsert_library_track(
            {"id": f"trk-{n}", "album_id": "alb-1", "artist_id": "ar-1", "title": f"Song {n}", "track_number": n}
        )
        _add_file(test_db, f"trk-{n}")
    return "alb-1"


def _record_import(db) -> None:
    db.record_download_event(
        "imported", album_id="alb-1", release_title="Bad.Release.FLAC", info_hash="ABCDEF", indexer="ix",
        protocol="torrent", artist="The Beatles", album="Abbey Road",
    )


def _reject(client, headers, entity, entity_id):
    return client.post(f"/api/library/{entity}/{entity_id}/reject-current", headers=headers)


def test_reject_album_blocklists_source_and_queues_replacement(client, hdr, library, test_db):
    _record_import(test_db)
    with patch.object(backlog_worker, "queue_album_replacement", return_value={"queued": 1}) as queue:
        res = _reject(client, hdr["admin"], "album", "alb-1")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["blocklisted"] is True and body["release"] == "Bad.Release.FLAC" and body["queued"] == 1
    assert body["releases"] == ["Bad.Release.FLAC"]
    assert queue.call_args.args[1] == "alb-1"
    entry = test_db.find_blocklist_entry(release_title="Bad.Release.FLAC")
    assert entry["reason"] == "Rejected from the library"
    # The current files are untouched.
    assert test_db.list_library_files_for_track("trk-1")


def test_reject_track_scopes_to_one_track(client, hdr, library, test_db):
    _record_import(test_db)
    with patch.object(backlog_worker, "queue_wanted_search", return_value={"queued": 1}) as queue:
        res = _reject(client, hdr["admin"], "track", "trk-2")
    assert res.status_code == 200, res.text
    assert [t["track_id"] for t in queue.call_args.args[1]] == ["trk-2"]
    assert queue.call_args.kwargs["replacement"].issue_id is None


def test_reject_track_blocklists_the_tracks_own_release(client, hdr, library, test_db):
    test_db.record_download_event(
        "imported", track_id="trk-2", release_title="Release.B", info_hash="bbbb", artist="The Beatles"
    )
    test_db.record_download_event(
        "imported", album_id="alb-1", release_title="Release.A", info_hash="aaaa", artist="The Beatles"
    )
    with patch.object(backlog_worker, "queue_wanted_search", return_value={"queued": 1}):
        res = _reject(client, hdr["admin"], "track", "trk-2")
    assert res.status_code == 200, res.text
    assert res.json()["release"] == "Release.B"
    assert test_db.find_blocklist_entry(release_title="Release.B") is not None
    assert test_db.find_blocklist_entry(release_title="Release.A") is None


def test_reject_records_blocklisted_item_event(client, hdr, library, test_db):
    _record_import(test_db)
    with patch.object(backlog_worker, "queue_wanted_search", return_value={"queued": 1}):
        assert _reject(client, hdr["admin"], "track", "trk-1").status_code == 200
    events = [e for e in test_db.list_item_events("track", "trk-1", limit=10) if e["event"] == "blocklisted"]
    assert events, "no blocklisted event on the track's history"
    assert "Rejected from the library" in (events[0]["message"] + str(events[0]["details"]))


def test_reject_without_source_still_searches(client, hdr, library, test_db):
    with patch.object(backlog_worker, "queue_album_replacement", return_value={"queued": 1}) as queue:
        res = _reject(client, hdr["admin"], "album", "alb-1")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["blocklisted"] is False and body["release"] is None and body["queued"] == 1
    assert "could not be identified" in body["message"]
    assert queue.called
    assert test_db.list_blocklist() == []


def test_reject_no_files_409(client, hdr, test_db):
    test_db.upsert_library_artist({"id": "ar-1", "name": "A"})
    test_db.upsert_library_album({"id": "alb-9", "artist_id": "ar-1", "title": "Empty"})
    test_db.upsert_library_track(
        {"id": "trk-9", "album_id": "alb-9", "artist_id": "ar-1", "title": "S", "track_number": 1}
    )
    with patch.object(backlog_worker, "queue_wanted_search") as queue, patch.object(
        backlog_worker, "queue_album_replacement"
    ) as album_queue:
        assert _reject(client, hdr["admin"], "album", "alb-9").status_code == 409
        assert _reject(client, hdr["admin"], "track", "trk-9").status_code == 409
        assert _reject(client, hdr["admin"], "album", "missing").status_code == 404
    queue.assert_not_called()
    album_queue.assert_not_called()


def test_reject_lidarr_mode_409(client, hdr, library, test_db):
    lm.switch_mode(test_db, lm.MODE_LIDARR, source="test")
    with patch.object(backlog_worker, "queue_album_replacement") as queue:
        res = _reject(client, hdr["admin"], "album", "alb-1")
    assert res.status_code == 409 and "Lidarr" in res.json()["detail"]
    queue.assert_not_called()


def test_reject_requires_admin(client, hdr, library):
    assert _reject(client, hdr["alice"], "album", "alb-1").status_code == 403
    assert client.post("/api/library/album/alb-1/reject-current").status_code == 401


# --- album reject: every source, whole album first -----------------------------------------------------------


def _record_two_sources(db) -> None:
    db.record_download_event(
        "imported", track_id="trk-1", release_title="Release.A", info_hash="aaaa", artist="The Beatles"
    )
    db.record_download_event(
        "imported", track_id="trk-2", release_title="Release.B", info_hash="bbbb", artist="The Beatles"
    )
    db.record_download_event(
        "imported", track_id="trk-3", release_title="Release.B", info_hash="bbbb", artist="The Beatles"
    )


@pytest.fixture
def three_song_album(test_db, library):
    test_db.upsert_library_track(
        {"id": "trk-3", "album_id": "alb-1", "artist_id": "ar-1", "title": "Song 3", "track_number": 3}
    )
    _add_file(test_db, "trk-3")


def test_album_reject_blocklists_every_source_of_current_files(client, hdr, three_song_album, test_db):
    _record_two_sources(test_db)
    with patch.object(backlog_worker, "queue_album_replacement", return_value={"queued": 1}):
        res = _reject(client, hdr["admin"], "album", "alb-1")
    assert res.status_code == 200, res.text
    body = res.json()
    assert sorted(body["releases"]) == ["Release.A", "Release.B"]
    assert "Blocklisted 2 releases" in body["message"] and "whole album as one release" in body["message"]
    assert len(test_db.list_blocklist()) == 2


def test_album_reject_skips_already_blocklisted_source(client, hdr, three_song_album, test_db):
    _record_two_sources(test_db)
    test_db.add_to_blocklist(source_title="Release.A", info_hash="aaaa", reason="earlier")
    with patch.object(backlog_worker, "queue_album_replacement", return_value={"queued": 1}):
        res = _reject(client, hdr["admin"], "album", "alb-1")
    assert res.json()["releases"] == ["Release.B"]
    assert len(test_db.list_blocklist()) == 2


def _run_replacement(db, search_side_effect, targets_ret=None):
    """Runs the album replacement thread body synchronously with the search mocked."""
    from trackseerr.acquisition_coordinator import acquisition_coordinator

    with patch("trackseerr.backlog_worker._gate_search", return_value=None), patch.object(
        acquisition_coordinator, "search_and_grab", side_effect=search_side_effect
    ) as grab, patch.object(
        backlog_worker, "search_wanted_tracks", return_value=2
    ) as songs, patch("trackseerr.backlog_worker.threading.Thread") as thread_cls:
        res = backlog_worker.queue_album_replacement(db, "alb-1", "admin-1")
        assert thread_cls.call_args.kwargs["name"] == "WantedAlbumReplacementThread"
        target, args = thread_cls.call_args.kwargs["target"], thread_cls.call_args.kwargs["args"]
        target(*args)
    return res, grab, songs


def test_album_reject_searches_whole_album_first(test_db, library):
    res, grab, songs = _run_replacement(test_db, [{"success": True}])
    assert res["queued"] == 1
    assert grab.call_count == 1
    kwargs = grab.call_args.kwargs
    assert kwargs["item_type"] == "album" and kwargs["bypass_delay"] is True and kwargs["album_id"] == "alb-1"
    assert kwargs["artist"] == "The Beatles" and kwargs["title"] == "Abbey Road"
    assert kwargs["trigger"].label == "Rejected release replacement"
    songs.assert_not_called()


def test_album_reject_falls_back_to_songs_when_no_album_found(test_db, library):
    _res, grab, songs = _run_replacement(test_db, [{"success": False}])
    assert grab.call_count == 1
    assert songs.call_count == 1
    assert sorted(t["track_id"] for t in songs.call_args.args[1]) == ["trk-1", "trk-2"]
    spec = songs.call_args.kwargs["replacement"]
    assert spec.issue_id is None and spec.require_better is False


def test_album_reject_falls_back_to_songs_when_album_search_raises(test_db, library):
    _res, _grab, songs = _run_replacement(test_db, RuntimeError("indexer down"))
    assert songs.call_count == 1


def test_album_reject_while_album_downloading_queues_nothing(test_db, library):
    from trackseerr.acquisition_coordinator import acquisition_coordinator

    with patch("trackseerr.backlog_worker._active_album_ids_any", return_value={"alb-1"}), patch.object(
        acquisition_coordinator, "search_and_grab"
    ) as grab, patch.object(backlog_worker, "search_wanted_tracks") as songs, patch(
        "trackseerr.backlog_worker._gate_search", return_value=None
    ):
        res = backlog_worker.queue_album_replacement(test_db, "alb-1", "admin-1")
    assert res == {"queued": 0, "message": "This album is already downloading."}
    grab.assert_not_called()
    songs.assert_not_called()


def test_track_reject_unchanged(client, hdr, library, test_db):
    _record_import(test_db)
    with patch.object(backlog_worker, "queue_wanted_search", return_value={"queued": 1}) as songs, patch.object(
        backlog_worker, "queue_album_replacement"
    ) as album:
        res = _reject(client, hdr["admin"], "track", "trk-1")
    assert res.status_code == 200, res.text
    assert len(test_db.list_blocklist()) == 1
    assert [t["track_id"] for t in songs.call_args.args[1]] == ["trk-1"]
    album.assert_not_called()


def test_bug9_queue_album_replacement_respects_lock_runs_inline_and_skips_unmonitored_fileless(test_db, library):
    import threading
    from trackseerr.acquisition_coordinator import acquisition_coordinator

    # Add trk-3 (unmonitored, has file) and trk-4 (unmonitored, no file)
    test_db.upsert_library_track(
        {"id": "trk-3", "album_id": "alb-1", "artist_id": "ar-1", "title": "Song 3", "track_number": 3, "monitored": False}
    )
    _add_file(test_db, "trk-3")
    test_db.upsert_library_track(
        {"id": "trk-4", "album_id": "alb-1", "artist_id": "ar-1", "title": "Song 4", "track_number": 4, "monitored": False}
    )

    # While a search batch is running, queue_album_replacement refuses to queue another.
    gate = threading.Event()
    blocker = threading.Thread(target=gate.wait, daemon=True)
    blocker.start()
    backlog_worker.last_search_thread = blocker
    try:
        busy = backlog_worker.queue_album_replacement(test_db, "alb-1", "admin-1")
        assert busy == {"queued": 0, "message": "A search batch is already running"}
    finally:
        gate.set()
        blocker.join(timeout=2.0)

    # Otherwise, album fallback runs inline on WantedAlbumReplacementThread and skips trk-4.
    saved_pace = backlog_worker.pace_delay
    backlog_worker.pace_delay = 0.0
    calls: list[tuple[str, str | None, str]] = []

    def fake_grab(**kwargs):
        calls.append((kwargs["item_type"], kwargs.get("track_id"), kwargs["title"]))
        return {"success": False}

    try:
        with patch("trackseerr.backlog_worker._gate_search", return_value=None), patch.object(
            acquisition_coordinator, "search_and_grab", side_effect=fake_grab
        ):
            res = backlog_worker.queue_album_replacement(test_db, "alb-1", "admin-1")
            assert res["queued"] == 1
            thread = backlog_worker.last_search_thread
            assert thread is not None and thread.name == "WantedAlbumReplacementThread"
            thread.join(timeout=5.0)
            assert backlog_worker.last_search_thread is thread
    finally:
        backlog_worker.pace_delay = saved_pace

    assert calls == [
        ("album", None, "Abbey Road"),
        ("track", "trk-1", "Song 1"),
        ("track", "trk-2", "Song 2"),
        ("track", "trk-3", "Song 3"),
    ]


def test_bug14_album_reject_skips_discarded_and_superseded_imports(client, hdr, three_song_album, test_db):
    # Older song-by-song imports
    test_db.record_download_event(
        "imported", track_id="trk-1", release_title="Release.Old1", info_hash="1111", artist="The Beatles"
    )
    test_db.record_download_event(
        "imported", track_id="trk-2", release_title="Release.Old2", info_hash="2222", artist="The Beatles"
    )
    # Newer whole-album import supersedes the older song imports
    test_db.record_download_event(
        "imported", album_id="alb-1", release_title="Release.Current", info_hash="3333", artist="The Beatles"
    )
    # Discarded duplicate import must never be treated as a source of current files
    test_db.record_download_event(
        "imported",
        track_id="trk-1",
        release_title="Release.Discarded",
        info_hash="4444",
        artist="The Beatles",
        message="Not better than the file you already have — discarded",
    )

    orig = test_db.list_current_release_sources
    calls = 0

    def counting_sources(album_id, track_ids):
        nonlocal calls
        calls += 1
        return orig(album_id, track_ids)

    with patch.object(test_db, "list_current_release_sources", side_effect=counting_sources), patch.object(
        backlog_worker, "queue_album_replacement", return_value={"queued": 1}
    ):
        res = _reject(client, hdr["admin"], "album", "alb-1")
    assert res.status_code == 200, res.text
    assert calls == 1
    assert res.json()["releases"] == ["Release.Current"]
    assert test_db.find_blocklist_entry(release_title="Release.Old1") is None
    assert test_db.find_blocklist_entry(release_title="Release.Old2") is None
    assert test_db.find_blocklist_entry(release_title="Release.Discarded") is None

    # If every track on the album is later replaced after the album import, the old album import is dropped too.
    for n, h in ((1, "a1"), (2, "a2"), (3, "a3")):
        test_db.record_download_event(
            "imported", track_id=f"trk-{n}", release_title=f"Release.New{n}", info_hash=h, artist="The Beatles"
        )
    sources = orig("alb-1", ["trk-1", "trk-2", "trk-3"])
    assert sorted(s["release_title"] for s in sources) == ["Release.New1", "Release.New2", "Release.New3"]


def test_inconsistency3_blocklist_album_releases_attaches_album_event(library, test_db):
    from trackseerr.release_reject import blocklist_album_releases

    # Album title in history doesn't match library title and there is no download_id, so album_id must attach the event.
    test_db.record_download_event(
        "imported", album_id="alb-1", release_title="Mismatched.Album.FLAC", info_hash="mism", artist="Unknown", album="Other"
    )
    titles = blocklist_album_releases(test_db, "alb-1", ["trk-1", "trk-2"], "Rejected")
    assert titles == ["Mismatched.Album.FLAC"]
    events = [e for e in test_db.list_item_events("album", "alb-1", limit=10) if e["event"] == "blocklisted"]
    assert events and "Mismatched.Album.FLAC" in events[0]["message"]


def test_inconsistency5_reject_current_api_key_without_admin_uses_actor_id(client, library, test_db):
    test_db.conn.execute("UPDATE users SET disabled = 1 WHERE is_admin = 1")
    test_db.conn.commit()
    headers = {"X-Api-Key": test_db.get_api_key()}
    with patch("trackseerr.api.routes.library.tracks.reject_current_release", return_value={"blocklisted": False, "queued": 1, "message": "ok"}) as rej:
        res = _reject(client, headers, "track", "trk-1")
    assert res.status_code == 200, res.text
    assert rej.call_args.args[3] is None
