"""Tests for acquisition import title cleaning, prefixes, and fallbacks."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from trackseerr.acquisition_import import (
    _clean_pack_title,
    _match_files_for_track,
    _strip_any_artist_prefix,
    _strip_artist_prefix,
)


def test_strip_artist_prefix_drops_feat_credit() -> None:
    assert (
        _strip_artist_prefix("Coolio Feat. L.V. - Gangsta's Paradise", "Coolio")
        == "Gangsta's Paradise"
    )
    assert (
        _strip_artist_prefix("Coolio ft. L.V. - Gangsta's Paradise", "Coolio")
        == "Gangsta's Paradise"
    )
    assert (
        _strip_artist_prefix("Coolio feat L.V. - Gangsta's Paradise", "Coolio")
        == "Gangsta's Paradise"
    )
    assert (
        _strip_artist_prefix("Coolio featuring L.V. - Gangsta's Paradise", "Coolio")
        == "Gangsta's Paradise"
    )


def test_strip_artist_prefix_feat_without_separator_unchanged() -> None:
    assert (
        _strip_artist_prefix("Coolio Feat. L.V. Gangsta's Paradise", "Coolio")
        == "Feat. L.V. Gangsta's Paradise"
    )


def test_clean_pack_title_drops_bpm() -> None:
    assert _clean_pack_title("Gotta Be Cool 124", None) == "Gotta Be Cool"
    assert _clean_pack_title("Rafael - Gotta Be Cool 124", None) == "Rafael - Gotta Be Cool"


def test_clean_pack_title_keeps_summer_of_69() -> None:
    assert _clean_pack_title("Summer Of 69", None) == "Summer Of 69"


def test_clean_pack_title_keeps_number_in_wanted_title() -> None:
    assert _clean_pack_title("Club 120", "Club 120") == "Club 120"
    assert _clean_pack_title("Club 120", "Club") == "Club"


def test_clean_pack_title_strips_clean_dirty_tags() -> None:
    assert (
        _clean_pack_title("All The Small Things (Clean) 148", None)
        == "All The Small Things"
    )
    assert _clean_pack_title("Song Title (Dirty) 130", None) == "Song Title"


def test_strip_any_artist_prefix() -> None:
    assert _strip_any_artist_prefix("Silkroad Ensemble - Green") == "Green"
    assert _strip_any_artist_prefix("A - 01 - Song") == "Song"
    assert _strip_any_artist_prefix("Jay-Z") == "Jay-Z"
    assert _strip_any_artist_prefix("Re-Up") == "Re-Up"


def test_match_files_other_artist_prefix_unique(tmp_path: Path) -> None:
    green = tmp_path / "01. Silkroad Ensemble - Green (Vincent's Tune).flac"
    ethiopia = tmp_path / "02. Silkroad Ensemble - Ethiopia.flac"
    green.touch()
    ethiopia.touch()

    with patch("trackseerr.acquisition_import.inspect_audio_file", return_value={}):
        matches = _match_files_for_track(
            [green, ethiopia],
            "Green (Vincent's Tune) (feat. Roomful of Teeth)",
            "Yo-Yo Ma",
        )

    assert len(matches) == 1
    assert matches[0][0] == green


def test_match_files_other_artist_prefix_not_unique(tmp_path: Path) -> None:
    first = tmp_path / "01. A - Green.flac"
    second = tmp_path / "05. B - Green.flac"
    first.touch()
    second.touch()

    with patch("trackseerr.acquisition_import.inspect_audio_file", return_value={}):
        matches = _match_files_for_track([first, second], "Green", "Yo-Yo Ma")

    assert matches == []


def test_imported_album_folder_common_parent() -> None:
    from trackseerr.notifications import imported_album_folder

    assert imported_album_folder(["/m/A/B/01.flac", "/m/A/B/02.flac"]) == "/m/A/B"


def test_imported_album_folder_multi_disc() -> None:
    from trackseerr.notifications import imported_album_folder

    assert imported_album_folder(["/m/A/B/CD1/x.flac", "/m/A/B/CD2/y.flac"]) == "/m/A/B"


def test_imported_album_folder_empty() -> None:
    from trackseerr.notifications import imported_album_folder

    assert imported_album_folder([]) is None


def test_finding_3_acquisition_import_keeps_credited_artist_name(tmp_path: Path) -> None:
    from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryTrack
    from trackseerr.storage import Database
    from tests.test_manual_import_hold import MATCHED, _flac, _run_worker, _seed

    db = Database(str(tmp_path / "finding3.db"))
    try:
        music, staging, *_ = _seed(db, tmp_path)
        db.upsert_library_artist(
            LibraryArtist(id="art-1", name="Daft Punk", mbid="daft-mbid", path=str(music / "DP"))
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-1",
                artist_id="art-1",
                title="Discovery",
                year=2001,
                total_tracks=14,
                mb_release_id="rel-1",
                mb_release_group_id="rg-1",
                release_date="2001-03-12",
            )
        )
        db.upsert_library_track(
            LibraryTrack(
                id="trk-2",
                album_id="alb-1",
                artist_id="art-1",
                title="Aerodynamic",
                track_number=2,
                disc_number=1,
                mb_recording_id="rec-2",
            )
        )
        db.replace_track_artists(
            "trk-2",
            [{"artist_name": "Credited Alias", "artist_mbid": "daft-mbid", "join_phrase": ""}],
        )
        db.update_media_management_settings(
            {"write_audio_tags": True, "embed_artwork": False, "enrich_mbids": False}
        )
        dl = staging / "Daft.Punk.Discovery.FLAC"
        _flac(dl / "good.flac")
        written: list[dict] = []

        def _cap(path, tags=None, *args, **kwargs):
            written.append(dict(tags if tags is not None else kwargs.get("tags") or {}))
            return True

        meta = {
            **MATCHED,
            "artist": "Daft Punk",
            "artistsort": "Punk, Daft",
            "musicbrainz_artistid": "daft-mbid",
        }
        with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=_cap):
            _run_worker(db, dl, staging, {"good.flac": meta})

        assert len(written) == 1
        assert written[0]["artist"] == "Daft Punk"
        assert written[0]["artistsort"] == "Punk, Daft"
    finally:
        db.close()


def test_finding_8_acquisition_import_clears_stale_sort_tags(tmp_path: Path) -> None:
    from trackseerr.models import LibraryAlbum, LibraryTrack
    from trackseerr.storage import Database
    from tests.test_manual_import_hold import MATCHED, _flac, _run_worker, _seed

    db = Database(str(tmp_path / "finding8.db"))
    try:
        _music, staging, *_ = _seed(db, tmp_path)
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-1",
                artist_id="art-1",
                title="Discovery",
                year=2001,
                total_tracks=14,
                mb_release_id="rel-1",
                mb_release_group_id="rg-1",
                release_date="2001-03-12",
            )
        )
        db.upsert_library_track(
            LibraryTrack(
                id="trk-2",
                album_id="alb-1",
                artist_id="art-1",
                title="Aerodynamic",
                track_number=2,
                disc_number=1,
                mb_recording_id="rec-2",
            )
        )
        db.update_media_management_settings(
            {
                "write_audio_tags": True,
                "embed_artwork": False,
                "enrich_mbids": False,
                "tag_sort_names": True,
            }
        )
        dl = staging / "Daft.Punk.Discovery.FLAC"
        _flac(dl / "good.flac")
        written: list[dict] = []

        def _cap(path, tags=None, *args, **kwargs):
            written.append(dict(tags if tags is not None else kwargs.get("tags") or {}))
            return True

        meta = {**MATCHED, "albumsort": "Wrong Album, The"}
        with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=_cap):
            _run_worker(db, dl, staging, {"good.flac": meta})

        assert len(written) == 1
        assert written[0]["albumsort"] == ""
    finally:
        db.close()


def test_finding_9_folder_version_mismatch_empty_wanted_album() -> None:
    from trackseerr.acquisition_coordinator import _folder_version_mismatch
    from trackseerr.clients.acquisition.base import AcquisitionSearchResult

    def _cand(folder: str) -> AcquisitionSearchResult:
        return AcquisitionSearchResult(
            download_id="s1",
            title="Song.flac",
            artist="Artist",
            source="slskd",
            protocol="slskd",
            item_type="track",
            extra={"filename": f"user/music/Artist/{folder}/01 Song.flac"},
        )

    assert _folder_version_mismatch(_cand("Artist - MTV Acoustic"), "Song", None) is not None
    assert _folder_version_mismatch(_cand("Demo 1998"), "Song", None) is not None
    assert _folder_version_mismatch(_cand("Song (Live)"), "Song", None) is not None
    assert _folder_version_mismatch(_cand("Instrumental Mixes"), "Song", None) is not None
    assert _folder_version_mismatch(_cand("Acapella"), "Song", None) is not None

    # Asking for that version on purpose must still pass.
    assert _folder_version_mismatch(_cand("Artist - MTV Acoustic"), "Song (Acoustic)", None) is None
    assert _folder_version_mismatch(_cand("Demo 1998"), "Song (Demo)", None) is None
    assert _folder_version_mismatch(_cand("Song (Live)"), "Song (Live)", None) is None
    assert _folder_version_mismatch(_cand("Live at MTV"), "Song (Unplugged)", None) is None
