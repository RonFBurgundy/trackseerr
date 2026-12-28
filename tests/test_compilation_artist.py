"""Unit tests for compilation album-artist resolution and MusicBrainz identity lookup."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from trackseerr.clients.mbid_enricher import (
    VARIOUS_ARTISTS_MBID,
    MbidEnricherClient,
    _is_ranked_list_series,
    _parse_rg_series,
)
from trackseerr.compilation_artist import (
    compilation_display_artist,
    series_from_title,
    soundtrack_name,
    work_out_compilation_artist,
)
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.models import LibraryAlbum, LibraryArtist
from trackseerr.storage import Database


def _resp(status_code: int, payload: dict) -> MagicMock:
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = payload
    return r


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Now That's What I Call Music! 44", "Now That's What I Call Music!"),
        ("UKF Drum & Bass 2013", "UKF Drum & Bass"),
        ("Glitch & Funk, Volume 2", "Glitch & Funk"),
        ("we are friends, vol. 9", "we are friends"),
        ("Hospitality (Vol. 1)", "Hospitality"),
        ("FabricLive #3", "FabricLive"),
        ("Black Label XL", None),
        ("Michael", None),
        ("AB 1", None),
        ("", None),
    ],
)
def test_series_from_title(title: str, expected: str | None) -> None:
    assert series_from_title(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Rocky IV: Original Motion Picture Soundtrack", "Rocky IV"),
        ("The Music of Grand Theft Auto V, Volume 1: Original Music", "Grand Theft Auto V"),
        ("Saturday Night Fever: The Original Movie Sound Track", "Saturday Night Fever"),
        ("Drive (Original Soundtrack)", "Drive"),
        ("Akira OST", "Akira"),
        ("Pulp Fiction: Music from the Motion Picture", "Pulp Fiction"),
        ("Original Soundtrack", ""),
    ],
)
def test_soundtrack_name(title: str, expected: str) -> None:
    assert soundtrack_name(title) == expected


def test_work_out_compilation_artist_precedence_and_no_rg_id() -> None:
    enricher = MagicMock()

    # 1. Soundtrack beats MB series, title series, and label
    enricher.get_release_group_identity.return_value = {
        "series": ["UKF Drum & Bass series"],
        "labels": ["UKF Music"],
    }
    assert (
        work_out_compilation_artist(
            enricher,
            {
                "title": "Rocky IV: Original Motion Picture Soundtrack 2013",
                "secondary_types": ["Soundtrack", "Compilation"],
                "mb_release_group_id": "rg-1",
            },
        )
        == ("Rocky IV", True)
    )

    # 2. MB series beats title series and label (and strips trailing " series")
    enricher.get_release_group_identity.return_value = {
        "series": ["UKF Drum & Bass series"],
        "labels": ["UKF Music"],
    }
    assert (
        work_out_compilation_artist(
            enricher,
            {
                "title": "UKF Drum & Bass 2013",
                "secondary_types": ["Compilation"],
                "mb_release_group_id": "rg-1b",
            },
        )
        == ("UKF Drum & Bass", True)
    )

    # 2. Soundtrack beats title series and label (handles JSON string secondary_types)
    enricher.get_release_group_identity.return_value = {
        "series": [],
        "labels": ["Capitol Records"],
    }
    assert (
        work_out_compilation_artist(
            enricher,
            {
                "title": "The Music of Grand Theft Auto V, Volume 1: Original Music",
                "secondary_types": '["Compilation", "Soundtrack"]',
                "mb_release_group_id": "rg-2",
            },
        )
        == ("Grand Theft Auto V", True)
    )

    # 3. Title series beats label
    enricher.get_release_group_identity.return_value = {
        "series": [],
        "labels": ["OWSLA"],
    }
    assert (
        work_out_compilation_artist(
            enricher,
            {
                "title": "we are friends, vol. 9",
                "secondary_types": ["Compilation"],
                "mb_release_group_id": "rg-3",
            },
        )
        == ("we are friends", True)
    )

    # 4. Label used when nothing else matches
    enricher.get_release_group_identity.return_value = {
        "series": [],
        "labels": ["Technique Recordings"],
    }
    assert (
        work_out_compilation_artist(
            enricher,
            {
                "title": "Black Label XL",
                "secondary_types": ["Compilation"],
                "mb_release_group_id": "rg-4",
            },
        )
        == ("Technique Recordings", True)
    )

    # 5. "" when nothing matches and no mb_release_group_id skips enricher
    enricher.get_release_group_identity.reset_mock()
    assert (
        work_out_compilation_artist(
            enricher,
            {
                "title": "Black Label XL",
                "secondary_types": ["Compilation"],
                "mb_release_group_id": None,
            },
        )
        == ("", True)
    )
    enricher.get_release_group_identity.assert_not_called()


def test_compilation_display_artist_guards_and_db_caching(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "comp.db"))
    try:
        db.upsert_library_artist(
            LibraryArtist(id="va-1", name="Various Artists", mbid=VARIOUS_ARTISTS_MBID, monitored=True)
        )
        db.upsert_library_artist(
            LibraryArtist(id="art-2", name="Daft Punk", mbid="056e4f3e-d505-4dad-8ec1-d04f521cbb56", monitored=True)
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-1",
                artist_id="va-1",
                title="UKF Drum & Bass 2013",
                mb_release_group_id="rg-ukf",
            )
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-empty",
                artist_id="va-1",
                title="Untitled Compilation",
                mb_release_group_id=None,
            )
        )

        va_artist = db.get_library_artist("va-1")
        other_artist = db.get_library_artist("art-2")
        assert va_artist is not None and other_artist is not None

        enricher = MagicMock()
        enricher.get_release_group_identity.return_value = {"series": [], "labels": []}

        # Setting "various" -> None, enricher not called
        alb = db.get_library_album("alb-1")
        assert alb is not None
        assert (
            compilation_display_artist(db, enricher, alb, va_artist, {"compilation_album_artist": "various"})
            is None
        )
        enricher.get_release_group_identity.assert_not_called()

        # Non-VA artist -> None even when setting is "series_label"
        assert (
            compilation_display_artist(
                db, enricher, alb, other_artist, {"compilation_album_artist": "series_label"}
            )
            is None
        )
        enricher.get_release_group_identity.assert_not_called()

        # Setting "series_label" on VA -> works out once, persists, second call skips enricher
        first = compilation_display_artist(
            db, enricher, alb, va_artist, {"compilation_album_artist": "series_label"}
        )
        assert first == "UKF Drum & Bass"
        assert enricher.get_release_group_identity.call_count == 1

        reloaded = db.get_library_album("alb-1")
        assert reloaded is not None
        assert reloaded["compilation_artist"] == "UKF Drum & Bass"
        second = compilation_display_artist(
            db, enricher, reloaded, va_artist, {"compilation_album_artist": "series_label"}
        )
        assert second == "UKF Drum & Bass"
        assert enricher.get_release_group_identity.call_count == 1

        # Empty result stores "" and returns None without recomputing on subsequent calls
        alb_empty = db.get_library_album("alb-empty")
        assert alb_empty is not None
        assert (
            compilation_display_artist(
                db, enricher, alb_empty, va_artist, {"compilation_album_artist": "series_label"}
            )
            is None
        )
        reloaded_empty = db.get_library_album("alb-empty")
        assert reloaded_empty is not None
        assert reloaded_empty["compilation_artist"] == ""
        assert (
            compilation_display_artist(
                db, enricher, reloaded_empty, va_artist, {"compilation_album_artist": "series_label"}
            )
            is None
        )
    finally:
        db.close()


def test_get_release_group_identity_parsing_filtering_and_caching(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "mb_cache.db"))
    try:
        store = MbMetadataStore(db)
        enricher = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=store)

        series_payload = {
            "id": "rg-1",
            "relations": [
                {"target-type": "url", "url": {"resource": "https://example.com"}},
                {"target-type": "series", "series": {"id": "s1", "name": "UKF Drum & Bass"}},
                {"target-type": "series", "series": {"id": "s1", "name": "UKF Drum & Bass"}},
                {"target-type": "series", "series": {"id": "s2", "name": "UKF Compilations"}},
            ],
        }
        releases_payload = {
            "releases": [
                {
                    "id": "r1",
                    "label-info": [
                        {"label": {"name": "[no label]"}},
                        {"label": {"name": "Not On Label"}},
                        {"label": {"name": "No Label Records"}},
                        {"label": {"name": "OWSLA"}},
                        {"label": {"name": "Technique Recordings"}},
                    ],
                },
                {
                    "id": "r2",
                    "label-info": [
                        {"label": {"name": "Technique Recordings"}},
                        {"label": {"name": "Beta Label"}},
                    ],
                },
            ]
        }

        enricher._request = MagicMock(
            side_effect=[_resp(200, series_payload), _resp(200, releases_payload)]
        )

        identity = enricher.get_release_group_identity("rg-1")
        assert identity == {
            "series": ["UKF Drum & Bass", "UKF Compilations"],
            "labels": ["Technique Recordings", "Beta Label", "OWSLA"],
            "secondary_types": [],
            "complete": True,
        }
        assert enricher._request.call_count == 2

        # L1 cache hit
        assert enricher.get_release_group_identity("rg-1") == identity
        assert enricher._request.call_count == 2

        # L2 cache hit in a fresh client sharing the persistent store
        enricher2 = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=store)
        enricher2._request = MagicMock()
        assert enricher2.get_release_group_identity("rg-1") == identity
        enricher2._request.assert_not_called()

        # Transient failure is not persisted to L2 store
        enricher2._request = MagicMock(side_effect=requests.ConnectionError("boom"))
        assert enricher2.get_release_group_identity("rg-transient") == {
            "series": [],
            "labels": [],
            "secondary_types": [],
            "complete": False,
        }
        assert store.get("rg_identity:v1:rg-transient") == (False, None)
    finally:
        db.close()


def test_identity_transient_marks_incomplete(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "mb_transient.db"))
    try:
        store = MbMetadataStore(db)
        enricher = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=store)
        enricher._request = MagicMock(
            side_effect=[_resp(200, {"relations": []}), _resp(503, {})]
        )
        identity = enricher.get_release_group_identity("rg-503")
        assert identity["complete"] is False
    finally:
        db.close()


def test_identity_success_marks_complete(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "mb_success.db"))
    try:
        store = MbMetadataStore(db)
        enricher = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=store)
        enricher._request = MagicMock(
            side_effect=[_resp(200, {"relations": []}), _resp(404, {})]
        )
        identity = enricher.get_release_group_identity("rg-ok")
        assert identity["complete"] is True
    finally:
        db.close()


def test_display_artist_not_cached_after_failed_lookup() -> None:
    db = MagicMock()
    enricher = MagicMock()
    enricher.get_release_group_identity.return_value = {
        "series": [],
        "labels": [],
        "complete": False,
    }
    album: dict[str, Any] = {
        "id": "alb-retry",
        "title": "we are friends, vol. 9",
        "mb_release_group_id": "rg-retry",
        "compilation_artist": None,
    }
    artist = {"mbid": VARIOUS_ARTISTS_MBID}
    settings = {"compilation_album_artist": "series_label"}

    first = compilation_display_artist(db, enricher, album, artist, settings)
    assert first == "we are friends"
    db.set_album_compilation_artist.assert_not_called()
    assert album["compilation_artist"] is None

    second = compilation_display_artist(db, enricher, album, artist, settings)
    assert second == "we are friends"
    assert enricher.get_release_group_identity.call_count == 2


def test_display_artist_cached_after_complete_lookup() -> None:
    db = MagicMock()
    enricher = MagicMock()
    enricher.get_release_group_identity.return_value = {
        "series": ["UKF Drum & Bass"],
        "labels": [],
        "complete": True,
    }
    album: dict[str, Any] = {
        "id": "alb-ok",
        "title": "UKF Drum & Bass 2013",
        "mb_release_group_id": "rg-ok",
        "compilation_artist": None,
    }
    artist = {"mbid": VARIOUS_ARTISTS_MBID}
    settings = {"compilation_album_artist": "series_label"}

    first = compilation_display_artist(db, enricher, album, artist, settings)
    assert first == "UKF Drum & Bass"
    db.set_album_compilation_artist.assert_called_once_with("alb-ok", "UKF Drum & Bass")
    assert album["compilation_artist"] == "UKF Drum & Bass"

    second = compilation_display_artist(db, enricher, album, artist, settings)
    assert second == "UKF Drum & Bass"
    assert enricher.get_release_group_identity.call_count == 1


def test_parse_rg_series_skips_awards_and_ranked_lists() -> None:
    payload = {
        "relations": [
            {
                "type": "part of",
                "target-type": "series",
                "series": {"name": "Grammy Award: Album of the Year nominees", "type": "Release group award"},
            },
            {
                "type": "part of",
                "target-type": "series",
                "series": {
                    "name": "Rolling Stone: 500 Greatest Albums of All Time: 2003 edition",
                    "type": "Release group series",
                },
            },
            {
                "type": "part of",
                "target-type": "series",
                "series": {"name": "Absolute Radio’s The 100 Collection", "type": "Release group series"},
            },
            {
                "type": "part of",
                "target-type": "series",
                "series": {
                    "name": "Pitchfork: The 50 Best Movie Soundtracks of All Time",
                    "type": "Release group series",
                },
            },
            {
                "type": "part of",
                "target-type": "series",
                "series": {"name": "Now That’s What I Call Music!", "type": "Release group series"},
            },
        ]
    }
    assert _parse_rg_series(payload) == ["Now That’s What I Call Music!"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Now That’s What I Call Music!", False),
        ("UKF Drum & Bass", False),
        ("20 Years of Technique", False),
        ("Ministry of Sound: The Chillout Sessions", False),
        ("Liquicity Drum & Bass Yearly Compilations", False),
        ("Toolroom Longplayer", False),
        ("Savage Selects", False),
        ("Pitchfork: The 50 Best Movie Soundtracks of All Time", True),
        ("Billboard 200 Decade-End Chart 1970s", True),
        ("The Guardian 100 Best Albums Ever", True),
        ("Absolute Radio’s The 100 Collection", True),
        ("Ampex Golden Reel Award winners", True),
    ],
)
def test_is_ranked_list_series(name: str, expected: bool) -> None:
    assert _is_ranked_list_series(name) is expected


def test_soundtrack_name_beats_series() -> None:
    enricher = MagicMock()
    enricher.get_release_group_identity.return_value = {
        "series": ["Some Series"],
        "labels": ["RSO"],
        "complete": True,
    }
    album = {
        "title": "Saturday Night Fever: The Original Movie Sound Track",
        "secondary_types": '["soundtrack"]',
        "mb_release_group_id": "rg",
    }
    assert work_out_compilation_artist(enricher, album) == ("Saturday Night Fever", True)


def test_cached_ranked_list_series_is_skipped() -> None:
    enricher = MagicMock()
    enricher.get_release_group_identity.return_value = {
        "series": ["Pitchfork: The 50 Best Movie Soundtracks of All Time"],
        "labels": ["Island"],
        "complete": True,
    }
    album = {
        "title": "The Harder They Come",
        "secondary_types": ["Compilation"],
        "mb_release_group_id": "rg",
    }
    assert work_out_compilation_artist(enricher, album) == ("Island", True)


def test_soundtrack_from_identity_secondary_types() -> None:
    enricher = MagicMock()
    enricher.get_release_group_identity.return_value = {
        "series": [],
        "labels": ["Island"],
        "secondary_types": ["Soundtrack"],
        "complete": True,
    }
    album = {
        "title": "The Harder They Come",
        "secondary_types": None,
        "mb_release_group_id": "rg-harder",
    }
    assert work_out_compilation_artist(enricher, album) == ("The Harder They Come", True)


def test_identity_returns_secondary_types(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "mb_cache_st.db"))
    try:
        store = MbMetadataStore(db)
        enricher = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=store)

        rg_resp = MagicMock(status_code=200)
        rg_resp.json.return_value = {
            "id": "rg-st",
            "relations": [],
            "secondary-types": ["Soundtrack"],
        }
        rel_resp = MagicMock(status_code=200)
        rel_resp.json.return_value = {"releases": []}

        enricher._request = MagicMock(side_effect=[rg_resp, rel_resp])
        result = enricher.get_release_group_identity("rg-st")

        assert result["secondary_types"] == ["Soundtrack"]
        assert result["complete"] is True
    finally:
        db.close()


def test_reset_compilation_artist_cache_once(tmp_path: Path) -> None:
    from trackseerr.compilation_artist import reset_compilation_artist_cache_once

    db = Database(str(tmp_path / "reset_comp.db"))
    try:
        db.upsert_library_artist(
            LibraryArtist(id="va-1", name="Various Artists", mbid=VARIOUS_ARTISTS_MBID, monitored=True)
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-1",
                artist_id="va-1",
                title="The Harder They Come",
                mb_release_group_id="rg-harder",
            )
        )
        db.set_album_compilation_artist("alb-1", "Island")
        enricher = MagicMock()
        enricher.get_release_group_identity.return_value = {"complete": False}

        assert reset_compilation_artist_cache_once(db, enricher) is True
        alb = db.get_library_album("alb-1")
        assert alb is not None
        assert alb["compilation_artist"] is None

        db.set_album_compilation_artist("alb-1", "The Harder They Come")
        assert reset_compilation_artist_cache_once(db, enricher) is False
        alb_after = db.get_library_album("alb-1")
        assert alb_after is not None
        assert alb_after["compilation_artist"] == "The Harder They Come"
    finally:
        db.close()


def test_local_soundtrack_skips_enricher_and_is_complete() -> None:
    enricher = MagicMock()
    enricher.get_release_group_identity.return_value = {"complete": False}

    result = work_out_compilation_artist(
        enricher,
        {
            "title": "Saturday Night Fever: The Original Movie Sound Track",
            "secondary_types": ["soundtrack"],
            "mb_release_group_id": "rg-snf",
        },
    )

    assert result == ("Saturday Night Fever", True)
    enricher.get_release_group_identity.assert_not_called()


def test_populate_various_compilation_artists_fills_null_va_albums(tmp_path: Path) -> None:
    from trackseerr.compilation_artist import reset_compilation_artist_cache_once

    db = Database(str(tmp_path / "populate_va.db"))
    try:
        db.upsert_library_artist(
            LibraryArtist(id="va-1", name="Various Artists", mbid=VARIOUS_ARTISTS_MBID, monitored=True)
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-now",
                artist_id="va-1",
                title="Now That's What I Call Music! 44",
                mb_release_group_id="rg-now",
            )
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-snf",
                artist_id="va-1",
                title="Saturday Night Fever: The Original Movie Sound Track",
                secondary_types=["soundtrack"],
                mb_release_group_id="rg-snf",
            )
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-preset",
                artist_id="va-1",
                title="Some Preset Album",
                mb_release_group_id="rg-preset",
            )
        )
        db.set_album_compilation_artist("alb-preset", "Preset")

        enricher = MagicMock()
        enricher.get_release_group_identity.return_value = {"complete": True, "series": [], "labels": []}

        # First call resets cache (clearing alb-preset too) and populates all VA albums
        assert reset_compilation_artist_cache_once(db, enricher) is True
        assert db.get_library_album("alb-now")["compilation_artist"] == "Now That's What I Call Music!"
        assert db.get_library_album("alb-snf")["compilation_artist"] == "Saturday Night Fever"
        assert db.get_library_album("alb-preset")["compilation_artist"] == ""

        # Re-set alb-preset and add a new VA album with compilation_artist=None
        db.set_album_compilation_artist("alb-preset", "Preset")
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-ukf",
                artist_id="va-1",
                title="UKF Drum & Bass 2013",
                mb_release_group_id="rg-ukf",
            )
        )

        # Second call does not reset, but still populates the new NULL VA album
        assert reset_compilation_artist_cache_once(db, enricher) is False
        assert db.get_library_album("alb-preset")["compilation_artist"] == "Preset"
        assert db.get_library_album("alb-ukf")["compilation_artist"] == "UKF Drum & Bass"
    finally:
        db.close()


def test_finding_1_enricher_none_does_not_cache_empty_compilation_artist(tmp_path: Path) -> None:
    worked, complete = work_out_compilation_artist(
        None,
        {"title": "Some Compilation", "mb_release_group_id": "rg-va-1"},
    )
    assert (worked, complete) == ("", False)

    db = Database(str(tmp_path / "va_none.db"))
    try:
        va = db.upsert_library_artist(
            LibraryArtist(id="va-1", name="Various Artists", mbid=VARIOUS_ARTISTS_MBID, monitored=True)
        )
        alb = db.upsert_library_album(
            LibraryAlbum(
                id="alb-va",
                artist_id="va-1",
                title="Some Compilation",
                mb_release_group_id="rg-va-1",
            )
        )
        result = compilation_display_artist(
            db, None, alb, va, {"compilation_album_artist": "series_label"}
        )
        assert result is None
        reloaded = db.get_library_album("alb-va")
        assert reloaded is not None
        assert reloaded["compilation_artist"] is None
    finally:
        db.close()
