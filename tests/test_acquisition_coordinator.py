"""Unit and integration tests for Automated Search & Grab Coordinator (Phase 3).

Covers:
- search_all_indexers across Torznab, Newznab, and slskd
- Resilient multi-indexer error isolation
- evaluate_and_rank scoring, filtering, and torrent seeder tiebreakers
- find_client_for_protocol priority resolution
- search_and_grab lifecycle for qBittorrent, SABnzbd, and slskd
- Active downloads recording in database
- Graceful Lidarr trickle fallback on requests API
- Remote path mapping translation and path traversal prevention
- POST /api/missing/{track_id}/grab endpoint
"""

import json
import httpx
from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient

from trackseerr.clients.acquisition.base import AcquisitionUnavailableError
from trackseerr.clients.acquisition.slskd import SlskdNotLoggedInError
from trackseerr.item_history import GrabTrigger
import trackseerr.acquisition_coordinator as ac_mod
from trackseerr import slskd_reconnect
from trackseerr.acquisition_coordinator import (
    AcquisitionCoordinator,
    NoClientAvailable,
    SearchStats,
    _BANNED_ARTISTS,
    _BANNED_CACHE_LOCK,
    _BANNED_TIER_MISSES,
    _SOULSEEK_LOCK,
    _artist_banned,
    _mark_artist_banned,
    _set_soulseek_offline,
    _tier_recently_missed,
    acquisition_coordinator,
    soulseek_offline_flagged,
    soulseek_offline_reason,
    soulseek_outage_blocks_search,
)
from trackseerr.import_files import translate_remote_path
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_lidarr_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.models import (
    AcquisitionSearchResult,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    IndexerConfig,
    MusicRequest,
    QualityProfile,
    QualityProfileItem,
    RequestStatus,
)
from trackseerr.storage import Database
from trackseerr.indexer_status import indexer_status


@pytest.fixture(autouse=True)
def _reset_indexer_backoff_state():
    indexer_status.reset()
    yield
    indexer_status.reset()


@pytest.fixture(autouse=True)
def _clear_banned_term_caches():
    with _BANNED_CACHE_LOCK:
        _BANNED_ARTISTS.clear()
        _BANNED_TIER_MISSES.clear()
    _set_soulseek_offline(False)
    with _SOULSEEK_LOCK:
        ac_mod._OUTAGE_NOTIFIED = False
    slskd_reconnect.reset_for_tests()
    yield
    with _BANNED_CACHE_LOCK:
        _BANNED_ARTISTS.clear()
        _BANNED_TIER_MISSES.clear()
    _set_soulseek_offline(False)
    with _SOULSEEK_LOCK:
        ac_mod._OUTAGE_NOTIFIED = False
    slskd_reconnect.reset_for_tests()


@pytest.fixture
def test_db():
    """Provides an isolated in-memory Database instance."""
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    """Provides test Config pointing to tmp_path."""
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="test-token",
        data_dir=str(tmp_path),
        auto_approve_requests=True,
    )


@pytest.fixture
def seeded_users(test_db):
    """Seeds admin and standard user."""
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    alice = test_db.upsert_user("user-alice", "alice", "alice@plex.tv", is_admin=False)
    return {"admin": admin, "alice": alice}


@pytest.fixture
def app_and_client(test_db, test_config):
    """Creates FastAPI test client."""
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    client = TestClient(app)
    return app, client


def _auth_headers(user: dict, test_db: Database, config: Config) -> dict[str, str]:
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=user["id"],
        username=user.get("username", "user"),
        is_admin=bool(user.get("is_admin")),
        secret_key=secret,
    )
    test_db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# 1. search_all_indexers Tests
# ---------------------------------------------------------------------------

def test_search_all_indexers_aggregates_sources(test_db):
    """Verifies search_all_indexers queries Torznab, Newznab, and slskd and aggregates results."""
    # Seed Torznab and Newznab indexers
    test_db.create_indexer(
        IndexerConfig(
            id="idx-torznab",
            name="Prowlarr Torznab",
            indexer_type="torznab",
            host_url="http://prowlarr:9696",
            api_key="key1",
            enabled=True,
        )
    )
    test_db.create_indexer(
        IndexerConfig(
            id="idx-newznab",
            name="NZBGeek Newznab",
            indexer_type="newznab",
            host_url="http://nzbgeek.info",
            api_key="key2",
            enabled=True,
        )
    )
    # Seed slskd client
    test_db.create_download_client(
        DownloadClientConfig(
            id="cli-slskd",
            name="slskd Soulseek",
            driver_type="slskd",
            host_url="http://slskd:5030",
            api_key="slskdkey",
            enabled=True,
        )
    )

    torznab_res = [
        AcquisitionSearchResult(
            download_id="t1",
            title="Radiohead - Karma Police [FLAC]",
            artist="Radiohead",
            item_type="track",
            source="torznab",
            protocol="torrent",
        )
    ]
    newznab_res = [
        AcquisitionSearchResult(
            download_id="n1",
            title="Radiohead - Karma Police (1997) [MP3 320]",
            artist="Radiohead",
            item_type="track",
            source="newznab",
            protocol="usenet",
        )
    ]
    slskd_res = [
        AcquisitionSearchResult(
            download_id="s1",
            title="Radiohead - Karma Police.flac",
            artist="Radiohead",
            item_type="track",
            source="slskd",
            protocol="slskd",
        )
    ]

    mock_torznab_driver = MagicMock()
    mock_torznab_driver.search.return_value = torznab_res

    mock_newznab_driver = MagicMock()
    mock_newznab_driver.search.return_value = newznab_res

    mock_slskd_driver = MagicMock()
    mock_slskd_driver.search.return_value = slskd_res

    def mock_get_indexer_driver(cfg):
        return mock_torznab_driver if cfg.get("indexer_type") == "torznab" else mock_newznab_driver

    def mock_get_acquisition_driver(cfg):
        return mock_slskd_driver

    coordinator = AcquisitionCoordinator()

    with patch(
        "trackseerr.acquisition_coordinator.get_indexer_driver",
        side_effect=mock_get_indexer_driver,
    ), patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver",
        side_effect=mock_get_acquisition_driver,
    ):
        results = coordinator.search_all_indexers("Radiohead", "Karma Police", db=test_db)

    assert len(results) == 3
    titles = [r.title for r in results]
    assert "Radiohead - Karma Police [FLAC]" in titles
    assert "Radiohead - Karma Police (1997) [MP3 320]" in titles
    assert "Radiohead - Karma Police.flac" in titles


def test_search_indexers_records_indexer_error(test_db):
    """Verifies that when an indexer driver raises IndexerRateLimited, the error is recorded
    in search_log and returned in the errors list, while other indexers still return results.
    """
    from trackseerr.clients.acquisition.torznab import IndexerRateLimited
    test_db.create_indexer(
        IndexerConfig(
            id="idx-torznab",
            name="Prowlarr Torznab",
            indexer_type="torznab",
            host_url="http://prowlarr:9696",
            api_key="key1",
            enabled=True,
        )
    )
    test_db.create_indexer(
        IndexerConfig(
            id="idx-newznab",
            name="NZBGeek Newznab",
            indexer_type="newznab",
            host_url="http://nzbgeek.info",
            api_key="key2",
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="cli-slskd",
            name="slskd Soulseek",
            driver_type="slskd",
            host_url="http://slskd:5030",
            api_key="slskdkey",
            enabled=True,
        )
    )

    newznab_res = [
        AcquisitionSearchResult(
            download_id="n1",
            title="Radiohead - Karma Police (1997) [MP3 320]",
            artist="Radiohead",
            item_type="track",
            source="newznab",
            protocol="usenet",
        )
    ]
    slskd_res = [
        AcquisitionSearchResult(
            download_id="s1",
            title="Radiohead - Karma Police.flac",
            artist="Radiohead",
            item_type="track",
            source="slskd",
            protocol="slskd",
        )
    ]

    mock_torznab_driver = MagicMock()
    mock_torznab_driver.search.side_effect = IndexerRateLimited("Request limit reached", code=500, retry_after=60)

    mock_newznab_driver = MagicMock()
    mock_newznab_driver.search.return_value = newznab_res

    mock_slskd_driver = MagicMock()
    mock_slskd_driver.search.return_value = slskd_res

    def mock_get_indexer_driver(cfg):
        return mock_torznab_driver if cfg.get("indexer_type") == "torznab" else mock_newznab_driver

    def mock_get_acquisition_driver(cfg):
        return mock_slskd_driver

    coordinator = AcquisitionCoordinator()
    errors: list[dict[str, str]] = []

    with patch(
        "trackseerr.acquisition_coordinator.get_indexer_driver",
        side_effect=mock_get_indexer_driver,
    ), patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver",
        side_effect=mock_get_acquisition_driver,
    ):
        results = coordinator.search_all_indexers("Radiohead", "Karma Police", db=test_db, errors=errors)

    assert len(results) == 2
    titles = [r.title for r in results]
    assert "Radiohead - Karma Police (1997) [MP3 320]" in titles
    assert "Radiohead - Karma Police.flac" in titles

    assert len(errors) == 1
    assert errors[0]["source"] == "Prowlarr Torznab"
    assert "Request limit reached" in errors[0]["error"]

    rows, _ = test_db.list_search_log(1, 50)
    torznab_row = next(r for r in rows if r["source_name"] == "Prowlarr Torznab")
    assert torznab_row["error"] is not None
    assert "Request limit reached" in torznab_row["error"]
    assert torznab_row["result_count"] == 0

    newznab_row = next(r for r in rows if r["source_name"] == "NZBGeek Newznab")
    assert newznab_row["error"] is None
    assert newznab_row["result_count"] == 1


def test_paused_indexer_is_skipped(test_db):
    """Verifies that an indexer paused after repeated failures is skipped without calling driver.search,
    while non-paused indexers are still searched.
    """
    test_db.create_indexer(
        IndexerConfig(
            id="idx-torznab",
            name="Prowlarr Torznab",
            indexer_type="torznab",
            host_url="http://prowlarr:9696",
            api_key="key1",
            enabled=True,
        )
    )
    test_db.create_indexer(
        IndexerConfig(
            id="idx-newznab",
            name="NZBGeek Newznab",
            indexer_type="newznab",
            host_url="http://nzbgeek.info",
            api_key="key2",
            enabled=True,
        )
    )

    indexer_status.record_failure("idx-torznab", RuntimeError("error 1"))
    indexer_status.record_failure("idx-torznab", RuntimeError("error 2"))
    assert indexer_status.paused_until("idx-torznab") is not None

    newznab_res = [
        AcquisitionSearchResult(
            download_id="n1",
            title="Radiohead - Karma Police (1997) [MP3 320]",
            artist="Radiohead",
            item_type="track",
            source="newznab",
            protocol="usenet",
        )
    ]

    mock_torznab_driver = MagicMock()
    mock_newznab_driver = MagicMock()
    mock_newznab_driver.search.return_value = newznab_res

    def mock_get_indexer_driver(cfg):
        return mock_torznab_driver if cfg.get("indexer_type") == "torznab" else mock_newznab_driver

    coordinator = AcquisitionCoordinator()
    errors: list[dict[str, str]] = []

    with patch(
        "trackseerr.acquisition_coordinator.get_indexer_driver",
        side_effect=mock_get_indexer_driver,
    ):
        results = coordinator.search_all_indexers("Radiohead", "Karma Police", db=test_db, errors=errors)

    mock_torznab_driver.search.assert_not_called()
    mock_newznab_driver.search.assert_called_once()

    assert len(results) == 1
    assert results[0].title == "Radiohead - Karma Police (1997) [MP3 320]"

    assert len(errors) == 1
    assert errors[0]["source"] == "Prowlarr Torznab"
    assert "Paused until" in errors[0]["error"]
    assert "UTC after repeated failures" in errors[0]["error"]

    rows, _ = test_db.list_search_log(1, 50)
    torznab_rows = [r for r in rows if r["source_name"] == "Prowlarr Torznab"]
    assert len(torznab_rows) == 0


