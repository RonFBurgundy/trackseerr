"""Tests for track matching rules."""
from pathlib import Path
from unittest.mock import MagicMock

from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryTrack
from trackseerr.storage import Database
from trackseerr.track_matching import (
    find_fileless_equivalent,
    reconcile_audio_file_to_track_scored,
    resolve_download_expected_tracks,
    titles_match,
)


def test_album_version_matches_plain_title() -> None:
    assert titles_match("Won't Get Fooled Again (Original Album Version)", "Won’t Get Fooled Again")
    assert not titles_match("Beat Goes On (Extended Mix)", "Beat Goes On")
    assert not titles_match("Mountain Sound (The Cabin Sessions)", "Mountain Sound")


def test_number_match_rejected_when_title_differs() -> None:
    candidates = [{"id": "t11", "title": "Butterflies", "track_number": 11, "disc_number": 1}]
    meta = {"title": "Grand", "track_number": 11, "disc_number": 1}
    track, _ = reconcile_audio_file_to_track_scored(meta, candidates)
    assert track is None or track["title"] != "Butterflies"


def test_instrumental_file_not_matched_to_vocal_by_number() -> None:
    candidates = [
        {"id": "t3", "title": "Legend Has It", "track_number": 3, "disc_number": 1},
        {"id": "t13", "title": "Legend Has It (instrumental)", "track_number": 13, "disc_number": 1},
    ]
    meta = {
        "title": "Legend Has It",
        "track_number": 3,
        "disc_number": 1,
        "file_path": "/dl/03 Legend Has It (Instrumental).flac",
    }
    track, _ = reconcile_audio_file_to_track_scored(meta, candidates)
    assert track is not None and track["id"] == "t13"


def test_number_match_still_strong_when_titles_agree() -> None:
    candidates = [{"id": "t1", "title": "Song", "track_number": 1, "disc_number": 1}]
    meta = {"title": "Song", "track_number": 1, "disc_number": 1}
    track, strength = reconcile_audio_file_to_track_scored(meta, candidates)
    assert track is not None and track["id"] == "t1"
    assert strength == "strong"


def _fileless_db(*tracks: dict) -> MagicMock:
    db = MagicMock()
    db.list_fileless_tracks_for_artist.return_value = list(tracks)
    return db


def test_fileless_equivalent_isrc_match_ignores_duration() -> None:
    track = {"id": "t1", "title": "This Year's Girl", "duration_seconds": 230.0, "isrc": "GBASQ7800024"}
    db = _fileless_db(track)
    assert find_fileless_equivalent(db, ["a1"], "This Year's Girl", 200.0, isrc=" gbasq7800024 ") == track
    assert find_fileless_equivalent(db, ["a1"], "This Year's Girl", None, isrc="GBASQ7800024") == track


def test_fileless_equivalent_isrc_mismatch_falls_back_to_duration() -> None:
    track = {"id": "t1", "title": "This Year's Girl", "duration_seconds": 230.0, "isrc": "GBASQ7800024"}
    db = _fileless_db(track)
    assert find_fileless_equivalent(db, ["a1"], "This Year's Girl", 200.0, isrc="USXXX0000001") is None


def test_fileless_equivalent_two_candidates_still_none() -> None:
    t1 = {"id": "t1", "title": "This Year's Girl", "duration_seconds": 204.0}
    t2 = {"id": "t2", "title": "This Year's Girl", "duration_seconds": 202.0}
    assert find_fileless_equivalent(_fileless_db(t1, t2), ["a1"], "This Year's Girl", 203.0) is None


