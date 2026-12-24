"""Imports (downloads, Manual Import, Inbox) write the tags Retag expects, so a fresh file shows no Retag diff."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

from trackseerr import inbox as inbox_mod
from trackseerr.api.routes.library import tagging
from trackseerr.models import LibraryAlbum, LibraryTrack
from trackseerr.storage import Database

from tests.test_inbox_import import (  # noqa: F401  (fixtures + helpers)
    _age_files, _inspect_map, _reset_inbox_state, _seed_library, _flac as _inbox_flac,
)
from tests.test_manual_import_hold import (  # noqa: F401  (fixtures + helpers)
    MATCHED, _commit, _flac, _held_download, _item, _run_worker, _seed, client, config, db, headers,
)

_DB_ONLY = {"tag_sort_names": True, "tag_genre": "off"}


class _Capture:
    """Records the tags dict handed to ``write_audio_tags`` (the file bytes are not real audio)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, path: Any, tags: dict[str, Any] | None = None, *args: Any, **kwargs: Any) -> bool:
        self.calls.append(dict(tags if tags is not None else kwargs.get("tags") or {}))
        return True


def _as_current_meta(written: dict[str, Any]) -> dict[str, Any]:
    """What ``inspect_audio_file`` would report for a file carrying exactly ``written``."""
    return {meta_key: written[tag_key] for tag_key, meta_key in tagging.TAG_DIFF_FIELDS if tag_key in written}


def _retag_diffs(db: Database, track_id: str, written: dict[str, Any]) -> list[dict[str, Any]]:
    """The Retag preview evaluation for a track whose file carries ``written``."""
    settings = db.get_media_management_settings()
    track = db.get_library_track(track_id)
    album = db.get_library_album(track["album_id"])
    artist = db.get_library_artist(album["artist_id"])
    total_discs = tagging._album_total_discs(db, album["id"])
    base = tagging._resolve_retag_album_artist_mbid(db, album, artist)
    name, mbid = tagging._resolve_retag_album_artist(db, None, album, artist, settings, base)
    proposed = tagging._retag_tags(
        db, None, album, artist, track, settings,
        total_discs=total_discs, album_artist_name=name, album_artist_mbid=mbid,
    )
    return tagging._compute_tag_diffs(_as_current_meta(written), proposed, id3_version=None)


def _enrich_catalog(db: Database) -> None:
    db.upsert_library_album(LibraryAlbum(
        id="alb-1", artist_id="art-1", title="Discovery", year=2001, total_tracks=14,
        mb_release_id="rel-1", mb_release_group_id="rg-1", release_date="2001-03-12",
    ))
    db.upsert_library_track(LibraryTrack(
        id="trk-2", album_id="alb-1", artist_id="art-1", title="Aerodynamic",
        track_number=2, disc_number=1, mb_recording_id="rec-2",
    ))


def _download_tags(tmp_path: Path, db: Database, *, seeded: bool = False, **settings: Any) -> dict[str, Any]:
    music, staging, *_ = (_seed(db, tmp_path) if not seeded else (None, tmp_path / "staging"))
    _enrich_catalog(db)
    db.update_media_management_settings({"write_audio_tags": True, "embed_artwork": False, **settings})
    dl = staging / "Daft.Punk.Discovery.FLAC"
    _flac(dl / "good.flac")
    cap = _Capture()
    with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=cap):
        _run_worker(db, dl, staging, {"good.flac": MATCHED})
    assert len(cap.calls) == 1
    return cap.calls[0]


def test_download_import_has_no_retag_diff(tmp_path, db):
    written = _download_tags(tmp_path, db, **_DB_ONLY)
    assert written["musicbrainz_trackid"] == "rec-2" and written["totaltracks"] == 14
    assert _retag_diffs(db, "trk-2", written) == []


def test_manual_import_has_no_retag_diff(tmp_path, db, client, headers):
    music, files = _held_download(db, tmp_path, ["a.flac"])
    _enrich_catalog(db)
    db.update_media_management_settings({"embed_artwork": False, **_DB_ONLY})
    item = {**_item(files[0], "trk-2", 2, "Aerodynamic"), "write_tags": True}
    cap = _Capture()
    with patch("trackseerr.api.routes.library.manual_import.write_audio_tags", side_effect=cap):
        _commit(client, headers, [item])
    assert len(cap.calls) == 1
    # Source-file leftovers (title "t" from the stubbed inspect) never beat the catalog.
    assert cap.calls[0]["title"] == "Aerodynamic"
    assert _retag_diffs(db, "trk-2", cap.calls[0]) == []