def test_success_clears_pause_state(test_db):
    """Verifies that a successful search records success and clears any failure state in indexer_status."""
    test_db.create_indexer(
        IndexerConfig(
            id="idx-torznab",
            name="Prowlarr Torznab",
            indexer_type="torznab",
            host_url="http://prowlarr:9696",
            api_key="key1",
            enabled=True,
        )
    )

    # Record 1 failure (first failure does not pause)
    indexer_status.record_failure("idx-torznab", RuntimeError("temporary network hiccup"))
    state = indexer_status.snapshot("idx-torznab")
    assert state is not None
    assert state.failures == 1

    mock_driver = MagicMock()
    mock_driver.search.return_value = []

    coordinator = AcquisitionCoordinator()
    with patch(
        "trackseerr.acquisition_coordinator.get_indexer_driver",
        return_value=mock_driver,
    ):
        coordinator.search_all_indexers("Radiohead", "Karma Police", db=test_db)

    assert indexer_status.snapshot("idx-torznab") is None


def _result(title):
    return AcquisitionSearchResult(
        download_id=title, title=title, artist="Morgan Page", item_type="track", source="torznab", protocol="torrent"
    )


_MP_ARTIST = "Morgan Page, BT, Ned Shepard & Sultan"
_MP_TITLE = "In the Air (Mord Fustang Remix) [feat. Angela McCluskey]"


def test_search_with_fallback_stops_at_first_hit():
    hit = _result("Morgan Page - In The Air (Mord Fustang Remix) FLAC")
    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=[[], [hit]]) as m:
        out = AcquisitionCoordinator().search_with_fallback(_MP_ARTIST, _MP_TITLE, None, MagicMock())
    assert out == [hit]
    assert m.call_count == 2
    assert m.call_args_list[1].kwargs["artist"] == "Morgan Page"


def test_search_with_fallback_filters_irrelevant_on_fallback_rungs():
    wrong = _result("Morgan Page - In The Air (Original Mix)")
    good = _result("Morgan Page - In The Air (Mord Fustang Remix)")
    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=[[], [wrong], [good]]) as m:
        out = AcquisitionCoordinator().search_with_fallback(_MP_ARTIST, _MP_TITLE, None, MagicMock())
    assert out == [good]
    assert m.call_count == 3


def test_search_with_fallback_uses_slskd_path_for_artist():
    slskd = AcquisitionSearchResult(
        download_id="u1", title="In the Air (Mord Fustang Remix)", artist="", item_type="track", source="slskd",
        protocol="soulseek",
        extra={"filename": "Music\\Morgan Page\\Remixes\\03 In the Air (Mord Fustang Remix).flac"},
    )
    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=[[], [slskd]]):
        out = AcquisitionCoordinator().search_with_fallback(_MP_ARTIST, _MP_TITLE, None, MagicMock())
    assert out == [slskd]


def test_search_with_fallback_rung1_drops_unrelated_release():
    odd = _result("Totally Unrelated Name")
    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=[[odd], [], []]) as m:
        out = AcquisitionCoordinator().search_with_fallback(_MP_ARTIST, _MP_TITLE, None, MagicMock())
    assert out == []
    assert m.call_count >= 2


def _slskd_file(stem, folder="ALEX - AKUMA (2019)", item_type="track"):
    return AcquisitionSearchResult(
        download_id=stem, title=f"{stem} [FLAC 16bit 44.1kHz]", artist="", item_type=item_type, source="slskd",
        protocol="slskd", extra={"filename": f"Music\\ALEX\\{folder}\\{stem}.flac"},
    )


def test_search_with_fallback_rung1_drops_wrong_slskd_file():
    wrong = _slskd_file("01 - 05 - Danger City")
    right = _slskd_file("03 - AKUMA")
    with patch.object(AcquisitionCoordinator, "search_all_indexers", return_value=[wrong, right]) as m:
        out = AcquisitionCoordinator().search_with_fallback("ALEX", "AKUMA", "AKUMA", MagicMock())
    assert out == [right]
    assert m.call_count == 1


def test_search_with_fallback_rung1_all_wrong_slskd_falls_through():
    wrong = _slskd_file("01 - 05 - Danger City")
    right = _slskd_file("03 - AKUMA")
    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=[[wrong], [right]]) as m:
        out = AcquisitionCoordinator().search_with_fallback("ALEX, BT", "AKUMA (feat. X)", "AKUMA", MagicMock())
    assert out == [right]
    assert m.call_count == 2


def test_search_with_fallback_rung1_keeps_relevant_torrent():
    torrent = _result("ALEX - AKUMA [FLAC]")
    wrong = _slskd_file("01 - 05 - Danger City")
    with patch.object(AcquisitionCoordinator, "search_all_indexers", return_value=[torrent, wrong]):
        out = AcquisitionCoordinator().search_with_fallback("ALEX", "AKUMA", "AKUMA", MagicMock())
    assert out == [torrent]


