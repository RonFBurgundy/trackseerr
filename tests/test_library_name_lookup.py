"""Tests for library artist and album name lookups using repair folding and title-matching rules."""

from __future__ import annotations

from pathlib import Path

import pytest

from trackseerr.artist_repair import primary_credit
from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryTrack
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "lookup.db"))
    yield database
    database.close()


def test_artist_lookup_folds_dashes_and_and(db: Database):
    jayz = db.upsert_library_artist(LibraryArtist(id="a-jayz", name="JAY-Z"))
    simon = db.upsert_library_artist(LibraryArtist(id="a-sg", name="Simon & Garfunkel"))
    beatles = db.upsert_library_artist(LibraryArtist(id="a-beatles", name="The Beatles"))

    assert db.get_library_artist_by_name("JAY\u2010Z")["id"] == jayz["id"]
    assert db.get_library_artist_by_name("Jay Z")["id"] == jayz["id"]
    assert db.get_library_artist_by_name("JA\u0178-Z")["id"] == jayz["id"]
    assert db.get_library_artist_by_name("Simon and Garfunkel")["id"] == simon["id"]
    assert db.get_library_artist_by_name("Beatles")["id"] == beatles["id"]


def test_artist_lookup_prefers_mbid_then_oldest(db: Database):
    db.upsert_library_artist(
        LibraryArtist(id="a-old", name="Jay Z", created_at="2020-01-01 00:00:00")
    )
    with_mbid = db.upsert_library_artist(
        LibraryArtist(
            id="a-mbid",
            name="JAY-Z",
            mbid="f82bcf78-5b69-4622-a5ef-73800768d9ac",
            created_at="2022-01-01 00:00:00",
        )
    )
    assert db.get_library_artist_by_name("JAY\u2010Z")["id"] == with_mbid["id"]

    oldest = db.upsert_library_artist(
        LibraryArtist(id="b-1", name="The Prodigy", created_at="2019-01-01 00:00:00")
    )
    db.upsert_library_artist(
        LibraryArtist(id="b-2", name="Prodigy, The", created_at="2021-01-01 00:00:00")
    )
    assert db.get_library_artist_by_name("Prodigy")["id"] == oldest["id"]


def test_artist_lookup_joined_credit_returns_primary(db: Database):
    tupac = db.upsert_library_artist(
        LibraryArtist(id="a-2pac", name="2Pac", mbid="382f1005-e9ab-4684-afd4-0bdae4ee37f2")
    )
    ab = db.upsert_library_artist(
        LibraryArtist(id="a-ab", name="Above & Beyond", mbid="175f4a83-1071-41e4-8b50-989f1b93fa9d")
    )

    assert db.get_library_artist_by_name("2Pac; Dr. Dre")["id"] == tupac["id"]
    assert db.get_library_artist_by_name("2Pac feat. Dr. Dre")["id"] == tupac["id"]
    assert db.get_library_artist_by_name("2Pac & Dr. Dre")["id"] == tupac["id"]
    assert db.get_library_artist_by_name("2Pac, Dr. Dre")["id"] == tupac["id"]
    assert db.get_library_artist_by_name("Above & Beyond x Zo\u00eb")["id"] == ab["id"]
    assert primary_credit("2Pac; Dr. Dre") == "2Pac"
    assert primary_credit("2Pac feat. Dr. Dre") == "2Pac"
    assert primary_credit("Above & Beyond x Zo\u00eb") == "Above & Beyond"
    assert primary_credit("2Pac") is None


def test_joined_credit_ignores_primary_without_mbid(db: Database):
    db.upsert_library_artist(LibraryArtist(id="a-simon", name="Simon"))

    assert db.get_library_artist_by_name("Simon & Garfunkel") is None


def test_artist_lookup_real_duo_without_primary_is_none(db: Database):
    db.upsert_library_artist(LibraryArtist(id="a-2pac", name="2Pac"))

    assert db.get_library_artist_by_name("Simon & Garfunkel") is None
    assert db.get_library_artist_by_name("Hall & Oates") is None


def test_artist_cache_sees_new_artist(db: Database):
    assert db.get_library_artist_by_name("Beatles") is None

    created = db.upsert_library_artist(LibraryArtist(id="a-beatles", name="The Beatles"))
    hit = db.get_library_artist_by_name("Beatles")
    assert hit is not None and hit["id"] == created["id"]

    db.delete_library_artist(created["id"])
    assert db.get_library_artist_by_name("Beatles") is None


