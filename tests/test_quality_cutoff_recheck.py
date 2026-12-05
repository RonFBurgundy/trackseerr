"""Tests for library file quality cutoff evaluation and manual recheck task."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from trackseerr.quality_cutoff import evaluate_file_cutoff, run_quality_cutoff_recheck
from trackseerr.storage import Database


@pytest.fixture
def test_db(tmp_path: Path):
    """Isolated Database instance in native library mode."""
    db = Database(str(tmp_path / "test_quality_cutoff.db"))
    db.upsert_user("user-1", "testuser", "test@example.com", is_admin=True)
    db.update_media_management_settings({"library_mode": "native"})
    try:
        yield db
    finally:
        db.close()


def _seed_file(
    db: Database,
    *,
    artist_id: str = "art-1",
    artist_name: str = "Radiohead",
    quality_profile_id: str | None = None,
    track_id: str = "trk-1",
    file_id: str = "file-1",
    file_path: str = "/music/Radiohead/OK Computer/01 Airbag.mp3",
    codec: str = "MP3",
    quality_name: str = "MP3 320",
    cutoff_met: bool = True,
) -> None:
    artist_payload: dict[str, object] = {"id": artist_id, "name": artist_name}
    if quality_profile_id is not None:
        artist_payload["quality_profile_id"] = quality_profile_id
    db.upsert_library_artist(artist_payload)
    db.upsert_library_album({"id": f"alb-{artist_id}", "artist_id": artist_id, "title": "OK Computer"})
    db.upsert_library_track(
        {
            "id": track_id,
            "album_id": f"alb-{artist_id}",
            "artist_id": artist_id,
            "title": f"Track {track_id}",
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": 240.0,
        }
    )
    db.upsert_library_file(
        {
            "id": file_id,
            "track_id": track_id,
            "file_path": file_path,
            "relative_path": Path(file_path).name,
            "codec": codec,
            "quality_name": quality_name,
            "size_bytes": 5_000_000,
            "cutoff_met": cutoff_met,
        }
    )


def _set_default_cutoff_flac(db: Database) -> dict[str, object]:
    """Ensure the default quality profile has cutoff set to FLAC 16bit."""
    default_prof = db.get_default_quality_profile()
    default_prof["cutoff"] = "FLAC 16bit"
    default_prof["upgrade_allowed"] = True
    return db.upsert_quality_profile(default_prof)


def test_mp3_under_flac_profile_flips_to_below_cutoff(test_db: Database):
    _set_default_cutoff_flac(test_db)
    _seed_file(
        test_db,
        file_id="file-mp3",
        codec="MP3",
        quality_name="MP3 320",
        cutoff_met=True,
    )

    counts = run_quality_cutoff_recheck(test_db)

    assert counts == {"checked": 1, "now_below_cutoff": 1, "now_meets_cutoff": 0, "quality_name_fixed": 0}
    row = test_db.get_library_file_by_path("/music/Radiohead/OK Computer/01 Airbag.mp3")
    assert row is not None
    assert row["cutoff_met"] is False


def test_flac_stays_met(test_db: Database):
    _set_default_cutoff_flac(test_db)
    _seed_file(
        test_db,
        file_id="file-flac",
        file_path="/music/Radiohead/OK Computer/01 Airbag.flac",
        codec="FLAC",
        quality_name="FLAC",
        cutoff_met=True,
    )

    counts = run_quality_cutoff_recheck(test_db)

    assert counts == {"checked": 1, "now_below_cutoff": 0, "now_meets_cutoff": 0, "quality_name_fixed": 0}
    row = test_db.get_library_file_by_path("/music/Radiohead/OK Computer/01 Airbag.flac")
    assert row is not None
    assert row["cutoff_met"] is True


def test_wrongly_unmet_flac_flips_back(test_db: Database):
    _set_default_cutoff_flac(test_db)
    _seed_file(
        test_db,
        file_id="file-flac-unmet",
        file_path="/music/Radiohead/OK Computer/01 Airbag.flac",
        codec="FLAC",
        quality_name="FLAC",
        cutoff_met=False,
    )

    counts = run_quality_cutoff_recheck(test_db)

    assert counts == {"checked": 1, "now_below_cutoff": 0, "now_meets_cutoff": 1, "quality_name_fixed": 0}
    row = test_db.get_library_file_by_path("/music/Radiohead/OK Computer/01 Airbag.flac")
    assert row is not None
    assert row["cutoff_met"] is True


def test_artist_profile_overrides_default(test_db: Database):
    default_prof = _set_default_cutoff_flac(test_db)
    mp3_prof = dict(default_prof)
    mp3_prof["id"] = "qp-mp3"
    mp3_prof["name"] = "MP3 320 Cutoff"
    mp3_prof["is_default"] = False
    mp3_prof["cutoff"] = "MP3 320"
    mp3_prof["items"] = [
        {"type": "quality", "quality": "FLAC 16bit", "allowed": True},
        {"type": "quality", "quality": "MP3 320", "allowed": True},
    ]
    test_db.upsert_quality_profile(mp3_prof)

    _seed_file(
        test_db,
        artist_id="art-mp3",
        artist_name="Daft Punk",
        quality_profile_id="qp-mp3",
        track_id="trk-mp3",
        file_id="file-mp3",
        file_path="/music/Daft Punk/Discovery/01 One More Time.mp3",
        codec="MP3",
        quality_name="MP3 320",
        cutoff_met=True,
    )

    counts = run_quality_cutoff_recheck(test_db)

    assert counts == {"checked": 1, "now_below_cutoff": 0, "now_meets_cutoff": 0, "quality_name_fixed": 0}
    row = test_db.get_library_file_by_path("/music/Daft Punk/Discovery/01 One More Time.mp3")
    assert row is not None
    assert row["cutoff_met"] is True


def test_second_run_changes_nothing(test_db: Database):
    _set_default_cutoff_flac(test_db)
    _seed_file(
        test_db,
        file_id="file-mp3",
        codec="MP3",
        quality_name="MP3 320",
        cutoff_met=True,
    )

    first = run_quality_cutoff_recheck(test_db)
    second = run_quality_cutoff_recheck(test_db)

    assert first == {"checked": 1, "now_below_cutoff": 1, "now_meets_cutoff": 0, "quality_name_fixed": 0}
    assert second == {"checked": 1, "now_below_cutoff": 0, "now_meets_cutoff": 0, "quality_name_fixed": 0}


def test_skipped_in_lidarr_mode(test_db: Database):
    test_db.update_media_management_settings({"library_mode": "lidarr"})
    _seed_file(test_db, cutoff_met=True)

    assert run_quality_cutoff_recheck(test_db) == {}


def test_stop_between_batches(test_db: Database):
    _set_default_cutoff_flac(test_db)
    _seed_file(
        test_db,
        track_id="trk-1",
        file_id="file-1",
        file_path="/music/Radiohead/OK Computer/01 Airbag.mp3",
        codec="MP3",
        quality_name="MP3 320",
        cutoff_met=True,
    )
    _seed_file(
        test_db,
        track_id="trk-2",
        file_id="file-2",
        file_path="/music/Radiohead/OK Computer/02 Paranoid Android.mp3",
        codec="MP3",
        quality_name="MP3 320",
        cutoff_met=True,
    )

    orig_iter = test_db.iter_library_files_for_cutoff

    def one_per_batch(batch_size: int = 500):
        return orig_iter(batch_size=1)

    checks = 0

    def stop_after_first() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 1

    with patch.object(test_db, "iter_library_files_for_cutoff", side_effect=one_per_batch):
        counts = run_quality_cutoff_recheck(test_db, should_stop=stop_after_first)

    assert counts == {"checked": 1, "now_below_cutoff": 1, "now_meets_cutoff": 0, "quality_name_fixed": 0}
    row1 = test_db.get_library_file_by_path("/music/Radiohead/OK Computer/01 Airbag.mp3")
    row2 = test_db.get_library_file_by_path("/music/Radiohead/OK Computer/02 Paranoid Android.mp3")
    assert row1 is not None and row1["cutoff_met"] is False
    assert row2 is not None and row2["cutoff_met"] is True


def test_evaluate_file_cutoff_none_profile():
    assert evaluate_file_cutoff("MP3 320", 1000, None, []) == (True, "MP3 320")
    assert evaluate_file_cutoff("", 0, None, []) == (True, "Unknown")


def test_mp3_file_labelled_flac_is_rescored_from_codec(test_db: Database):
    _set_default_cutoff_flac(test_db)
    _seed_file(
        test_db,
        file_id="file-mp3-mislabeled",
        file_path="/music/Radiohead/OK Computer/01 Airbag.mp3",
        codec="MP3",
        quality_name="FLAC 16bit",
        cutoff_met=True,
    )

    counts = run_quality_cutoff_recheck(test_db)

    assert counts == {"checked": 1, "now_below_cutoff": 1, "now_meets_cutoff": 0, "quality_name_fixed": 1}
    row = test_db.get_library_file_by_path("/music/Radiohead/OK Computer/01 Airbag.mp3")
    assert row is not None
    assert row["cutoff_met"] is False
    assert str(row["quality_name"]).startswith("MP3")


def test_flac_file_labelled_mp3_is_rescored_from_codec(test_db: Database):
    _set_default_cutoff_flac(test_db)
    _seed_file(
        test_db,
        file_id="file-flac-mislabeled",
        file_path="/music/Radiohead/OK Computer/01 Airbag.flac",
        codec="FLAC",
        quality_name="MP3 320",
        cutoff_met=False,
    )

    counts = run_quality_cutoff_recheck(test_db)

    assert counts == {"checked": 1, "now_below_cutoff": 0, "now_meets_cutoff": 1, "quality_name_fixed": 1}
    row = test_db.get_library_file_by_path("/music/Radiohead/OK Computer/01 Airbag.flac")
    assert row is not None
    assert row["cutoff_met"] is True
    assert str(row["quality_name"]).startswith("FLAC")