def test_inbox_import_has_no_retag_diff(db, tmp_path):
    music, inbox_dir = _seed_library(db, tmp_path)
    _enrich_catalog(db)
    db.update_media_management_settings({"write_audio_tags": True, "embed_artwork": False, **_DB_ONLY})
    folder = inbox_dir / "Discovery"
    f1, f2 = folder / "01 - One More Time.flac", folder / "02 - Aerodynamic.flac"
    _inbox_flac(f1)
    _inbox_flac(f2)
    _age_files(folder, 600)
    inspect = _inspect_map({
        f1.name: {"title": "One More Time", "track_number": 1},
        f2.name: {"title": "Aerodynamic", "track_number": 2},
    })
    cap = _Capture()
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.api.routes.library.manual_import.write_audio_tags", side_effect=cap):
        res = inbox_mod.run_inbox_import(db)
    assert res.imported_files == 2 and res.errors == []
    by_title = {c["title"]: c for c in cap.calls}
    assert _retag_diffs(db, "trk-1", by_title["One More Time"]) == []
    assert _retag_diffs(db, "trk-2", by_title["Aerodynamic"]) == []


def test_unmatched_import_keeps_legacy_tags(tmp_path, db):
    """No catalog track for the file: the pre-recipe path (request/metadata driven) is unchanged."""
    music, staging, *_ = _seed(db, tmp_path, with_download=True, album_id="alb-1")
    db.update_media_management_settings({"write_audio_tags": True, "embed_artwork": False})
    dl = staging / "Daft.Punk.Discovery.FLAC"
    _flac(dl / "stray.flac")
    cap = _Capture()
    with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=cap):
        _run_worker(db, dl, staging, {"stray.flac": {"title": "Zzz Qqq Nothing", "track_number": None}})
    assert cap.calls == []  # an unmatched file is held for manual import, never tagged by the recipe
    from trackseerr.acquisition_import import _recipe_tags_for_match

    assert _recipe_tags_for_match(db, {}, None, {"id": "a"}, {"id": "x"}) is None
    assert _recipe_tags_for_match(db, {}, {"id": "t"}, None, {"id": "x"}) is None
    assert _recipe_tags_for_match(db, {}, {"id": "t"}, {"id": "a"}, None) is None


def test_featured_artist_style_same_as_retag(tmp_path):
    cases = (
        ({"tag_featured_artists": "in_artist"}, "artist", "Daft Punk feat. Guest"),
        ({"tag_featured_artists": "same_as_files", "featured_artists": "add_to_title"}, "title",
         "Aerodynamic (feat. Guest)"),
    )
    for i, (settings, field, expected) in enumerate(cases):
        sub = tmp_path / f"case{i}"
        sub.mkdir()
        case_db = Database(str(sub / "x.db"))
        try:
            _seed(case_db, sub)
            case_db.replace_track_artists("trk-2", [
                {"artist_name": "Daft Punk", "role": "primary", "source": "musicbrainz"},
                {"artist_name": "Guest", "role": "featured", "source": "musicbrainz"},
            ])
            written = _download_tags(sub, case_db, seeded=True, **settings)
            assert written[field] == expected
            assert _retag_diffs(case_db, "trk-2", written) == []
        finally:
            case_db.close()


def test_edition_track_count_from_linked_album(tmp_path, db):
    """total_tracks comes from the catalog album the file is linked to, not from the source file's own tag."""
    music, staging, *_ = _seed(db, tmp_path)
    _enrich_catalog(db)
    db.update_media_management_settings({"write_audio_tags": True, "embed_artwork": False})
    dl = staging / "Daft.Punk.Discovery.FLAC"
    _flac(dl / "good.flac")
    cap = _Capture()
    with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=cap):
        _run_worker(db, dl, staging, {"good.flac": {**MATCHED, "total_tracks": 99}})
    assert cap.calls[0]["totaltracks"] == 14
    assert _retag_diffs(db, "trk-2", cap.calls[0]) == []


def test_catalog_none_keeps_fallback_values(tmp_path, db):
    """A catalog gap (None) must not blank the request/file fallback for that tag."""
    import trackseerr.acquisition_import as ai

    real = ai._recipe_tags_for_match

    def _with_gaps(*a, **kw):
        tags = real(*a, **kw)
        return {**tags, "date": None, "tracknumber": None, "totaltracks": None, "discnumber": None}

    with patch.object(ai, "_recipe_tags_for_match", side_effect=_with_gaps):
        written = _download_tags(tmp_path, db, **_DB_ONLY)
    for key in ("date", "tracknumber", "totaltracks", "discnumber"):
        assert key not in written or written[key] is not None, key
    assert written.get("tracknumber") is not None or written.get("date") is not None
