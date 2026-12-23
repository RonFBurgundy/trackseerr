"""Unit tests for trackseerr.tag_profile and manual import tag wiring."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from trackseerr.api.routes.library.manual_import import _manual_import_tags
from trackseerr.tag_profile import album_tag_dates, id3_version_for, tag_extras


class _FakeEnricher:
    def __init__(self, releases: list[dict[str, Any]] | Exception) -> None:
        self._releases = releases
        self.calls: list[str] = []

    def get_release_group_releases(self, rg_id: str) -> list[dict[str, Any]]:
        self.calls.append(rg_id)
        if isinstance(self._releases, Exception):
            raise self._releases
        return self._releases


def test_album_tag_dates_original_mode() -> None:
    album = {
        "id": "alb-1",
        "release_date": "1985-06-01",
        "mb_release_id": "rel-1",
        "mb_release_group_id": "rg-1",
    }
    enricher = _FakeEnricher([{"id": "rel-1", "date": "2011-09-26"}])
    date, original = album_tag_dates(album, {"tag_date_source": "original"}, enricher=enricher)
    assert (date, original) == ("1985-06-01", "1985-06-01")
    assert enricher.calls == []


def test_album_tag_dates_edition_mode_matches_release() -> None:
    album = {
        "id": "alb-1",
        "release_date": "1985-06-01",
        "mb_release_id": "rel-1",
        "mb_release_group_id": "rg-1",
    }
    enricher = _FakeEnricher(
        [{"id": "rel-1", "date": "2011-09-26"}, {"id": "rel-2", "date": "1985-06-01"}]
    )
    date, original = album_tag_dates(album, {"tag_date_source": "edition"}, enricher=enricher)
    assert (date, original) == ("2011-09-26", "1985-06-01")
    assert enricher.calls == ["rg-1"]


def test_album_tag_dates_edition_mode_release_missing_falls_back() -> None:
    album = {
        "id": "alb-1",
        "release_date": "1985-06-01",
        "mb_release_id": "rel-missing",
        "mb_release_group_id": "rg-1",
    }
    enricher = _FakeEnricher([{"id": "rel-2", "date": "1985-06-01"}])
    date, original = album_tag_dates(album, {"tag_date_source": "edition"}, enricher=enricher)
    assert (date, original) == ("1985-06-01", "1985-06-01")


def test_album_tag_dates_edition_mode_http_error_logs_and_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    album = {
        "id": "alb-err",
        "release_date": "1985-06-01",
        "mb_release_id": "rel-1",
        "mb_release_group_id": "rg-1",
    }
    enricher = _FakeEnricher(httpx.ConnectError("connection refused"))
    with caplog.at_level(logging.WARNING, logger="trackseerr.tag_profile"):
        date, original = album_tag_dates(album, {"tag_date_source": "edition"}, enricher=enricher)

    assert (date, original) == ("1985-06-01", "1985-06-01")
    assert any("Edition date lookup failed for album alb-err" in rec.message for rec in caplog.records)


def test_album_tag_dates_edition_cache_calls_enricher_once() -> None:
    album = {
        "id": "alb-1",
        "release_date": "1985-06-01",
        "mb_release_id": "rel-1",
        "mb_release_group_id": "rg-1",
    }
    enricher = _FakeEnricher([{"id": "rel-1", "date": "2011-09-26"}])
    cache: dict[Any, str | None] = {}

    first = album_tag_dates(album, {"tag_date_source": "edition"}, enricher=enricher, cache=cache)
    second = album_tag_dates(album, {"tag_date_source": "edition"}, enricher=enricher, cache=cache)
    assert first == ("2011-09-26", "1985-06-01")
    assert second == ("2011-09-26", "1985-06-01")
    assert enricher.calls == ["rg-1"]

    # Misses are cached too
    missing_album = {
        "id": "alb-miss",
        "release_date": "1985-06-01",
        "mb_release_id": "rel-none",
        "mb_release_group_id": "rg-2",
    }
    album_tag_dates(missing_album, {"tag_date_source": "edition"}, enricher=enricher, cache=cache)
    album_tag_dates(missing_album, {"tag_date_source": "edition"}, enricher=enricher, cache=cache)
    assert cache["alb-miss"] is None
    assert enricher.calls == ["rg-1", "rg-2"]


def test_album_tag_dates_no_album() -> None:
    assert album_tag_dates(None, {"tag_date_source": "edition"}) == (None, None)


def test_tag_extras_genre_modes_and_fallback() -> None:
    album_with_genres = {"title": "Album", "release_date": "1990-01-01", "genres": "shoegaze, dream pop, indie rock, noise"}
    album_no_genres = {"title": "Album", "release_date": "1990-01-01"}
    artist_with_genres = {"name": "Band", "genres": "alternative rock, grunge"}
    artist_no_genres = {"name": "Band"}

    off = tag_extras(
        album=album_with_genres,
        album_artist_name="Band",
        track_artist_name="Band",
        artist=artist_with_genres,
        settings={"tag_genre": "off"},
    )
    assert "genre" not in off

    primary = tag_extras(
        album=album_with_genres,
        album_artist_name="Band",
        track_artist_name="Band",
        artist=artist_with_genres,
        settings={"tag_genre": "primary"},
    )
    assert primary["genre"] == ["Shoegaze"]

    top3_album = tag_extras(
        album=album_with_genres,
        album_artist_name="Band",
        track_artist_name="Band",
        artist=artist_with_genres,
        settings={"tag_genre": "top3"},
    )
    assert top3_album["genre"] == ["Shoegaze", "Dream Pop", "Indie Rock"]

    top3_artist_fallback = tag_extras(
        album=album_no_genres,
        album_artist_name="Band",
        track_artist_name="Band",
        artist=artist_with_genres,
        settings={"tag_genre": "top3"},
    )
    assert top3_artist_fallback["genre"] == ["Alternative Rock", "Grunge"]

    top3_empty = tag_extras(
        album=album_no_genres,
        album_artist_name="Band",
        track_artist_name="Band",
        artist=artist_no_genres,
        settings={"tag_genre": "top3"},
    )
    assert "genre" not in top3_empty


def test_tag_extras_sort_names() -> None:
    album = {"title": "The Queen Is Dead", "release_date": "1986-06-16"}
    artist = {"name": "The Smiths"}

    disabled = tag_extras(
        album=album,
        album_artist_name="The Smiths",
        track_artist_name="The Smiths",
        artist=artist,
        settings={"tag_sort_names": False},
    )
    assert "artistsort" not in disabled
    assert "albumartistsort" not in disabled
    assert "albumsort" not in disabled

    enabled_articles = tag_extras(
        album=album,
        album_artist_name="The Smiths",
        track_artist_name="The Smiths",
        artist=artist,
        settings={"tag_sort_names": True},
    )
    assert enabled_articles["artistsort"] == "Smiths, The"
    assert enabled_articles["albumartistsort"] == "Smiths, The"
    assert enabled_articles["albumsort"] == "Queen Is Dead, The"

    enabled_no_article = tag_extras(
        album={"title": "OK Computer", "release_date": "1997-05-21"},
        album_artist_name="Radiohead",
        track_artist_name="Radiohead",
        artist={"name": "Radiohead"},
        settings={"tag_sort_names": True},
    )
    assert "artistsort" not in enabled_no_article
    assert "albumartistsort" not in enabled_no_article
    assert "albumsort" not in enabled_no_article


def test_id3_version_for() -> None:
    assert id3_version_for({"id3_version": "2.3"}) == 3
    assert id3_version_for({"id3_version": "2.4"}) == 4
    assert id3_version_for({}) == 4
    assert id3_version_for(None) == 4


def test_manual_import_tags_builds_separate_dict_and_falls_back_in_edition_mode() -> None:
    run = SimpleNamespace(
        media_settings={
            "tag_date_source": "edition",
            "tag_genre": "top3",
            "tag_sort_names": True,
            "tag_featured_artists": "in_title",
        }
    )
    meta = {
        "artist": "The Smiths",
        "album_artist": "The Smiths",
        "title": "Song",
        "date": "1999",
        "track_credits": [
            {"artist_name": "The Smiths", "artist_mbid": "mbid-smiths", "role": "primary", "position": 1},
            {"artist_name": "Guest", "artist_mbid": "mbid-guest", "role": "featured", "position": 2},
        ],
    }
    meta_snapshot = dict(meta)
    artist = {"name": "The Smiths", "genres": "indie rock, jangle pop"}
    album = {
        "id": "alb-1",
        "title": "The Queen Is Dead",
        "release_date": "1986-06-16",
        "mb_release_id": "rel-1",
        "mb_release_group_id": "rg-1",
    }
    track = {"title": "Song"}

    tags = _manual_import_tags(run, meta, artist, album, track)  # type: ignore[arg-type]

    # Naming meta must not be mutated
    assert meta == meta_snapshot
    assert tags["artist"] == "The Smiths"
    assert tags["albumartist"] == "The Smiths"
    assert tags["title"] == "Song (feat. Guest)"
    assert tags["musicbrainz_artistid"] == "mbid-smiths"
    assert tags["date"] == "1986-06-16"
    assert tags["originaldate"] == "1986-06-16"
    assert tags["genre"] == ["Indie Rock", "Jangle Pop"]
    assert tags["artistsort"] == "Smiths, The"
    assert tags["albumartistsort"] == "Smiths, The"
    assert tags["albumsort"] == "Queen Is Dead, The"


def test_tag_extras_compilation_uses_track_artist_genres_only() -> None:
    album = {"title": "Mix", "release_date": "2010-01-01", "album_type": "compilation", "genres": "rock"}
    va_row = {"name": "Various Artists", "genres": "absolute, bogus artist, rock"}
    got = tag_extras(
        album=album,
        album_artist_name="Various Artists",
        track_artist_name="Some DJ",
        artist=va_row,
        track_artist_row={"genres": "techno, minimal techno"},
        settings={"tag_genre": "top3"},
    )
    assert got["genre"] == ["Techno", "Minimal Techno"]

    without_row = tag_extras(
        album=album,
        album_artist_name="Various Artists",
        track_artist_name="Some DJ",
        artist=va_row,
        settings={"tag_genre": "top3"},
    )
    assert "genre" not in without_row