@pytest.mark.parametrize(
    "artist,title,album,grabbed",
    [
        (
            "The xx",
            "All on Me",
            "Coexist",
            "Haydn The Creation Part II Scene II Part III nmr 16. The Creation, Hob. XXI 2 Part III, XX",
        ),
        (
            "The xx",
            "17",
            "I See You",
            "The.xx-On.Hold.Jamie.xx.Remix-[24BIT]-[WEBFLAC]-[2017]-TDS",
        ),
        (
            "LAV.ISH",
            "U R",
            "U R",
            "Ransom And Harry Fraud-Lavish Misery-24BIT-WEB-FLAC-2024-TiMES",
        ),
        (
            "Metric",
            'Romanticize the Dive (From the Netflix Series "Nobody Wants This" Season 3)',
            'Romanticize the Dive (From the Netflix Series "Nobody Wants This" Season 3)',
            "Erase This Earth-Horrors Unearthed-EP-24BIT-WEB-FLAC-2026-MOONBLOOD",
        ),
    ],
)
def test_rung1_rejects_live_wrong_grabs(artist, title, album, grabbed):
    res = AcquisitionSearchResult(
        download_id="d1",
        title=grabbed,
        artist=artist,
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    assert AcquisitionCoordinator()._relevant([res], 1, artist, title, album) == []


@pytest.mark.parametrize(
    "grabbed",
    [
        "Eminem-The Death Of Slim Shady Coup De Grace-PROPER-24BIT-WEB-FLAC-2024-TVRf",
        "The Coup De Grave-No Stone Unturned-CD-FLAC-2026-FATHEAD",
    ],
)
def test_relevant_drops_release_led_by_other_artist(grabbed: str):
    res = AcquisitionSearchResult(
        download_id="d-coup",
        title=grabbed,
        artist="The Coup",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    assert AcquisitionCoordinator()._relevant([res], 1, "The Coup", "The Coup", "The EP") == []


@pytest.mark.parametrize(
    "release_title,req_title",
    [
        ("The Coup-Steal This Album-CD-FLAC-1998-X", "Steal This Album"),
        ("The_Coup-Party_Music-WEB-FLAC-2001-X", "Party Music"),
    ],
)
def test_relevant_keeps_release_led_by_artist(release_title: str, req_title: str):
    res = AcquisitionSearchResult(
        download_id="d-coup-keep",
        title=release_title,
        artist="The Coup",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    assert AcquisitionCoordinator()._relevant([res], 1, "The Coup", req_title, None) == [res]


def test_relevant_keeps_hyphenated_artist():
    res = AcquisitionSearchResult(
        download_id="d-jayz",
        title="Jay-Z-The Blueprint-CD-FLAC-2001-X",
        artist="Jay-Z",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    assert AcquisitionCoordinator()._relevant([res], 1, "Jay-Z", "Izzo", "The Blueprint") == [res]


def test_relevant_keeps_collab_and_va():
    from trackseerr.search_terms import release_leads_with_artist

    collab = AcquisitionSearchResult(
        download_id="d-collab",
        title="Boots Riley and The Coup-Something-WEB-FLAC-2020-X",
        artist="The Coup",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    assert AcquisitionCoordinator()._relevant([collab], 1, "The Coup", "Something", None) == [collab]

    va_title = "VA-Hip Hop Classics-2CD-FLAC-2001-X"
    assert release_leads_with_artist(va_title, "The Coup") is None
    va_res = AcquisitionSearchResult(
        download_id="d-va",
        title=va_title,
        artist="The Coup",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    # VA falls back to matches_request: rejected only when artist is absent, kept when artist is named
    assert AcquisitionCoordinator()._relevant([va_res], 1, "The Coup", "Hip Hop Classics", None) == []
    va_with_artist = AcquisitionSearchResult(
        download_id="d-va-artist",
        title="VA-Hip Hop Classics The Coup-2CD-FLAC-2001-X",
        artist="The Coup",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    assert AcquisitionCoordinator()._relevant([va_with_artist], 1, "The Coup", "Hip Hop Classics", None) == [
        va_with_artist
    ]


@pytest.mark.parametrize(
    "title",
    [
        "The Coup The EP FLAC",
        "Haydn The Creation Part II",
        "",
    ],
)
def test_release_leads_with_artist_returns_none_without_hyphen(title: str):
    from trackseerr.search_terms import release_leads_with_artist

    assert release_leads_with_artist(title, "The Coup") is None


def test_release_leads_with_artist_ignores_leading_the():
    from trackseerr.search_terms import release_leads_with_artist

    assert release_leads_with_artist("The Black Eyed Peas-I Gotta Feeling-CDS-FLAC-2009-MAHOU", "Black Eyed Peas") is True
    assert release_leads_with_artist("Black Eyed Peas-I Gotta Feeling-CDS-FLAC-2009-MAHOU", "The Black Eyed Peas") is True
    assert release_leads_with_artist("The Coup De Grave-No Stone Unturned-CD-FLAC-2026-FATHEAD", "The Coup") is False
    assert release_leads_with_artist("Coup-X-WEB-FLAC-2020-Y", "The Coup") is True


def test_rung1_keeps_album_release_for_track_request():
    res = AcquisitionSearchResult(
        download_id="xx-album",
        title="The xx - Coexist (2012) [FLAC]",
        artist="The xx",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    kept = AcquisitionCoordinator()._relevant([res], 1, "The xx", "All on Me", "Coexist")
    assert kept == [res]


def test_release_leads_dotted_and_spaced_names():
    from trackseerr.search_terms import release_leads_with_artist

    assert release_leads_with_artist("R.E.M.-Automatic For The People-CD-FLAC-1992-X", "R.E.M.") is True
    assert release_leads_with_artist("R.E.M. - Automatic for the People (1992) [FLAC]", "R.E.M.") is True
    assert release_leads_with_artist("M.I.A. - Arular [FLAC]", "M.I.A.") is True
    assert release_leads_with_artist("B.B. King - Live at the Regal [FLAC]", "B.B. King") is True
    assert release_leads_with_artist("K.Flay - Every Where Is Some Where [FLAC]", "K.Flay") is True
    assert release_leads_with_artist("Jay Z - The Blueprint [FLAC]", "Jay-Z") is True
    assert release_leads_with_artist("The Coup De Grave-No Stone Unturned-CD-FLAC-2026-FATHEAD", "The Coup") is False


def test_release_leads_featured_after_dash_is_false():
    from trackseerr.search_terms import release_leads_with_artist

    assert release_leads_with_artist("Other Artist - Forever feat. Drake - 2024 - FLAC", "Drake") is False
    assert release_leads_with_artist("Other Artist-Forever feat. Drake-2024-FLAC", "Drake") is False
    assert release_leads_with_artist("Other Artist - Forever feat. Drake - 2024 - FLAC", "Other Artist") is True


def test_release_leads_leading_brackets_year_catalog():
    from trackseerr.search_terms import release_leads_with_artist

    assert release_leads_with_artist("[2024] The Coup - Steal This Album [FLAC]", "The Coup") is True
    assert release_leads_with_artist("2024 - The Coup - Steal This Album", "The Coup") is None
    assert release_leads_with_artist("WARP001 - Aphex Twin - Syro", "Aphex Twin") is None
    assert release_leads_with_artist("VA (2024) - Hip Hop Classics", "The Coup") is None


def test_relevant_album_search_drops_other_artist():
    wrong_artist = AcquisitionSearchResult(
        download_id="wrong-album",
        title="Other Artist - Steal This Album [FLAC]",
        artist="The Coup",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    right_artist = AcquisitionSearchResult(
        download_id="right-album",
        title="[2024] The Coup - Steal This Album [FLAC]",
        artist="The Coup",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    assert AcquisitionCoordinator()._relevant(
        [wrong_artist, right_artist], 1, "The Coup", None, "Steal This Album"
    ) == [right_artist]


def test_rung1_keeps_single_release_named_after_track():
    res = AcquisitionSearchResult(
        download_id="bryan-1",
        title="Bryan Adams - (Everything I Do) I Do It For You (1991) (CDM) [FLAC] [MP3]",
        artist="Bryan Adams",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )
    kept = AcquisitionCoordinator()._relevant([res], 1, "Bryan Adams", "(Everything I Do) I Do It For You", None)
    assert kept == [res]


def test_rung1_keeps_pack_file_result():
    res = AcquisitionSearchResult(
        download_id="coolio-1",
        title="Coolio Feat. L.V. - Gangsta's Paradise [MP3] (in pack: VA -Top Disco 70'S 80'S 90'S)",
        artist="Coolio",
        protocol="torrent",
        source="torznab",
        item_type="track",
        extra={"pack_id": "pack-1"},
    )
    kept = AcquisitionCoordinator()._relevant([res], 1, "Coolio", "Gangsta's Paradise", None)
    assert kept == [res]


def test_search_with_fallback_album_request_does_not_filter_slskd_rung1():
    folder = _slskd_file("Whatever", item_type="album")
    with patch.object(AcquisitionCoordinator, "search_all_indexers", return_value=[folder]):
        out = AcquisitionCoordinator().search_with_fallback("ALEX", None, "AKUMA", MagicMock())
    assert out == [folder]


def test_search_with_fallback_exhausted_returns_empty():
    with patch.object(AcquisitionCoordinator, "search_all_indexers", return_value=[]) as m:
        out = AcquisitionCoordinator().search_with_fallback(_MP_ARTIST, _MP_TITLE, None, MagicMock())
    assert out == []
    assert m.call_count == 3


def test_banned_tier_runs_on_zero_responses():
    target_file = AcquisitionSearchResult(
        download_id="slskd-darts-1",
        title="01 Darts of Pleasure.flac",
        artist="",
        item_type="track",
        source="slskd",
        protocol="slskd",
        extra={"filename": r"Music\Franz Ferdinand\Hits\01 Darts of Pleasure.flac"},
    )

    calls = []

    def fake_search_all_indexers(*args, **kwargs):
        calls.append(kwargs)
        stats = kwargs.get("stats")
        if stats is not None:
            stats.slskd_searched = 1
            stats.slskd_responses = 0
        if kwargs.get("slskd_query_text") == "Darts of Pleasure":
            return [target_file]
        return []

    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=fake_search_all_indexers):
        out = AcquisitionCoordinator().search_with_fallback("Franz Ferdinand", "Darts of Pleasure", None, MagicMock())

    assert out == [target_file]
    assert _artist_banned("Franz Ferdinand") is True
    tier_calls = [c for c in calls if c.get("slskd_only") is True]
    assert len(tier_calls) == 1
    assert tier_calls[0].get("slskd_query_text") == "Darts of Pleasure"


def test_offline_slskd_records_error_in_search_log(test_db):
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.search.side_effect = SlskdNotLoggedInError("Soulseek is not connected: 409")
    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver):
        results = AcquisitionCoordinator().search_all_indexers("Radiohead", "Kid A", db=test_db)
    assert results == []
    rows, total = test_db.list_search_log(1, 10)
    assert total == 1
    assert rows[0]["error"] is not None
    assert "Soulseek is not connected" in rows[0]["error"]


def test_search_with_fallback_stops_after_offline_rung():
    calls = []

    def fake_search_all_indexers(*args, **kwargs):
        calls.append(kwargs)
        stats = kwargs.get("stats")
        if stats is not None:
            stats.slskd_offline = True
        return []

    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=fake_search_all_indexers):
        out = AcquisitionCoordinator().search_with_fallback("Radiohead", "Kid A", None, MagicMock())

    assert out == []
    assert len(calls) == 1


def test_banned_tier_not_marked_missed_when_offline():
    miss_key = ("Radiohead", "Kid A")
    assert _tier_recently_missed(miss_key) is False

    def fake_search_all_indexers(*args, **kwargs):
        stats = kwargs.get("stats")
        if stats is not None:
            stats.slskd_offline = True
        return []

    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=fake_search_all_indexers):
        out = AcquisitionCoordinator()._banned_term_tier("Radiohead", "Kid A", None, MagicMock())

    assert out == []
    assert _tier_recently_missed(miss_key) is False


def test_soulseek_offline_reason_tries_reconnect_once_then_reports(test_db):
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.server_logged_in.return_value = False
    mock_driver.reconnect.return_value = True

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver):
        r1 = soulseek_offline_reason(test_db)
        assert r1 == "Soulseek is not connected (slskd is not logged in)"
        assert mock_driver.reconnect.call_count == 1

        # Second call immediately after (within 10 minutes) -> reconnect not called again
        r2 = soulseek_offline_reason(test_db)
        assert r2 == "Soulseek is not connected (slskd is not logged in)"
        assert mock_driver.reconnect.call_count == 1


def test_reconnect_not_throttled_on_first_attempt_with_low_monotonic(test_db):
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.server_logged_in.return_value = False
    mock_driver.reconnect.return_value = True

    with patch("trackseerr.acquisition_coordinator.time.monotonic", return_value=5.0), \
         patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver):
        r1 = soulseek_offline_reason(test_db)
        assert r1 == "Soulseek is not connected (slskd is not logged in)"
        assert mock_driver.reconnect.call_count == 1


def test_soulseek_offline_reason_clears_stale_flag_when_logged_in(test_db):
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.server_logged_in.return_value = True

    _set_soulseek_offline(True)
    assert soulseek_offline_flagged() is True

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver):
        r = soulseek_offline_reason(test_db)
        assert r is None
        assert soulseek_offline_flagged() is False


def test_soulseek_offline_reason_fails_open_on_unknown_state(test_db):
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.server_logged_in.return_value = None

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver):
        res = soulseek_offline_reason(test_db)
        assert res is None
        assert mock_driver.reconnect.call_count == 0


def test_slskd_search_retries_after_successful_reconnect(test_db):
    slskd_reconnect.reset_for_tests()
    _set_soulseek_offline(False)
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    expected = AcquisitionSearchResult(
        download_id="s1",
        title="Radiohead - Kid A [FLAC]",
        artist="Radiohead",
        item_type="track",
        source="slskd",
        protocol="soulseek",
    )
    mock_driver = MagicMock()
    mock_driver.last_response_count = 1
    mock_driver.reconnect.return_value = True
    mock_driver.server_logged_in.return_value = True
    mock_driver.search.side_effect = [
        SlskdNotLoggedInError("Soulseek is not connected: 409"),
        [expected],
    ]
    errors: list[dict[str, str]] = []
    stats = SearchStats()

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver), \
         patch("trackseerr.acquisition_coordinator.time.sleep"):
        results = AcquisitionCoordinator().search_all_indexers(
            "Radiohead", "Kid A", db=test_db, errors=errors, stats=stats
        )

    assert len(results) == 1
    assert results[0].download_id == "s1"
    assert mock_driver.search.call_count == 2
    assert stats.slskd_offline is False
    assert soulseek_offline_flagged() is False
    assert errors == []


def test_slskd_search_retry_other_error_is_contained(test_db):
    slskd_reconnect.reset_for_tests()
    _set_soulseek_offline(False)
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.reconnect.return_value = True
    mock_driver.server_logged_in.return_value = True
    mock_driver.search.side_effect = [
        SlskdNotLoggedInError("Soulseek is not connected: 409"),
        httpx.ReadTimeout("t"),
    ]
    errors: list[dict[str, str]] = []
    stats = SearchStats()

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver), \
         patch("trackseerr.acquisition_coordinator.time.sleep"):
        results = AcquisitionCoordinator().search_all_indexers(
            "Radiohead", "Kid A", db=test_db, errors=errors, stats=stats
        )

    assert results == []
    assert mock_driver.search.call_count == 2
    assert stats.slskd_offline is True
    assert len(errors) == 1


def test_slskd_search_no_retry_when_reconnect_throttled(test_db):
    slskd_reconnect.reset_for_tests()
    _set_soulseek_offline(False)
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.search.side_effect = SlskdNotLoggedInError("Soulseek is not connected: 409")
    errors: list[dict[str, str]] = []
    stats = SearchStats()

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver), \
         patch("trackseerr.acquisition_coordinator.slskd_reconnect.maybe_reconnect", return_value=False):
        results = AcquisitionCoordinator().search_all_indexers(
            "Radiohead", "Kid A", db=test_db, errors=errors, stats=stats
        )

    assert results == []
    assert mock_driver.search.call_count == 1
    assert stats.slskd_offline is True
    assert soulseek_offline_flagged() is True
    assert len(errors) == 1


def test_slskd_search_retry_gives_up_when_login_never_returns(test_db):
    slskd_reconnect.reset_for_tests()
    _set_soulseek_offline(False)
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.reconnect.return_value = True
    mock_driver.server_logged_in.return_value = False
    mock_driver.search.side_effect = SlskdNotLoggedInError("Soulseek is not connected: 409")
    errors: list[dict[str, str]] = []
    stats = SearchStats()

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver), \
         patch("trackseerr.acquisition_coordinator.time.sleep"):
        results = AcquisitionCoordinator().search_all_indexers(
            "Radiohead", "Kid A", db=test_db, errors=errors, stats=stats
        )

    assert results == []
    assert mock_driver.server_logged_in.call_count == 5
    assert mock_driver.search.call_count == 1
    assert stats.slskd_offline is True
    assert soulseek_offline_flagged() is True
    assert len(errors) == 1


def test_soulseek_outage_blocks_search_only_without_indexers(test_db):
    slskd_reconnect.reset_for_tests()
    _set_soulseek_offline(False)
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )

    _set_soulseek_offline(True)
    assert soulseek_outage_blocks_search(test_db) is True

    _set_soulseek_offline(False)
    assert soulseek_outage_blocks_search(test_db) is False

    test_db.create_indexer(
        IndexerConfig(
            id="idx-torznab-1",
            name="TorrentLeech",
            indexer_type="torznab",
            host_url="http://prowlarr:9696",
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="c-qbit-1",
            name="qBittorrent",
            driver_type="qbittorrent",
            host_url="http://qbittorrent:8080",
            enabled=True,
        )
    )

    _set_soulseek_offline(True)
    assert soulseek_outage_blocks_search(test_db) is False

    _set_soulseek_offline(False)
    assert soulseek_outage_blocks_search(test_db) is False


def test_soulseek_outage_event_and_notification_once(test_db):
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_driver = MagicMock()
    mock_driver.server_logged_in.return_value = False
    mock_driver.reconnect.return_value = True

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver), \
         patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch") as mock_dispatch:
        r1 = soulseek_offline_reason(test_db)
        assert r1 is not None
        assert mock_dispatch.call_count == 0

        # Second offline check -> no second event or dispatch
        r2 = soulseek_offline_reason(test_db)
        assert r2 is not None
        assert mock_dispatch.call_count == 0

        events = test_db.conn.execute("SELECT * FROM system_events WHERE event_type LIKE 'soulseek_%'").fetchall()
        assert len(events) == 1
        assert events[0]["event_type"] == "soulseek_disconnected"

        # Recovery -> reconnected event
        mock_driver.server_logged_in.return_value = True
        r3 = soulseek_offline_reason(test_db)
        assert r3 is None

        events_after = test_db.conn.execute(
            "SELECT * FROM system_events WHERE event_type LIKE 'soulseek_%' ORDER BY id ASC"
        ).fetchall()
        assert len(events_after) == 2
        assert events_after[1]["event_type"] == "soulseek_reconnected"


