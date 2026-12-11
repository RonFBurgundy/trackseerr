"""At home: physical copies on albums, digital plans, bulk edit, facet filter, smart collections."""

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_collecting_state import _client, _headers, _seed_album
from trackseerr.config import Config
from trackseerr.library_filters import LibraryFacetFilter, library_facets
from trackseerr.smart_collections import SmartRules
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "athome.db"))
    (tmp_path / "music").mkdir(exist_ok=True)
    database.update_media_management_settings({"root_folder_path": str(tmp_path / "music"), "library_mode": "native"})
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _album_row(db: Database, album_id: str) -> dict:
    row = db.get_library_album(album_id)
    assert row is not None
    return row


def test_rip_plan_marks_collecting_and_monitors(db: Database) -> None:
    _seed_album(db, monitored=False)
    assert db.set_album_physical("alb-1", ["cd", "vinyl"], "rip") is True
    assert db.get_album_physical(["alb-1"]) == {"alb-1": ["cd", "vinyl"]}
    row = _album_row(db, "alb-1")
    assert row["physical_plan"] == "rip"
    assert row["collecting_since"] is not None
    assert row["monitored"]


def test_download_plan_monitors_and_clears_collecting(db: Database) -> None:
    _seed_album(db, monitored=False)
    db.set_album_collecting("alb-1", True)
    db.set_album_physical("alb-1", ["cassette"], "download")
    row = _album_row(db, "alb-1")
    assert row["collecting_since"] is None
    assert row["monitored"]
    assert row["monitored_by_hand"]


def test_none_plan_unmonitors_by_hand(db: Database) -> None:
    _seed_album(db, monitored=True)
    db.set_album_collecting("alb-1", True)
    db.set_album_physical("alb-1", ["cd"], "none")
    row = _album_row(db, "alb-1")
    assert row["collecting_since"] is None
    assert not row["monitored"]
    assert row["physical_plan"] == "none"


def test_clearing_formats_keeps_monitoring_and_collecting(db: Database) -> None:
    _seed_album(db, monitored=False)
    db.set_album_physical("alb-1", ["cd"], "rip")
    db.set_album_physical("alb-1", [], None)
    row = _album_row(db, "alb-1")
    assert row["physical_plan"] is None
    assert row["collecting_since"] is not None
    assert row["monitored"]
    assert db.get_album_physical(["alb-1"]) == {}


def test_formats_need_a_plan_and_missing_album(db: Database) -> None:
    _seed_album(db)
    with pytest.raises(ValueError):
        db.set_album_physical("alb-1", ["cd"], None)
    assert db.set_album_physical("nope", ["cd"], "rip") is False


