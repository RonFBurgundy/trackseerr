"""Tests for keeping the file's credited artist name when MusicBrainz artist IDs match."""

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
from trackseerr.library_self_heal import run_self_heal
from trackseerr.storage import Database
from trackseerr.tag_recipe import VARIOUS_ARTISTS_MBID, keep_credited_artist_names
from trackseerr.task_manager import RunHandle


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "credited_artist.db")
    yield database
    database.close()


def _seed_tagged(db: Database, tmp_path: Path, *, recording_id: bool = True) -> Path:
    """One catalog track + FLAC fully tagged from the catalog (written by a normal full retag)."""
    path = _setup_library_track(db, tmp_path / "music" / "Daft Punk" / "Discovery", artist_name="Elio Mei")[1]
    if not recording_id:
        db.conn.execute("UPDATE library_tracks SET mb_recording_id = NULL WHERE id = 'trk-1'")
        db.conn.commit()
    res = retag_library(db)
    assert res["retagged"] == 1 and res["errors"] == 0
    return path


def _credit_track_to_other_name(db: Database) -> None:
    """MusicBrainz credits this track to 'Madilyn Mei' under the library artist's own MBID."""
    db.replace_track_artists(
        "trk-1",
        [{"artist_name": "Madilyn Mei", "artist_mbid": "mbid-artist-1", "join_phrase": ""}],
    )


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


def _heal_with_group(monkeypatch: pytest.MonkeyPatch, release_ids: list[str]) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(lsh, "get_shared_enricher", lambda d: _FakeEnricher(release_ids))
    monkeypatch.setattr(
        lsh,
        "apply_edition",
        lambda d, e, album_id, release_id, **kw: calls.append((album_id, release_id)) or {},
    )
    return calls


def _cfg() -> Config:
    return Config(plex_url="http://plex.invalid:32400", plex_token="t")


def _library_artist(db: Database, name: str = "Elio Mei", mbid: str = "X") -> None:
    db.upsert_library_artist({"id": "art-x", "name": name, "mbid": mbid, "monitored": True})


def test_keep_name_when_artist_id_matches(db: Database) -> None:
    _library_artist(db)
    current = {"artist": "Elio Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Elio"}
    tags = {"artist": "Madilyn Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Madilyn"}

    result = keep_credited_artist_names(db, current, tags)

    assert result["artist"] == "Elio Mei"
    assert result["artistsort"] == "Mei, Elio"
    assert tags["artist"] == "Madilyn Mei"


def test_misspelled_name_with_right_id_is_corrected(db: Database) -> None:
    _library_artist(db)
    current = {"artist": "Elio Mie", "musicbrainz_artistid": "X", "artistsort": "Mie, Elio"}
    tags = {"artist": "Madilyn Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Madilyn"}

    result = keep_credited_artist_names(db, current, tags)

    assert result["artist"] == "Madilyn Mei"
    assert result["artistsort"] == "Mei, Madilyn"


def test_no_library_row_uses_catalog_name(db: Database) -> None:
    current = {"artist": "Elio Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Elio"}
    tags = {"artist": "Madilyn Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Madilyn"}

    result = keep_credited_artist_names(db, current, tags)

    assert result["artist"] == "Madilyn Mei"
    assert result["artistsort"] == "Mei, Madilyn"


def test_name_compare_ignores_case_and_accents(db: Database) -> None:
    _library_artist(db)
    current = {"artist": "ELIO M\u00c9I", "musicbrainz_artistid": "X", "artistsort": "Mei, Elio"}
    tags = {"artist": "Madilyn Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Madilyn"}

    result = keep_credited_artist_names(db, current, tags)

    assert result["artist"] == "ELIO M\u00c9I"


def test_lookup_is_cached_per_id(db: Database) -> None:
    _library_artist(db)
    cache: dict[str, str | None] = {}
    current = {"artist": "Elio Mei", "musicbrainz_artistid": "X"}
    tags = {"artist": "Madilyn Mei", "musicbrainz_artistid": "X"}

    keep_credited_artist_names(db, current, tags, name_cache=cache)

    assert cache == {"x": "Elio Mei"}


def test_catalog_name_when_artist_id_differs(db: Database) -> None:
    _library_artist(db)
    current = {"artist": "Elio Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Elio"}
    tags = {"artist": "Madilyn Mei", "musicbrainz_artistid": "Y", "artistsort": "Mei, Madilyn"}

    result = keep_credited_artist_names(db, current, tags)

    assert result["artist"] == "Madilyn Mei"
    assert result["artistsort"] == "Mei, Madilyn"