def test_search_not_logged_in_triggers_reconnect_with_indexers(test_db):
    test_db.create_indexer(
        {
            "id": "idx-torznab-1",
            "name": "Torznab",
            "host_url": "http://127.0.0.1:9117",
            "indexer_type": "torznab",
            "api_key": "k",
            "enabled": True,
        }
    )
    test_db.create_download_client(
        {
            "id": "c-slskd-1",
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )
    mock_indexer = MagicMock()
    mock_indexer.search.return_value = []
    mock_driver = MagicMock()
    mock_driver.search.side_effect = SlskdNotLoggedInError("Soulseek is not connected: 409")
    mock_driver.reconnect.return_value = True

    with patch("trackseerr.acquisition_coordinator.get_indexer_driver", return_value=mock_indexer), \
         patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=mock_driver):
        AcquisitionCoordinator().search_all_indexers("Radiohead", "Kid A", db=test_db)
        assert mock_driver.reconnect.call_count == 1

        # Second search within 10 minutes is throttled
        AcquisitionCoordinator().search_all_indexers("Radiohead", "Kid A", db=test_db)
        assert mock_driver.reconnect.call_count == 1


def test_banned_tier_skipped_when_peers_responded():
    calls = []

    def fake_search_all_indexers(*args, **kwargs):
        calls.append(kwargs)
        stats = kwargs.get("stats")
        if stats is not None:
            stats.slskd_searched = 1
            stats.slskd_responses = 5
        return []

    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=fake_search_all_indexers):
        out = AcquisitionCoordinator().search_with_fallback("Franz Ferdinand", "Darts of Pleasure", None, MagicMock())

    assert out == []
    assert not any(c.get("slskd_only") is True for c in calls)
    assert _artist_banned("Franz Ferdinand") is False


def test_banned_tier_filters_wrong_artist():
    wrong_artist_file = AcquisitionSearchResult(
        download_id="slskd-wrong-1",
        title="01 Darts of Pleasure.flac",
        artist="",
        item_type="track",
        source="slskd",
        protocol="slskd",
        extra={"filename": r"Music\Different Artist\Hits\01 Darts of Pleasure.flac"},
    )

    def fake_search_all_indexers(*args, **kwargs):
        stats = kwargs.get("stats")
        if stats is not None:
            stats.slskd_searched = 1
            stats.slskd_responses = 0
        if kwargs.get("slskd_only") is True:
            return [wrong_artist_file]
        return []

    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=fake_search_all_indexers):
        out = AcquisitionCoordinator().search_with_fallback("Franz Ferdinand", "Darts of Pleasure", None, MagicMock())

    assert out == []


def test_banned_artist_runs_tier_first():
    _mark_artist_banned("Franz Ferdinand")
    calls = []

    def fake_search_all_indexers(*args, **kwargs):
        calls.append(kwargs)
        return []

    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=fake_search_all_indexers):
        out = AcquisitionCoordinator().search_with_fallback("Franz Ferdinand", "Darts of Pleasure", None, MagicMock())

    assert out == []
    assert len(calls) > 0
    assert calls[0].get("slskd_only") is True


def test_banned_tier_miss_cached():
    calls = []

    def fake_search_all_indexers(*args, **kwargs):
        calls.append(kwargs)
        stats = kwargs.get("stats")
        if stats is not None:
            stats.slskd_searched = 1
            stats.slskd_responses = 0
        return []

    coord = AcquisitionCoordinator()
    db = MagicMock()

    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=fake_search_all_indexers):
        out1 = coord.search_with_fallback("Franz Ferdinand", "Darts of Pleasure", None, db)
    assert out1 == []
    tier_calls_1 = [c for c in calls if c.get("slskd_only") is True]
    assert len(tier_calls_1) > 0

    calls.clear()
    with patch.object(AcquisitionCoordinator, "search_all_indexers", side_effect=fake_search_all_indexers):
        out2 = coord.search_with_fallback("Franz Ferdinand", "Darts of Pleasure", None, db)
    assert out2 == []
    tier_calls_2 = [c for c in calls if c.get("slskd_only") is True]
    assert len(tier_calls_2) == 0


def test_search_and_grab_uses_fallback(test_db):
    with patch.object(AcquisitionCoordinator, "search_with_fallback", return_value=[]) as fb:
        res = AcquisitionCoordinator().search_and_grab(
            "Morgan Page, BT", "In the Air (feat. X)", db=test_db, trigger=GrabTrigger("request")
        )
    fb.assert_called_once()
    assert fb.call_args.args[:3] == ("Morgan Page, BT", "In the Air (feat. X)", None)
    assert res["success"] is False


def _held_search(test_db, trigger_kind, held_request="req-h", search_request="req-h"):
    """Runs _search_and_grab with one candidate whose release was held for ``held_request``; returns ranked input."""
    cand = AcquisitionSearchResult(
        download_id="slsk-1", title="user/Funkadelic - Whole Lot of BS.flac", artist="Funkadelic",
        item_type="track", source="slskd", protocol="soulseek",
    )
    test_db.record_download_event("held", None, request_id=held_request, release_title=cand.title)
    seen: list = []

    def fake_rank(**kwargs):
        seen.extend(kwargs["candidates"])
        return []

    coord = AcquisitionCoordinator()
    with patch.object(AcquisitionCoordinator, "search_with_fallback", return_value=[cand]), \
         patch.object(AcquisitionCoordinator, "evaluate_and_rank", side_effect=fake_rank):
        coord.search_and_grab(
            "Funkadelic", "Whole Lot of BS", db=test_db, request_id=search_request,
            trigger=GrabTrigger(trigger_kind),
        )
    return seen


def test_wanted_search_skips_release_held_for_same_request(test_db):
    assert _held_search(test_db, "wanted") == []


def test_manual_trigger_keeps_previously_held_release(test_db):
    assert len(_held_search(test_db, "manual")) == 1


def test_held_release_for_other_request_is_not_skipped(test_db):
    assert len(_held_search(test_db, "wanted", held_request="req-other")) == 1


def test_search_all_indexers_logs_per_source(test_db, caplog):
    test_db.create_indexer(
        IndexerConfig(
            id="idx-t", name="Prowlarr Torznab", indexer_type="torznab",
            host_url="http://prowlarr:9696", api_key="k", enabled=True,
        )
    )
    driver = MagicMock()
    driver.search.return_value = [_result("Radiohead - Karma Police")]
    with patch("trackseerr.acquisition_coordinator.get_indexer_driver", return_value=driver):
        with caplog.at_level("INFO", logger="trackseerr.acquisition_coordinator"):
            AcquisitionCoordinator().search_all_indexers("Radiohead", "Karma Police", db=test_db)
    assert any("source=Prowlarr Torznab" in r.getMessage() and "-> 1 results" in r.getMessage() for r in caplog.records)


def test_search_all_indexers_error_isolation(test_db):
    """Ensures a failure on one indexer does not abort searches on other indexers."""
    test_db.create_indexer(
        IndexerConfig(
            id="idx-fail",
            name="Failing Indexer",
            indexer_type="torznab",
            host_url="http://offline-indexer:9696",
            enabled=True,
        )
    )
    test_db.create_indexer(
        IndexerConfig(
            id="idx-healthy",
            name="Healthy Indexer",
            indexer_type="torznab",
            host_url="http://healthy-indexer:9696",
            enabled=True,
        )
    )

    healthy_res = [
        AcquisitionSearchResult(
            download_id="h1",
            title="Daft Punk - One More Time [FLAC]",
            artist="Daft Punk",
            item_type="track",
            source="torznab",
            protocol="torrent",
        )
    ]

    mock_fail = MagicMock()
    mock_fail.search.side_effect = RuntimeError("Connection refused")

    mock_healthy = MagicMock()
    mock_healthy.search.return_value = healthy_res

    def mock_get_indexer(cfg):
        return mock_fail if cfg.get("id") == "idx-fail" else mock_healthy

    coordinator = AcquisitionCoordinator()
    with patch(
        "trackseerr.acquisition_coordinator.get_indexer_driver",
        side_effect=mock_get_indexer,
    ):
        results = coordinator.search_all_indexers("Daft Punk", "One More Time", db=test_db)

    assert len(results) == 1
    assert results[0].download_id == "h1"


def _blocklist_setup(test_db):
    test_db.create_indexer(
        IndexerConfig(
            id="idx-bl", name="BL Indexer", indexer_type="torznab", host_url="http://bl:9696", enabled=True
        )
    )
    test_db.add_to_blocklist(source_title="Bad - Release [FLAC]")
    res = [
        AcquisitionSearchResult(
            download_id="b1", title="Bad - Release [FLAC]", artist="Bad", item_type="album",
            source="torznab", protocol="torrent",
        ),
        AcquisitionSearchResult(
            download_id="g1", title="Good - Release [FLAC]", artist="Good", item_type="album",
            source="torznab", protocol="torrent",
        ),
    ]
    driver = MagicMock()
    driver.search.return_value = res
    return driver


def test_search_all_indexers_drops_blocklisted_by_default(test_db):
    driver = _blocklist_setup(test_db)
    with patch("trackseerr.acquisition_coordinator.get_indexer_driver", return_value=driver):
        results = AcquisitionCoordinator().search_all_indexers("Bad", "Release", db=test_db)
    assert [r.download_id for r in results] == ["g1"]


def test_search_all_indexers_include_blocklisted_marks_extra(test_db):
    driver = _blocklist_setup(test_db)
    with patch("trackseerr.acquisition_coordinator.get_indexer_driver", return_value=driver):
        results = AcquisitionCoordinator().search_all_indexers(
            "Bad", "Release", db=test_db, include_blocklisted=True
        )
    by_id = {r.download_id: r for r in results}
    assert set(by_id) == {"b1", "g1"}
    assert by_id["b1"].extra["blocklisted"] is True
    assert not (by_id["g1"].extra or {}).get("blocklisted")


def test_search_all_indexers_collects_errors(test_db):
    test_db.create_indexer(
        IndexerConfig(
            id="idx-x", name="Down Indexer", indexer_type="torznab", host_url="http://down:9696", enabled=True
        )
    )
    driver = MagicMock()
    driver.search.side_effect = RuntimeError("boom")
    errors: list = []
    with patch("trackseerr.acquisition_coordinator.get_indexer_driver", return_value=driver):
        results = AcquisitionCoordinator().search_all_indexers("A", "B", db=test_db, errors=errors)
    assert results == []
    assert errors == [{"source": "Down Indexer", "error": "boom"}]


# ---------------------------------------------------------------------------
# 2. evaluate_and_rank Tests
# ---------------------------------------------------------------------------

def test_evaluate_and_rank_quality_and_seeder_tiebreaker():
    """Validates ranking order, quality rejection filtering, and torrent seeder tiebreaking."""
    profile = QualityProfile(
        id="p1",
        name="Test Profile",
        cutoff="FLAC 16bit",
        items=[
            QualityProfileItem(quality="FLAC 24bit", allowed=True, weight=1000),
            QualityProfileItem(quality="FLAC 16bit", allowed=True, weight=900),
            QualityProfileItem(quality="MP3 320", allowed=True, weight=800),
            QualityProfileItem(quality="MP3 192", allowed=False, weight=500),
            QualityProfileItem(quality="Unknown", allowed=False, weight=100),
        ],
        preferred_tags=["cd", "web"],
        ignored_tags=["live", "bootleg"],
    )

    cands = [
        # Candidate 1: FLAC 16bit, 5 seeders
        AcquisitionSearchResult(
            download_id="c1",
            title="Pink Floyd - Time (1973) [FLAC]",
            artist="Pink Floyd",
            source="torznab",
            protocol="torrent",
            seeders=5,
        ),
        # Candidate 2: FLAC 16bit, 50 seeders (tiebreaker should place this above Candidate 1)
        AcquisitionSearchResult(
            download_id="c2",
            title="Pink Floyd - Time [FLAC]",
            artist="Pink Floyd",
            source="torznab",
            protocol="torrent",
            seeders=50,
        ),
        # Candidate 3: FLAC 24bit (should rank highest overall)
        AcquisitionSearchResult(
            download_id="c3",
            title="Pink Floyd - Time [24bit Hi-Res]",
            artist="Pink Floyd",
            source="torznab",
            protocol="torrent",
            seeders=2,
        ),
        # Candidate 4: Live bootleg (rejected by ignored_tags)
        AcquisitionSearchResult(
            download_id="c4",
            title="Pink Floyd - Time Live Bootleg [FLAC]",
            artist="Pink Floyd",
            source="torznab",
            protocol="torrent",
            seeders=100,
        ),
        # Candidate 5: Disallowed MP3 192 (rejected by profile.items)
        AcquisitionSearchResult(
            download_id="c5",
            title="Pink Floyd - Time [192kbps]",
            artist="Pink Floyd",
            source="torznab",
            protocol="torrent",
            seeders=20,
        ),
    ]

    coordinator = AcquisitionCoordinator()
    ranked = coordinator.evaluate_and_rank(cands, profile)

    assert len(ranked) == 3
    # First place: FLAC 24bit (c3)
    assert ranked[0][0].download_id == "c3"
    # Second place: FLAC 16bit with 50 seeders (c2)
    assert ranked[1][0].download_id == "c2"
    # Third place: FLAC 16bit with 5 seeders (c1)
    assert ranked[2][0].download_id == "c1"