def test_expected_tracks_include_same_named_sibling_album(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    artist = db.upsert_library_artist(LibraryArtist(id="art-beyonce", name="Beyoncé"))
    alb_plat = db.upsert_library_album(
        LibraryAlbum(id="alb-plat", artist_id=artist["id"], title="BEYONCÉ [Platinum Edition]", album_type="album")
    )
    alb_studio = db.upsert_library_album(
        LibraryAlbum(id="alb-studio", artist_id=artist["id"], title="BEYONCÉ", album_type="album")
    )
    t_plat = db.upsert_library_track(
        LibraryTrack(
            id="trk-plat-1",
            album_id=alb_plat["id"],
            artist_id=artist["id"],
            title="Standing on the Sun Remix",
            track_number=1,
            disc_number=1,
        )
    )
    db.upsert_library_file({"track_id": t_plat["id"], "file_path": "/music/Beyonce/Standing.flac", "cutoff_met": True})
    db.upsert_library_track(
        LibraryTrack(
            id="trk-studio-1",
            album_id=alb_studio["id"],
            artist_id=artist["id"],
            title="Haunted",
            track_number=1,
            disc_number=1,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-studio-2",
            album_id=alb_studio["id"],
            artist_id=artist["id"],
            title="Partition",
            track_number=2,
            disc_number=1,
        )
    )

    item = {"item_type": "track", "artist": "Beyoncé", "title": "Haunted"}
    req = {"artist": "Beyoncé", "album": "BEYONCÉ [Platinum Edition]", "title": "Haunted"}

    target, expected = resolve_download_expected_tracks(db, item, req)
    assert target is not None
    assert target["id"] == alb_plat["id"]
    assert target["title"] == "BEYONCÉ [Platinum Edition]"
    expected_ids = [t["id"] for t in expected]
    assert expected_ids == ["trk-plat-1", "trk-studio-1", "trk-studio-2"]
    db.close()


def test_expected_tracks_sibling_used_when_exact_missing(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    artist = db.upsert_library_artist(LibraryArtist(id="art-beyonce", name="Beyoncé"))
    alb_studio = db.upsert_library_album(
        LibraryAlbum(id="alb-studio", artist_id=artist["id"], title="BEYONCÉ", album_type="album")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-studio-1",
            album_id=alb_studio["id"],
            artist_id=artist["id"],
            title="Haunted",
            track_number=1,
            disc_number=1,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-studio-2",
            album_id=alb_studio["id"],
            artist_id=artist["id"],
            title="Partition",
            track_number=2,
            disc_number=1,
        )
    )

    item = {"item_type": "track", "artist": "Beyoncé", "title": "Haunted"}
    req = {"artist": "Beyoncé", "album": "BEYONCÉ [Platinum Edition]", "title": "Haunted"}

    target, expected = resolve_download_expected_tracks(db, item, req)
    assert target is not None
    assert target["id"] == alb_studio["id"]
    assert target["title"] == "BEYONCÉ"
    expected_ids = [t["id"] for t in expected]
    assert expected_ids == ["trk-studio-1", "trk-studio-2"]
    db.close()


def test_album_download_ignores_siblings(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    artist = db.upsert_library_artist(LibraryArtist(id="art-beyonce", name="Beyoncé"))
    alb_plat = db.upsert_library_album(
        LibraryAlbum(id="alb-plat", artist_id=artist["id"], title="BEYONCÉ [Platinum Edition]", album_type="album")
    )
    alb_studio = db.upsert_library_album(
        LibraryAlbum(id="alb-studio", artist_id=artist["id"], title="BEYONCÉ", album_type="album")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-plat-1",
            album_id=alb_plat["id"],
            artist_id=artist["id"],
            title="Standing on the Sun Remix",
            track_number=1,
            disc_number=1,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-studio-1",
            album_id=alb_studio["id"],
            artist_id=artist["id"],
            title="Haunted",
            track_number=1,
            disc_number=1,
        )
    )

    item = {"item_type": "album", "album_id": alb_plat["id"], "artist": "Beyoncé", "title": "BEYONCÉ [Platinum Edition]"}
    req = None

    target, expected = resolve_download_expected_tracks(db, item, req)
    assert target is not None
    assert target["id"] == alb_plat["id"]
    assert [t["id"] for t in expected] == ["trk-plat-1"]
    db.close()


def test_title_match_rejects_far_duration() -> None:
    candidates = [{"id": "t1", "title": "Partition", "duration_seconds": 229.0}]
    meta = {"title": "Partition", "duration_seconds": 138.0}
    track, strength = reconcile_audio_file_to_track_scored(meta, candidates)
    assert track is None
    assert strength == "none"


def test_title_match_accepts_close_duration() -> None:
    candidates = [{"id": "t1", "title": "Partition", "duration_seconds": 229.0}]
    meta = {"title": "Partition", "duration_seconds": 225.0}
    track, strength = reconcile_audio_file_to_track_scored(meta, candidates)
    assert track is not None
    assert track["id"] == "t1"
    assert strength == "strong"


def test_number_match_unaffected_by_duration() -> None:
    candidates = [{"id": "t1", "title": "Partition", "track_number": 3, "disc_number": 1, "duration_seconds": 229.0}]
    meta = {"title": "Partition", "track_number": 3, "disc_number": 1, "duration_seconds": 138.0}
    track, strength = reconcile_audio_file_to_track_scored(meta, candidates)
    assert track is not None
    assert track["id"] == "t1"
    assert strength == "strong"


def test_duplicate_title_disambiguated_by_duration_is_weak() -> None:
    candidates = [
        {"id": "t1", "title": "Partition", "duration_seconds": 229.0},
        {"id": "t2", "title": "Partition", "duration_seconds": 138.0},
    ]
    meta = {"title": "Partition", "duration_seconds": 227.0}
    track, strength = reconcile_audio_file_to_track_scored(meta, candidates)
    assert track is not None
    assert track["id"] == "t1"
    assert strength == "weak"


def test_title_qualifiers_splits_semicolon_parts() -> None:
    from trackseerr.track_matching import _title_qualifiers

    assert (
        _title_qualifiers("Happiest Girl - Jack Mix; 2006 Remaster")
        == _title_qualifiers("Happiest Girl (Jack Mix)")
        == frozenset({"jack mix"})
    )


def test_title_qualifiers_soundtrack_label_is_noise() -> None:
    from trackseerr.track_matching import _title_qualifiers

    assert _title_qualifiers('Baby Your Baby - From "Pure Country/" Soundtrack') == frozenset()


def test_title_qualifiers_keeps_remix_and_live() -> None:
    from trackseerr.track_matching import _title_qualifiers

    assert _title_qualifiers("The Recipe (Black Hippy Remix) - Bonus Track") == frozenset({"black hippy remix"})
    assert _title_qualifiers("Sabre Dance - Live at the Marquee Club, London, 1979")


def test_title_qualifiers_porcelain_all_noise() -> None:
    from trackseerr.track_matching import _title_qualifiers

    assert _title_qualifiers("Porcelain - Single Version; 2006 Remaster") == frozenset()


def test_title_qualifiers_from_label_is_noise() -> None:
    from trackseerr.track_matching import _title_qualifiers

    assert _title_qualifiers("Sexy Magic (from GTAVI: The Album)") == frozenset()
    assert _title_qualifiers("Song (Live)") == frozenset({"live"})


def test_get_request_omits_catalog_ids_and_resolves_via_catalog_link(tmp_path: Path) -> None:
    from trackseerr.models import MusicRequest

    db = Database(db_path=str(tmp_path / "catalog_link.db"))
    db.upsert_user("u1", "user", "u@example.com", is_admin=True)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist One"))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Album One"))
    db.upsert_library_track(
        LibraryTrack(id="trk-1", album_id="alb-1", artist_id="art-1", title="Track One", track_number=1, disc_number=1)
    )
    req = db.create_request(
        MusicRequest(id="req-1", user_id="u1", item_type="track", title="Track One", artist="Artist One")
    )
    assert "catalog_track_id" not in req
    assert "catalog_album_id" not in req

    db.set_request_catalog("req-1", status="matched", track_id="trk-1", album_id="alb-1")
    fetched = db.get_request("req-1")
    assert fetched is not None
    assert "catalog_track_id" not in fetched
    assert "catalog_album_id" not in fetched
    assert db.get_request_catalog_link("req-1") == ("trk-1", "alb-1")
    assert db.get_request_catalog_link("missing-id") == (None, None)

    target, expected = resolve_download_expected_tracks(db, {"item_type": "track", "title": "Unmatched"}, fetched)
    assert target is not None
    assert target["id"] == "alb-1"
    assert [t["id"] for t in expected] == ["trk-1"]
    db.close()


