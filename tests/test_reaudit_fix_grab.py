"""Regression tests for sole-source dropped bookkeeping (relevance, skip checks, per-rung isolation)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.acquisition_coordinator import AcquisitionCoordinator
from trackseerr.item_history import GrabTrigger
from trackseerr.media_servers import refresh_scheduler
from trackseerr.models import (
    AcquisitionSearchResult,
    DownloadClientConfig,
    DownloadDriverType,
    QualityProfile,
    QualityProfileItem,
)
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _reset_refresh_scheduler():
    refresh_scheduler.reset_for_tests()
    yield
    refresh_scheduler.reset_for_tests()


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


def _slskd_client(db: Database, cid: str = "slskd-1") -> dict[str, Any]:
    return db.create_download_client(
        DownloadClientConfig(
            id=cid,
            name=cid,
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
            priority=1,
            enabled=True,
        )
    )


def _seed_track(
    db: Database,
    track_id: str,
    title: str = "Rare Song",
    artist: str = "Artist",
    duration_seconds: float | None = None,
) -> None:
    db.upsert_library_artist({"id": "art-1", "name": artist})
    db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album"})
    track_row: dict[str, Any] = {
        "id": track_id,
        "album_id": "alb-1",
        "artist_id": "art-1",
        "title": title,
    }
    if duration_seconds is not None:
        track_row["duration_seconds"] = duration_seconds
    db.upsert_library_track(track_row)


def _slskd_candidate(
    user: str,
    filename: str = "Music/rare_song.flac",
    *,
    title: str = "Artist - Rare Song [FLAC]",
    artist: str = "Artist",
    item_type: str = "track",
    download_id: str | None = None,
    length_seconds: int | None = None,
) -> AcquisitionSearchResult:
    encoded = filename.replace("/", "%2F")
    extra: dict[str, Any] = {
        "username": user,
        "filename": filename,
        "peer": {
            "has_free_slot": True,
            "queue_length": 0,
            "upload_speed": 1000,
        },
    }
    if length_seconds is not None:
        extra["length_seconds"] = length_seconds
    return AcquisitionSearchResult(
        download_id=download_id or f"{user}::{encoded}",
        title=title,
        artist=artist,
        item_type=item_type,
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra=extra,
    )


def _torrent_candidate(
    download_id: str = "tor-1",
    title: str = "Artist - Greatest Hits [FLAC]",
    artist: str = "Artist",
) -> AcquisitionSearchResult:
    return AcquisitionSearchResult(
        download_id=download_id,
        title=title,
        artist=artist,
        item_type="track",
        source="torznab",
        protocol="torrent",
        seeders=5,
        size_bytes=25 * 1024 * 1024,
    )


def _lossless_profile() -> QualityProfile:
    return QualityProfile(
        id="p1",
        name="Lossless",
        cutoff="FLAC 16bit",
        items=[QualityProfileItem(quality="FLAC 16bit", allowed=True)],
    )


def test_irrelevant_blocklisted_torrent_on_rung1_does_not_suppress_rung2_sole_source_pin(test_db: Database):
    _slskd_client(test_db)
    _seed_track(test_db, "trk-rare", "Rare Song (feat. Guest)", artist="Artist, Collaborator")

    irrelevant_tor = _torrent_candidate(
        download_id="tor-unrelated",
        title="Artist - Greatest Hits [FLAC]",
    )
    test_db.add_to_blocklist(
        source_title=irrelevant_tor.title,
        artist="Artist",
        release_guid=irrelevant_tor.download_id,
        reason="Bad torrent",
    )
    sole_slskd = _slskd_candidate(
        "alice",
        "Artist/Rare Song.flac",
        title="Artist - Rare Song [FLAC]",
    )

    indexer_calls = 0

    def fake_indexers(db, artist, title, album, context, errors):
        nonlocal indexer_calls
        indexer_calls += 1
        return [irrelevant_tor] if context and context.rung == 1 else []

    def fake_slskd(db, artist, title, album, context, errors, slskd_query_text, stats):
        return [sole_slskd] if context and context.rung == 2 else []

    grab_driver = MagicMock()
    grab_driver.download.return_value = sole_slskd.download_id

    coordinator = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator._search_indexers", side_effect=fake_indexers), \
            patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_slskd", side_effect=fake_slskd), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist, Collaborator",
            title="Rare Song (feat. Guest)",
            item_type="track",
            track_id="trk-rare",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    assert indexer_calls == 2
    pin = test_db.get_slskd_pin(sole_slskd.download_id)
    assert pin is not None
    assert pin["username"] == "alice"


def test_relevant_blocklisted_on_empty_rung1_does_not_leak_to_rung2_pin(test_db: Database):
    _slskd_client(test_db)
    _seed_track(test_db, "trk-rare2", "Rare Song (feat. Guest)", artist="Artist, Collaborator")

    rung1_blocked_tor = _torrent_candidate(
        download_id="tor-rung1-rel",
        title="Artist, Collaborator - Rare Song (feat. Guest) [FLAC]",
        artist="Artist, Collaborator",
    )
    test_db.add_to_blocklist(
        source_title=rung1_blocked_tor.title,
        artist="Artist, Collaborator",
        release_guid=rung1_blocked_tor.download_id,
        reason="Corrupt release",
    )
    sole_slskd = _slskd_candidate(
        "alice",
        "Artist/Rare Song.flac",
        title="Artist - Rare Song [FLAC]",
    )

    def fake_indexers(db, artist, title, album, context, errors):
        return [rung1_blocked_tor] if context and context.rung == 1 else []

    def fake_slskd(db, artist, title, album, context, errors, slskd_query_text, stats):
        return [sole_slskd] if context and context.rung == 2 else []

    grab_driver = MagicMock()
    grab_driver.download.return_value = sole_slskd.download_id

    coordinator = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator._search_indexers", side_effect=fake_indexers), \
            patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_slskd", side_effect=fake_slskd), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist, Collaborator",
            title="Rare Song (feat. Guest)",
            item_type="track",
            track_id="trk-rare2",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    pin = test_db.get_slskd_pin(sole_slskd.download_id)
    assert pin is not None
    assert pin["username"] == "alice"


def test_irrelevant_and_skipped_dropped_candidates_on_same_rung_still_pin(test_db: Database):
    _slskd_client(test_db)
    _seed_track(test_db, "trk-dur", "Rare Song", duration_seconds=200.0)

    # 1. Irrelevant blocklisted torrent on the ranked rung
    irrelevant_tor = _torrent_candidate(
        download_id="tor-wrong-song",
        title="Artist - Totally Different Song [FLAC]",
    )
    test_db.add_to_blocklist(
        source_title=irrelevant_tor.title,
        artist="Artist",
        release_guid=irrelevant_tor.download_id,
        reason="Bad rip",
    )
    # 2. Cooling Soulseek album folder (wrong kind for a track request -> fails _skip_reason)
    test_db.record_slskd_user_strike("folderpeer", "Peer offline")
    cooling_folder = _slskd_candidate(
        "folderpeer",
        "Artist/Rare Song",
        title="Artist - Rare Song [FLAC]",
        item_type="album",
        download_id="folderpeer::dir::Artist%2FRare%20Song",
    )
    # 3. Cooling Soulseek track with wrong duration (600s vs expected 200s -> fails _skip_reason)
    test_db.record_slskd_user_strike("longpeer", "Peer offline")
    cooling_wrong_len = _slskd_candidate(
        "longpeer",
        "Artist/Rare Song.flac",
        title="Artist - Rare Song [FLAC]",
        length_seconds=600,
    )
    # 4. Valid sole Soulseek source
    sole_slskd = _slskd_candidate(
        "alice",
        "Artist/Rare Song.flac",
        title="Artist - Rare Song [FLAC]",
        length_seconds=200,
    )

    grab_driver = MagicMock()
    grab_driver.download.return_value = sole_slskd.download_id

    coordinator = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator._search_indexers", return_value=[irrelevant_tor]), \
            patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]), \
            patch(
                "trackseerr.acquisition_coordinator._search_slskd",
                return_value=[cooling_folder, cooling_wrong_len, sole_slskd],
            ), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Rare Song",
            item_type="track",
            track_id="trk-dur",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    pin = test_db.get_slskd_pin(sole_slskd.download_id)
    assert pin is not None
    assert pin["username"] == "alice"


def test_relevant_cooling_alternative_on_ranked_rung_prevents_pin(test_db: Database):
    _slskd_client(test_db)
    _seed_track(test_db, "trk-cool", "Rare Song (feat. Guest)", artist="Artist, Collaborator", duration_seconds=200.0)
    test_db.record_slskd_user_strike("bob", "Peer offline")

    alice = _slskd_candidate(
        "alice",
        "Artist/Rare Song.flac",
        title="Artist - Rare Song [FLAC]",
        length_seconds=200,
    )
    bob_cooling = _slskd_candidate(
        "bob",
        "Artist/Rare Song.flac",
        title="Artist - Rare Song [FLAC]",
        length_seconds=202,
    )

    def fake_slskd(db, artist, title, album, context, errors, slskd_query_text, stats):
        return [alice, bob_cooling] if context and context.rung == 2 else []

    grab_driver = MagicMock()
    grab_driver.download.return_value = alice.download_id

    coordinator = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator._search_indexers", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_slskd", side_effect=fake_slskd), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist, Collaborator",
            title="Rare Song (feat. Guest)",
            item_type="track",
            track_id="trk-cool",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    assert test_db.get_slskd_pin(alice.download_id) is None


def test_evaluate_and_rank_does_not_record_skipped_blocked_candidate(test_db: Database):
    _seed_track(test_db, "trk-eval", "Rare Song", duration_seconds=200.0)
    for _ in range(10):
        test_db.record_slskd_attempt("flaky")
    test_db.record_slskd_user_strike("bob", "Peer offline")

    flaky = _slskd_candidate("flaky", "Artist/Rare Song.flac", title="Artist - Rare Song [FLAC]", length_seconds=200)
    bob_wrong_len = _slskd_candidate(
        "bob",
        "Artist/Rare Song.flac",
        title="Artist - Rare Song [FLAC]",
        length_seconds=600,
    )

    dropped: set[str] = set()
    ranked = AcquisitionCoordinator().evaluate_and_rank(
        [flaky, bob_wrong_len],
        _lossless_profile(),
        db=test_db,
        track_id="trk-eval",
        item_type="track",
        dropped=dropped,
    )

    assert len(ranked) == 1
    assert dropped == set()
    assert "peer_unreliable" not in (flaky.extra or {})


def test_callers_without_dropped_remain_unchanged(test_db: Database):
    _slskd_client(test_db)
    blocked_tor = _torrent_candidate(download_id="tor-b", title="Artist - Rare Song (Bad Rip) [FLAC]")
    test_db.add_to_blocklist(
        source_title=blocked_tor.title,
        artist="Artist",
        release_guid=blocked_tor.download_id,
        reason="Bad",
    )
    good_slskd = _slskd_candidate("alice", "Artist/Rare Song.flac", title="Artist - Rare Song [FLAC]")

    coordinator = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator._search_indexers", return_value=[blocked_tor]), \
            patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_slskd", return_value=[good_slskd]):
        direct = coordinator.search_all_indexers("Artist", "Rare Song", db=test_db)
        fallback = coordinator.search_with_fallback("Artist", "Rare Song", None, db=test_db)

    assert [c.download_id for c in direct] == [good_slskd.download_id]
    assert [c.download_id for c in fallback] == [good_slskd.download_id]
