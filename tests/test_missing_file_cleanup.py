"""Tests for library-wide missing file record cleanup."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from trackseerr.item_history import TRIGGER_SCAN
from trackseerr.missing_file_cleanup import prune_missing_file_records
from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryFile, LibraryTrack
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "cleanup.db")
    yield database
    database.close()


def _seed_track_with_file(
    db: Database,
    *,
    artist_id: str = "art-1",
    album_id: str = "alb-1",
    index: int,
    file_path: Path,
    create_file: bool = True,
    quality_name: str = "FLAC",
    codec: str = "FLAC",
) -> tuple[str, str]:
    db.upsert_library_artist(LibraryArtist(id=artist_id, name="ZZ Top", path=str(file_path.parent.parent)))
    db.upsert_library_album(LibraryAlbum(id=album_id, artist_id=artist_id, title="Eliminator"))
    track_id = f"trk-{index}"
    file_id = f"fil-{index}"
    db.upsert_library_track(
        LibraryTrack(
            id=track_id,
            album_id=album_id,
            artist_id=artist_id,
            title=f"Track {index}",
            track_number=index,
            disc_number=1,
        )
    )
    if create_file:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(b"audio")
    db.upsert_library_file(
        LibraryFile(
            id=file_id,
            track_id=track_id,
            file_path=str(file_path),
            relative_path=file_path.name,
            codec=codec,
            quality_name=quality_name,
            size_bytes=5,
        )
    )
    return track_id, file_id


def test_checks_every_record_past_one_batch(db: Database, tmp_path: Path) -> None:
    root = tmp_path / "music"
    album_dir = root / "ZZ Top" / "Eliminator (1983)"
    album_dir.mkdir(parents=True)

    missing_indices = {2, 7}
    file_ids: dict[int, str] = {}
    for i in range(8):
        fpath = album_dir / f"{i:02d} - Track.flac"
        _, fid = _seed_track_with_file(
            db,
            index=i,
            file_path=fpath,
            create_file=(i not in missing_indices),
        )
        file_ids[i] = fid

    res = prune_missing_file_records(
        db,
        root=root,
        trigger=TRIGGER_SCAN,
        trigger_label="Library scan",
        batch_size=3,
    )

    assert res == {"removed": 2, "checked": 8, "outside_root": 0}
    remaining = {row["id"] for row in db.iter_library_file_rows(batch_size=3)}
    assert remaining == {file_ids[i] for i in range(8) if i not in missing_indices}


def test_aborts_when_root_missing(db: Database, tmp_path: Path) -> None:
    missing_root = tmp_path / "offline-music"
    fpath = missing_root / "Artist" / "Album" / "01 - Song.flac"
    _, fid = _seed_track_with_file(db, index=1, file_path=fpath, create_file=False)

    res = prune_missing_file_records(
        db,
        root=missing_root,
        trigger=TRIGGER_SCAN,
        trigger_label="Library scan",
    )

    assert res["removed"] == 0
    assert "skipped" in res
    assert db.get_library_file_by_path(str(fpath)) is not None
    assert [row["id"] for row in db.iter_library_file_rows()] == [fid]

    empty_root = tmp_path / "empty-music"
    empty_root.mkdir()
    res_empty = prune_missing_file_records(
        db,
        root=empty_root,
        trigger=TRIGGER_SCAN,
        trigger_label="Library scan",
    )
    assert res_empty["removed"] == 0
    assert "skipped" in res_empty


def test_aborts_when_too_many_missing(db: Database, tmp_path: Path) -> None:
    root = tmp_path / "music"
    album_dir = root / "Artist" / "Album"
    album_dir.mkdir(parents=True)

    for i in range(30):
        fpath = album_dir / f"{i:02d} - Song.flac"
        _seed_track_with_file(
            db,
            index=i,
            file_path=fpath,
            create_file=(i >= 26),
        )

    res = prune_missing_file_records(
        db,
        root=root,
        trigger=TRIGGER_SCAN,
        trigger_label="Library scan",
    )

    assert res["removed"] == 0
    assert res["missing"] == 26
    assert "skipped" in res
    assert len(list(db.iter_library_file_rows())) == 30


def test_outside_root_never_removed(db: Database, tmp_path: Path) -> None:
    root = tmp_path / "music"
    (root / "Artist" / "Album").mkdir(parents=True)
    inside = root / "Artist" / "Album" / "01 - Present.flac"
    outside = tmp_path / "other" / "02 - External.flac"

    _seed_track_with_file(db, index=1, file_path=inside, create_file=True)
    _seed_track_with_file(db, index=2, file_path=outside, create_file=False)

    res = prune_missing_file_records(
        db,
        root=root,
        trigger=TRIGGER_SCAN,
        trigger_label="Library scan",
    )

    assert res == {"removed": 0, "checked": 1, "outside_root": 1}
    assert db.get_library_file_by_path(str(outside)) is not None


def test_emits_file_missing_history(db: Database, tmp_path: Path) -> None:
    root = tmp_path / "music"
    album_dir = root / "ZZ Top" / "Eliminator (1983)"
    album_dir.mkdir(parents=True)

    present = album_dir / "01 - Gimme All Your Lovin.flac"
    missing = album_dir / "06 - Legs (2).flac"
    _seed_track_with_file(db, index=1, file_path=present, create_file=True)
    track_id, _ = _seed_track_with_file(
        db,
        index=6,
        file_path=missing,
        create_file=False,
        quality_name="Lossless",
        codec="FLAC",
    )

    res = prune_missing_file_records(
        db,
        root=root,
        trigger="scheduled",
        trigger_label="Library self-heal",
    )

    assert res == {"removed": 1, "checked": 2, "outside_root": 0}
    assert db.get_library_file_by_path(str(missing)) is None

    events = db.list_item_events("track", track_id)
    missing_events = [e for e in events if e["event"] == "file_missing"]
    assert len(missing_events) == 1
    ev = missing_events[0]
    assert ev["trigger"] == "scheduled"
    assert ev["trigger_label"] == "Library self-heal"
    assert ev["message"] == "Scanner found the file gone from disk"
    assert ev["details"]["path"] == str(missing)
    assert ev["details"]["quality"] == "Lossless"
    assert ev["details"]["codec"] == "FLAC"
