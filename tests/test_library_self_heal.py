"""Unit and integration tests for the scheduled library_self_heal task and worker."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import pytest

import trackseerr.artist_repair as artist_repair
import trackseerr.library_self_heal as lsh
from tests.test_rename_verify_api import R1, R2, _seed, _seed_copy_suffix, _settings
from trackseerr.api.routes.library.tagging import safe_rename_file_ids
from trackseerr.config import Config
from trackseerr.library_self_heal import LibrarySelfHealWorker, _seconds_since, run_self_heal
from trackseerr.storage import Database
from trackseerr.task_manager import RunHandle, set_paused


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "self_heal.db")
    yield database
    database.close()


def _cfg() -> Config:
    return Config(plex_url="http://plex.invalid:32400", plex_token="t")


def test_self_heal_runs_repair_then_safe_renames(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    sentinel_server = object()

    def fake_repair(d: Any, run: Any, **kw: Any) -> None:
        events.append("repair")
        run.message = "repair: artists=1"

    def fake_safe_ids(d: Any) -> list[str]:
        events.append("safe_ids")
        return ["fl-1", "fl-2"]

    def fake_apply(d: Any, ids: list[str], server: Any) -> dict[str, Any]:
        assert ids == ["fl-1", "fl-2"]
        assert server is sentinel_server
        events.append("apply")
        return {"renamed_count": 2, "blocked_count": 0, "errors": []}

    monkeypatch.setattr(artist_repair, "run_repair_and_match", fake_repair)
    monkeypatch.setattr(lsh, "safe_rename_file_ids", fake_safe_ids)
    monkeypatch.setattr(lsh, "apply_renames", fake_apply)
    monkeypatch.setattr(lsh, "get_media_server", lambda cfg: sentinel_server)

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert events == ["repair", "safe_ids", "apply"]
    assert run.message is not None
    assert "repair: artists=1" in run.message
    assert "renames: renamed=2 blocked=0 errors=0" in run.message


def test_self_heal_skips_renames_in_lidarr_mode(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.update_media_management_settings({"library_mode": "lidarr"})
    events: list[str] = []

    def fake_repair(d: Any, run: Any, **kw: Any) -> None:
        events.append("repair")
        run.message = "repair: ok"

    monkeypatch.setattr(artist_repair, "run_repair_and_match", fake_repair)
    monkeypatch.setattr(
        lsh,
        "safe_rename_file_ids",
        lambda d: (_ for _ in ()).throw(AssertionError("safe_rename_file_ids must not run in Lidarr mode")),
    )
    monkeypatch.setattr(
        lsh,
        "apply_renames",
        lambda d, ids, srv: (_ for _ in ()).throw(AssertionError("apply_renames must not run in Lidarr mode")),
    )

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert events == ["repair"]
    assert run.message is not None
    assert "; renames: skipped (Lidarr mode)" in run.message


def test_self_heal_stops_after_repair_when_cancelled(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    def fake_repair(d: Any, run: Any, **kw: Any) -> None:
        events.append("repair")
        run.stop_event.set()

    monkeypatch.setattr(artist_repair, "run_repair_and_match", fake_repair)
    monkeypatch.setattr(
        lsh,
        "safe_rename_file_ids",
        lambda d: (_ for _ in ()).throw(AssertionError("safe_rename_file_ids must not run when stopped")),
    )
    monkeypatch.setattr(
        lsh,
        "apply_renames",
        lambda d, ids, srv: (_ for _ in ()).throw(AssertionError("apply_renames must not run when stopped")),
    )

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert events == ["repair"]


def test_safe_rename_file_ids_only_default_selected(db: Database, tmp_path: Path) -> None:
    root = tmp_path / "music"
    root.mkdir()
    _settings(db, root)

    selected_id, _copy_path, _target = _seed_copy_suffix(db, root, R1)
    unselected_id, _other_path = _seed(db, root, 2, R2, number=4)

    ids = safe_rename_file_ids(db)
    assert ids == [selected_id]
    assert unselected_id not in ids


def test_worker_records_scheduled_run(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        artist_repair, "run_repair_and_match", lambda d, run, **kw: setattr(run, "message", "repair: ok")
    )
    monkeypatch.setattr(lsh, "safe_rename_file_ids", lambda d: ["fl-1"])
    monkeypatch.setattr(
        lsh, "apply_renames", lambda d, ids, srv: {"renamed_count": 1, "blocked_count": 0, "errors": []}
    )
    monkeypatch.setattr(lsh, "get_media_server", lambda cfg: None)

    worker = LibrarySelfHealWorker()
    assert worker.run_once(db, _cfg()) is True

    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    runs = db.list_task_runs("library_self_heal", since)
    assert len(runs) == 1
    assert runs[0]["trigger"] == "scheduled"
    assert runs[0]["status"] == "success"
    assert "renames: renamed=1 blocked=0 errors=0" in (runs[0]["message"] or "")


def test_worker_skips_when_mb_release_match_is_running(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = db.start_task_run("mb_release_match", "manual", datetime.now(timezone.utc).isoformat())
    try:
        monkeypatch.setattr(
            artist_repair,
            "run_repair_and_match",
            lambda d, run: (_ for _ in ()).throw(AssertionError("should not run while mb_release_match is active")),
        )
        worker = LibrarySelfHealWorker()
        assert worker.run_once(db, _cfg()) is False
        since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        assert db.list_task_runs("library_self_heal", since) == []
    finally:
        db.finish_task_run(run_id, "success", datetime.now(timezone.utc).isoformat(), "done", 10)


def test_retag_stage_runs_safe_only(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "music"
    root.mkdir()
    _settings(db, root)
    _seed_copy_suffix(db, root, R1)

    calls: list[bool] = []

    def fake_retag(d: Any, server: Any, **kw: Any) -> dict[str, Any]:
        calls.append(bool(kw.get("safe_only")))
        return {"retagged": 0, "errors": 0, "held_edition": 0, "held_review": 0, "unconfirmed": 0, "edition_findings": []}

    monkeypatch.setattr(lsh, "retag_library", fake_retag)
    monkeypatch.setattr(
        artist_repair, "run_repair_and_match", lambda d, run, **kw: setattr(run, "message", "repair: ok")
    )
    monkeypatch.setattr(lsh, "get_media_server", lambda cfg: None)

    run = RunHandle()
    run_self_heal(db, _cfg(), run)
    assert run.message is not None
    assert "renames: renamed=1 blocked=0 errors=0" in run.message
    assert calls == [True]


def test_run_if_due_skips_when_paused(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    set_paused(db, "library_self_heal", True)
    monkeypatch.setattr(
        lsh,
        "run_self_heal",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("run_self_heal must not be called when paused")),
    )
    worker = LibrarySelfHealWorker()
    assert worker.run_if_due(db, _cfg(), 7 * 86400) is False


def test_run_if_due_skips_when_recent_run(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    one_hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    run_id = db.start_task_run("library_self_heal", "scheduled", one_hour_ago)
    db.finish_task_run(run_id, "success", one_hour_ago, "ok", 100)

    monkeypatch.setattr(
        lsh,
        "run_self_heal",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("run_self_heal must not be called when recent")),
    )
    worker = LibrarySelfHealWorker()
    assert worker.run_if_due(db, _cfg(), 7 * 86400) is False


def test_run_if_due_runs_when_never_run(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[bool] = []
    monkeypatch.setattr(lsh, "run_self_heal", lambda d, cfg, run: called.append(True))
    worker = LibrarySelfHealWorker()
    assert worker.run_if_due(db, _cfg(), 7 * 86400) is True
    assert called == [True]


def test_run_if_due_runs_when_last_run_older_than_interval(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    eight_days_ago = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    run_id = db.start_task_run("library_self_heal", "scheduled", eight_days_ago)
    db.finish_task_run(run_id, "success", eight_days_ago, "ok", 100)

    called: list[bool] = []
    monkeypatch.setattr(lsh, "run_self_heal", lambda d, cfg, run: called.append(True))
    worker = LibrarySelfHealWorker()
    assert worker.run_if_due(db, _cfg(), 7 * 86400) is True
    assert called == [True]


def test_run_if_due_runs_when_finished_at_unparseable(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = db.start_task_run("library_self_heal", "scheduled", "not-a-date")
    db.finish_task_run(run_id, "success", "not-a-date", "ok", 100)

    worker = LibrarySelfHealWorker()
    called: list[bool] = []

    def fake_run_once(d: Any, cfg: Any = None) -> bool:
        called.append(True)
        return True

    monkeypatch.setattr(worker, "run_once", fake_run_once)
    assert worker.run_if_due(db, _cfg(), 7 * 86400) is True
    assert called == [True]


def test_seconds_since_parses_naive_as_utc() -> None:
    naive_iso = (datetime.now(timezone.utc) - timedelta(seconds=120)).replace(tzinfo=None).isoformat()
    elapsed = _seconds_since(naive_iso)
    assert elapsed is not None
    assert elapsed == pytest.approx(120.0, abs=5.0)




def _never_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        lsh,
        "run_self_heal",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("run_self_heal must not start a second run")),
    )


def test_scheduled_skips_while_manual_run_unfinished(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.start_task_run("library_self_heal", "manual", datetime.now(timezone.utc).isoformat())
    _never_run(monkeypatch)
    assert LibrarySelfHealWorker().run_if_due(db, _cfg(), 7 * 86400) is False


def test_run_once_skips_when_self_heal_running(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _never_run(monkeypatch)
    run_id = db.start_task_run("library_self_heal", "manual", datetime.now(timezone.utc).isoformat())
    assert LibrarySelfHealWorker().run_once(db, _cfg()) is False
    db.finish_task_run(run_id, "success", datetime.now(timezone.utc).isoformat(), "done", 10)
    worker = LibrarySelfHealWorker()
    worker._active_run = True
    assert worker.run_once(db, _cfg()) is False


def test_stale_unfinished_row_does_not_block_forever(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """A row orphaned by a restart is closed by startup housekeeping, after which the worker can run again."""
    from trackseerr.task_manager import startup_housekeeping

    db.start_task_run("library_self_heal", "manual", (datetime.now(timezone.utc) - timedelta(days=9)).isoformat())
    startup_housekeeping(db)
    called: list[bool] = []
    monkeypatch.setattr(lsh, "run_self_heal", lambda d, cfg, run: called.append(True))
    assert LibrarySelfHealWorker().run_if_due(db, _cfg(), 7 * 86400) is True
    assert called == [True]


def test_manual_trigger_refused_while_scheduled_run_active(db: Database) -> None:
    from fastapi import HTTPException

    from trackseerr.api.routes.system import tasks as tasks_mod

    tasks_mod.library_self_heal_worker._active_run = True
    try:
        with pytest.raises(HTTPException) as exc_info:
            tasks_mod.run_scheduled_task(
                "library_self_heal", db=db, config=_cfg(), plex_client=None, spotify_client=None,
                deezer_client=None, lidarr_client=None, media_server=None, _admin={},
            )
        assert exc_info.value.status_code == 409
    finally:
        tasks_mod.library_self_heal_worker._active_run = False


def test_self_heal_records_stages_in_order(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    import trackseerr.backup
    import trackseerr.compilation_filing
    import trackseerr.match_suggestions
    import trackseerr.mb_metadata_store
    import trackseerr.recording_search
    import trackseerr.release_matching

    monkeypatch.setattr(trackseerr.backup, "create_backup", lambda *a, **kw: None)
    monkeypatch.setattr(trackseerr.mb_metadata_store, "get_shared_enricher", lambda d: object())
    monkeypatch.setattr(artist_repair, "run_artist_repair", lambda *a, **kw: {"artists": 0})
    monkeypatch.setattr(trackseerr.recording_search, "fill_recordings_from_search", lambda *a, **kw: {})
    monkeypatch.setattr(trackseerr.release_matching, "link_albums_by_recording", lambda *a, **kw: {})
    monkeypatch.setattr(trackseerr.release_matching, "merge_title_duplicates", lambda *a, **kw: {})
    monkeypatch.setattr(trackseerr.compilation_filing, "refile_various_albums", lambda *a, **kw: {})
    monkeypatch.setattr(trackseerr.compilation_filing, "refile_out_of_various", lambda *a, **kw: {})
    monkeypatch.setattr(trackseerr.release_matching, "match_album_releases", lambda *a, **kw: {})
    monkeypatch.setattr(trackseerr.match_suggestions, "auto_match_unlinked", lambda *a, **kw: {"applied": 1})
    monkeypatch.setattr(lsh, "safe_rename_file_ids", lambda d: [])
    monkeypatch.setattr(lsh, "apply_renames", lambda d, ids, srv: {"renamed_count": 0, "blocked_count": 0, "errors": []})
    monkeypatch.setattr(lsh, "get_media_server", lambda cfg: None)

    stages: list[tuple[int, int, str]] = []

    class _RecordingRun(RunHandle):
        def set_stage(self, index: int, count: int, label: str) -> None:
            stages.append((index, count, label))
            super().set_stage(index, count, label)

    run = _RecordingRun()
    run_self_heal(db, _cfg(), run)

    expected_total = len(artist_repair.REPAIR_STAGES) + 4
    assert [s[0] for s in stages] == list(range(1, expected_total + 1))
    assert all(s[1] == expected_total for s in stages)
    assert stages[-4][2] == "Removing missing file records"
    assert stages[-3][2] == "Filling artist genres and popularity"
    assert stages[-2][2] == "Renaming files"
    assert stages[-1][2] == "Fixing tags"


def test_self_heal_removes_missing_file_records(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "music"
    root.mkdir()
    _settings(db, root)

    present_id, present_path = _seed(db, root, 1, R1, number=1)
    missing_id, missing_path = _seed(db, root, 2, R1, number=2)
    missing_path.unlink()

    monkeypatch.setattr(
        artist_repair,
        "run_repair_and_match",
        lambda d, run, **kw: setattr(run, "message", "repair: ok"),
    )
    monkeypatch.setattr(lsh, "safe_rename_file_ids", lambda d: [])
    monkeypatch.setattr(
        lsh, "apply_renames", lambda d, ids, srv: {"renamed_count": 0, "blocked_count": 0, "errors": []}
    )
    monkeypatch.setattr(lsh, "get_media_server", lambda cfg: None)

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert db.get_library_file_by_path(str(present_path)) is not None
    assert db.get_library_file_by_path(str(missing_path)) is None
    assert [row["id"] for row in db.iter_library_file_rows()] == [present_id]
    assert missing_id not in {row["id"] for row in db.iter_library_file_rows()}
    assert run.message is not None
    assert "; missing files: removed=1" in run.message


def test_self_heal_resolves_confident_weak_findings(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trackseerr.library_health import record_weak_match

    root = tmp_path / "music"
    root.mkdir()
    _settings(db, root)

    path = str(root / "Crazy P" / "01 - Stop Space Return.mp3")
    record_weak_match(
        db,
        path,
        track_id="trk-cp",
        title="Stop Space Return (Simon Baker & Jamie Jones remix)",
        source_name="Crazy P - Stop Space Return",
        strength="weak",
        reason="title_close",
        file_title="Stop Space Return (Simon Baker and Jamie Jones remix)",
        file_duration=493.63,
        track_duration=493.63,
    )

    monkeypatch.setattr(
        artist_repair,
        "run_repair_and_match",
        lambda d, run, **kw: setattr(run, "message", "repair: ok"),
    )
    monkeypatch.setattr(lsh, "safe_rename_file_ids", lambda d: [])
    monkeypatch.setattr(
        lsh, "apply_renames", lambda d, ids, srv: {"renamed_count": 0, "blocked_count": 0, "errors": []}
    )
    monkeypatch.setattr(lsh, "get_media_server", lambda cfg: None)

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert db.list_library_health_findings() == []
    assert run.message is not None
    assert "; weak matches resolved=1" in run.message


def test_self_heal_runs_genre_and_fame_stage(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    stages: list[str] = []
    monkeypatch.setattr(artist_repair, "run_repair_and_match", lambda d, run, **kw: None)
    monkeypatch.setattr(lsh, "safe_rename_file_ids", lambda d: [])
    monkeypatch.setattr(lsh, "apply_renames", lambda d, ids, s: {"renamed_count": 0, "blocked_count": 0, "errors": []})
    monkeypatch.setattr(lsh, "get_media_server", lambda cfg: object())
    monkeypatch.setattr(lsh, "fill_artist_genres", lambda d, should_stop=None: 7)
    monkeypatch.setattr(lsh, "fill_artist_fame", lambda d, should_stop=None: 9)
    monkeypatch.setattr(lsh, "_run_retag_stage", lambda *a, **k: None)
    run = RunHandle()
    orig = run.set_stage
    monkeypatch.setattr(run, "set_stage", lambda i, t, label: (stages.append(label), orig(i, t, label))[1])
    run_self_heal(db, _cfg(), run)
    assert "Filling artist genres and popularity" in stages
    assert stages.index("Filling artist genres and popularity") < stages.index("Renaming files")
    assert "genres filled=7, popularity=9" in (run.message or "")
