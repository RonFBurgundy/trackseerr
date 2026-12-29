"""Library Self-Heal retag stage: safe confirmed retags, edition holds, findings lifecycle."""

from pathlib import Path
from typing import Any, Iterator

import pytest
from mutagen.flac import FLAC

import trackseerr.api.routes.library.tagging  # noqa: F401  (import first: avoids a circular import via the API package)
import trackseerr.artist_repair as artist_repair
import trackseerr.library_self_heal as lsh
from tests.test_retag import _setup_library_track
from trackseerr.api.routes.library.tagging import retag_library
from trackseerr.config import Config
from trackseerr.library_health import KIND_EDITION_MISMATCH
from trackseerr.library_self_heal import run_self_heal
from trackseerr.storage import Database
from trackseerr.task_manager import RunHandle


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "heal_retag.db")
    yield database
    database.close()


def _seed_tagged(db: Database, tmp_path: Path, *, recording_id: bool = True) -> Path:
    """One catalog track + FLAC fully tagged from the catalog (written by a normal full retag)."""
    path = _setup_library_track(db, tmp_path / "music" / "Daft Punk" / "Discovery")[1]
    if not recording_id:
        db.conn.execute("UPDATE library_tracks SET mb_recording_id = NULL WHERE id = 'trk-1'")
        db.conn.commit()
    res = retag_library(db)
    assert res["retagged"] == 1 and res["errors"] == 0
    return path


def _edit(path: Path, **tags: str | None) -> None:
    audio = FLAC(path)
    for key, value in tags.items():
        if value is None:
            if key in audio:
                del audio[key]
        else:
            audio[key] = value
    audio.save()


def _read(path: Path, key: str) -> list[str]:
    return list(FLAC(path).get(key, []))


class _FakeEnricher:
    def __init__(self, release_ids: list[str]) -> None:
        self.release_ids = release_ids

    def get_release_group_releases(self, rg: str) -> list[dict[str, Any]]:
        return [{"id": r} for r in self.release_ids]


def _patch_heal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(artist_repair, "run_repair_and_match", lambda d, run, **kw: setattr(run, "message", "repair"))
    monkeypatch.setattr(lsh, "safe_rename_file_ids", lambda d: [])
    monkeypatch.setattr(lsh, "apply_renames", lambda d, ids, srv: {"renamed_count": 0, "blocked_count": 0, "errors": []})
    monkeypatch.setattr(lsh, "get_media_server", lambda cfg: None)
    monkeypatch.setattr(lsh, "get_shared_enricher", lambda d: _FakeEnricher([]))


def _cfg() -> Config:
    return Config(plex_url="http://plex.invalid:32400", plex_token="t")