def _slsk_profile():
    return QualityProfile(
        id="p-slsk",
        name="Slsk",
        cutoff="FLAC 16bit",
        items=[
            QualityProfileItem(quality="FLAC 16bit", allowed=True, weight=900),
            QualityProfileItem(quality="MP3 320", allowed=True, weight=800),
        ],
    )


def _slsk(cid, title, free=True, queue=0, speed=1000, length=None):
    extra = {"peer": {"has_free_slot": free, "queue_length": queue, "upload_speed": speed}}
    if length is not None:
        extra["length_seconds"] = length
    return AcquisitionSearchResult(
        download_id=cid, title=title, artist="A", source="slskd", protocol="slskd", extra=extra
    )


_FLAC = "03 Song [FLAC 16bit 44.1kHz]"
_MP3 = "03 Song [MP3 320]"


def _ids(ranked):
    return [c.download_id for c, _ in ranked]


def test_slskd_free_slot_beats_queued_peer_same_quality():
    cands = [
        _slsk("queued", _FLAC, free=False, queue=0, speed=9_000_000),
        _slsk("free", _FLAC, free=True, queue=5, speed=10),
    ]
    ranked = AcquisitionCoordinator().evaluate_and_rank(cands, _slsk_profile())
    assert _ids(ranked) == ["free", "queued"]


def test_slskd_shorter_queue_wins_when_no_free_slots():
    cands = [
        _slsk("long", _FLAC, free=False, queue=40),
        _slsk("short", _FLAC, free=False, queue=2),
    ]
    ranked = AcquisitionCoordinator().evaluate_and_rank(cands, _slsk_profile())
    assert _ids(ranked) == ["short", "long"]


def test_slskd_quality_still_beats_peer():
    cands = [
        _slsk("mp3-free", _MP3, free=True, queue=0),
        _slsk("flac-queued", _FLAC, free=False, queue=99),
    ]
    ranked = AcquisitionCoordinator().evaluate_and_rank(cands, _slsk_profile())
    assert _ids(ranked) == ["flac-queued", "mp3-free"]


def test_non_slskd_ranking_unchanged():
    def tor(cid, seeders):
        return AcquisitionSearchResult(
            download_id=cid, title=_FLAC, artist="A", source="torznab", protocol="torrent", seeders=seeders
        )

    ranked = AcquisitionCoordinator().evaluate_and_rank([tor("few", 3), tor("many", 30)], _slsk_profile())
    assert _ids(ranked) == ["many", "few"]


def test_slskd_length_mismatch_rejected(test_db):
    from trackseerr.decision_engine import DurationInfo

    cands = [_slsk("long", _FLAC, length=420), _slsk("ok", _FLAC, length=214)]
    with patch("trackseerr.acquisition_coordinator.resolve_duration", return_value=DurationInfo(210.0)):
        ranked = AcquisitionCoordinator().evaluate_and_rank(
            cands, _slsk_profile(), db=test_db, track_id="t1", item_type="track"
        )
    assert _ids(ranked) == ["ok"]


def _slsk_with_filename(cid: str, filename: str) -> AcquisitionSearchResult:
    return AcquisitionSearchResult(
        download_id=cid,
        title=_FLAC,
        artist="A",
        source="slskd",
        protocol="slskd",
        item_type="track",
        extra={"peer": {"has_free_slot": True, "queue_length": 0, "upload_speed": 1000}, "filename": filename},
    )


def test_slskd_live_folder_skipped_for_studio_track(test_db):
    cand = _slsk_with_filename(
        "live-folder", r"user\music\Band\Here I Am_ Live from the Listening Room\20 Song.flac"
    )
    with patch.object(AcquisitionCoordinator, "_wanted_track_title", return_value="Song"), patch.object(
        test_db, "get_library_track", return_value={"id": "t1", "album_id": "a1"}
    ), patch.object(test_db, "get_library_album", return_value={"id": "a1", "title": "Studio"}):
        ranked = AcquisitionCoordinator().evaluate_and_rank(
            [cand], _slsk_profile(), db=test_db, track_id="t1", item_type="track"
        )
    assert _ids(ranked) == []


def test_slskd_live_folder_kept_when_request_is_live(test_db):
    cand = _slsk_with_filename(
        "live-folder", r"user\music\Band\Here I Am_ Live from the Listening Room\20 Song.flac"
    )
    with patch.object(AcquisitionCoordinator, "_wanted_track_title", return_value="Song (Live)"), patch.object(
        test_db, "get_library_track", return_value={"id": "t1", "album_id": "a1"}
    ), patch.object(test_db, "get_library_album", return_value={"id": "a1", "title": "Studio"}):
        ranked = AcquisitionCoordinator().evaluate_and_rank(
            [cand], _slsk_profile(), db=test_db, track_id="t1", item_type="track"
        )
    assert _ids(ranked) == ["live-folder"]


def test_slskd_live_folder_kept_when_album_is_live(test_db):
    cand = _slsk_with_filename(
        "live-folder", r"user\music\Band\Here I Am_ Live from the Listening Room\20 Song.flac"
    )
    with patch.object(AcquisitionCoordinator, "_wanted_track_title", return_value="Song"), patch.object(
        test_db, "get_library_track", return_value={"id": "t1", "album_id": "a1"}
    ), patch.object(test_db, "get_library_album", return_value={"id": "a1", "title": "Live at X"}):
        ranked = AcquisitionCoordinator().evaluate_and_rank(
            [cand], _slsk_profile(), db=test_db, track_id="t1", item_type="track"
        )
    assert _ids(ranked) == ["live-folder"]


def test_slskd_mix_folder_not_skipped(test_db):
    cand = _slsk_with_filename("mix-folder", r"user\music\Band\Cottagecore Mix\20 Song.flac")
    with patch.object(AcquisitionCoordinator, "_wanted_track_title", return_value="Song"), patch.object(
        test_db, "get_library_track", return_value={"id": "t1", "album_id": "a1"}
    ), patch.object(test_db, "get_library_album", return_value={"id": "a1", "title": "Studio"}):
        ranked = AcquisitionCoordinator().evaluate_and_rank(
            [cand], _slsk_profile(), db=test_db, track_id="t1", item_type="track"
        )
    assert _ids(ranked) == ["mix-folder"]


def test_folder_version_mismatch_unit():
    from trackseerr.acquisition_coordinator import _folder_version_mismatch

    fwd = _slsk_with_filename("fwd", "user/music/Band/Live at Red Rocks/20 Song.flac")
    assert _folder_version_mismatch(fwd, "Song", "Studio") == "folder 'Live at Red Rocks' is a live release"
    assert _folder_version_mismatch(fwd, "Song (Live)", "Studio") is None

    tor = AcquisitionSearchResult(
        download_id="tor1",
        title=_FLAC,
        artist="A",
        source="torznab",
        protocol="torrent",
        item_type="track",
        extra={"filename": "user/music/Band/Live at Red Rocks/20 Song.flac"},
    )
    assert _folder_version_mismatch(tor, "Song", "Studio") is None


def test_folder_guard_disc_subfolder_under_live_album():
    from trackseerr.acquisition_coordinator import _folder_version_mismatch

    cand = _slsk_with_filename(
        "disc1", "user/music/Artist/Here I Am_ Live from the Listening Room/CD1/20 Song.flac"
    )
    assert _folder_version_mismatch(cand, "Song", "Here I Am") is not None


def test_folder_guard_runs_for_request_without_track_id(test_db):
    live = _slsk_with_filename("live", "user/music/Band/Live at Red Rocks/20 Song.flac")
    studio = _slsk_with_filename("studio", "user/music/Band/Studio Album/01 Song.flac")
    ranked = AcquisitionCoordinator().evaluate_and_rank(
        [live, studio],
        _slsk_profile(),
        db=test_db,
        track_id=None,
        item_type="track",
        wanted_title_hint="Song",
        wanted_album_hint="Studio Album",
        wanted_artist="Band",
    )
    assert _ids(ranked) == ["studio"]


def test_folder_guard_band_named_live():
    from trackseerr.acquisition_coordinator import _folder_version_mismatch

    cand = _slsk_with_filename("live_band", "user/music/Live/01 Lightning Crashes.flac")
    assert _folder_version_mismatch(cand, "Lightning Crashes", "Throwing Copper", wanted_artist="Live") is None


def test_folder_guard_studio_album_live_through_this_unknown_album():
    from trackseerr.acquisition_coordinator import _folder_version_mismatch

    studio_cand = _slsk_with_filename("hole", "user/music/Hole/Live Through This/01 Violet.flac")
    assert _folder_version_mismatch(studio_cand, "Violet", None, wanted_artist="Hole") is None

    live_cand = _slsk_with_filename("reading", "user/music/Hole/Live at Reading/01 Violet.flac")
    assert _folder_version_mismatch(live_cand, "Violet", None, wanted_artist="Hole") is not None


def test_length_check_skipped_for_estimated_or_album(test_db):
    from trackseerr.decision_engine import DurationInfo

    cands = [_slsk("long", _FLAC, length=420)]
    with patch(
        "trackseerr.acquisition_coordinator.resolve_duration",
        return_value=DurationInfo(210.0, estimated=True, source="estimate"),
    ):
        est = AcquisitionCoordinator().evaluate_and_rank(
            cands, _slsk_profile(), db=test_db, track_id="t1", item_type="track"
        )
    folder = _folder("long-folder", ["x.flac"], track_count=1, total=420)
    with patch("trackseerr.acquisition_coordinator.resolve_duration", return_value=DurationInfo(210.0)):
        alb = AcquisitionCoordinator().evaluate_and_rank(
            [folder], _slsk_profile(), db=test_db, album_id="a1", item_type="album"
        )
    assert _ids(est) == ["long"]
    assert _ids(alb) == ["long-folder"]


def test_length_check_skipped_without_length(test_db):
    from trackseerr.decision_engine import DurationInfo

    with patch("trackseerr.acquisition_coordinator.resolve_duration", return_value=DurationInfo(210.0)):
        ranked = AcquisitionCoordinator().evaluate_and_rank(
            [_slsk("nolen", _FLAC)], _slsk_profile(), db=test_db, track_id="t1", item_type="track"
        )
    assert _ids(ranked) == ["nolen"]


def test_pick_release_duration_track_named_uses_track():
    from trackseerr.acquisition_coordinator import pick_release_duration
    from trackseerr.decision_engine import DurationInfo

    track_dur = DurationInfo(200.0, estimated=False, source="tracks")
    album_dur = DurationInfo(1000.0, estimated=False, source="album")
    picked = pick_release_duration(
        "Yo-Yo Ma - Green (Vincent's Tune) [FLAC]",
        "Green (Vincent's Tune)",
        track_dur,
        album_dur,
    )
    assert picked is track_dur


def test_pick_release_duration_album_release_uses_album():
    from trackseerr.acquisition_coordinator import pick_release_duration
    from trackseerr.decision_engine import DurationInfo

    track_dur = DurationInfo(200.0, estimated=False, source="tracks")
    album_dur = DurationInfo(1000.0, estimated=False, source="album")
    picked = pick_release_duration(
        "Yo.Yo.Ma.Silkroad.Ensemble.Sing.Me.Home.2016.FLAC.[16bit.44.1kHz]-PK",
        "Green (Vincent's Tune)",
        track_dur,
        album_dur,
    )
    assert picked is album_dur