def test_catalog_name_when_file_has_no_artist_id(db: Database) -> None:
    _library_artist(db)
    tags = {"artist": "Madilyn Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Madilyn"}

    for current in (
        {"artist": "Elio Mei", "musicbrainz_artistid": ""},
        {"artist": "Elio Mei"},
    ):
        result = keep_credited_artist_names(db, current, tags)
        assert result["artist"] == "Madilyn Mei"
        assert result["artistsort"] == "Mei, Madilyn"


def test_feat_formatting_still_applies(db: Database) -> None:
    _library_artist(db)
    current = {"artist": "Elio Mei", "musicbrainz_artistid": "X", "artistsort": "Mei, Elio"}
    tags = {"artist": "Elio Mei feat. Someone", "musicbrainz_artistid": "X", "artistsort": "Mei, Elio"}

    result = keep_credited_artist_names(db, current, tags)

    assert result["artist"] == "Elio Mei feat. Someone"


def test_album_artist_kept_when_albumartist_id_matches(db: Database) -> None:
    _library_artist(db)
    current = {
        "album_artist": "Elio Mei",
        "musicbrainz_albumartistid": "X",
        "albumartistsort": "Mei, Elio",
    }
    tags = {
        "albumartist": "Madilyn Mei",
        "musicbrainz_albumartistid": "X",
        "albumartistsort": "Mei, Madilyn",
    }

    result = keep_credited_artist_names(db, current, tags)

    assert result["albumartist"] == "Elio Mei"
    assert result["albumartistsort"] == "Mei, Elio"


def test_various_artists_id_never_keeps_file_name(db: Database) -> None:
    _library_artist(db, name="Old Album Artist", mbid=VARIOUS_ARTISTS_MBID)
    current_album = {"albumartist": "Old Album Artist", "musicbrainz_albumartistid": VARIOUS_ARTISTS_MBID}
    tags_album = {"albumartist": "Various Artists", "musicbrainz_albumartistid": VARIOUS_ARTISTS_MBID}
    assert keep_credited_artist_names(db, current_album, tags_album)["albumartist"] == "Various Artists"

    current_artist = {"artist": "Old Artist", "musicbrainz_artistid": VARIOUS_ARTISTS_MBID}
    tags_artist = {"artist": "Various Artists", "musicbrainz_artistid": VARIOUS_ARTISTS_MBID}
    assert keep_credited_artist_names(db, current_artist, tags_artist)["artist"] == "Various Artists"


def test_retag_preview_no_artist_diff_for_renamed_artist(db: Database, tmp_path: Path) -> None:
    path = _seed_tagged(db, tmp_path)
    _edit(path, artist="Elio Mei", albumartist="Elio Mei", artistsort="Mei, Elio", albumartistsort="Mei, Elio")
    _credit_track_to_other_name(db)

    res = retag_library(db, None, safe_only=True)

    assert res["held_review"] == 0
    assert res["errors"] == 0
    assert _read(path, "artist") == ["Elio Mei"]


def test_self_heal_retags_stray_with_old_artist_credit(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seed_tagged(db, tmp_path)
    db.conn.execute("UPDATE library_files SET source = 'download' WHERE id = 'fl-1'")
    db.conn.commit()
    _patch_heal(monkeypatch)
    _heal_with_group(monkeypatch, ["different-group-only"])
    _edit(path, musicbrainz_albumid="other-release", artist="Elio Mei", albumartist="Elio Mei")
    _credit_track_to_other_name(db)

    run = RunHandle()
    run_self_heal(db, _cfg(), run)

    assert _read(path, "musicbrainz_albumid") == ["mbid-album-1"]
    assert _read(path, "artist") == ["Elio Mei"]
    assert db.list_library_health_findings() == []
    assert "strays_fixed=1" in (run.message or "")


def test_finding_3_manual_import_keeps_credited_artist_name(db: Database, tmp_path: Path) -> None:
    from types import SimpleNamespace
    from trackseerr.api.routes.library.manual_import import _manual_import_tags

    _seed_tagged(db, tmp_path)
    _credit_track_to_other_name(db)
    artist = db.get_library_artist("art-1")
    album = db.get_library_album("alb-1")
    track = db.get_library_track("trk-1")
    assert artist is not None and album is not None and track is not None

    run = SimpleNamespace(db=db, media_settings=db.get_media_management_settings())
    meta = {
        "title": track["title"],
        "artist": "Elio Mei",
        "artistsort": "Mei, Elio",
        "musicbrainz_artistid": "mbid-artist-1",
        "album": album["title"],
    }
    tags = _manual_import_tags(run, meta, artist, album, track)  # type: ignore[arg-type]
    assert tags["artist"] == "Elio Mei"
    assert tags["artistsort"] == "Mei, Elio"