def test_album_lookup_ignores_remaster_suffix(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-bowie", name="David Bowie"))
    album = db.upsert_library_album(
        LibraryAlbum(id="alb-hd", artist_id=artist["id"], title="Hunky Dory")
    )

    hit = db.get_library_album_by_title(artist["id"], "Hunky Dory (2015 Remaster)")
    assert hit is not None and hit["id"] == album["id"]

    # Reverse direction: stored with remaster suffix, queried with plain title
    remastered = db.upsert_library_album(
        LibraryAlbum(id="alb-low", artist_id=artist["id"], title="Low (2017 Remastered Version)")
    )
    hit_plain = db.get_library_album_by_title(artist["id"], "Low")
    assert hit_plain is not None and hit_plain["id"] == remastered["id"]

    # Several matches -> None
    db.upsert_library_album(
        LibraryAlbum(id="alb-hd-deluxe", artist_id=artist["id"], title="Hunky Dory (Deluxe Edition)")
    )
    assert db.get_library_album_by_title(artist["id"], "Hunky Dory (2015 Remaster)") is None


def test_album_lookup_keeps_live_distinct(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-bowie", name="David Bowie"))
    db.upsert_library_album(
        LibraryAlbum(id="alb-hd", artist_id=artist["id"], title="Hunky Dory")
    )

    assert db.get_library_album_by_title(artist["id"], "Hunky Dory (Live)") is None
    assert db.get_library_album_by_title(artist["id"], "Hunky Dory (Remix)") is None
    assert db.get_library_album_by_title(artist["id"], "Hunky Dory (Instrumental)") is None


def test_album_lookup_respects_release_group(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-bowie", name="David Bowie"))
    linked = db.upsert_library_album(
        LibraryAlbum(
            id="alb-hd-rg1",
            artist_id=artist["id"],
            title="Hunky Dory",
            mb_release_group_id="rg-album",
        )
    )

    assert (
        db.get_library_album_by_title(
            artist["id"], "Hunky Dory (2015 Remaster)", release_group_id="rg-other"
        )
        is None
    )
    same_rg = db.get_library_album_by_title(
        artist["id"], "Hunky Dory (2015 Remaster)", release_group_id="rg-album"
    )
    assert same_rg is not None and same_rg["id"] == linked["id"]

    unlinked = db.upsert_library_album(
        LibraryAlbum(
            id="alb-ziggy",
            artist_id=artist["id"],
            title="The Rise and Fall of Ziggy Stardust",
        )
    )
    unlinked_hit = db.get_library_album_by_title(
        artist["id"],
        "The Rise and Fall of Ziggy Stardust (2012 Remaster)",
        release_group_id="rg-ziggy",
    )
    assert unlinked_hit is not None and unlinked_hit["id"] == unlinked["id"]


def test_album_lookup_ignores_year_and_single_suffix(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-cake", name="Cake"))
    stored_with_junk = db.upsert_library_album(
        LibraryAlbum(
            id="alb-lj",
            artist_id=artist["id"],
            title="Long Jacket - Single (2026)",
        )
    )

    hit = db.get_library_album_by_title(artist["id"], "Long Jacket")
    assert hit is not None and hit["id"] == stored_with_junk["id"]

    plain = db.upsert_library_album(
        LibraryAlbum(
            id="alb-fn",
            artist_id=artist["id"],
            title="Fashion Nugget",
        )
    )
    hit_with_year = db.get_library_album_by_title(artist["id"], "Fashion Nugget (1996)")
    assert hit_with_year is not None and hit_with_year["id"] == plain["id"]


def test_get_library_album_by_title_prefers_linked_row(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-ss", name="Stealing Sheep"))
    db.upsert_library_album(
        LibraryAlbum(
            id="alb-unlinked",
            artist_id=artist["id"],
            title="Shut Eye",
            mb_release_id=None,
            mb_release_group_id=None,
        )
    )
    rg_only = db.upsert_library_album(
        LibraryAlbum(
            id="alb-rg-only",
            artist_id=artist["id"],
            title="Shut Eye",
            mb_release_id=None,
            mb_release_group_id="rg-1",
        )
    )
    hit_rg = db.get_library_album_by_title(artist["id"], "Shut Eye")
    assert hit_rg is not None and hit_rg["id"] == rg_only["id"]

    rel_linked = db.upsert_library_album(
        LibraryAlbum(
            id="alb-rel-linked",
            artist_id=artist["id"],
            title="Shut Eye",
            mb_release_id="rel-1",
            mb_release_group_id="rg-1",
        )
    )
    hit_rel = db.get_library_album_by_title(artist["id"], "Shut Eye")
    assert hit_rel is not None and hit_rel["id"] == rel_linked["id"]


def _add_tracks(db: Database, artist_id: str, album_id: str, count: int) -> None:
    for i in range(1, count + 1):
        db.upsert_library_track(
            LibraryTrack(
                id=f"{album_id}-t{i}",
                album_id=album_id,
                artist_id=artist_id,
                title=f"Track {i}",
                track_number=i,
            )
        )


def test_pick_prefers_single_with_tracks_over_empty_album(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-pick-1", name="Stealing Sheep"))
    db.upsert_library_album(
        LibraryAlbum(
            id="alb-empty",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="album",
            total_tracks=None,
            mb_release_id=None,
            mb_release_group_id=None,
        )
    )
    linked_single = db.upsert_library_album(
        LibraryAlbum(
            id="alb-single-linked",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="single",
            total_tracks=None,
            mb_release_id="rel-single-1",
            mb_release_group_id="rg-single-1",
        )
    )
    _add_tracks(db, artist["id"], linked_single["id"], 2)
    hit = db.get_library_album_by_title(artist["id"], "Shut Eye")
    assert hit is not None and hit["id"] == linked_single["id"]


def test_pick_prefers_full_album_over_single_both_with_tracks(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-pick-2", name="Stealing Sheep"))
    full_album = db.upsert_library_album(
        LibraryAlbum(
            id="alb-full",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="album",
            total_tracks=None,
            mb_release_id=None,
            mb_release_group_id=None,
        )
    )
    _add_tracks(db, artist["id"], full_album["id"], 9)
    linked_single = db.upsert_library_album(
        LibraryAlbum(
            id="alb-single-linked",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="single",
            total_tracks=None,
            mb_release_id="rel-single-1",
            mb_release_group_id="rg-single-1",
        )
    )
    _add_tracks(db, artist["id"], linked_single["id"], 1)
    hit = db.get_library_album_by_title(artist["id"], "Shut Eye")
    assert hit is not None and hit["id"] == full_album["id"]


def test_pick_prefers_linked_when_types_equal(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-pick-3", name="Stealing Sheep"))
    unlinked_single = db.upsert_library_album(
        LibraryAlbum(
            id="alb-single-unlinked",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="single",
            total_tracks=None,
            mb_release_id=None,
            mb_release_group_id=None,
        )
    )
    _add_tracks(db, artist["id"], unlinked_single["id"], 3)
    linked_single = db.upsert_library_album(
        LibraryAlbum(
            id="alb-single-linked",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="single",
            total_tracks=None,
            mb_release_id="rel-single-1",
            mb_release_group_id="rg-single-1",
        )
    )
    _add_tracks(db, artist["id"], linked_single["id"], 2)
    hit = db.get_library_album_by_title(artist["id"], "Shut Eye")
    assert hit is not None and hit["id"] == linked_single["id"]


def test_pick_ignores_null_total_tracks(db: Database):
    artist = db.upsert_library_artist(LibraryArtist(id="a-pick-4", name="Stealing Sheep"))
    empty_with_total = db.upsert_library_album(
        LibraryAlbum(
            id="alb-empty-with-total",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="album",
            total_tracks=12,
            mb_release_id=None,
            mb_release_group_id=None,
        )
    )
    assert empty_with_total["total_tracks"] == 12
    single_with_tracks = db.upsert_library_album(
        LibraryAlbum(
            id="alb-single-real",
            artist_id=artist["id"],
            title="Shut Eye",
            album_type="single",
            total_tracks=None,
            mb_release_id=None,
            mb_release_group_id=None,
        )
    )
    _add_tracks(db, artist["id"], single_with_tracks["id"], 2)
    hit = db.get_library_album_by_title(artist["id"], "Shut Eye")
    assert hit is not None and hit["id"] == single_with_tracks["id"]