def test_pick_release_duration_album_unknown_returns_none():
    from trackseerr.acquisition_coordinator import pick_release_duration
    from trackseerr.decision_engine import DurationInfo

    track_dur = DurationInfo(200.0, estimated=False, source="tracks")
    picked = pick_release_duration(
        "Yo.Yo.Ma.Silkroad.Ensemble.Sing.Me.Home.2016.FLAC.[16bit.44.1kHz]-PK",
        "Green (Vincent's Tune)",
        track_dur,
        None,
    )
    assert picked is None


def test_pick_release_duration_no_wanted_title_keeps_track():
    from trackseerr.acquisition_coordinator import pick_release_duration
    from trackseerr.decision_engine import DurationInfo

    track_dur = DurationInfo(200.0, estimated=False, source="tracks")
    album_dur = DurationInfo(1000.0, estimated=False, source="album")
    picked = pick_release_duration(
        "Yo.Yo.Ma.Silkroad.Ensemble.Sing.Me.Home.2016.FLAC.[16bit.44.1kHz]-PK",
        None,
        track_dur,
        album_dur,
    )
    assert picked is track_dur


def test_album_duration_for_track_from_track_id(test_db):
    from trackseerr.acquisition_coordinator import album_duration_for_track

    _seed_tracks(test_db)
    info = album_duration_for_track(test_db, album_id=None, track_id="alb-t0")
    assert info is not None
    assert info.seconds == 200.0 * len(_TITLES)
    assert info.source == "album"
    assert info.estimated is False


def test_album_duration_for_track_missing_track_returns_none(test_db):
    from trackseerr.acquisition_coordinator import album_duration_for_track

    assert album_duration_for_track(test_db, album_id=None, track_id="missing-track-id") is None


def test_evaluate_and_rank_track_search_measures_album_torrent_against_album(test_db):
    from trackseerr.decision_engine import evaluate_prepared as real_evaluate_prepared

    _seed_tracks(test_db)
    cand = AcquisitionSearchResult(
        download_id="alb",
        title="A1 - alb 2016 FLAC",
        artist="A1",
        source="torznab",
        protocol="torrent",
        seeders=5,
        size_bytes=120_000_000,
    )
    with patch(
        "trackseerr.acquisition_coordinator.evaluate_prepared",
        wraps=real_evaluate_prepared,
    ) as mock_eval:
        ranked = AcquisitionCoordinator().evaluate_and_rank(
            [cand],
            _slsk_profile(),
            db=test_db,
            album_id="alb",
            track_id="alb-t0",
            item_type="track",
        )
    assert _ids(ranked) == ["alb"]
    assert mock_eval.call_count == 1
    assert mock_eval.call_args.kwargs["duration"].source == "album"


# --- Soulseek album folders ------------------------------------------------

_TITLES = ["Title One", "Title Two", "Title Three", "Title Four", "Title Five"]


def _folder(cid, names, track_count=None, total=None, title="Album (2011) [FLAC 16bit 44.1kHz]"):
    extra = {
        "directory": f"@@u\\Music\\{cid}",
        "filename": f"@@u\\Music\\{cid}",
        "files": [{"filename": f"@@u\\Music\\{cid}\\{n}", "size": 1000, "length_seconds": 200} for n in names],
        "track_count": len(names) if track_count is None else track_count,
        "total_length_seconds": total,
        "peer": {"has_free_slot": True, "queue_length": 0, "upload_speed": 1000},
    }
    return AcquisitionSearchResult(
        download_id=cid, title=title, artist="A", source="slskd", protocol="slskd",
        item_type="album", size_bytes=5000, extra=extra,
    )


def _good_names(n=5):
    return [f"{i + 1:02d} - {_TITLES[i]}.flac" for i in range(n)]


def _seed_tracks(db, titles=_TITLES, discs=1, album_id="alb"):
    db.upsert_library_artist({"id": "A1", "name": "A1"})
    db.upsert_library_album({"id": album_id, "artist_id": "A1", "title": album_id})
    for i, t in enumerate(titles):
        db.upsert_library_track(
            {"id": f"{album_id}-t{i}", "album_id": album_id, "artist_id": "A1", "title": t,
             "track_number": i + 1, "disc_number": 1 + (i % discs), "duration_seconds": 200.0}
        )


def _rank_album(db, cands):
    return AcquisitionCoordinator().evaluate_and_rank(
        cands, _slsk_profile(), db=db, album_id="alb", item_type="album"
    )


def test_album_request_ignores_slskd_track_files(test_db):
    ranked = _rank_album(test_db, [_slsk("file", _FLAC), _folder("dir", _good_names())])
    assert _ids(ranked) == ["dir"]


def test_track_request_ignores_slskd_folders(test_db):
    ranked = AcquisitionCoordinator().evaluate_and_rank(
        [_slsk("file", _FLAC), _folder("dir", _good_names())], _slsk_profile(), db=test_db, track_id="t1", item_type="track"
    )
    assert _ids(ranked) == ["file"]


def test_non_slskd_album_unaffected(test_db):
    _seed_tracks(test_db)
    tor = AcquisitionSearchResult(
        download_id="tor", title="Album [FLAC 16bit 44.1kHz]", artist="A", source="torznab",
        protocol="torrent", item_type="track", seeders=5,
    )
    assert _ids(_rank_album(test_db, [tor])) == ["tor"]


def test_slskd_folder_track_count_short_rejected(test_db):
    _seed_tracks(test_db)
    assert _rank_album(test_db, [_folder("short", _good_names(4))]) == []


def test_slskd_folder_bonus_tracks_tolerated(test_db):
    _seed_tracks(test_db)
    ok = _folder("bonus2", _good_names() + ["06 - Extra A.flac", "07 - Extra B.flac"])
    too_many = _folder("bonus3", _good_names() + ["06 - Extra A.flac", "07 - Extra B.flac", "08 - Extra C.flac"])
    assert _ids(_rank_album(test_db, [ok, too_many])) == ["bonus2"]


def test_slskd_folder_titles_must_match(test_db):
    _seed_tracks(test_db)
    wrong = _folder("wrong", [f"{i:02d} - Completely Different {i}.flac" for i in range(1, 6)])
    ranked = _rank_album(test_db, [wrong, _folder("right", _good_names())])
    assert _ids(ranked) == ["right"]


def test_slskd_folder_multi_disc_rejected(test_db):
    _seed_tracks(test_db, discs=2)
    assert _rank_album(test_db, [_folder("multi", _good_names())]) == []


def test_slskd_folder_total_length_checked(test_db):
    _seed_tracks(test_db)
    from trackseerr.decision_engine import DurationInfo

    cands = [_folder("long", _good_names(), total=1500), _folder("ok", _good_names(), total=1010)]
    with patch("trackseerr.acquisition_coordinator.resolve_duration", return_value=DurationInfo(1000.0)):
        ranked = _rank_album(test_db, cands)
    assert _ids(ranked) == ["ok"]


def test_slskd_folder_no_library_tracks_accepted(test_db):
    ranked = _rank_album(test_db, [_slsk("file", _FLAC), _folder("dir", ["a.flac"])])
    assert _ids(ranked) == ["dir"]


# ---------------------------------------------------------------------------
# 3. find_client_for_protocol Tests
# ---------------------------------------------------------------------------

def test_find_client_for_protocol(test_db):
    """Validates selecting enabled download client by protocol and priority."""
    # Seed qBittorrent priority 2, SABnzbd priority 1, slskd priority 1
    test_db.create_download_client(
        DownloadClientConfig(
            id="qbit-low",
            name="qBittorrent Backup",
            driver_type="qbittorrent",
            host_url="http://qbit-backup:8080",
            priority=2,
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="qbit-primary",
            name="qBittorrent Primary",
            driver_type="qbittorrent",
            host_url="http://qbit:8080",
            priority=1,
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="sab-primary",
            name="SABnzbd Usenet",
            driver_type="sabnzbd",
            host_url="http://sab:8080",
            priority=1,
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="slskd-client",
            name="slskd Client",
            driver_type="slskd",
            host_url="http://slskd:5030",
            priority=1,
            enabled=True,
        )
    )

    coordinator = AcquisitionCoordinator()

    # Torrent protocol -> should pick highest priority qbittorrent (qbit-primary)
    torrent_client = coordinator.find_client_for_protocol("torrent", test_db)
    assert torrent_client is not None
    assert torrent_client["id"] == "qbit-primary"

    # Usenet protocol -> sabnzbd
    usenet_client = coordinator.find_client_for_protocol("usenet", test_db)
    assert usenet_client is not None
    assert usenet_client["id"] == "sab-primary"

    # slskd protocol -> slskd
    slskd_client = coordinator.find_client_for_protocol("slskd", test_db)
    assert slskd_client is not None
    assert slskd_client["id"] == "slskd-client"

    # Unsupported protocol
    none_client = coordinator.find_client_for_protocol("ftp", test_db)
    assert none_client is None


# ---------------------------------------------------------------------------
# 4. search_and_grab Lifecycle Tests
# ---------------------------------------------------------------------------