def test_verified_by_recording_id_gets_missing_originaldate(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    original = _read(path, "originaldate")
    assert original, "full retag should have written ORIGINALDATE"
    _edit(path, originaldate=None, originalyear=None)

    res = retag_library(db, safe_only=True)

    assert res["retagged"] == 1
    assert res["edition_findings"] == []
    assert _read(path, "originaldate") == original


def test_edition_mismatch_not_written_and_reported(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(path, musicbrainz_albumid="other-release", originaldate=None, originalyear=None)

    res = retag_library(db, safe_only=True)

    assert res["retagged"] == 0
    assert res["held_edition"] == 1
    assert _read(path, "musicbrainz_albumid") == ["other-release"]
    assert _read(path, "originaldate") == []
    (finding,) = res["edition_findings"]
    assert finding["album_id"] == "alb-1"
    assert finding["album_title"] == "Discovery"
    assert finding["artist_name"] == "Daft Punk"
    assert finding["album_path"] == str(path.parent)
    assert finding["file_count"] == 1
    assert finding["fields"] == ["musicbrainz_albumid"]
    assert finding["sample"][0]["field"] == "musicbrainz_albumid"
    assert finding["sample"][0]["current"] == "other-release"


def test_unconfirmed_file_not_written(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path, recording_id=False)
    _edit(path, originaldate=None, originalyear=None)

    res = retag_library(db, safe_only=True)

    assert res["retagged"] == 0
    assert res["unconfirmed"] == 1
    assert _read(path, "originaldate") == []


def test_review_change_not_written(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(path, artist="Someone Else", originaldate=None, originalyear=None)

    res = retag_library(db, safe_only=True)

    assert res["retagged"] == 0
    assert res["held_review"] == 1
    assert _read(path, "artist") == ["Someone Else"]


def test_full_retag_still_writes_edition_mismatch(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(path, musicbrainz_albumid="other-release")

    res = retag_library(db, safe_only=False)

    assert res["retagged"] == 1
    assert "edition_findings" not in res
    assert _read(path, "tracknumber") == ["1"]


def test_self_heal_off_writes_nothing_and_keeps_findings(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    _edit(path, musicbrainz_albumid="other-release")
    run_self_heal(db, _cfg(), RunHandle())
    assert len(db.list_library_health_findings()) == 1

    db.update_media_management_settings({"self_heal_retag": False})
    _edit(path, originaldate=None, originalyear=None)
    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "originaldate") == []
    assert "retags: skipped (turned off in settings)" in (run.message or "")
    findings = db.list_library_health_findings()
    assert [f["kind"] for f in findings] == [KIND_EDITION_MISMATCH]


def test_self_heal_on_records_finding_then_clears_after_fix(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    _edit(path, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert "retags: fixed=0 held_edition=1 held_review=0 unconfirmed=0 errors=0" in (run.message or "")
    (finding,) = db.list_library_health_findings()
    assert finding["kind"] == KIND_EDITION_MISMATCH
    assert finding["cause"] == "edition_mismatch"
    assert finding["group_key"] == "album:alb-1"
    assert finding["path"] == str(path.parent)
    assert finding["detail"]["album_id"] == "alb-1"

    _edit(path, musicbrainz_albumid="mbid-album-1")
    run_self_heal(db, _cfg(), RunHandle())
    assert db.list_library_health_findings() == []


def test_self_heal_fixes_safe_tag_when_on(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _seed_tagged(db, tmp_path)
    original = _read(path, "originaldate")
    _patch_heal(monkeypatch)
    _edit(path, originaldate=None, originalyear=None)

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "originaldate") == original
    assert "retags: fixed=1" in (run.message or "")


def test_self_heal_lidarr_mode_skips_retag_stage(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    _edit(path, musicbrainz_albumid="other-release")
    run_self_heal(db, _cfg(), RunHandle())
    db.update_media_management_settings({"library_mode": "lidarr"})
    monkeypatch.setattr(
        lsh, "retag_library", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not retag in Lidarr mode"))
    )

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert "retags: skipped (Lidarr mode)" in (run.message or "")
    assert len(db.list_library_health_findings()) == 1


def test_self_heal_tag_writing_off_skips_stage(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    db.update_media_management_settings({"write_audio_tags": False})
    run = RunHandle()
    run_self_heal(db, _cfg(), run)
    assert "retags: skipped (tag writing is off)" in (run.message or "")


def test_edition_findings_param_type(db: Database) -> None:
    from trackseerr.library_health import record_edition_mismatch_findings

    rows: list[dict[str, Any]] = [
        {"album_id": "a1", "album_title": "T", "artist_name": "A", "album_path": "/m/a", "file_count": 2,
         "fields": ["totaltracks"], "sample": []}
    ]
    assert record_edition_mismatch_findings(db, rows, "2026-01-01T00:00:00+00:00") == 1
    assert record_edition_mismatch_findings(db, [], "2026-01-02T00:00:00+00:00") == 0
    assert db.list_library_health_findings() == []


def _heal_with_group(monkeypatch: pytest.MonkeyPatch, release_ids: list[str]) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(lsh, "get_shared_enricher", lambda d: _FakeEnricher(release_ids))
    monkeypatch.setattr(lsh, "apply_edition", lambda d, e, album_id, release_id, **kw: calls.append((album_id, release_id)) or {})
    return calls


def test_selfheal_relinks_confirmed_same_group_edition(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    calls = _heal_with_group(monkeypatch, ["other-release"])
    _edit(path, musicbrainz_albumid="other-release")
    run = RunHandle()
    run_self_heal(db, _cfg(), run)
    assert calls == [("alb-1", "other-release")]
    assert db.list_library_health_findings() == []
    assert "relinked_editions=1" in (run.message or "")


def test_selfheal_no_relink_across_release_groups(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    calls = _heal_with_group(monkeypatch, ["something-else"])
    _edit(path, musicbrainz_albumid="other-release")
    run_self_heal(db, _cfg(), RunHandle())
    assert calls == []
    assert len(db.list_library_health_findings()) == 1


def test_selfheal_no_relink_when_files_disagree(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_heal(monkeypatch)
    calls = _heal_with_group(monkeypatch, ["r1", "r2"])
    findings = [
        {"album_id": "alb-1", "album_title": "D", "release_group_id": "rg", "relink_release_id": None}
    ]
    remaining, relinked = lsh._relink_confirmed_editions(db, findings)
    assert (remaining, relinked, calls) == (findings, 0, [])


def test_selfheal_no_relink_when_tag_switch_off(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    calls = _heal_with_group(monkeypatch, ["other-release"])
    db.update_media_management_settings({"self_heal_retag": False})
    _edit(path, musicbrainz_albumid="other-release")
    run_self_heal(db, _cfg(), RunHandle())
    assert calls == []


def test_unconfirmed_edition_not_marked_for_relink(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path, recording_id=False)
    _edit(path, musicbrainz_albumid="other-release")
    res = retag_library(db, safe_only=True)
    (finding,) = res["edition_findings"]
    assert finding["relink_release_id"] is None


def test_same_release_numbers_written_by_selfheal(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(path, tracknumber="5")
    res = retag_library(db, safe_only=True)
    assert res["retagged"] == 1 and res["edition_findings"] == []
    assert _read(path, "tracknumber") == ["1"]


def test_relink_skips_pinned_album(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    calls = _heal_with_group(monkeypatch, ["other-release"])
    db.conn.execute("UPDATE library_albums SET edition_pinned = 1 WHERE id = 'alb-1'")
    db.conn.commit()
    _edit(path, musicbrainz_albumid="other-release")
    run_self_heal(db, _cfg(), RunHandle())
    assert calls == []
    assert db.list_library_health_findings() == []
    assert _read(path, "musicbrainz_albumid") == ["mbid-album-1"]


def test_relink_requires_all_files_in_finding() -> None:
    from trackseerr.api.routes.library import tagging as tg

    album = {"id": "alb-1", "title": "D", "mb_release_id": "A", "mb_release_group_id": "rg"}
    artist = {"name": "X"}
    edition_albums: dict[str, dict[str, Any]] = {}
    album_files: dict[str, dict[str, int]] = {}
    for _ in range(11):  # already on the linked release: no albumid diff, nothing held
        tg._count_album_file(
            album_files,
            {"album": album, "diffs": [], "current_meta": {"musicbrainz_albumid": album["mb_release_id"]}},
        )
    stray = {
        "album": album,
        "artist": artist,
        "path": "/m/x/stray.flac",
        "diffs": [{"field": "musicbrainz_albumid", "current": "B", "proposed": "A"}],
    }
    tg._count_album_file(album_files, stray)
    tg._note_edition_hold(edition_albums, stray, ["musicbrainz_albumid"], True)
    (finding,) = tg._finalize_edition_findings(edition_albums, album_files)
    assert finding["relink_release_id"] is None
    assert finding["file_count"] == 1


def test_relink_history_trigger_self_heal(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import trackseerr.album_editions as ae

    seen: dict[str, Any] = {}
    monkeypatch.setattr(lsh, "get_shared_enricher", lambda d: _FakeEnricher(["other-release"]))
    monkeypatch.setattr(lsh, "apply_edition", lambda d, e, a, r, **kw: seen.update(kw) or {})
    finding = {"album_id": "alb-1", "release_group_id": "rg", "relink_release_id": "other-release"}
    _, relinked = lsh._relink_confirmed_editions(db, [finding])
    assert relinked == 1 and seen == {"trigger": "self_heal", "monitor_added": False}
    import inspect

    assert inspect.signature(ae.apply_edition).parameters["trigger"].default == "manual"


def _add_second_track_file(
    db: Database,
    music_dir: Path,
    *,
    idx: int = 2,
    recording_id: bool = True,
    source: str | None = None,
) -> Path:
    from tests.test_retag import _create_minimal_flac

    file_name = f"track_{idx}.flac"
    file_path = music_dir / file_name
    _create_minimal_flac(file_path)
    db.upsert_library_track({
        "id": f"trk-{idx}",
        "album_id": "alb-1",
        "artist_id": "art-1",
        "title": f"Aerodynamic {idx}",
        "track_number": idx,
        "disc_number": 1,
        "mb_recording_id": f"mbid-trk-{idx}" if recording_id else None,
        "monitored": True,
    })
    db.upsert_library_file({
        "id": f"fl-{idx}",
        "track_id": f"trk-{idx}",
        "file_path": str(file_path),
        "relative_path": file_name,
        "codec": "FLAC",
        "source": source,
    })
    res = retag_library(db)
    assert res["errors"] == 0
    return file_path


def test_stray_file_with_sibling_on_linked_release_is_retagged(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2)
    _patch_heal(monkeypatch)
    _edit(p2, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p1, "musicbrainz_albumid") == ["mbid-album-1"]
    assert _read(p2, "musicbrainz_albumid") == ["mbid-album-1"]
    assert db.list_library_health_findings() == []
    assert "strays_fixed=1" in (run.message or "")


def test_downloaded_sole_file_on_other_edition_is_retagged(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    db.conn.execute("UPDATE library_files SET source = 'download' WHERE id = 'fl-1'")
    db.conn.commit()
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])
    _edit(path, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "musicbrainz_albumid") == ["mbid-album-1"]
    assert db.list_library_health_findings() == []
    assert "strays_fixed=1" in (run.message or "")


def test_user_sole_file_on_other_edition_still_reported(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])
    _edit(path, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "musicbrainz_albumid") == ["other-release"]
    assert len(db.list_library_health_findings()) == 1
    assert "strays_fixed=0" in (run.message or "")


def test_user_complete_other_edition_not_retagged(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2)
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])
    _edit(p1, musicbrainz_albumid="other-release")
    _edit(p2, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p1, "musicbrainz_albumid") == ["other-release"]
    assert _read(p2, "musicbrainz_albumid") == ["other-release"]
    assert len(db.list_library_health_findings()) == 1
    assert "strays_fixed=0" in (run.message or "")


def test_unconfirmed_stray_not_retagged(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2, recording_id=False)
    _patch_heal(monkeypatch)
    _edit(p2, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p2, "musicbrainz_albumid") == ["other-release"]
    assert len(db.list_library_health_findings()) == 1
    assert "strays_fixed=0" in (run.message or "")


def test_stray_retag_error_keeps_finding(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2)
    _patch_heal(monkeypatch)
    _edit(p2, musicbrainz_albumid="other-release")
    monkeypatch.setattr(lsh, "retag_file_ids", lambda d, srv, ids: {"retagged": 0, "errors": 1, "skipped": 0})

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p2, "musicbrainz_albumid") == ["other-release"]
    assert len(db.list_library_health_findings()) == 1
    assert "strays_fixed=0" in (run.message or "")


def test_finalize_sets_stray_file_ids() -> None:
    from trackseerr.api.routes.library import tagging as tg

    album = {"id": "alb-1", "title": "D", "mb_release_id": "A", "mb_release_group_id": "rg"}
    artist = {"name": "X"}

    def _run_case(
        *,
        on_linked: int = 0,
        pinned: bool = False,
        files: list[tuple[str, str, bool, str | None]],
    ) -> dict[str, Any]:
        alb = {**album, "edition_pinned": pinned}
        edition_albums: dict[str, dict[str, Any]] = {}
        album_files: dict[str, dict[str, int]] = {}
        for _ in range(on_linked):
            tg._count_album_file(
                album_files,
                {"album": alb, "diffs": [], "current_meta": {"musicbrainz_albumid": alb["mb_release_id"]}},
            )
        for fid, rel, confirmed, source in files:
            res = {
                "album": alb,
                "artist": artist,
                "path": f"/m/x/{fid}.flac",
                "diffs": [{"field": "musicbrainz_albumid", "current": rel, "proposed": "A"}],
            }
            tg._count_album_file(album_files, res)
            tg._note_edition_hold(
                edition_albums, res, ["musicbrainz_albumid"], confirmed, file_row={"id": fid, "source": source}
            )
        (finding,) = tg._finalize_edition_findings(edition_albums, album_files)
        assert "_held_files" not in finding
        return finding

    # can_relink True with download file -> stray_file_ids includes confirmed download file
    f_relink = _run_case(files=[("f1", "B", True, "download")])
    assert f_relink["relink_release_id"] == "B"
    assert f_relink["stray_file_ids"] == ["f1"]

    # can_relink True with user file -> stray_file_ids == [] (no stray condition applies)
    f_relink_user = _run_case(files=[("f1", "B", True, None)])
    assert f_relink_user["relink_release_id"] == "B"
    assert f_relink_user["stray_file_ids"] == []

    # (a) on_linked >= 1
    f_a = _run_case(on_linked=1, files=[("f1", "B", True, None), ("f2", "B", False, None)])
    assert f_a["stray_file_ids"] == ["f1"]

    # (b) len(ids) > 1 (held files disagree)
    f_b = _run_case(files=[("f1", "B", True, None), ("f2", "C", True, None)])
    assert f_b["stray_file_ids"] == ["f1", "f2"]

    # (c) edition_pinned True
    f_c = _run_case(pinned=True, files=[("f1", "B", True, None)])
    assert f_c["stray_file_ids"] == ["f1"]

    # (d) source == "download" when not relinkable (e.g. unconfirmed sibling prevents can_relink)
    f_d = _run_case(files=[("f1", "B", True, "download"), ("f2", "B", False, None)])
    assert f_d["relink_release_id"] is None
    assert f_d["stray_file_ids"] == ["f1"]


def test_review_held_download_file_not_retagged_after_rejected_relink(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2)
    db.conn.execute("UPDATE library_files SET source = 'download' WHERE id IN ('fl-1', 'fl-2')")
    db.conn.commit()
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])
    _edit(p1, musicbrainz_albumid="other-release")
    _edit(p2, title="Custom Review Title")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p1, "musicbrainz_albumid") == ["mbid-album-1"]
    assert _read(p2, "title") == ["Custom Review Title"]
    assert "strays_fixed=1" in (run.message or "")


def test_stray_with_title_diff_not_retagged(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    db.conn.execute("UPDATE library_files SET source = 'download' WHERE id = 'fl-1'")
    db.conn.commit()
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])
    _edit(path, musicbrainz_albumid="other-release", title="Custom Title")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "musicbrainz_albumid") == ["other-release"]
    assert _read(path, "title") == ["Custom Title"]
    assert len(db.list_library_health_findings()) == 1
    assert "strays_fixed=0" in (run.message or "")


def test_compilation_tags_not_retagged_to_single(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    db.conn.execute("UPDATE library_files SET source = 'download' WHERE id = 'fl-1'")
    db.conn.commit()
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])
    _edit(path, musicbrainz_albumid="other-release", album="Comp", albumartist="Various Artists")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "musicbrainz_albumid") == ["other-release"]
    assert _read(path, "album") == ["Comp"]
    assert _read(path, "albumartist") == ["Various Artists"]
    assert len(db.list_library_health_findings()) == 1


def test_skipped_file_does_not_count_as_on_linked(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2)
    p3 = _add_second_track_file(db, p1.parent, idx=3)
    p3.unlink()
    _edit(p1, musicbrainz_albumid="other-release")
    _edit(p2, musicbrainz_albumid="other-release")
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p1, "musicbrainz_albumid") == ["other-release"]
    assert _read(p2, "musicbrainz_albumid") == ["other-release"]
    assert "strays_fixed=0" in (run.message or "")


def test_missing_albumid_tag_does_not_make_album_stray(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2)
    _edit(p1, musicbrainz_albumid="other-release")
    _edit(p2, musicbrainz_albumid=None, totaltracks="99", tracktotal="99")
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p1, "musicbrainz_albumid") == ["other-release"]
    assert _read(p2, "totaltracks") == ["99"]
    assert "strays_fixed=0" in (run.message or "")


def test_relink_lookup_failure_does_not_retag_downloads(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    db.conn.execute("UPDATE library_files SET source = 'download' WHERE id = 'fl-1'")
    db.conn.commit()
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, [])
    _edit(path, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "musicbrainz_albumid") == ["other-release"]
    assert len(db.list_library_health_findings()) == 1
    assert "strays_fixed=0" in (run.message or "")


def test_relink_rejected_outside_group_then_retags_download(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    db.conn.execute("UPDATE library_files SET source = 'download' WHERE id = 'fl-1'")
    db.conn.commit()
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["other-group-release"])
    _edit(path, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "musicbrainz_albumid") == ["mbid-album-1"]
    assert db.list_library_health_findings() == []
    assert "strays_fixed=1" in (run.message or "")


def test_skipped_retag_keeps_finding(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2)
    _patch_heal(monkeypatch)
    _edit(p2, musicbrainz_albumid="other-release")
    monkeypatch.setattr(lsh, "retag_file_ids", lambda d, srv, ids: {"retagged": 0, "errors": 0, "skipped": 1})

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p2, "musicbrainz_albumid") == ["other-release"]
    assert len(db.list_library_health_findings()) == 1
    assert "strays_fixed=0" in (run.message or "")