def test_put_physical_route_and_records(db: Database, config: Config) -> None:
    _seed_album(db)
    client: TestClient = _client(db, config)
    headers = _headers(db, config)
    res = client.put("/api/library/albums/alb-1/physical", json={"formats": ["cd"], "plan": "download"}, headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["physical_formats"] == ["cd"]
    assert body["physical_plan"] == "download"

    listed = client.get("/api/library/albums", headers=headers).json()
    assert listed[0]["physical_formats"] == ["cd"]
    assert listed[0]["physical_plan"] == "download"

    assert client.get("/api/library/albums/alb-1", headers=headers).json()["physical_formats"] == ["cd"]


def test_put_physical_route_validation_and_404(db: Database, config: Config) -> None:
    _seed_album(db)
    client = _client(db, config)
    headers = _headers(db, config)
    assert client.put("/api/library/albums/alb-1/physical", json={"formats": ["cd"]}, headers=headers).status_code == 422
    assert client.put("/api/library/albums/alb-1/physical", json={"formats": ["dat"], "plan": "rip"}, headers=headers).status_code == 422
    assert client.put("/api/library/albums/zzz/physical", json={"formats": ["cd"], "plan": "rip"}, headers=headers).status_code == 404


def test_put_physical_lidarr_mode_409(db: Database, config: Config) -> None:
    db.update_media_management_settings({"library_mode": "lidarr"})
    client = _client(db, config)
    res = client.put("/api/library/albums/alb-1/physical", json={"formats": ["cd"], "plan": "rip"}, headers=_headers(db, config))
    assert res.status_code == 409


def test_bulk_edit_physical_and_monitored(db: Database, config: Config) -> None:
    _seed_album(db, album_id="alb-1", track_ids=("t1",))
    _seed_album(db, album_id="alb-2", album_title="Kid A", track_ids=("t2",), monitored=False)
    client = _client(db, config)
    headers = _headers(db, config)

    res = client.post(
        "/api/library/albums/bulk-edit",
        json={"album_ids": ["alb-1", "alb-2"], "physical_formats": ["vinyl"], "physical_plan": "rip"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    assert res.json()["albums_updated"] == 2
    assert db.get_album_physical(["alb-1", "alb-2"]) == {"alb-1": ["vinyl"], "alb-2": ["vinyl"]}
    assert _album_row(db, "alb-2")["collecting_since"] is not None

    # Existing behaviour: monitored alone still works.
    res = client.post("/api/library/albums/bulk-edit", json={"album_ids": ["alb-1"], "monitored": False}, headers=headers)
    assert res.status_code == 200
    assert not _album_row(db, "alb-1")["monitored"]

    # Neither field given.
    assert client.post("/api/library/albums/bulk-edit", json={"album_ids": ["alb-1"]}, headers=headers).status_code == 400
    # Formats without plan.
    bad = client.post(
        "/api/library/albums/bulk-edit", json={"album_ids": ["alb-1"], "physical_formats": ["cd"]}, headers=headers
    )
    assert bad.status_code == 422


def test_bulk_edit_physical_lidarr_409(db: Database, config: Config) -> None:
    db.update_media_management_settings({"library_mode": "lidarr"})
    client = _client(db, config)
    res = client.post(
        "/api/library/albums/bulk-edit",
        json={"album_ids": ["1"], "physical_formats": ["cd"], "physical_plan": "rip"},
        headers=_headers(db, config),
    )
    assert res.status_code == 409


def _two_albums(db: Database) -> None:
    _seed_album(db, artist_id="art-1", album_id="alb-1", track_ids=("t1",))
    _seed_album(db, artist_id="art-2", artist_name="Björk", album_id="alb-2", album_title="Homogenic", track_ids=("t2",))
    db.set_album_physical("alb-1", ["cd"], "rip")
    db.set_album_physical("alb-2", ["vinyl"], "none")


def test_facet_filter_albums_artists_tracks(db: Database, config: Config) -> None:
    _two_albums(db)
    client = _client(db, config)
    headers = _headers(db, config)
    albums = client.get("/api/library/albums/paged?physical_format=cd", headers=headers).json()["records"]
    assert [a["id"] for a in albums] == ["alb-1"]
    artists = client.get("/api/library/artists/paged?physical_format=vinyl", headers=headers)
    assert artists.status_code == 200, artists.text
    assert [a["id"] for a in artists.json()["records"]] == ["art-2"]
    tracks = client.get("/api/library/tracks/paged?physical_format=cd", headers=headers)
    assert tracks.status_code == 200, tracks.text
    assert [t["id"] for t in tracks.json()["records"]] == ["t1"]
    assert client.get("/api/library/albums/paged?physical_format=dat", headers=headers).status_code == 422


def test_facets_endpoint_counts_physical_formats(db: Database) -> None:
    _two_albums(db)
    db.set_album_physical("alb-2", ["vinyl", "cd"], "none")
    counts = {row["value"]: row["count"] for row in library_facets(db)["physical_formats"]}
    assert counts == {"cd": 2, "vinyl": 1}


def test_facet_filter_dict_roundtrip_and_validation() -> None:
    f = LibraryFacetFilter(physical_formats=("CD", " vinyl "))
    assert f.physical_formats == ("cd", "vinyl")
    assert not f.is_empty()
    assert LibraryFacetFilter.from_dict(f.to_dict()) == f
    with pytest.raises(ValueError):
        LibraryFacetFilter(physical_formats=("dat",))


def test_smart_collection_physical_roundtrip_and_preview(db: Database, config: Config) -> None:
    _two_albums(db)
    rules = SmartRules(filter=LibraryFacetFilter(physical_formats=("cd",)), sort="random", limit=10)
    assert SmartRules.from_json(rules.to_json()).filter.physical_formats == ("cd",)

    for tid, path in (("t1", "/m/1.flac"), ("t2", "/m/2.flac")):
        db.upsert_library_file(
            {"track_id": tid, "file_path": path, "relative_path": path[3:], "codec": "flac", "quality_name": "FLAC"}
        )
    client = _client(db, config)
    res = client.post(
        "/api/smart-collections/preview",
        json={"physical_formats": ["cd"]},
        headers=_headers(db, config),
    )
    assert res.status_code == 200, res.text
    assert res.json()["track_count"] == 1


def test_bulk_edit_add_mode_keeps_existing_formats(db: Database, config: Config) -> None:
    _seed_album(db, album_id="alb-1", track_ids=("t1",))
    _seed_album(db, album_id="alb-2", album_title="Kid A", track_ids=("t2",))
    client = _client(db, config)
    headers = _headers(db, config)
    db.set_album_physical("alb-1", ["vinyl"], "download")

    res = client.post(
        "/api/library/albums/bulk-edit",
        json={"album_ids": ["alb-1", "alb-2"], "physical_formats": ["cd"], "physical_mode": "add"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    assert db.get_album_physical(["alb-1", "alb-2"]) == {"alb-1": ["cd", "vinyl"], "alb-2": ["cd"]}
    assert _album_row(db, "alb-1")["collecting_since"] is None  # kept its download plan
    assert _album_row(db, "alb-2")["collecting_since"] is not None  # no plan before: cd defaults to rip


def test_bulk_edit_replace_mode_still_replaces(db: Database, config: Config) -> None:
    _seed_album(db, album_id="alb-1", track_ids=("t1",))
    client = _client(db, config)
    headers = _headers(db, config)
    db.set_album_physical("alb-1", ["vinyl"], "rip")
    res = client.post(
        "/api/library/albums/bulk-edit",
        json={"album_ids": ["alb-1"], "physical_formats": ["cd"], "physical_plan": "rip"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    assert db.get_album_physical(["alb-1"]) == {"alb-1": ["cd"]}


def test_artist_detail_albums_carry_at_home_and_source_fields(db: Database, config: Config) -> None:
    _seed_album(db, track_ids=("t1",))
    db.set_album_physical("alb-1", ["cd", "vinyl"], "rip")
    db.upsert_library_file(
        {
            "track_id": "t1",
            "file_path": "/m/1.flac",
            "relative_path": "1.flac",
            "codec": "FLAC",
            "source": "purchase",
            "source_store": "bandcamp",
        }
    )
    client, headers = _client(db, config), _headers(db, config)
    albums = client.get("/api/library/artists/art-1", headers=headers).json()["albums"]
    assert albums[0]["physical_formats"] == ["cd", "vinyl"]
    assert albums[0]["physical_plan"] == "rip"
    assert albums[0]["file_sources"] == ["purchase"]
    assert albums[0]["file_source_stores"] == ["bandcamp"]