def test_search_and_grab_qbittorrent(test_db):
    """Tests end-to-end search_and_grab for a torrent candidate with active_download record."""
    # Seed indexer & qBittorrent client
    test_db.create_indexer(
        IndexerConfig(
            id="idx-1",
            name="Prowlarr",
            indexer_type="torznab",
            host_url="http://prowlarr:9696",
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="client-qbit",
            name="qBittorrent",
            driver_type="qbittorrent",
            host_url="http://qbittorrent:8080",
            enabled=True,
        )
    )

    # Seed user and request to satisfy request_id foreign key constraint
    test_db.upsert_user("admin-1", "admin", "admin@test.com", is_admin=True)
    test_db.create_request(
        MusicRequest(
            id="req-123",
            user_id="admin-1",
            item_type="track",
            title="In Bloom",
            artist="Nirvana",
        )
    )

    candidate = AcquisitionSearchResult(
        download_id="dl-hash-12345",
        title="Nirvana - In Bloom [FLAC]",
        artist="Nirvana",
        item_type="track",
        size_bytes=35 * 1024 * 1024,
        magnet_url="magnet:?xt=urn:btih:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        source="torznab",
        protocol="torrent",
        seeders=42,
    )

    coordinator = AcquisitionCoordinator()

    mock_driver = MagicMock()
    mock_driver.download.return_value = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

    with patch.object(coordinator, "search_all_indexers", return_value=[candidate]), patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver",
        return_value=mock_driver,
    ):
        result = coordinator.search_and_grab(
            artist="Nirvana",
            title="In Bloom",
            request_id="req-123",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert result["success"] is True
    assert result["download_hash"] == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert result["client"] == "qBittorrent"
    assert result["release"] == "Nirvana - In Bloom [FLAC]"

    # Verify active_download in database
    dl_id = result["download_id"]
    active_dl = test_db.get_active_download(dl_id)
    assert active_dl is not None
    assert active_dl["request_id"] == "req-123"
    assert active_dl["client_id"] == "client-qbit"
    assert active_dl["status"] == DownloadStatus.QUEUED.value
    assert active_dl["title"] == "Nirvana - In Bloom [FLAC]"
    assert active_dl["size_bytes"] == 35 * 1024 * 1024


def test_search_and_grab_sabnzbd(test_db):
    """Tests search_and_grab dispatching to SABnzbd for usenet releases."""
    test_db.create_indexer(
        IndexerConfig(
            id="idx-nzb",
            name="NZBGeek",
            indexer_type="newznab",
            host_url="http://nzbgeek:5076",
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="client-sab",
            name="SABnzbd",
            driver_type="sabnzbd",
            host_url="http://sabnzbd:8080",
            enabled=True,
        )
    )

    candidate = AcquisitionSearchResult(
        download_id="nzb-100",
        title="Fleetwood Mac - Dreams [FLAC]",
        artist="Fleetwood Mac",
        download_url="http://nzbgeek:5076/getnzb/100.nzb",
        source="newznab",
        protocol="usenet",
        size_bytes=28 * 1024 * 1024,
    )

    coordinator = AcquisitionCoordinator()
    mock_sab = MagicMock()
    mock_sab.download.return_value = "SABnzbd_nzo_abc999"

    with patch.object(coordinator, "search_all_indexers", return_value=[candidate]), patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver",
        return_value=mock_sab,
    ):
        res = coordinator.search_and_grab(
            artist="Fleetwood Mac",
            title="Dreams",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    assert res["download_hash"] == "SABnzbd_nzo_abc999"
    assert res["client"] == "SABnzbd"


def test_search_and_grab_slskd(test_db):
    """Tests search_and_grab dispatching to slskd for Soulseek P2P results."""
    test_db.create_download_client(
        DownloadClientConfig(
            id="client-slskd",
            name="slskd",
            driver_type="slskd",
            host_url="http://slskd:5030",
            enabled=True,
        )
    )

    candidate = AcquisitionSearchResult(
        download_id="user1::Music/Song.flac",
        title="Aphex Twin - Xtal [FLAC]",
        artist="Aphex Twin",
        source="slskd",
        protocol="slskd",
        size_bytes=40 * 1024 * 1024,
    )

    coordinator = AcquisitionCoordinator()
    mock_slskd = MagicMock()
    mock_slskd.download.return_value = "user1::Music/Song.flac"

    with patch.object(coordinator, "search_all_indexers", return_value=[candidate]), patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver",
        return_value=mock_slskd,
    ):
        res = coordinator.search_and_grab(
            artist="Aphex Twin",
            title="Xtal",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    assert res["download_hash"] == "user1::Music/Song.flac"
    assert res["client"] == "slskd"


def test_search_and_grab_no_acceptable_releases(test_db):
    """Verifies search_and_grab returns failure when all releases are filtered out."""
    candidate_live = AcquisitionSearchResult(
        download_id="live-1",
        title="The Beatles - Hey Jude (Live Bootleg)",
        artist="The Beatles",
        source="torznab",
        protocol="torrent",
    )

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_all_indexers", return_value=[candidate_live]):
        res = coordinator.search_and_grab("The Beatles", "Hey Jude", db=test_db, trigger=GrabTrigger("request"))

    assert res["success"] is False
    assert "No acceptable releases found" in res["message"]


def test_search_and_grab_no_client_available(test_db):
    """Verifies graceful failure when no client is enabled for the candidate's protocol."""
    # Usenet candidate, but no SABnzbd client configured
    candidate_nzb = AcquisitionSearchResult(
        download_id="nzb-1",
        title="Led Zeppelin - Kashmir [FLAC]",
        artist="Led Zeppelin",
        source="newznab",
        protocol="usenet",
    )

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_all_indexers", return_value=[candidate_nzb]):
        res = coordinator.search_and_grab("Led Zeppelin", "Kashmir", db=test_db, trigger=GrabTrigger("request"))

    assert res["success"] is False
    assert "No enabled download client available for usenet" in res["message"]


# ---------------------------------------------------------------------------
# 5. Remote Path Mapping Tests
# ---------------------------------------------------------------------------

def test_translate_remote_path_scenarios():
    """Tests remote path translation and security traversal defense."""
    mappings = [
        {"remote_path": "/downloads/qbittorrent", "local_path": "/downloads"},
        {"remote_path": "/data/music", "local_path": "/mnt/music"},
    ]

    # Valid prefix match
    translated = translate_remote_path("/downloads/qbittorrent/Artist/Album", mappings)
    assert translated == "/downloads/Artist/Album"

    # Exact directory match without trailing slash
    exact = translate_remote_path("/downloads/qbittorrent", mappings)
    assert exact == "/downloads"

    # Path not matching any mapping
    unmatched = translate_remote_path("/var/lib/other/file.flac", mappings)
    assert unmatched == "/var/lib/other/file.flac"

    # None input
    assert translate_remote_path(None, mappings) is None

    # Path traversal attack defense
    traversal = translate_remote_path("/downloads/qbittorrent/../../etc/passwd", mappings)
    assert traversal is None


# ---------------------------------------------------------------------------
# 6. Requests API Native First with Lidarr Fallback
# ---------------------------------------------------------------------------

def test_requests_api_native_grab_precedence(app_and_client, test_db, test_config, seeded_users):
    """Tests requests API triggering native search_and_grab and skipping Lidarr when successful."""
    _, client = app_and_client
    admin = seeded_users["admin"]
    headers = _auth_headers(admin, test_db, test_config)

    # Seed native indexer and client
    test_db.create_indexer(
        IndexerConfig(
            id="idx-1",
            name="Prowlarr",
            indexer_type="torznab",
            host_url="http://prowlarr:9696",
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="cli-qbit",
            name="qBittorrent",
            driver_type="qbittorrent",
            host_url="http://qbit:8080",
            enabled=True,
        )
    )

    with patch(
        "trackseerr.request_submission.seed_request_catalog"
    ), patch(
        "trackseerr.api.routes.requests.acquisition_coordinator.search_and_grab",
        return_value={"success": True, "download_id": "dl-12345", "download_hash": "hash123"},
    ) as mock_grab, patch(
        "trackseerr.lidarr_queue.lidarr_worker.start_trickle"
    ) as mock_lidarr:
        resp = client.post(
            "/api/requests",
            headers=headers,
            json={
                "item_type": "album",
                "title": "OK Computer",
                "artist": "Radiohead",
            },
        )

    assert resp.status_code == 201
    assert mock_grab.called
    assert not mock_lidarr.called


def test_requests_api_no_lidarr_fallback_when_native_unmatched(app_and_client, test_db, test_config, seeded_users):
    """In native mode an unmatched native search never falls back to Lidarr (the interlock is strict)."""
    app, client = app_and_client
    admin = seeded_users["admin"]
    headers = _auth_headers(admin, test_db, test_config)

    # Seed native indexer and client
    test_db.create_indexer(
        IndexerConfig(
            id="idx-1",
            name="Prowlarr",
            indexer_type="torznab",
            host_url="http://prowlarr:9696",
            enabled=True,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="cli-qbit",
            name="qBittorrent",
            driver_type="qbittorrent",
            host_url="http://qbit:8080",
            enabled=True,
        )
    )

    mock_lidarr_client = MagicMock()
    app.dependency_overrides[get_lidarr_client] = lambda: mock_lidarr_client

    try:
        with patch(
            "trackseerr.request_submission.seed_request_catalog"
        ), patch(
            "trackseerr.api.routes.requests.acquisition_coordinator.search_and_grab",
            return_value={"success": False, "message": "No acceptable releases found"},
        ) as mock_grab, patch(
            "trackseerr.lidarr_queue.lidarr_worker.start_trickle"
        ) as mock_lidarr:
            resp = client.post(
                "/api/requests",
                headers=headers,
                json={
                    "item_type": "album",
                    "title": "Rare B-Sides",
                    "artist": "Radiohead",
                },
            )

        assert resp.status_code == 201
        assert mock_grab.called
        assert not mock_lidarr.called
    finally:
        app.dependency_overrides.pop(get_lidarr_client, None)


# ---------------------------------------------------------------------------
# 7. POST /api/missing/{track_id}/grab Endpoint Tests
# ---------------------------------------------------------------------------

def test_missing_track_grab_endpoint(app_and_client, test_db, test_config, seeded_users):
    """Tests the admin-only POST /api/missing/{track_id}/grab endpoint."""
    _, client = app_and_client
    admin = seeded_users["admin"]
    alice = seeded_users["alice"]

    # Insert playlist first to satisfy foreign key constraint on missing_tracks
    test_db.upsert_playlist("pl-1", "My Playlist", service="spotify")

    # Insert missing track into DB
    with test_db._lock:
        cur = test_db.conn.execute(
            """
            INSERT INTO missing_tracks (playlist_id, title, artist, album, url, lidarr_status)
            VALUES ('pl-1', 'Creep', 'Radiohead', 'Pablo Honey', '', 'unmonitored')
            """
        )
        test_db.conn.commit()
        track_id = cur.lastrowid

    # 1. Non-admin access should be forbidden (403)
    user_headers = _auth_headers(alice, test_db, test_config)
    resp_user = client.post(f"/api/missing/{track_id}/grab", headers=user_headers)
    assert resp_user.status_code == 403

    # 2. Non-existent track ID should return 404
    admin_headers = _auth_headers(admin, test_db, test_config)
    resp_404 = client.post("/api/missing/999999/grab", headers=admin_headers)
    assert resp_404.status_code == 404

    # 3. Successful admin grab dispatch
    with patch(
        "trackseerr.api.routes.missing.acquisition_coordinator.search_and_grab",
        return_value={
            "success": True,
            "download_id": "dl-missing-1",
            "download_hash": "hash-missing-1",
            "release": "Radiohead - Creep [FLAC]",
            "client": "qBittorrent",
            "score": 950,
        },
    ) as mock_grab:
        resp_admin = client.post(f"/api/missing/{track_id}/grab", headers=admin_headers)

    assert resp_admin.status_code == 200
    data = resp_admin.json()
    assert data["success"] is True
    assert data["download_id"] == "dl-missing-1"
    assert data["client"] == "qBittorrent"
    mock_grab.assert_called_once_with(
        artist="Radiohead",
        title="Creep",
        album="Pablo Honey",
        item_type="track",
        db=test_db,
        trigger=GrabTrigger("wanted", ref="pl-1", label="My Playlist", actor_user_id="admin-1"),
    )


# ---------------------------------------------------------------------------
# 8. Download Client Category & Remote Path Mappings Payload Tests
# ---------------------------------------------------------------------------

def test_download_client_category_and_mappings_payload(app_and_client, test_db, test_config, seeded_users):
    """Tests saving category and remote_path_mappings via download clients API."""
    _, client = app_and_client
    admin = seeded_users["admin"]
    headers = _auth_headers(admin, test_db, test_config)

    payload = {
        "name": "qBittorrent Mapped",
        "driver_type": "qbittorrent",
        "host_url": "http://qbittorrent:8080",
        "category": "music",
        "remote_path_mappings": [
            {"remote_path": "/downloads/torrents", "local_path": "/local/downloads"}
        ],
    }
    resp = client.post("/api/settings/download-clients", headers=headers, json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["category"] == "music"
    assert len(data["remote_path_mappings"]) == 1
    assert data["remote_path_mappings"][0]["remote_path"] == "/downloads/torrents"
    assert data["remote_path_mappings"][0]["local_path"] == "/local/downloads"

    # Verify stored in DB extra_settings_json
    client_row = test_db.get_download_client(data["id"])
    assert client_row is not None
    extra = json.loads(client_row["extra_settings_json"])
    assert extra["category"] == "music"
    assert extra["remote_path_mappings"] == [
        {"remote_path": "/downloads/torrents", "local_path": "/local/downloads"}
    ]



def test_find_blocklist_entry_matches_hash_guid_title(test_db):
    test_db.add_to_blocklist(source_title="Hash Rel", info_hash="ABCDEF0123", reason="r-hash", indexer="i1")
    test_db.add_to_blocklist(source_title="Guid Rel", release_guid="guid-1", reason="r-guid")
    test_db.add_to_blocklist(source_title="Artist - Title [FLAC]", reason="r-title")
    by_hash = test_db.find_blocklist_entry(info_hash="abcdef0123")
    assert by_hash["reason"] == "r-hash" and by_hash["indexer"] == "i1" and by_hash["created_at"]
    assert test_db.find_blocklist_entry(release_guid="guid-1")["reason"] == "r-guid"
    assert test_db.find_blocklist_entry(release_title="artist - title [flac]")["reason"] == "r-title"
    assert test_db.find_blocklist_entry(release_title="Nope", release_guid="x", info_hash="y") is None
    assert test_db.is_blocklisted(release_guid="guid-1") is True
    assert test_db.is_blocklisted(release_title="Nope") is False


# ---------------------------------------------------------------------------
# Indexer / client priority, round-robin and failover
# ---------------------------------------------------------------------------

def _mk_client(db, cid, driver_type="qbittorrent", priority=1):
    db.create_download_client(
        DownloadClientConfig(
            id=cid, name=cid, driver_type=driver_type, host_url=f"http://{cid}:8080", priority=priority, enabled=True
        )
    )


def _torrent_candidate():
    return AcquisitionSearchResult(
        download_id="t1", title="A - B [FLAC]", artist="A", item_type="track", source="torznab", protocol="torrent",
        magnet_url="magnet:?xt=urn:btih:" + "a" * 40,
    )


def test_search_all_indexers_stamps_indexer_priority(test_db):
    test_db.create_indexer(
        IndexerConfig(
            id="idx-1", name="Pri Indexer", indexer_type="torznab", host_url="http://prowlarr:9696",
            api_key="k", enabled=True, priority=7,
        )
    )
    _mk_client(test_db, "slskd-1", "slskd", priority=3)
    torrent = AcquisitionSearchResult(
        download_id="t1", title="A - B", artist="A", item_type="track", source="torznab", protocol="torrent"
    )
    soulseek = AcquisitionSearchResult(
        download_id="s1", title="A - B.flac", artist="A", item_type="track", source="slskd", protocol="slskd"
    )
    idx_driver, sl_driver = MagicMock(), MagicMock()
    idx_driver.search.return_value = [torrent]
    sl_driver.search.return_value = [soulseek]
    with patch("trackseerr.acquisition_coordinator.get_indexer_driver", return_value=idx_driver), patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=sl_driver
    ):
        results = AcquisitionCoordinator().search_all_indexers("A", "B", db=test_db)
    by_id = {r.download_id: r for r in results}
    assert by_id["t1"].extra["indexer_priority"] == 7
    assert by_id["s1"].extra["indexer_priority"] == 3
    assert by_id["s1"].extra["indexer_name"] == "slskd-1"


def test_clients_for_protocol_orders_by_priority(test_db):
    _mk_client(test_db, "low", priority=5)
    _mk_client(test_db, "high", priority=1)
    _mk_client(test_db, "mid", priority=3)
    _mk_client(test_db, "sab", "sabnzbd", priority=1)
    ids = [c["id"] for c in AcquisitionCoordinator().clients_for_protocol("torrent", test_db)]
    assert ids == ["high", "mid", "low"]
    assert AcquisitionCoordinator().clients_for_protocol("ftp", test_db) == []


def test_clients_for_protocol_round_robin_equal_priority(test_db):
    _mk_client(test_db, "a", priority=1)
    _mk_client(test_db, "b", priority=1)
    _mk_client(test_db, "c", priority=2)
    coordinator = AcquisitionCoordinator()
    heads = [coordinator.clients_for_protocol("torrent", test_db)[0]["id"] for _ in range(4)]
    assert heads[0] != heads[1] and heads[0] == heads[2] and heads[1] == heads[3]
    assert {heads[0], heads[1]} == {"a", "b"}
    assert coordinator.clients_for_protocol("torrent", test_db)[-1]["id"] == "c"


def test_clients_for_protocol_backed_off_client_goes_last(test_db):
    _mk_client(test_db, "a", priority=1)
    _mk_client(test_db, "b", priority=2)
    coordinator = AcquisitionCoordinator()
    coordinator._mark_client_failed({"id": "a", "name": "a"}, "boom")
    assert [c["id"] for c in coordinator.clients_for_protocol("torrent", test_db)] == ["b", "a"]
    coordinator._client_backoff["a"] = 0.0  # deadline passed
    assert [c["id"] for c in coordinator.clients_for_protocol("torrent", test_db)] == ["a", "b"]


def _drivers(**by_client):
    return lambda cfg: by_client[cfg["id"]]


def test_dispatch_failover_to_next_client(test_db):
    _mk_client(test_db, "first", priority=1)
    _mk_client(test_db, "second", priority=2)
    bad, good = MagicMock(), MagicMock()
    bad.download.side_effect = httpx.ConnectError("refused")
    good.download.return_value = "hash-2"
    coordinator = AcquisitionCoordinator()
    client, dl_hash = coordinator.dispatch_with_failover(test_db, _torrent_candidate(), _drivers(first=bad, second=good))
    assert client["id"] == "second" and dl_hash == "hash-2"
    assert not coordinator._client_available("first")
    # next grab tries the healthy client first
    assert coordinator.clients_for_protocol("torrent", test_db)[0]["id"] == "second"


def test_dispatch_unavailable_does_not_failover(test_db):
    _mk_client(test_db, "first", priority=1)
    _mk_client(test_db, "second", priority=2)
    gone, other = MagicMock(), MagicMock()
    gone.download.side_effect = AcquisitionUnavailableError("gone")
    coordinator = AcquisitionCoordinator()
    with pytest.raises(AcquisitionUnavailableError):
        coordinator.dispatch_with_failover(test_db, _torrent_candidate(), _drivers(first=gone, second=other))
    other.download.assert_not_called()
    assert coordinator._client_available("first")


def test_dispatch_all_fail_returns_last_error(test_db):
    _mk_client(test_db, "first", priority=1)
    _mk_client(test_db, "second", priority=2)
    one, two = MagicMock(), MagicMock()
    one.download.side_effect = httpx.ConnectError("one down")
    two.download.side_effect = RuntimeError("two down")
    coordinator = AcquisitionCoordinator()
    with pytest.raises(RuntimeError, match="two down"):
        coordinator.dispatch_with_failover(test_db, _torrent_candidate(), _drivers(first=one, second=two))
    # grab_candidate reports it as a failed dispatch rather than raising
    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", side_effect=_drivers(first=one, second=two)):
        res = coordinator.grab_candidate(
            test_db, _torrent_candidate(), parsed_quality="FLAC", score=1, artist="A", album=None, item_type="track",
            request_id=None, track_id=None, album_id=None, trigger=GrabTrigger("request"),
        )
    assert res["success"] is False and "two down" in res["message"]


@pytest.mark.parametrize(
    "reason,cleared",
    [("download_failed", True), ("awaiting_sync", True), ("rate_limited", False)],
)
def test_successful_grab_clears_only_stale_download_notes(test_db, reason, cleared):
    from trackseerr.models import MusicRequest

    _mk_client(test_db, "first", priority=1)
    test_db.upsert_user("u-note", "note_user", "note@example.com")
    test_db.create_request(
        MusicRequest(id="req-note", user_id="u-note", item_type="track", title="T", artist="A")
    )
    test_db.set_request_outcome("req-note", reason, "some note", schedule=False)
    drv = MagicMock()
    drv.download.return_value = "hash-note-1"
    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", side_effect=_drivers(first=drv)):
        res = AcquisitionCoordinator().grab_candidate(
            test_db, _torrent_candidate(), parsed_quality="FLAC", score=1, artist="A", album=None, item_type="track",
            request_id="req-note", track_id=None, album_id=None, trigger=GrabTrigger("request"),
        )
    assert res["success"] is True
    req = test_db.get_request("req-note")
    if cleared:
        assert req["status_reason"] is None and req["status_message"] is None
    else:
        assert req["status_reason"] == reason and req["status_message"] == "some note"


def test_dispatch_no_client_raises(test_db):
    with pytest.raises(NoClientAvailable):
        AcquisitionCoordinator().dispatch_with_failover(test_db, _torrent_candidate())


# ---------------------------------------------------------------------------- search_log recording


def _seed_two_sources(db):
    db.create_indexer(
        IndexerConfig(id="idx-t", name="Prowlarr Torznab", indexer_type="torznab",
                      host_url="http://prowlarr:9696", api_key="k", enabled=True)
    )
    db.create_download_client(
        DownloadClientConfig(id="cli-s", name="slskd Soulseek", driver_type="slskd",
                             host_url="http://slskd:5030", api_key="k", enabled=True)
    )


def _patched_drivers(torz_search, slsk_search):
    torz, slsk = MagicMock(), MagicMock()
    torz.search.side_effect = torz_search
    slsk.search.side_effect = slsk_search
    return (
        patch("trackseerr.acquisition_coordinator.get_indexer_driver", return_value=torz),
        patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=slsk),
    )