def test_album_sort_prefers_linked_single_over_empty_unlinked_album(tmp_path: Path) -> None:
    from trackseerr.track_matching import _album_sort_preference

    db = Database(str(tmp_path / "sort_pref.db"))
    artist = db.upsert_library_artist(LibraryArtist(id="art-ss", name="Stealing Sheep"))
    empty_album = db.upsert_library_album(
        LibraryAlbum(
            id="alb-empty",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="album",
            mb_release_id=None,
            mb_release_group_id=None,
            total_tracks=None,
        )
    )
    linked_single = db.upsert_library_album(
        LibraryAlbum(
            id="alb-single",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="single",
            mb_release_id="rel-single-1",
            mb_release_group_id="rg-single-1",
            total_tracks=2,
        )
    )
    candidates = [empty_album, linked_single]
    candidates.sort(key=lambda a: _album_sort_preference(db, a), reverse=True)
    assert candidates[0]["id"] == linked_single["id"]
    db.close()


def test_full_album_beats_linked_single(tmp_path: Path) -> None:
    from trackseerr.track_matching import _album_sort_preference

    db = Database(str(tmp_path / "full_album_sort.db"))
    artist = db.upsert_library_artist(LibraryArtist(id="art-ss", name="Stealing Sheep"))
    full_album = db.upsert_library_album(
        LibraryAlbum(
            id="alb-full",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="album",
            mb_release_id=None,
            mb_release_group_id=None,
            total_tracks=12,
        )
    )
    linked_single = db.upsert_library_album(
        LibraryAlbum(
            id="alb-single",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="single",
            mb_release_id="rel-single-1",
            mb_release_group_id="rg-single-1",
            total_tracks=1,
        )
    )
    candidates = [linked_single, full_album]
    candidates.sort(key=lambda a: _album_sort_preference(db, a), reverse=True)
    assert candidates[0]["id"] == full_album["id"]
    db.close()


