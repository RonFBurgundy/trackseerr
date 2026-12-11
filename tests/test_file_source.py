"""Where each library file came from: provenance mapping, stamping, backfill, album records, facet filter."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Optional
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests.test_collecting_state import _client, _headers, _seed_album
from tests.test_inbox_import import (
    _age_files,
    _flac,
    _inspect_map,
    _reset_inbox_state,  # noqa: F401 - autouse fixture the inbox helpers rely on
    _run_settled,
    _seed_library,
)
from trackseerr.acquisition_catalog import ImportCatalogMixin
from trackseerr.config import Config
from trackseerr.file_source import SOURCES, source_from_provenance
from trackseerr.item_history import (
    TRIGGER_MANUAL_IMPORT,
    TRIGGER_REQUEST,
    TRIGGER_SCAN,
    TRIGGER_SYSTEM,
    TRIGGER_USER,
    GrabTrigger,
    provenance,
)
from trackseerr.library_filters import LibraryFacetFilter, library_facets
from trackseerr.models import LibraryFile
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "source.db"))
    (tmp_path / "music").mkdir(exist_ok=True)
    database.update_media_management_settings({"root_folder_path": str(tmp_path / "music"), "library_mode": "native"})
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _file(track_id: str, name: str = "a.flac", **extra: object) -> dict:
    return {"track_id": track_id, "file_path": f"/m/{name}", "relative_path": name, "codec": "FLAC", **extra}


def _source_of(db: Database, track_id: str) -> tuple[Optional[str], Optional[str]]:
    row = db.get_library_file_for_track(track_id)
    assert row is not None
    return row["source"], row["source_store"]


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (None, (None, None)),
        (GrabTrigger(kind=TRIGGER_SCAN), (None, None)),
        (GrabTrigger(kind=TRIGGER_USER), (None, None)),
        (GrabTrigger(kind=TRIGGER_SYSTEM), (None, None)),
        (GrabTrigger(kind="something_new"), (None, None)),
        (GrabTrigger(kind=TRIGGER_REQUEST), ("download", None)),
        (GrabTrigger(kind="wanted", ref="x"), ("download", None)),
        (GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="rip"), ("rip", None)),
        (GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="purchase:bandcamp"), ("purchase", "bandcamp")),
        (GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="purchase"), ("purchase", None)),
        (GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="purchase:"), ("purchase", None)),
        (GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="inbox"), ("inbox", None)),
        (GrabTrigger(kind=TRIGGER_MANUAL_IMPORT), ("manual", None)),
        (GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="something-else"), ("manual", None)),
    ],
)
def test_source_from_provenance_table(trigger: Optional[GrabTrigger], expected: tuple) -> None:
    assert source_from_provenance(trigger) == expected
    assert expected[0] is None or expected[0] in SOURCES


def test_insert_stamps_source_for_each_provenance(db: Database) -> None:
    _seed_album(db, track_ids=("t1", "t2", "t3", "t4"))
    with provenance(GrabTrigger(kind=TRIGGER_REQUEST)):
        db.upsert_library_file(_file("t1", "1.flac"))
    with provenance(GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="purchase:bandcamp")):
        db.upsert_library_file(_file("t2", "2.flac"))
    with provenance(GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="rip")):
        db.upsert_library_files_batch([_file("t3", "3.flac")])
    db.upsert_library_file(_file("t4", "4.flac"))  # a scan: no provenance
    assert _source_of(db, "t1") == ("download", None)
    assert _source_of(db, "t2") == ("purchase", "bandcamp")
    assert _source_of(db, "t3") == ("rip", None)
    assert _source_of(db, "t4") == (None, None)


def test_explicit_source_on_record_wins(db: Database) -> None:
    _seed_album(db, track_ids=("t1",))
    with provenance(GrabTrigger(kind=TRIGGER_REQUEST)):
        db.upsert_library_file(_file("t1", source="purchase", source_store="qobuz"))
    assert _source_of(db, "t1") == ("purchase", "qobuz")


def test_upgrade_replaces_source_and_scan_keeps_it(db: Database) -> None:
    _seed_album(db, track_ids=("t1",))
    with provenance(GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="purchase:bandcamp")):
        saved = db.upsert_library_file(_file("t1"))
    # A later scan of the same file has no provenance: the known source is kept, store included.
    db.upsert_library_file({**_file("t1"), "id": saved["id"], "size_bytes": 5})
    assert _source_of(db, "t1") == ("purchase", "bandcamp")
    # An upgrade download replaces it.
    with provenance(GrabTrigger(kind=TRIGGER_REQUEST)):
        db.upsert_library_file({**_file("t1"), "id": saved["id"]})
    assert _source_of(db, "t1") == ("download", None)


def test_library_file_dataclass_carries_source(db: Database) -> None:
    _seed_album(db, track_ids=("t1",))
    db.upsert_library_file(
        LibraryFile(id="f1", track_id="t1", file_path="/m/a.flac", relative_path="a.flac", codec="FLAC",
                    source="rip")
    )
    assert _source_of(db, "t1") == ("rip", None)


def test_backfill_marks_downloaded_and_manual_files(db: Database) -> None:
    _seed_album(db, track_ids=("t1", "t2", "t3"))
    for tid in ("t1", "t2", "t3"):
        db.upsert_library_file(_file(tid, f"{tid}.flac"))
    db.conn.execute(
        "INSERT INTO download_history (id, event, track_id) VALUES ('h1', 'imported', 't1')"
    )
    db.conn.execute(
        "INSERT INTO item_events (event, track_id, \"trigger\", trigger_ref) "
        "VALUES ('imported', 't2', 'manual_import', 'purchase:qobuz')"
    )
    db.conn.commit()
    cur = db.conn.cursor()
    db._migration_v126(cur)
    db._migration_v126(cur)  # safe to run twice
    db.conn.commit()
    assert _source_of(db, "t1") == ("download", None)
    assert _source_of(db, "t2") == ("purchase", "qobuz")
    assert _source_of(db, "t3") == (None, None)


def test_album_file_sources_batched_and_on_records(db: Database, config: Config) -> None:
    _seed_album(db, track_ids=("t1", "t2"))
    with provenance(GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="purchase:bandcamp")):
        db.upsert_library_file(_file("t1", "1.flac"))
    with provenance(GrabTrigger(kind=TRIGGER_REQUEST)):
        db.upsert_library_file(_file("t2", "2.flac"))
    assert db.get_album_file_sources(["alb-1", "nope"]) == {"alb-1": (["download", "purchase"], ["bandcamp"])}
    client, headers = _client(db, config), _headers(db, config)
    detail = client.get("/api/library/albums/alb-1", headers=headers).json()
    assert detail["file_sources"] == ["download", "purchase"]
    assert detail["file_source_stores"] == ["bandcamp"]
    by_track = {t["id"]: t["file"] for t in detail["tracks"]}
    assert by_track["t1"]["source"] == "purchase" and by_track["t1"]["source_store"] == "bandcamp"
    listed = client.get("/api/library/albums/paged", headers=headers).json()["records"]
    assert listed[0]["file_sources"] == ["download", "purchase"]


def test_source_facet_filter_and_counts(db: Database, config: Config) -> None:
    _seed_album(db, artist_id="art-1", album_id="alb-1", track_ids=("t1",))
    _seed_album(db, artist_id="art-2", artist_name="Bjork", album_id="alb-2", album_title="Homogenic", track_ids=("t2",))
    with provenance(GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="rip")):
        db.upsert_library_file(_file("t1", "1.flac"))
    with provenance(GrabTrigger(kind=TRIGGER_REQUEST)):
        db.upsert_library_file(_file("t2", "2.flac"))
    client, headers = _client(db, config), _headers(db, config)
    albums = client.get("/api/library/albums/paged?source=rip", headers=headers).json()["records"]
    assert [a["id"] for a in albums] == ["alb-1"]
    artists = client.get("/api/library/artists/paged?source=download", headers=headers).json()["records"]
    assert [a["id"] for a in artists] == ["art-2"]
    tracks = client.get("/api/library/tracks/paged?source=rip", headers=headers).json()["records"]
    assert [t["id"] for t in tracks] == ["t1"]
    assert client.get("/api/library/albums/paged?source=teleport", headers=headers).status_code == 422
    assert {r["value"]: r["count"] for r in library_facets(db)["sources"]} == {"rip": 1, "download": 1}


def test_facet_filter_dict_roundtrip_and_validation() -> None:
    f = LibraryFacetFilter(sources=("RIP", " purchase "))
    assert f.sources == ("rip", "purchase")
    assert not f.is_empty()
    assert LibraryFacetFilter.from_dict(f.to_dict()) == f
    with pytest.raises(ValueError):
        LibraryFacetFilter(sources=("teleport",))


def test_inbox_purchase_import_stamps_purchase_and_store(db: Database, tmp_path: Path) -> None:
    _music, inbox_dir = _seed_library(db, tmp_path)
    folder = inbox_dir / "purchase" / "bandcamp" / "Discovery"
    f1, f2 = folder / "01 - One More Time.flac", folder / "02 - Aerodynamic.flac"
    _flac(f1)
    _flac(f2)
    _age_files(folder, 600)
    inspect = _inspect_map(
        {f1.name: {"title": "One More Time", "track_number": 1}, f2.name: {"title": "Aerodynamic", "track_number": 2}}
    )
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        res = _run_settled(db)
    assert res.imported_files == 2
    assert _source_of(db, "trk-1") == ("purchase", "bandcamp")
    assert _source_of(db, "trk-2") == ("purchase", "bandcamp")


@pytest.mark.parametrize("kind", [TRIGGER_SCAN, TRIGGER_USER, TRIGGER_SYSTEM])
def test_scans_and_admin_actions_never_stamp_or_overwrite(db: Database, kind: str) -> None:
    _seed_album(db, track_ids=("t1", "t2"))
    with provenance(GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref="purchase:bandcamp")):
        saved = db.upsert_library_file(_file("t1", "1.flac"))
    with provenance(GrabTrigger(kind=kind)):
        db.upsert_library_file({**_file("t1", "1.flac"), "id": saved["id"], "size_bytes": 9})  # rename/relink/rescan
        db.upsert_library_files_batch([_file("t2", "2.flac")])
    assert _source_of(db, "t1") == ("purchase", "bandcamp")
    assert _source_of(db, "t2") == (None, None)


def test_native_download_import_stamps_download(db: Database, tmp_path: Path) -> None:
    _seed_album(db, track_ids=("t1",))
    root = tmp_path / "music"
    placed = root / "Radiohead" / "OK Computer" / "01 Track 1.flac"
    _flac(placed)
    track = db.get_library_track("t1")
    job = SimpleNamespace(
        root_path=root,
        placed_to_track={str(placed.resolve()): track},
        target_album=db.get_library_album("alb-1"),
        item={"id": "dl-1", "title": "Radiohead - OK Computer FLAC", "artist": "Radiohead", "size_bytes": 1},
        req=None,
        imported_paths=[str(placed.resolve())],
        recycled_in_place={},
        replacement_issue_id=None,
        replaced_retired=[],
        replaced_kept=[],
    )
    ctx = SimpleNamespace(media_settings={"library_mode": "native"})
    # No ambient provenance here (the real import path has none), so the explicit stamp must do it.
    with patch("trackseerr.acquisition_catalog.inspect_audio_file", return_value={"codec": "FLAC"}):
        ImportCatalogMixin()._upsert_catalog_for_file(db, ctx, job, str(placed.resolve()), {})
    assert _source_of(db, "t1") == ("download", None)