def test_search_all_indexers_records_each_source_with_context(test_db):
    from trackseerr.acquisition_coordinator import SearchContext

    _seed_two_sources(test_db)
    p1, p2 = _patched_drivers(lambda **kw: [_result("a")], lambda **kw: [_result("b"), _result("c")])
    ctx = SearchContext(trigger_kind="manual", trigger_ref="ref1", trigger_label="lbl", request_id="rq",
                        track_id="tr", album_id="al", rung=2)
    with p1, p2:
        AcquisitionCoordinator().search_all_indexers("Radiohead", "Karma Police", db=test_db, context=ctx)
    rows, total = test_db.list_search_log(1, 50)
    assert total == 2
    by_type = {r["source_type"]: r for r in rows}
    assert by_type["torznab"]["source_name"] == "Prowlarr Torznab" and by_type["torznab"]["result_count"] == 1
    assert by_type["slskd"]["result_count"] == 2
    for r in rows:
        assert (r["trigger_kind"], r["trigger_ref"], r["trigger_label"]) == ("manual", "ref1", "lbl")
        assert (r["request_id"], r["track_id"], r["album_id"], r["rung"]) == ("rq", "tr", "al", 2)
        assert r["query_artist"] == "Radiohead" and r["query_title"] == "Karma Police" and r["error"] is None


def test_search_all_indexers_records_error_row(test_db):
    _seed_two_sources(test_db)

    def boom(**kw):
        raise httpx.ConnectError("connection refused")

    p1, p2 = _patched_drivers(boom, lambda **kw: [])
    with p1, p2:
        AcquisitionCoordinator().search_all_indexers("A", "T", db=test_db)
    rows, _ = test_db.list_search_log(1, 50)
    err = next(r for r in rows if r["source_type"] == "torznab")
    assert err["result_count"] == 0 and "connection refused" in err["error"]
    assert next(r for r in rows if r["source_type"] == "slskd")["error"] is None


def test_search_with_fallback_records_rung_numbers(test_db):
    from trackseerr.acquisition_coordinator import SearchContext

    test_db.create_indexer(
        IndexerConfig(id="idx-t", name="Prowlarr Torznab", indexer_type="torznab",
                      host_url="http://prowlarr:9696", api_key="k", enabled=True)
    )
    driver = MagicMock()
    driver.search.return_value = []
    with patch("trackseerr.acquisition_coordinator.get_indexer_driver", return_value=driver):
        AcquisitionCoordinator().search_with_fallback(
            "Radiohead", "Karma Police (Remastered 2009)", "OK Computer (Deluxe)", test_db,
            context=SearchContext(trigger_kind="manual"),
        )
    rows, total = test_db.list_search_log(1, 50)
    rungs = sorted(r["rung"] for r in rows)
    assert total >= 2 and rungs[0] == 1 and rungs == list(range(1, total + 1))
    assert all(r["trigger_kind"] == "manual" for r in rows)


def test_search_recording_failure_does_not_break_search(test_db, caplog):
    import sqlite3

    _seed_two_sources(test_db)
    p1, p2 = _patched_drivers(lambda **kw: [_result("a")], lambda **kw: [_result("b")])
    with p1, p2, patch.object(test_db, "record_search", side_effect=sqlite3.OperationalError("locked")):
        with caplog.at_level("WARNING", logger="trackseerr.acquisition_coordinator"):
            results = AcquisitionCoordinator().search_all_indexers("A", "T", db=test_db)
    assert len(results) == 2
    assert any("Could not record search" in r.getMessage() for r in caplog.records)


def test_slskd_search_skips_gated_peer(test_db):
    from datetime import datetime, timedelta, timezone
    from trackseerr.clients.acquisition.slskd import SlskdDriver

    test_db.create_download_client(
        DownloadClientConfig(id="cli-slskd", name="slskd", driver_type="slskd", host_url="http://slskd:5030", enabled=True)
    )
    until = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    test_db.set_slskd_peer_state("cli-slskd", "GatedGuy", "gated", until)
    test_db.set_slskd_peer_state("cli-slskd", "FriendlyGuy", "unlocked", until)
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="k")
    seen = []

    def fake_search(artist=None, title=None, album=None):
        for name in ("GatedGuy", "FriendlyGuy"):
            if not driver._peer_rejected({"username": name}):
                seen.append(name)
        return [AcquisitionSearchResult(download_id=n, title=f"{n} - Song.flac", artist="A", item_type="track",
                                        source="slskd", protocol="slskd") for n in seen]

    with patch.object(driver, "search", side_effect=fake_search), patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver
    ):
        AcquisitionCoordinator().search_all_indexers("A", "Song", db=test_db)
    assert seen == ["FriendlyGuy"]