def test_same_title_other_recording_long_duration_is_different_version(tmp_path: Path) -> None:
    from unittest.mock import patch
    from trackseerr.track_matching import fingerprint_verdict

    audio = tmp_path / "tongues_live.flac"
    audio.write_bytes(b"fLaC")
    track = {
        "id": "t-tt",
        "title": "Tongues & Teeth",
        "duration_seconds": 221.0,
        "mb_recording_id": "7f38f4fe-0000-0000-0000-000000000001",
    }
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": "aid-live",
                "recording_id": "bdd91dee-0000-0000-0000-000000000002",
                "title": "Tongues & Teeth",
                "artist": "The Crane Wives",
                "score": 1.0,
            }
        ],
    }
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, file_duration=236.0)
    assert verdict is not None
    assert verdict["acoustid_id"] is None
    assert verdict["wrong_song"] is not None
    assert verdict["wrong_song"]["different_version"] is True
    assert verdict["wrong_song"]["title"] == "Tongues & Teeth"


def test_same_title_other_recording_close_duration_accepted(tmp_path: Path) -> None:
    from unittest.mock import patch
    from trackseerr.track_matching import fingerprint_verdict

    audio = tmp_path / "tongues_studio.flac"
    audio.write_bytes(b"fLaC")
    track = {
        "id": "t-tt",
        "title": "Tongues & Teeth",
        "duration_seconds": 221.0,
        "mb_recording_id": "7f38f4fe-0000-0000-0000-000000000001",
    }
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": "aid-dup",
                "recording_id": "bdd91dee-0000-0000-0000-000000000002",
                "title": "Tongues & Teeth",
                "artist": "The Crane Wives",
                "score": 1.0,
            }
        ],
    }
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, file_duration=224.0)
    assert verdict == {"wrong_song": None, "acoustid_id": "aid-dup"}


def test_same_title_other_recording_live_title_is_different_version(tmp_path: Path) -> None:
    from unittest.mock import patch
    from trackseerr.track_matching import fingerprint_verdict

    audio = tmp_path / "song_live_title.flac"
    audio.write_bytes(b"fLaC")
    track = {
        "id": "t-song",
        "title": "Song",
        "duration_seconds": 200.0,
        "mb_recording_id": "rec-studio-1",
    }
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": "aid-live",
                "recording_id": "rec-live-2",
                "title": "Song (Live)",
                "artist": "Artist",
                "score": 0.98,
            }
        ],
    }
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, file_duration=201.0)
    assert verdict is not None
    assert verdict["acoustid_id"] is None
    assert verdict["wrong_song"] is not None
    assert verdict["wrong_song"]["different_version"] is True


def test_no_catalog_recording_unchanged(tmp_path: Path) -> None:
    from unittest.mock import patch
    from trackseerr.track_matching import fingerprint_verdict

    audio = tmp_path / "no_rec.flac"
    audio.write_bytes(b"fLaC")
    track = {
        "id": "t-norec",
        "title": "Song",
        "duration_seconds": 200.0,
        "mb_recording_id": None,
    }
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": "aid-other",
                "recording_id": "rec-live-2",
                "title": "Song",
                "artist": "Artist",
                "score": 0.98,
            }
        ],
    }
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, file_duration=250.0)
    assert verdict == {"wrong_song": None, "acoustid_id": "aid-other"}