def test_read_only_blocks_self_heal_retag(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trackseerr.api.routes.library import tagging as tg

    path = _seed_tagged(db, tmp_path)
    _edit(path, originaldate=None, originalyear=None)
    monkeypatch.setattr(tg, "is_read_only", lambda: True)
    assert tg.retag_file_ids(db, None, ["fl-1"]) == {"retagged": 0, "errors": 0, "skipped": 0}
    assert _read(path, "originaldate") == []

    monkeypatch.setattr(lsh, "is_read_only", lambda: True)
    run = RunHandle()
    run_self_heal(db, _cfg(), run)
    assert _read(path, "originaldate") == []
    assert run.message is None


def test_moved_file_album_fields_written(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(
        path,
        album="Discovery (Special Edition)",
        date="2005",
        musicbrainz_albumid="other-release",
    )

    res = retag_library(db, safe_only=True, moved_file_ids={"fl-1"})

    assert res["retagged"] == 1
    assert res["held_edition"] == 0
    assert res["held_review"] == 0
    assert _read(path, "album") == ["Discovery"]
    assert _read(path, "musicbrainz_albumid") == ["mbid-album-1"]


def test_moved_file_title_diff_held(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(
        path,
        title="Completely Different Song",
        album="Discovery (Special Edition)",
        musicbrainz_albumid="other-release",
    )

    res = retag_library(db, safe_only=True, moved_file_ids={"fl-1"})

    assert res["retagged"] == 0
    assert res["held_edition"] == 1
    assert _read(path, "title") == ["Completely Different Song"]
    assert _read(path, "album") == ["Discovery (Special Edition)"]


def test_unconfirmed_moved_file_held(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path, recording_id=False)
    _edit(
        path,
        album="Discovery (Special Edition)",
        date="2005",
        musicbrainz_albumid="other-release",
    )

    res = retag_library(db, safe_only=True, moved_file_ids={"fl-1"})

    assert res["retagged"] == 0
    assert res["held_edition"] == 1
    assert _read(path, "album") == ["Discovery (Special Edition)"]


def test_not_moved_file_unchanged_behavior(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(
        path,
        album="Discovery (Special Edition)",
        date="2005",
        musicbrainz_albumid="other-release",
    )

    res = retag_library(db, safe_only=True)

    assert res["retagged"] == 0
    assert res["held_edition"] == 1
    assert _read(path, "album") == ["Discovery (Special Edition)"]


def test_run_self_heal_retags_moved_file_from_repair_stage(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(
        path,
        album="Discovery (Special Edition)",
        date="2005",
        musicbrainz_albumid="other-release",
    )
    _patch_heal(monkeypatch)

    def _repair_that_moves(d: Database, run: RunHandle, **kw: Any) -> None:
        artist_repair._note_moved(["fl-1"])
        run.message = "repair"

    monkeypatch.setattr(artist_repair, "run_repair_and_match", _repair_that_moves)

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "album") == ["Discovery"]
    assert _read(path, "musicbrainz_albumid") == ["mbid-album-1"]
    assert db.list_library_health_findings() == []
    assert "moved_files=1" in (run.message or "")


def _cache_mismatch_fp(db: Database, fid: str, path: Path, other_rec: str = "99999999-9999-9999-9999-999999999999") -> None:
    import os

    st = os.stat(path)
    db.upsert_file_fingerprint({
        "file_id": fid,
        "file_path": str(path),
        "size_bytes": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "status": "ok",
        "duration": 100.0,
        "fingerprint": "fp",
        "error": None,
        "matches": [{"recording_id": other_rec, "title": "Wrong Song", "artist": "Other Artist", "score": 0.95}],
    })


def test_retag_file_ids_skips_acoustid_mismatch(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trackseerr.api.routes.library import tagging as tg

    path = _seed_tagged(db, tmp_path)
    _edit(path, originaldate=None, originalyear=None)
    _cache_mismatch_fp(db, "fl-1", path)

    writes: list[Any] = []
    monkeypatch.setattr(tg, "write_audio_tags", lambda *a, **kw: writes.append(a) or True)

    res = tg.retag_file_ids(db, None, ["fl-1"])

    assert res == {"retagged": 0, "errors": 0, "skipped": 1}
    assert writes == []
    assert _read(path, "originaldate") == []


def test_retag_file_ids_skips_no_diff_file(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from trackseerr.api.routes.library import tagging as tg

    path = _seed_tagged(db, tmp_path)
    sibling = path.with_name("seed_hardlink.flac")
    os.link(path, sibling)
    orig_inode = path.stat().st_ino
    assert path.stat().st_nlink == 2

    writes: list[Any] = []
    prepares: list[Any] = []
    monkeypatch.setattr(tg, "write_audio_tags", lambda *a, **kw: writes.append(a) or True)
    monkeypatch.setattr(tg, "prepare_file_for_tagging", lambda *a, **kw: prepares.append(a) or True)

    res = tg.retag_file_ids(db, None, ["fl-1"])

    assert res == {"retagged": 0, "errors": 0, "skipped": 1}
    assert writes == []
    assert prepares == []
    assert path.stat().st_ino == orig_inode == sibling.stat().st_ino


def test_untagged_file_not_counted_on_linked() -> None:
    from trackseerr.api.routes.library import tagging as tg

    album = {"id": "alb-1", "title": "D", "mb_release_id": "rel-A", "mb_release_group_id": "rg"}
    album_files: dict[str, dict[str, int]] = {}

    tg._count_album_file(album_files, {"album": album, "diffs": [], "current_meta": {}})
    tg._count_album_file(album_files, {"album": album, "diffs": [], "current_meta": {"codec": "FLAC"}})
    tg._count_album_file(
        album_files, {"album": album, "diffs": [], "current_meta": {"musicbrainz_albumid": "rel-B"}}
    )
    assert album_files["alb-1"] == {"scanned": 3, "on_linked": 0}

    tg._count_album_file(
        album_files, {"album": album, "diffs": [], "current_meta": {"musicbrainz_albumid": "rel-A"}}
    )
    assert album_files["alb-1"] == {"scanned": 4, "on_linked": 1}


def test_mismatch_verdict_not_confirmed(db: Database, tmp_path: Path) -> None:
    from trackseerr.api.routes.library import tagging as tg

    path = _seed_tagged(db, tmp_path)
    _edit(path, originaldate=None, originalyear=None)
    _cache_mismatch_fp(db, "fl-1", path)

    f = db.get_library_file("fl-1")
    t = db.get_library_track("trk-1")
    fp_row = db.get_file_fingerprint("fl-1")
    assert f is not None and t is not None and fp_row is not None
    assert tg._retag_confirmed(db, f, t, [], fp_row) is False

    res = retag_library(db, safe_only=True)
    assert res["retagged"] == 0
    assert res["unconfirmed"] == 1
    assert _read(path, "originaldate") == []


def test_partial_stray_updates_finding_count_and_sample(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2, recording_id=True)
    p3 = _add_second_track_file(db, p1.parent, idx=3, recording_id=False)
    _patch_heal(monkeypatch)
    _edit(p2, musicbrainz_albumid="other-release")
    _edit(p3, musicbrainz_albumid="other-release")

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(p2, "musicbrainz_albumid") == ["mbid-album-1"]
    assert _read(p3, "musicbrainz_albumid") == ["other-release"]
    (finding,) = db.list_library_health_findings()
    assert finding["detail"]["file_count"] == 1
    sample_paths = [entry["path"] for entry in finding["detail"]["sample"]]
    assert len(sample_paths) == 1
    assert "track_3.flac" in sample_paths[0]
    assert not any("track_2.flac" in sp for sp in sample_paths)


def test_retag_library_read_only(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trackseerr.api.routes.library import tagging as tg

    path = _seed_tagged(db, tmp_path)
    _edit(path, originaldate=None, originalyear=None)
    monkeypatch.setattr(tg, "is_read_only", lambda: True)

    assert retag_library(db, safe_only=False) == {
        "scanned": 0, "retagged": 0, "unchanged": 0, "skipped": 0, "errors": 0,
    }
    assert retag_library(db, safe_only=True) == {
        "scanned": 0, "retagged": 0, "unchanged": 0, "skipped": 0, "errors": 0,
        "held_edition": 0, "held_review": 0, "unconfirmed": 0, "edition_findings": [],
    }
    assert _read(path, "originaldate") == []


def test_same_song_verdict_not_confirmed_even_with_matching_tag(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from trackseerr.api.routes.library import tagging as tg
    from trackseerr.rename_verification import SAME_SONG, verdict_for

    path = _seed_tagged(db, tmp_path)
    t = db.get_library_track("trk-1")
    f = db.get_library_file("fl-1")
    assert t is not None and f is not None

    st = os.stat(path)
    db.upsert_file_fingerprint({
        "file_id": "fl-1",
        "file_path": str(path),
        "size_bytes": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "status": "ok",
        "duration": 100.0,
        "fingerprint": "fp",
        "error": None,
        "matches": [
            {
                "recording_id": "99999999-9999-9999-9999-999999999999",
                "title": t["title"],
                "artist": "Daft Punk",
                "score": 0.99,
            }
        ],
    })
    fp_row = db.get_file_fingerprint("fl-1")
    assert fp_row is not None
    verdict = verdict_for(db, fp_row, t, str(path))
    assert verdict is not None and verdict["status"] == SAME_SONG

    assert tg._retag_confirmed(db, f, t, [], fp_row) is False

    _patch_heal(monkeypatch)
    _edit(path, musicbrainz_albumid="other-release")
    run = RunHandle()
    run_self_heal(db, _cfg(), run)
    assert _read(path, "musicbrainz_albumid") == ["other-release"]


def test_moved_file_keeps_acoustid_confirmation(db: Database, tmp_path: Path) -> None:
    from trackseerr.api.routes.library import tagging as tg
    from trackseerr.rename_verification import VERIFIED, verdict_for

    path = _seed_tagged(db, tmp_path)
    f = db.get_library_file("fl-1")
    t = db.get_library_track("trk-1")
    assert f is not None and t is not None
    st = path.stat()
    db.upsert_file_fingerprint({
        "file_id": "fl-1",
        "file_path": str(tmp_path / "old-folder" / path.name),
        "size_bytes": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "status": "ok",
        "duration": 100.0,
        "fingerprint": "fp",
        "error": None,
        "matches": [
            {
                "recording_id": t["mb_recording_id"],
                "title": t["title"],
                "artist": "Daft Punk",
                "score": 0.99,
            }
        ],
    })
    fp_row = db.get_file_fingerprint("fl-1")
    assert fp_row is not None
    verdict = verdict_for(db, fp_row, t, str(path), current_size=f.get("size_bytes"))
    assert verdict is not None and verdict["status"] == VERIFIED
    assert tg._retag_confirmed(db, f, t, [], fp_row) is True


def test_moved_file_size_changed_not_confirmed(db: Database, tmp_path: Path) -> None:
    from trackseerr.api.routes.library import tagging as tg
    from trackseerr.rename_verification import verdict_for

    path = _seed_tagged(db, tmp_path)
    f = db.get_library_file("fl-1")
    t = db.get_library_track("trk-1")
    assert f is not None and t is not None
    t_no_rec = {**t, "mb_recording_id": None}
    st = path.stat()
    db.upsert_file_fingerprint({
        "file_id": "fl-1",
        "file_path": str(tmp_path / "old-folder" / path.name),
        "size_bytes": st.st_size + 123,
        "mtime_ns": st.st_mtime_ns,
        "status": "ok",
        "duration": 100.0,
        "fingerprint": "fp",
        "error": None,
        "matches": [
            {
                "recording_id": t["mb_recording_id"],
                "title": t["title"],
                "artist": "Daft Punk",
                "score": 0.99,
            }
        ],
    })
    fp_row = db.get_file_fingerprint("fl-1")
    assert fp_row is not None
    assert verdict_for(db, fp_row, t_no_rec, str(path), current_size=f.get("size_bytes")) is None
    assert tg._retag_confirmed(db, f, t_no_rec, [], fp_row) is False


def test_retag_clears_edition_finding_when_fixed(db: Database, tmp_path: Path) -> None:
    from trackseerr.api.routes.library.tagging import retag_file_ids
    from trackseerr.library_health import record_edition_mismatch_findings

    path = _seed_tagged(db, tmp_path)
    _edit(path, musicbrainz_albumid="other-release")
    assert record_edition_mismatch_findings(
        db,
        [
            {
                "album_id": "alb-1",
                "album_title": "Discovery",
                "artist_name": "Daft Punk",
                "album_path": str(path.parent),
                "file_count": 1,
                "fields": ["musicbrainz_albumid"],
                "sample": [],
            }
        ],
        "2026-01-01T00:00:00+00:00",
    ) == 1

    res = retag_file_ids(db, None, ["fl-1"])

    assert res == {"retagged": 1, "errors": 0, "skipped": 0}
    assert db.list_library_health_findings() == []
    assert _read(path, "musicbrainz_albumid") == ["mbid-album-1"]


def test_retag_keeps_finding_when_other_file_still_differs(db: Database, tmp_path: Path) -> None:
    from trackseerr.api.routes.library.tagging import retag_file_ids
    from trackseerr.library_health import record_edition_mismatch_findings

    p1 = _seed_tagged(db, tmp_path)
    p2 = _add_second_track_file(db, p1.parent, idx=2)
    _edit(p1, musicbrainz_albumid="other-release")
    _edit(p2, musicbrainz_albumid="other-release")
    assert record_edition_mismatch_findings(
        db,
        [
            {
                "album_id": "alb-1",
                "album_title": "Discovery",
                "artist_name": "Daft Punk",
                "album_path": str(p1.parent),
                "file_count": 2,
                "fields": ["musicbrainz_albumid"],
                "sample": [],
            }
        ],
        "2026-01-01T00:00:00+00:00",
    ) == 1

    res = retag_file_ids(db, None, ["fl-1"])

    assert res == {"retagged": 1, "errors": 0, "skipped": 0}
    findings = db.list_library_health_findings()
    assert len(findings) == 1
    assert findings[0]["kind"] == KIND_EDITION_MISMATCH
    assert _read(p1, "musicbrainz_albumid") == ["mbid-album-1"]
    assert _read(p2, "musicbrainz_albumid") == ["other-release"]


def test_retag_with_no_finding_is_unaffected(db: Database, tmp_path: Path) -> None:
    from trackseerr.api.routes.library.tagging import retag_file_ids

    path = _seed_tagged(db, tmp_path)
    _edit(path, musicbrainz_albumid="other-release")

    res = retag_file_ids(db, None, ["fl-1"])

    assert res == {"retagged": 1, "errors": 0, "skipped": 0}
    assert db.list_library_health_findings() == []
