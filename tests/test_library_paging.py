"""Phase 4 backend: paged library lists, the scrubber group index, sort-key persistence and tier/mode gating.

The critical property, asserted for every list / sort / direction / filter: each group the index returns starts at
exactly the offset where the paged list first shows that group, i.e. the item at ``offset`` carries the group's label
and the item at ``offset - 1`` does not.
"""

import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import library_paging
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.list_index import (
    NULL_LABEL,
    SortDef,
    _event_label,
    _utcnow,
    build_index,
    client_utc_offset,
    format_size,
    group_label_for_key,
    group_label_for_name,
    library_sort_key,
    parse_utc_offset,
)
from trackseerr.storage import Database

# ------------------------------------------------------------------------------------------------ fixtures


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


@pytest.fixture
def users(test_db):
    return {
        "admin": test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True),
        "alice": test_db.upsert_user("user-alice", "alice", "alice@plex.tv", is_admin=False),
    }


@pytest.fixture
def api(test_db, test_config):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return TestClient(app)


def _headers(user, db, config):
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=user["id"], username=user["username"], is_admin=user["is_admin"], secret_key=secret
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_h(test_db, test_config, users):
    return _headers(users["admin"], test_db, test_config)


ARTIST_NAMES = [
    "The Beatles", "Beatles Tribute", "A Tribe Called Quest", "An Horse", "Éric Clapton", "Eric Church", "Ørsted",
    "ábc", "123 Band", "!!!", "\U0001F600 Emoji", "", "[Brackets]", "Zebra", "zzz", "Жук", "The", "A",
    "Muse", "Metallica", "Mötley Crüe", "the who", "THE XX", "Anna", "Cher", "Daft Punk", "Radiohead",
    "Nine Inch Nails", "Ñandú", "Blur",
]
ALBUM_TITLES = ["The Wall", "A Night", "An Album", "Éclat", "OK Computer", "9", "#1 Hits", "Zen", "Abbey Road", ""]


def _seed(db, *, wide_dates=True):
    """30 artists (varied monitored / created_at), 0-4 albums each, 2 tracks per album; some tracks have files."""
    n_albums = 0
    n_tracks = 0
    for i, name in enumerate(ARTIST_NAMES):
        artist = db.upsert_library_artist(
            {
                "id": f"ar-{i:02d}", "name": name, "monitored": i % 3 != 0,
                "created_at": f"20{20 + i % 6}-0{1 + i % 9}-1{i % 10} 10:00:00",
            }
        )
        for j in range(i % 5):
            idx = n_albums
            n_albums += 1
            if wide_dates:
                year = 1990 + (idx * 7) % 35
            else:
                year = 2024 + (idx % 2)
            release = [f"{year}-0{1 + idx % 9}-15", f"{year}-0{1 + idx % 9}", str(year), None, ""][idx % 5]
            album = db.upsert_library_album(
                {
                    "id": f"al-{idx:03d}", "artist_id": artist["id"], "title": ALBUM_TITLES[idx % len(ALBUM_TITLES)],
                    "release_date": release, "year": None if idx % 7 == 0 else year, "monitored": idx % 4 != 0,
                    "created_at": f"2023-0{1 + idx % 9}-0{1 + idx % 9} 08:00:00",
                }
            )
            for k in range(2):
                tid = f"tr-{n_tracks:03d}"
                track = db.upsert_library_track(
                    {
                        "id": tid, "album_id": album["id"], "artist_id": artist["id"],
                        "title": ["Intro", "The Song", "Ünder", "9 Lives", "Zed", "An End", "~tilde", "Outro"][
                            n_tracks % 8
                        ],
                        "track_number": k + 1, "monitored": n_tracks % 5 != 0,
                        "created_at": f"2022-0{1 + n_tracks % 9}-2{n_tracks % 9} 09:00:00",
                    }
                )
                if n_tracks % 6 != 0:  # every sixth track has no file
                    db.upsert_library_file(
                        {
                            "id": f"f-{tid}", "track_id": track["id"], "file_path": f"/m/{tid}.flac",
                            "relative_path": f"{tid}.flac", "codec": "FLAC", "quality_name": "FLAC",
                            "size_bytes": (n_tracks * 37 % 50 + 1) * 700_000 + (n_tracks % 4) * 9_000_000,
                        }
                    )
                n_tracks += 1
    # Give albumless artists (i % 5 == 0) a track on a Various Artists compilation so they appear in Artists with album_count=0
    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID
    db.upsert_library_artist({"id": "ar-va", "name": "Various Artists", "mbid": VARIOUS_ARTISTS_MBID, "monitored": False})
    db.upsert_library_album(
        {
            "id": "al-va", "artist_id": "ar-va", "title": "VA Compilation",
            "release_date": "2024-01-01", "year": 2024, "monitored": False,
        }
    )
    n_albums += 1
    for i in range(0, len(ARTIST_NAMES), 5):
        tid = f"tr-{n_tracks:03d}"
        db.upsert_library_track(
            {
                "id": tid, "album_id": "al-va", "artist_id": f"ar-{i:02d}",
                "title": "Compilation Track", "track_number": n_tracks + 1, "monitored": True,
                "created_at": "2022-01-21 09:00:00",
            }
        )
        n_tracks += 1
    return n_albums, n_tracks


@pytest.fixture
def seeded(test_db):
    _seed(test_db)
    return test_db


# ------------------------------------------------------------------------------------------ the property


def _get(api, headers, path, **params):
    res = api.get(path, headers=headers, params={k: v for k, v in params.items() if v is not None})
    assert res.status_code == 200, (path, params, res.text)
    return res.json()


_WIDTH_FOR_MODE = {"hour": 13, "day": 10, "month": 7, "year": 4}
_MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _date_mode(groups):
    labels = [g["label"] for g in groups if g["label"] != NULL_LABEL]
    if any(re.fullmatch(r"\d{2}:00", lbl) for lbl in labels):
        return "hour"
    if any(re.fullmatch(r"\d{1,2} [A-Z][a-z]{2}", lbl) for lbl in labels):
        return "day"
    if any(re.fullmatch(r"[A-Z][a-z]{2} \d{4}", lbl) for lbl in labels):
        return "month"
    return "year"


def _month_mode(groups):
    return _date_mode(groups) == "month"


def _date_label(value, mode):
    if not value:
        return NULL_LABEL
    s = str(value)
    width = _WIDTH_FOR_MODE.get(mode, 4)
    key = s[:width]
    if len(key) == 13 and key[10] in (" ", "T") and key[11:13].isdigit():
        return f"{key[11:13]}:00"
    if len(key) == 10 and key[4] == "-" and key[7] == "-":
        m = int(key[5:7])
        d = int(key[8:10])
        return f"{d} {_MONTH_NAMES[m - 1]}"
    if len(key) == 7 and key[4] == "-":
        m = int(key[5:7])
        return f"{_MONTH_NAMES[m - 1]} {key[:4]}"
    return key[:4]


def _assert_index(api, headers, base, params, value_of, kind, records_key: str = "records"):
    """Walks every group of ``<base>/index`` against ``<base>`` paged at page_size=1."""
    idx_path = base[: -len("/paged")] + "/index" if base.endswith("/paged") else base + "/index"
    idx = _get(api, headers, idx_path, **params)
    groups = idx["groups"]
    first = _get(api, headers, base, page=1, page_size=1, **params)
    total = first["total"]
    assert idx["total"] == total == sum(g["count"] for g in groups)
    assert idx["sort_key"] == params.get("sort_key", idx["sort_key"])
    running = 0
    for g in groups:
        assert g["offset"] == running and g["count"] > 0
        running += g["count"]
    if kind == "date":
        mode = _date_mode(groups)
        label_of = lambda rec: _date_label(value_of(rec), mode)  # noqa: E731
    elif kind == "event":
        offset = parse_utc_offset(str(params["tz_offset"])) if "tz_offset" in params else client_utc_offset.get()
        today = (_utcnow() + timedelta(minutes=offset)).date()

        def _ev_lbl(rec):
            val = value_of(rec)
            if not val:
                return NULL_LABEL
            s = str(val).strip()
            if s.endswith("Z"):
                dt = datetime.fromisoformat(s[:-1] + "+00:00")
            elif len(s) > 19 and ("+" in s[19:] or "-" in s[19:]):
                dt = datetime.fromisoformat(s)
            else:
                dt = datetime.fromisoformat(s.replace("Z", "")).replace(tzinfo=timezone.utc)
            local_dt = dt + timedelta(minutes=offset)
            return _event_label(local_dt.date(), today)

        label_of = _ev_lbl
    elif kind == "name":
        label_of = lambda rec: group_label_for_name(value_of(rec))  # noqa: E731
    else:
        label_of = None
    for g in groups:
        item = _get(api, headers, base, page=g["offset"] + 1, page_size=1, **params)[records_key][0]
        last = _get(api, headers, base, page=g["offset"] + g["count"], page_size=1, **params)[records_key][0]
        before = (
            _get(api, headers, base, page=g["offset"], page_size=1, **params)[records_key][0] if g["offset"] else None
        )
        if label_of is not None:
            assert label_of(item) == g["label"], (g, item)
            assert label_of(last) == g["label"], (g, last)
            if before is not None:
                assert label_of(before) != g["label"], (g, before)
        else:  # number sorts: values never split across a boundary and move monotonically
            if before is not None:
                assert value_of(before) != value_of(item)
    labels = [g["label"] for g in groups]
    assert len(labels) == len(set(labels))
    return groups


# --------------------------------------------------------------------------------------------- normalizer


class TestSortKey:
    @pytest.mark.parametrize(
        "name,key",
        [
            ("The Beatles", "BEATLES"), ("the who", "WHO"), ("A Tribe Called Quest", "TRIBE CALLED QUEST"),
            ("An Horse", "HORSE"), ("Éric", "ERIC"), ("Ñandú", "NANDU"), ("Ørsted", "ORSTED"), ("Æon", "AEON"),
            ("a-ha", "A-HA"), ("The", "THE"), ("A", "A"), ("Anna", "ANNA"), ("Theory", "THEORY"),
            ("123", "#123"), ("!!!", "#!!!"), ("", "#"), (None, "#"), ("\U0001F600", "#\U0001F600"),
            ("[x]", "#[X]"), ("Ж", "#Ж"), ("  the   who ", "WHO"),
        ],
    )
    def test_key(self, name, key):
        assert library_sort_key(name) == key

    def test_labels(self):
        assert group_label_for_name("The Beatles") == "B"
        assert group_label_for_name("Éric") == "E"
        for odd in ("123", "!!!", "", "\U0001F600", "[x]", "Ж"):
            assert group_label_for_name(odd) == "#"
        assert group_label_for_key("") == "#" and group_label_for_key(None) == "#"

    def test_hash_block_is_contiguous_before_letters(self):
        keys = sorted(library_sort_key(n) for n in ARTIST_NAMES)
        labels = [group_label_for_key(k) for k in keys]
        collapsed = [lab for i, lab in enumerate(labels) if i == 0 or labels[i - 1] != lab]
        assert collapsed == sorted(set(collapsed)) and collapsed[0] == "#"

    def test_format_size(self):
        assert format_size(5 * 1024 * 1024) == "5 MB"
        assert format_size(1536 * 1024) == "1.5 MB"
        assert format_size(900) == "900 B"


# --------------------------------------------------------------------------------------------- migration

# --------------------------------------------------------------------------------------------- write paths


class TestWritePaths:
    def test_artist_insert_and_rename(self, test_db):
        row = test_db.upsert_library_artist({"id": "a1", "name": "The Beatles"})
        assert row["sort_name"] == "BEATLES"
        row = test_db.upsert_library_artist({"id": "a1", "name": "Éric Clapton"})
        assert row["sort_name"] == "ERIC CLAPTON"
        assert test_db.get_library_artist("a1")["sort_name"] == "ERIC CLAPTON"

    def test_album_and_track_insert_and_rename(self, test_db):
        test_db.upsert_library_artist({"id": "a1", "name": "X"})
        alb = test_db.upsert_library_album({"id": "b1", "artist_id": "a1", "title": "The Wall"})
        assert alb["sort_title"] == "WALL"
        assert test_db.upsert_library_album({"id": "b1", "artist_id": "a1", "title": "An Ode"})["sort_title"] == "ODE"
        trk = test_db.upsert_library_track({"id": "t1", "album_id": "b1", "artist_id": "a1", "title": "9 Lives"})
        assert trk["sort_title"] == "#9 LIVES"
        assert test_db.upsert_library_track(
            {"id": "t1", "album_id": "b1", "artist_id": "a1", "title": "Ünder"}
        )["sort_title"] == "UNDER"

    def test_partial_updates_leave_keys_alone(self, test_db):
        test_db.upsert_library_artist({"id": "a1", "name": "The Beatles"})
        test_db.set_artist_monitored("a1", False)
        assert test_db.get_library_artist("a1")["sort_name"] == "BEATLES"

    def test_lidarr_importer_populates_keys(self, test_db):
        from unittest.mock import MagicMock

        from trackseerr.clients.lidarr import LidarrClient
        from trackseerr.lidarr_migration import LidarrMigrationJob

        client = MagicMock(spec=LidarrClient)
        client.get_all_artists.return_value = [
            {"id": 1, "artistName": "The Cure", "foreignArtistId": "m-1", "path": "/m/Cure", "monitored": True}
        ]
        albums = [
            {"id": 2, "artistId": 1, "title": "A Forest", "foreignAlbumId": "m-2", "year": 1980, "monitored": True}
        ]
        tracks = [
            {"id": 3, "artistId": 1, "albumId": 2, "title": "The Hanging Garden", "trackNumber": 1, "discNumber": 1,
             "duration": 1000, "monitored": True, "foreignTrackId": "m-3"}
        ]
        client.fetch_artist_albums.side_effect = lambda artist_id, **kw: [
            a for a in albums if a["artistId"] == artist_id
        ]
        client.fetch_artist_tracks_strict.side_effect = lambda artist_id, **kw: [
            t for t in tracks if t["artistId"] == artist_id
        ]
        client.fetch_artist_track_files.side_effect = lambda artist_id, **kw: []
        res = LidarrMigrationJob().run_migration(test_db, client, auto_switch_mode=False)
        assert res["status"] == "completed"
        artist = test_db.get_library_artist_by_name("The Cure")
        assert artist["sort_name"] == "CURE"
        album = test_db.get_library_album_by_title(artist["id"], "A Forest")
        assert album["sort_title"] == "FOREST"
        assert test_db.get_library_track_by_title(album["id"], "The Hanging Garden", 1)["sort_title"] == "HANGING GARDEN"

    def test_scanner_style_dict_upserts(self, test_db):
        """The scanner and acquisition worker upsert plain dicts through the same storage methods."""
        a = test_db.upsert_library_artist({"name": "An Artist", "path": "/m/a"})
        b = test_db.upsert_library_album({"artist_id": a["id"], "title": "The Record"})
        t = test_db.upsert_library_track({"album_id": b["id"], "artist_id": a["id"], "title": "A Song"})
        assert (a["sort_name"], b["sort_title"], t["sort_title"]) == ("ARTIST", "RECORD", "SONG")


# ------------------------------------------------------------------------- the paged lists + index property

NAME_SORTS = {
    "artists": ("name", lambda r: r["name"]),
    "albums": ("title", lambda r: r["title"]),
    "tracks": ("title", lambda r: r["title"]),
}


class TestPagedShape:
    def test_artists_shape_and_counts(self, api, admin_h, seeded):
        body = _get(api, admin_h, "/api/library/artists/paged", page_size=200)
        assert set(body) == {"mode", "page", "page_size", "total", "sort_key", "sort_dir", "records"}
        assert body["mode"] == "native" and body["total"] == len(ARTIST_NAMES) + 1 == len(body["records"])  # +1 for ar-va
        rec = next(r for r in body["records"] if r["id"] == "ar-04")
        assert rec["album_count"] == 4 and rec["track_count"] == 8 and "image_url" in rec
        assert body["sort_key"] == "name" and body["sort_dir"] == "asc"
        legacy = api.get("/api/library/artists?limit=1000", headers=admin_h).json()
        assert {r["id"]: r["album_count"] for r in legacy} == {r["id"]: r["album_count"] for r in body["records"]}

    def test_albums_and_tracks_shape(self, api, admin_h, seeded):
        alb = _get(api, admin_h, "/api/library/albums/paged", page_size=5)["records"][0]
        assert "artist_name" in alb and "track_count" in alb
        trk = _get(api, admin_h, "/api/library/tracks/paged", page_size=5)["records"][0]
        assert {"artist_name", "album_title", "file"} <= set(trk)

    def test_pagination_covers_everything_without_overlap(self, api, admin_h, seeded):
        seen = []
        for page in range(1, 5):
            seen += [r["id"] for r in _get(api, admin_h, "/api/library/artists/paged", page=page, page_size=8,
                                           sort_key="album_count", sort_dir="desc")["records"]]
        assert len(seen) == len(set(seen)) == len(ARTIST_NAMES) + 1  # +1 for ar-va

    def test_name_order_ignores_articles_and_accents(self, api, admin_h, seeded):
        names = [r["name"] for r in _get(api, admin_h, "/api/library/artists/paged", page_size=200)["records"]]
        keys = [library_sort_key(n) for n in names]
        assert keys == sorted(keys)
        assert names.index("The Beatles") < names.index("Beatles Tribute") < names.index("Blur")
        assert names.index("Éric Clapton") > names.index("Eric Church") or names.index("Éric Clapton") < names.index("Ørsted")
        assert names[0] in ("", "!!!", "123 Band", "[Brackets]", "\U0001F600 Emoji", "Жук")

    def test_unknown_sort_key_422(self, api, admin_h):
        for kind in ("artists", "albums", "tracks"):
            assert api.get(f"/api/library/{kind}/paged?sort_key=bogus", headers=admin_h).status_code == 422
            assert api.get(f"/api/library/{kind}/index?sort_key=bogus", headers=admin_h).status_code == 422
            assert api.get(f"/api/library/{kind}/paged?sort_dir=sideways", headers=admin_h).status_code == 422
        assert api.get("/api/library/albums/paged?sort_key=name", headers=admin_h).status_code == 422
        assert api.get("/api/library/tracks/paged?page_size=201", headers=admin_h).status_code == 422

    def test_old_endpoints_unchanged(self, api, admin_h, seeded):
        assert len(api.get("/api/library/albums?limit=1000", headers=admin_h).json()) > 0
        assert len(api.get("/api/library/tracks?limit=1000", headers=admin_h).json()) > 0
        album = api.get("/api/library/albums/al-001", headers=admin_h)
        assert album.status_code == 200


class TestSearchAndFilters:
    def test_q_is_server_side_and_escaped(self, api, test_db, admin_h):
        for i, name in enumerate(["100% Pure", "100 Proof", "a_b", "axb", "back\\slash", "Plain"]):
            test_db.upsert_library_artist({"id": f"x{i}", "name": name})
            test_db.upsert_library_album({"id": f"xb{i}", "artist_id": f"x{i}", "title": f"Album {i}"})
        q = lambda text: [r["name"] for r in _get(api, admin_h, "/api/library/artists/paged", q=text)["records"]]  # noqa: E731
        assert q("100%") == ["100% Pure"]
        assert q("a_b") == ["a_b"]
        assert q("\\") == ["back\\slash"]
        assert q("%") == ["100% Pure"]
        assert sorted(q("pure")) == ["100% Pure"]
        assert _get(api, admin_h, "/api/library/artists/paged", q="%")["total"] == 1

    def test_q_is_accent_and_case_insensitive(self, api, seeded, admin_h):
        def names(kind, field, text):
            return sorted(r[field] for r in _get(api, admin_h, f"/api/library/{kind}/paged", q=text, page_size=200)["records"])

        assert names("artists", "name", "ERIC") == ["Eric Church", "Éric Clapton"]
        assert names("artists", "name", "éric c") == ["Eric Church", "Éric Clapton"]
        assert names("artists", "name", "orsted") == ["Ørsted"]
        assert names("artists", "name", "ØRSTED") == ["Ørsted"]
        assert names("artists", "name", "abc") == ["ábc"]
        assert names("artists", "name", "motley crue") == ["Mötley Crüe"]
        assert names("artists", "name", "nandu") == ["Ñandú"]
        assert {r for r in names("albums", "title", "ECLAT")} == {"Éclat"}
        assert "Ünder" in names("tracks", "title", "under")
        # accented needle against unaccented data, and the index/total see the same filter
        assert names("artists", "name", "ÉRIC C") == ["Eric Church", "Éric Clapton"]
        assert _get(api, admin_h, "/api/library/artists/index", q="ERIC")["total"] == 2

    def test_sql_injection_attempt_is_inert(self, api, seeded, admin_h):
        body = _get(api, admin_h, "/api/library/artists/paged", q="'; DROP TABLE library_artists; --")
        assert body["total"] == 0
        assert _get(api, admin_h, "/api/library/artists/paged")["total"] == len(ARTIST_NAMES) + 1  # +1 for ar-va

    def test_monitored_and_id_filters(self, api, admin_h, seeded):
        mon = _get(api, admin_h, "/api/library/artists/paged", monitored_only="true", page_size=200)
        assert mon["total"] == sum(1 for i in range(len(ARTIST_NAMES)) if i % 3 != 0)
        assert all(r["monitored"] for r in mon["records"])
        alb = _get(api, admin_h, "/api/library/albums/paged", artist_id="ar-04", page_size=200)
        assert alb["total"] == 4 and {r["artist_id"] for r in alb["records"]} == {"ar-04"}
        trk = _get(api, admin_h, "/api/library/tracks/paged", album_id="al-001", page_size=200)
        assert trk["total"] == 2 and {r["album_id"] for r in trk["records"]} == {"al-001"}
        trk = _get(api, admin_h, "/api/library/tracks/paged", artist_id="ar-04", page_size=200)
        assert trk["total"] == 8

    def test_album_search_matches_artist_name(self, api, admin_h, seeded):
        body = _get(api, admin_h, "/api/library/albums/paged", q="radiohead", page_size=200)
        assert body["total"] > 0 and {r["artist_name"] for r in body["records"]} == {"Radiohead"}


class TestIndexProperty:
    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    @pytest.mark.parametrize("kind", ["artists", "albums", "tracks"])
    def test_name_sorts(self, api, admin_h, seeded, kind, sort_dir):
        key, value_of = NAME_SORTS[kind]
        groups = _assert_index(api, admin_h, f"/api/library/{kind}/paged", {"sort_key": key, "sort_dir": sort_dir},
                               value_of, "name")
        assert groups
        letters = [g["label"] for g in groups]
        assert letters == sorted(letters, reverse=sort_dir == "desc")
        if kind == "artists":
            assert "#" in letters and {"B", "E", "T"} <= set(letters)  # "The Beatles" files under B, not T

    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    def test_artist_name_on_related_sorts(self, api, admin_h, seeded, sort_dir):
        _assert_index(api, admin_h, "/api/library/albums/paged", {"sort_key": "artist", "sort_dir": sort_dir},
                      lambda r: r["artist_name"], "name")
        _assert_index(api, admin_h, "/api/library/tracks/paged", {"sort_key": "artist", "sort_dir": sort_dir},
                      lambda r: r["artist_name"], "name")
        _assert_index(api, admin_h, "/api/library/tracks/paged", {"sort_key": "album", "sort_dir": sort_dir},
                      lambda r: r["album_title"], "name")

    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    @pytest.mark.parametrize("wide", [True, False])
    def test_album_release_date(self, api, test_db, admin_h, wide, sort_dir):
        _seed(test_db, wide_dates=wide)
        groups = _assert_index(
            api, admin_h, "/api/library/albums/paged", {"sort_key": "release_date", "sort_dir": sort_dir},
            lambda r: r["release_date"] or (str(r["year"]) if r["year"] else None), "date",
        )
        assert _month_mode(groups) is (not wide)
        labels = [g["label"] for g in groups]
        assert NULL_LABEL in labels
        assert labels[0 if sort_dir == "asc" else -1] == NULL_LABEL  # SQLite orders NULLs first ascending, last descending

    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    @pytest.mark.parametrize("kind", ["artists", "albums", "tracks"])
    def test_added_at(self, api, admin_h, seeded, kind, sort_dir, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc))
        _assert_index(api, admin_h, f"/api/library/{kind}/paged", {"sort_key": "added_at", "sort_dir": sort_dir},
                      lambda r: r["created_at"], "event")

    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    def test_artist_album_count_quantiles(self, api, admin_h, seeded, sort_dir):
        groups = _assert_index(api, admin_h, "/api/library/artists/paged",
                               {"sort_key": "album_count", "sort_dir": sort_dir}, lambda r: r["album_count"], "number")
        assert 1 <= len(groups) <= 10
        assert sum(g["count"] for g in groups) == len(ARTIST_NAMES) + 1  # +1 for ar-va
        assert all(re.search(r"albums?$", g["label"]) for g in groups)
        asc_labels = [g["label"] for g in groups][:: 1 if sort_dir == "asc" else -1]
        assert asc_labels[0].startswith("0")

    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    def test_track_size_quantiles(self, api, admin_h, seeded, sort_dir):
        params = {"sort_key": "size_bytes", "sort_dir": sort_dir}
        groups = _assert_index(api, admin_h, "/api/library/tracks/paged", params,
                               lambda r: (r["file"] or {}).get("size_bytes"), "number")
        total = _get(api, admin_h, "/api/library/tracks/paged", page_size=1)["total"]
        assert sum(g["count"] for g in groups) == total
        labels = [g["label"] for g in groups][:: 1 if sort_dir == "asc" else -1]
        assert labels[0] == NULL_LABEL  # tracks without a file sort first ascending
        sized = labels[1:]
        assert len(sized) > 2 and sized[0].startswith("<") and sized[-1].startswith("≥")
        assert any(re.fullmatch(r"[\d.]+(\s?[KMG]?B)?–[\d.]+ [KMG]?B|[\d.]+ [KMG]?B–[\d.]+ [KMG]?B", s)
                   for s in sized[1:-1])
        # values are monotone across the whole list, in the requested direction
        sizes = []
        for page in range(1, 4):
            sizes += [(r["file"] or {}).get("size_bytes") for r in
                      _get(api, admin_h, "/api/library/tracks/paged", page=page, page_size=40, **params)["records"]]
        present = [s for s in sizes if s is not None]
        assert present == sorted(present, reverse=sort_dir == "desc")

    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    def test_with_filters_and_q(self, api, admin_h, seeded, sort_dir):
        base = {"sort_dir": sort_dir}
        _assert_index(api, admin_h, "/api/library/artists/paged",
                      {**base, "sort_key": "name", "monitored_only": "true"}, lambda r: r["name"], "name")
        _assert_index(api, admin_h, "/api/library/artists/paged", {**base, "sort_key": "name", "q": "e"},
                      lambda r: r["name"], "name")
        _assert_index(api, admin_h, "/api/library/albums/paged",
                      {**base, "sort_key": "title", "monitored_only": "true", "q": "a"}, lambda r: r["title"], "name")
        _assert_index(api, admin_h, "/api/library/albums/paged",
                      {**base, "sort_key": "added_at", "artist_id": "ar-04"}, lambda r: r["created_at"], "date")
        _assert_index(api, admin_h, "/api/library/tracks/paged",
                      {**base, "sort_key": "title", "artist_id": "ar-09", "monitored_only": "true"},
                      lambda r: r["title"], "name")
        _assert_index(api, admin_h, "/api/library/tracks/paged", {**base, "sort_key": "size_bytes", "q": "e"},
                      lambda r: (r["file"] or {}).get("size_bytes"), "number")

    def test_empty_results_have_no_groups(self, api, admin_h, seeded):
        for kind, key in (("artists", "name"), ("albums", "release_date"), ("tracks", "size_bytes")):
            body = _get(api, admin_h, f"/api/library/{kind}/index", sort_key=key, q="zzzzqqqq")
            assert body["total"] == 0 and body["groups"] == []

    def test_index_total_matches_filtered_paged_total(self, api, admin_h, seeded):
        idx = _get(api, admin_h, "/api/library/albums/index", q="a", monitored_only="true")
        paged = _get(api, admin_h, "/api/library/albums/paged", q="a", monitored_only="true")
        assert idx["total"] == paged["total"] > 0

    def test_single_value_and_duplicate_values_do_not_split(self, api, test_db, admin_h):
        for i in range(12):
            test_db.upsert_library_artist({"id": f"s{i}", "name": f"Same {i}"})
            test_db.upsert_library_album({"id": f"sb{i}", "artist_id": f"s{i}", "title": f"Album {i}"})
        body = _get(api, admin_h, "/api/library/artists/index", sort_key="album_count")
        assert body["groups"] == [{"label": "1 album", "offset": 0, "count": 12}]


# ------------------------------------------------------------------------------------- wanted + history


def _seed_wanted(db):
    artists = ["The Beatles", "Beatles Tribute", "Éric Clapton", "123 Band", "Zebra", "A Tribe Called Quest", "!!!", "Muse"]
    n = 0
    for i, name in enumerate(artists):
        db.upsert_library_artist({"id": f"wa{i}", "name": name, "monitored": True})
        for j in range(3):
            db.upsert_library_album({
                "id": f"wb{i}-{j}", "artist_id": f"wa{i}", "title": ["The Wall", "Éclat", "9"][j],
                "release_date": [f"2020-0{1 + i % 9}-01", "2021", None][(i + j) % 3], "monitored": True,
                "year": 1999 if j == 2 else None,
            })
            for k in range(2):
                tid = f"wt{n}"
                db.upsert_library_track({
                    "id": tid, "album_id": f"wb{i}-{j}", "artist_id": f"wa{i}",
                    "title": ["Intro", "The Song", "Ünder", "9 Lives"][n % 4], "monitored": True,
                })
                if n % 2:  # odd: has a file below cutoff (cutoff list); even: no file (missing list)
                    db.upsert_library_file({
                        "id": f"wf{n}", "track_id": tid, "file_path": f"/w/{tid}.mp3", "relative_path": f"{tid}.mp3",
                        "codec": "MP3", "quality_name": "MP3-128", "cutoff_met": False,
                    })
                if n % 3 == 0:
                    db.conn.execute("UPDATE library_tracks SET last_searched_at = ? WHERE id = ?",
                                    (f"2026-0{1 + n % 9}-0{1 + n % 7} 10:00:00", tid))
                n += 1
    db.conn.commit()


class TestWantedIndex:
    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    @pytest.mark.parametrize("kind", ["missing", "cutoff"])
    @pytest.mark.parametrize(
        "key,kind_of,value_of",
        [
            ("artist", "name", lambda r: r["artist"]),
            ("album", "name", lambda r: r["album"]),
            ("title", "name", lambda r: r["title"]),
            ("release_date", "date", lambda r: r["release_date"]),
            ("last_searched_at", "event", lambda r: r["last_searched_at"]),
        ],
    )
    def test_offsets_match_paged_list(self, api, test_db, admin_h, kind, sort_dir, key, kind_of, value_of, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc))
        _seed_wanted(test_db)
        total = _get(api, admin_h, f"/api/wanted/{kind}", page_size=1)["total"]
        assert total > 0
        if kind_of in ("date", "event"):
            groups = _assert_index(api, admin_h, f"/api/wanted/{kind}",
                                   {"sort_key": key, "sort_dir": sort_dir}, value_of, kind_of)
            assert sum(g["count"] for g in groups) == total
        else:
            _assert_index(api, admin_h, f"/api/wanted/{kind}", {"sort_key": key, "sort_dir": sort_dir},
                          value_of, "name")

    def test_articles_fold_in_wanted_artist_sort(self, api, test_db, admin_h):
        _seed_wanted(test_db)
        recs = _get(api, admin_h, "/api/wanted/missing", page_size=200)["records"]
        keys = [library_sort_key(r["artist"]) for r in recs]
        assert keys == sorted(keys)
        groups = _get(api, admin_h, "/api/wanted/missing/index")["groups"]
        assert [g["label"] for g in groups][0] == "#"

    def test_unknown_sort_key_422(self, api, admin_h):
        assert api.get("/api/wanted/missing/index?sort_key=bogus", headers=admin_h).status_code == 422
        assert api.get("/api/wanted/cutoff/index?sort_dir=up", headers=admin_h).status_code == 422


def _seed_history(db, n=40):
    rows = []
    for i in range(n):
        month = 1 + i % 4
        rows.append((f"h{i}", "grabbed" if i % 3 else "imported", f"2026-0{month}-{10 + i % 15} 12:00:0{i % 10}"))
    for rid, event, created in rows:
        db.conn.execute("INSERT INTO download_history (id, event, created_at) VALUES (?, ?, ?)", (rid, event, created))
    db.conn.commit()


class TestHistoryIndex:
    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    @pytest.mark.parametrize("event", [None, "grabbed"])
    def test_offsets_match_paged_list(self, api, test_db, admin_h, sort_dir, event, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc))
        _seed_history(test_db)
        groups = _assert_index(api, admin_h, "/api/activity/history",
                               {"sort_dir": sort_dir, **({"event": event} if event else {})},
                               lambda r: r["date"] and r["date"].replace("T", " "), "event")
        assert all(re.fullmatch(r"[A-Z][a-z]{2}", g["label"]) for g in groups)

    def test_defaults_and_validation(self, api, admin_h):
        body = _get(api, admin_h, "/api/activity/history/index")
        assert body == {"sort_key": "date", "sort_dir": "desc", "total": 0, "groups": []}
        assert api.get("/api/activity/history/index?sort_key=artist", headers=admin_h).status_code == 422
        assert api.get("/api/activity/history/index?event=bogus", headers=admin_h).status_code == 422


class TestDateGranularity:
    def test_span_day_groups_when_under_two_months(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (d TEXT)")
        conn.executemany("INSERT INTO t (d) VALUES (?)", [(f"2026-10-{day:02d} 12:00:00",) for day in [1, 2, 3, 4, 5]])
        total, groups = build_index(conn, "FROM t", [], SortDef("d", "date"), "asc")
        assert total == 5
        assert len(groups) >= 2
        labels = [g["label"] for g in groups]
        assert "3 Oct" in labels
        assert all(re.fullmatch(r"\d{1,2} [A-Z][a-z]{2}", lbl) for lbl in labels)

    def test_date_kind_within_one_day_groups_by_day_not_hour(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (d TEXT)")
        conn.executemany("INSERT INTO t (d) VALUES (?)", [(f"2026-10-03 {hour}:15:00",) for hour in ["09", "12", "15"]])
        total, groups = build_index(conn, "FROM t", [], SortDef("d", "date"), "asc")
        assert total == 3
        assert groups == [{"label": "3 Oct", "offset": 0, "count": 3}]

    def test_bare_year_values_never_go_finer_than_month(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (d TEXT)")
        conn.executemany("INSERT INTO t (d) VALUES (?)", [("2001",), ("2001",), ("2002",)])
        total, groups = build_index(conn, "FROM t", [], SortDef("d", "date"), "asc")
        assert total == 3
        assert groups == [
            {"label": "2001", "offset": 0, "count": 2},
            {"label": "2002", "offset": 2, "count": 1},
        ]

    def test_event_tiers_labels(self, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc))
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (d TEXT)")
        rows = [
            ("2026-10-16 10:00:00",),
            ("2026-10-15 09:00:00",),
            ("2026-10-13 08:00:00",),
            ("2026-10-02 07:00:00",),
            ("2026-09-20 06:00:00",),
            ("2025-06-01 05:00:00",),
            (None,),
        ]
        conn.executemany("INSERT INTO t (d) VALUES (?)", rows)
        total_asc, groups_asc = build_index(conn, "FROM t", [], SortDef("d", "event"), "asc")
        assert total_asc == 7
        expected_labels_asc = ["—", "2025", "Sep", "Oct", "Tue 13", "Yesterday", "Today"]
        assert [g["label"] for g in groups_asc] == expected_labels_asc
        assert [g["count"] for g in groups_asc] == [1] * 7
        assert [g["offset"] for g in groups_asc] == list(range(7))

        total_desc, groups_desc = build_index(conn, "FROM t", [], SortDef("d", "event"), "desc")
        assert total_desc == 7
        expected_labels_desc = list(reversed(expected_labels_asc))
        assert [g["label"] for g in groups_desc] == expected_labels_desc
        assert [g["count"] for g in groups_desc] == [1] * 7
        assert [g["offset"] for g in groups_desc] == list(range(7))

    def test_event_tiers_timestamp_formats(self, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc))
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (d TEXT)")
        rows = [
            ("2026-10-16 08:30:00",),
            ("2026-10-16T14:20:00.123456+00:00",),
            ("2026-10-16T22:00:00Z",),
        ]
        conn.executemany("INSERT INTO t (d) VALUES (?)", rows)
        total, groups = build_index(conn, "FROM t", [], SortDef("d", "event"), "asc")
        assert total == 3
        assert groups == [{"label": "Today", "offset": 0, "count": 3}]

    def test_event_tz_offset_shifts_today(self, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 2, 0, tzinfo=timezone.utc))
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE t (d TEXT)")
        conn.execute("INSERT INTO t (d) VALUES (?)", ("2026-10-15 23:00:00",))

        tok0 = client_utc_offset.set(0)
        try:
            total0, groups0 = build_index(conn, "FROM t", [], SortDef("d", "event"), "asc")
            assert total0 == 1
            assert groups0[0]["label"] == "Yesterday"
        finally:
            client_utc_offset.reset(tok0)

        tok180 = client_utc_offset.set(180)
        try:
            total180, groups180 = build_index(conn, "FROM t", [], SortDef("d", "event"), "asc")
            assert total180 == 1
            assert groups180[0]["label"] == "Today"
        finally:
            client_utc_offset.reset(tok180)

    def test_parse_utc_offset(self):
        assert parse_utc_offset("120") == 120
        assert parse_utc_offset("-300") == -300
        assert parse_utc_offset("9999") == 840
        assert parse_utc_offset("-9999") == -840
        assert parse_utc_offset("abc") == 0
        assert parse_utc_offset(None) == 0

    def test_history_index_api_uses_tz_offset_query(self, api, test_db, admin_h, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 2, 0, tzinfo=timezone.utc))
        test_db.conn.execute(
            "INSERT INTO download_history (id, event, created_at) VALUES (?, ?, ?)",
            ("h-tz", "grabbed", "2026-10-15 23:00:00"),
        )
        test_db.conn.commit()

        res0 = api.get("/api/activity/history/index?sort_dir=desc&tz_offset=0", headers=admin_h)
        assert res0.status_code == 200
        assert res0.json()["groups"][0]["label"] == "Yesterday"

        res = api.get("/api/activity/history/index?sort_dir=desc&tz_offset=180", headers=admin_h)
        assert res.status_code == 200
        body = res.json()
        assert len(body["groups"]) >= 1
        assert body["groups"][0]["label"] == "Today"


def _seed_requests(db, users, n=40):
    for i in range(n):
        month = 1 + i % 4
        created = f"2026-0{month}-{10 + i % 15} 12:00:0{i % 10}"
        u_id = users["admin"]["id"] if i % 2 == 0 else users["alice"]["id"]
        status_val = "pending" if i % 3 == 0 else "approved"
        db.conn.execute(
            """
            INSERT INTO music_requests (
                id, user_id, item_type, title, artist, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (f"req-{i}", u_id, "album", f"Album {i}", f"Artist {i}", status_val, created, created),
        )
    db.conn.commit()


class TestRequestsIndex:
    @pytest.mark.parametrize("status_filter", [None, "pending"])
    def test_offsets_match_paged_list(self, api, test_db, admin_h, users, status_filter, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc))
        _seed_requests(test_db, users)
        params = {"sort_dir": "desc"}
        if status_filter:
            params["status"] = status_filter
        groups = _assert_index(
            api,
            admin_h,
            "/api/requests",
            params,
            lambda r: r["created_at"],
            "event",
            records_key="requests",
        )
        assert all(re.fullmatch(r"[A-Z][a-z]{2}", g["label"]) for g in groups)

    def test_non_manager_sees_only_own(self, api, test_db, test_config, users):
        _seed_requests(test_db, users)
        alice_h = _headers(users["alice"], test_db, test_config)
        alice_idx = _get(api, alice_h, "/api/requests/index")
        alice_requests = _get(api, alice_h, "/api/requests")
        assert alice_idx["total"] == alice_requests["total"]
        assert alice_idx["total"] == sum(1 for i in range(40) if i % 2 != 0)

    def test_defaults(self, api, admin_h):
        body = _get(api, admin_h, "/api/requests/index")
        assert body == {"sort_key": "date", "sort_dir": "desc", "total": 0, "groups": []}


def _seed_blocklist(db, n=40):
    for i in range(n):
        month = 1 + i % 4
        created = f"2026-0{month}-{10 + i % 15} 12:00:0{i % 10}"
        db.conn.execute(
            """
            INSERT INTO download_blocklist (
                id, source_title, artist, album, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (f"bl-{i}", f"Release {i}", f"Artist {i}", f"Album {i}", created),
        )
    db.conn.commit()


class TestBlocklistIndex:
    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    def test_offsets_match_paged_list(self, api, test_db, admin_h, sort_dir, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc))
        _seed_blocklist(test_db)
        groups = _assert_index(
            api,
            admin_h,
            "/api/activity/blocklist",
            {"sort_key": "date", "sort_dir": sort_dir},
            lambda r: r["date"] and r["date"].replace("T", " "),
            "event",
        )
        assert all(re.fullmatch(r"[A-Z][a-z]{2}", g["label"]) for g in groups)

    @pytest.mark.parametrize("sort_dir", ["asc", "desc"])
    def test_artist_sort_offsets_match(self, api, test_db, admin_h, sort_dir):
        artists = ["lowercase artist", "9th Wonder", None, "Radiohead", "Zola Jesus"]
        for i, name in enumerate(artists):
            test_db.conn.execute(
                "INSERT INTO download_blocklist (id, source_title, artist, album, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (f"bl-art-{i}", f"Rel {i}", name, f"Alb {i}", f"2026-10-0{1 + i} 12:00:00"),
            )
        test_db.conn.commit()
        groups = _assert_index(
            api,
            admin_h,
            "/api/activity/blocklist",
            {"sort_key": "artist", "sort_dir": sort_dir},
            lambda r: r["artist"],
            "name",
        )
        labels = [g["label"] for g in groups]
        assert "#" in labels


def _seed_searches(db, n=40):
    for i in range(n):
        month = 1 + i % 4
        created = f"2026-0{month}-{10 + i % 15} 12:00:0{i % 10}"
        stype = "torznab" if i % 2 == 0 else "slskd"
        db.conn.execute(
            """
            INSERT INTO search_log (
                created_at, source_name, source_type, query_artist, query_title
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (created, f"Indexer {i}", stype, f"Artist {i}", f"Title {i}"),
        )
    db.conn.commit()


class TestSearchesIndex:
    @pytest.mark.parametrize("source_type", [None, "torznab"])
    def test_offsets_match_paged_list(self, api, test_db, admin_h, source_type, monkeypatch):
        monkeypatch.setattr("trackseerr.list_index._utcnow", lambda: datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc))
        _seed_searches(test_db)
        params = {"sort_dir": "desc"}
        if source_type:
            params["source_type"] = source_type
        groups = _assert_index(
            api,
            admin_h,
            "/api/activity/searches",
            params,
            lambda r: r["created_at"],
            "event",
        )
        assert all(re.fullmatch(r"[A-Z][a-z]{2}", g["label"]) for g in groups)



# ------------------------------------------------------------------------------- tier, auth, lidarr mode

ENDPOINTS = [f"/api/library/{k}/{s}" for k in ("artists", "albums", "tracks") for s in ("paged", "index")] + [
    "/api/wanted/missing/index",
    "/api/wanted/cutoff/index",
    "/api/activity/history/index",
]


class TestGating:
    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_non_admin_forbidden_anonymous_rejected(self, api, test_db, test_config, users, path):
        alice = _headers(users["alice"], test_db, test_config)
        assert api.get(path, headers=alice).status_code == 403
        assert api.get(path).status_code in (401, 403)

    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_gateway_tier_404(self, test_db, tmp_path, users, path):
        cfg = Config(
            plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path), role="gateway",
            internal_core_secret="s" * 40, trackseerr_core_url="http://core.internal:5251",
        )
        app = create_app(db=test_db, config=cfg)
        app.dependency_overrides[get_db] = lambda: test_db
        app.dependency_overrides[get_config] = lambda: cfg
        client = TestClient(app)
        assert client.get(path, headers=_headers(users["admin"], test_db, cfg)).status_code == 404

    def test_not_in_gateway_allowlists(self):
        from trackseerr.api import tier_middleware as tm

        listed = [p for _m, p in (*tm.GATEWAY_LOCAL_ALLOWLIST, *tm.GATEWAY_FORWARD_SERVICE_ALLOWLIST,
                                  *tm.GATEWAY_FORWARD_ALLOWLIST)]
        for path in ENDPOINTS:
            assert not any(
                p == path or (p.endswith("/**") and path.startswith(p[:-3])) for p in listed
            ), path

    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_core_tier_dependency_blocks_gateway_role(self, test_db, tmp_path, path):
        from fastapi import HTTPException

        from trackseerr.api.dependencies import require_core_tier

        cfg = Config(plex_url="http://p", plex_token="t", data_dir=str(tmp_path), role="gateway",
                     internal_core_secret="s" * 40, trackseerr_core_url="http://core.internal:5251")
        with pytest.raises(HTTPException) as exc:
            require_core_tier(cfg)
        assert exc.value.status_code == 403


class TestLidarrMode:
    @pytest.fixture
    def lidarr_mode(self, test_db):
        test_db.update_lidarr_settings({"url": "http://lidarr.test:8686", "api_key": "lidarr-secret-key-abcdef123456"})
        test_db.update_media_management_settings({"library_mode": "lidarr"})

    @pytest.mark.parametrize(
        "path", ["/api/wanted/missing/index", "/api/wanted/cutoff/index", "/api/activity/history/index"]
    )
    def test_empty_groups_and_no_lidarr_http(self, api, admin_h, lidarr_mode, path):
        with patch("trackseerr.clients.lidarr.httpx.Client") as client_cls:
            res = api.get(path, headers=admin_h)
        assert res.status_code == 200
        assert res.json()["groups"] == [] and res.json()["total"] == 0
        client_cls.assert_not_called()
        client_cls.return_value.__enter__.return_value.get.assert_not_called()

    def test_lidarr_mode_still_validates_sort_key(self, api, admin_h, lidarr_mode):
        assert api.get("/api/wanted/missing/index?sort_key=bogus", headers=admin_h).status_code == 422

    def test_library_lists_come_from_lidarr_not_native_tables(self, api, admin_h, lidarr_mode, test_db):
        test_db.upsert_library_artist({"id": "a", "name": "The Cure"})
        with patch("trackseerr.clients.lidarr.httpx.Client") as client_cls:
            http = client_cls.return_value.__enter__.return_value
            http.get.return_value.status_code = 200
            http.get.return_value.json.return_value = [{"id": 7, "artistName": "Zebra"}]
            body = _get(api, admin_h, "/api/library/artists/index")
        assert body["mode"] == "lidarr" and body["groups"] == [{"label": "Z", "offset": 0, "count": 1}]


# ------------------------------------------------------------------------------------------ performance


class TestPerformance:
    N = 20_000

    @pytest.fixture
    def big_db(self):
        db = Database(":memory:")
        names = ["The Band %d" % i if i % 7 == 0 else "Éa Artist %d" % i if i % 11 == 0 else "Artist %05d" % i
                 for i in range(self.N)]
        db.conn.executemany(
            "INSERT INTO library_artists (id, name, clean_name, sort_name, monitored) VALUES (?, ?, ?, ?, 1)",
            [(f"id-{i:06d}", n, n.lower(), library_sort_key(n)) for i, n in enumerate(names)],
        )
        db.conn.executemany(
            "INSERT INTO library_albums (id, artist_id, title, clean_title, sort_title, monitored) VALUES (?, ?, 'Album', 'album', 'album', 1)",
            [(f"alb-{i:06d}", f"id-{i:06d}") for i in range(self.N)],
        )
        db.conn.commit()
        yield db
        db.close()

    def test_plans_use_the_sort_index(self, big_db):
        for direction in ("asc", "desc"):
            (sql, params), _count = library_paging.page_queries("artists", 300, 50, "name", direction)
            plan = " | ".join(r[3] for r in big_db.conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall())
            assert "idx_lib_artists_sort_name" in plan, plan
            assert "TEMP B-TREE" not in plan, plan
        # the index scan stays on the stored key too
        plan = " | ".join(
            r[3] for r in big_db.conn.execute(
                "EXPLAIN QUERY PLAN SELECT SUBSTR(a.sort_name, 1, 1) AS k, COUNT(*) FROM library_artists a GROUP BY k"
            ).fetchall()
        )
        assert "idx_lib_artists_sort_name" in plan, plan

    def test_index_and_deep_page_are_fast(self, big_db):
        def best(fn):
            samples = []
            for _ in range(3):
                start = time.perf_counter()
                fn()
                samples.append(time.perf_counter() - start)
            return min(samples)

        index_time = best(lambda: library_paging.index_library(big_db, "artists", "name", "asc"))
        page_time = best(lambda: library_paging.page_library(big_db, "artists", 399, 50, "name", "desc"))
        assert index_time < 0.2, index_time
        assert page_time < 0.2, page_time
        total, groups = library_paging.index_library(big_db, "artists", "name", "asc")
        assert total == self.N and sum(g["count"] for g in groups) == self.N
        assert groups[0]["label"] == "A" or groups[0]["label"] == "#"
        assert sqlite3.sqlite_version_info >= (3, 25)  # window functions back the quantile buckets


# ------------------------------------------------------------------------------------- v35 persisted search


class TestMigrationV35:
    def test_upserts_persist_folded_text(self, test_db):
        test_db.upsert_library_artist({"id": "a1", "name": "Ørsted"})
        test_db.upsert_library_album({"id": "b1", "artist_id": "a1", "title": "Éclat!"})
        test_db.upsert_library_track({"id": "t1", "album_id": "b1", "artist_id": "a1", "title": "Ünder"})
        q = lambda t, c: test_db.conn.execute(f"SELECT search_text, search_clean FROM {t} WHERE id = ?", (c,)).fetchone()  # noqa: E731
        assert tuple(q("library_artists", "a1")) == ("orsted", "orsted")
        assert q("library_albums", "b1")["search_text"] == "eclat!"
        assert q("library_albums", "b1")["search_clean"] == "eclat"
        assert q("library_tracks", "t1")["search_text"] == "under"
        test_db.upsert_library_track({"id": "t1", "album_id": "b1", "artist_id": "a1", "title": "Zoë"})
        assert q("library_tracks", "t1")["search_text"] == "zoe"
        # the folded columns never leak into API rows
        assert "search_text" not in test_db.get_library_track("t1")



class TestSearchFollowsRenames:
    """Related names are joined, not denormalized, so an artist rename is visible to album and track search."""

    def test_artist_rename_updates_album_and_track_search(self, test_db):
        test_db.upsert_library_artist({"id": "a1", "name": "Old Name"})
        test_db.upsert_library_album({"id": "b1", "artist_id": "a1", "title": "Record"})
        test_db.upsert_library_track({"id": "t1", "album_id": "b1", "artist_id": "a1", "title": "Song"})
        hits = lambda kind, q: library_paging.page_library(test_db, kind, 1, 50, library_paging.default_sort_key(kind), "asc", q)[1]  # noqa: E731
        assert (hits("albums", "old name"), hits("tracks", "old name")) == (1, 1)
        test_db.upsert_library_artist({"id": "a1", "name": "Ünique Rename"})
        assert (hits("albums", "old name"), hits("tracks", "old name")) == (0, 0)
        assert (hits("albums", "unique rename"), hits("tracks", "unique rename"), hits("artists", "unique")) == (1, 1, 1)
        # album rename flows to its tracks
        test_db.upsert_library_album({"id": "b1", "artist_id": "a1", "title": "Brand New"})
        assert hits("tracks", "brand new") == 1 and hits("tracks", "record") == 0

    def test_punctuation_widening_still_applies(self, test_db):
        test_db.upsert_library_artist({"id": "a1", "name": "AC/DC"})
        test_db.upsert_library_album({"id": "b1", "artist_id": "a1", "title": "Back in Black"})
        hits = lambda q: library_paging.page_library(test_db, "artists", 1, 50, "name", "asc", q)[1]  # noqa: E731
        assert hits("ac/dc") == 1 and hits("acdc") == 1 and hits("AC-DC") == 1


class TestSearchPerformance:
    def test_track_search_20k_rows_is_fast(self):
        db = Database(":memory:")
        db.upsert_library_artist({"id": "a1", "name": "Éric Clapton"})
        db.upsert_library_album({"id": "b1", "artist_id": "a1", "title": "Album"})
        rows = []
        for i in range(20_000):
            title = f"Love Night {i}" if i % 50 else f"Éric Song {i}"
            folded = title.lower().replace("é", "e")
            rows.append((f"t{i:06d}", "b1", "a1", title, folded, library_sort_key(title), folded, folded, 1))
        db.conn.executemany(
            "INSERT INTO library_tracks (id, album_id, artist_id, title, clean_title, sort_title, search_text, "
            "search_clean, monitored) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        db.conn.commit()
        samples = []
        for _ in range(3):
            start = time.perf_counter()
            records, total = library_paging.page_library(db, "tracks", 1, 50, "title", "asc", "nosuchthing")
            samples.append(time.perf_counter() - start)
        assert total == 0 and records == []
        _records, total = library_paging.page_library(db, "tracks", 1, 50, "title", "asc", "eric song")
        assert total == 400
        assert min(samples) < 0.1, samples
        plan = " ".join(r[3] for r in db.conn.execute(
            "EXPLAIN QUERY PLAN SELECT t.* FROM library_tracks t WHERE t.search_text LIKE '%x%'").fetchall())
        assert "fold_text" not in plan
        db.close()


class TestAlbumsHasFileFilter:
    def test_albums_has_file_filter(self, test_db):
        test_db.upsert_library_artist({"id": "a1", "name": "Artist One"})
        test_db.upsert_library_album({"id": "al1", "artist_id": "a1", "title": "Owned Album"})
        test_db.upsert_library_album({"id": "al2", "artist_id": "a1", "title": "Missing Album"})
        test_db.upsert_library_track({"id": "t1", "album_id": "al1", "artist_id": "a1", "title": "Track One"})
        test_db.upsert_library_track({"id": "t2", "album_id": "al2", "artist_id": "a1", "title": "Track Two"})
        test_db.upsert_library_file(
            {"id": "f1", "track_id": "t1", "file_path": "/m/f1.flac", "relative_path": "f1.flac",
             "codec": "FLAC", "quality_name": "FLAC", "size_bytes": 100}
        )

        owned_rows, owned_total = library_paging.page_library(test_db, "albums", 1, 50, "title", "asc", has_file=True)
        assert owned_total == 1
        assert [r["id"] for r in owned_rows] == ["al1"]

        unowned_rows, unowned_total = library_paging.page_library(test_db, "albums", 1, 50, "title", "asc", has_file=False)
        assert unowned_total == 1
        assert [r["id"] for r in unowned_rows] == ["al2"]

        all_rows, all_total = library_paging.page_library(test_db, "albums", 1, 50, "title", "asc")
        assert all_total == 2
        assert {r["id"] for r in all_rows} == {"al1", "al2"}

    def test_albums_has_file_route(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "a1", "name": "Artist One"})
        test_db.upsert_library_album({"id": "al1", "artist_id": "a1", "title": "Owned Album"})
        test_db.upsert_library_album({"id": "al2", "artist_id": "a1", "title": "Missing Album"})
        test_db.upsert_library_track({"id": "t1", "album_id": "al1", "artist_id": "a1", "title": "Track One"})
        test_db.upsert_library_file(
            {"id": "f1", "track_id": "t1", "file_path": "/m/f1.flac", "relative_path": "f1.flac",
             "codec": "FLAC", "quality_name": "FLAC", "size_bytes": 100}
        )

        paged = _get(api, admin_h, "/api/library/albums/paged", has_file="true")
        assert paged["total"] == 1
        assert [r["id"] for r in paged["records"]] == ["al1"]

        idx = _get(api, admin_h, "/api/library/albums/index", has_file="true")
        assert idx["total"] == 1


class TestTrackAlbumOrder:
    def test_album_sort_keeps_disc_and_track_order(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "ar-1", "name": "Test Artist"})
        test_db.upsert_library_album({"id": "al-1", "artist_id": "ar-1", "title": "Multi Disc"})
        for disc, num in [(1, 5), (1, 3), (1, 1), (1, 4), (1, 2), (2, 1)]:
            test_db.upsert_library_track({
                "id": f"t-d{disc}-{num}",
                "album_id": "al-1",
                "artist_id": "ar-1",
                "title": f"Track {disc}-{num}",
                "disc_number": disc,
                "track_number": num,
            })

        expected = [(1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (2, 1)]
        for sort_dir in ("asc", "desc"):
            recs = _get(
                api, admin_h, "/api/library/tracks/paged", sort_key="album", sort_dir=sort_dir, page_size=50
            )["records"]
            assert [(r["disc_number"], r["track_number"]) for r in recs] == expected

    def test_track_rows_carry_album_cover_url(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "ar-1", "name": "Cover Artist"})
        test_db.upsert_library_album({
            "id": "al-art", "artist_id": "ar-1", "title": "With Art",
        })
        with test_db.reader() as conn:
            conn.execute("UPDATE library_albums SET art_version = 'abc' WHERE id = 'al-art'")
            conn.commit()
        test_db.upsert_library_album({
            "id": "al-none", "artist_id": "ar-1", "title": "No Art",
        })
        test_db.upsert_library_track({
            "id": "t-art", "album_id": "al-art", "artist_id": "ar-1", "title": "Art Track",
        })
        test_db.upsert_library_track({
            "id": "t-none", "album_id": "al-none", "artist_id": "ar-1", "title": "No Art Track",
        })

        recs = {
            r["id"]: r
            for r in _get(api, admin_h, "/api/library/tracks/paged", page_size=50)["records"]
        }
        assert recs["t-art"]["album_cover_url"] == "/api/library/albums/al-art/cover?v=abc"
        assert recs["t-none"]["album_cover_url"] == "/api/library/albums/al-none/cover"

    def test_same_title_albums_do_not_interleave(self, api, admin_h, test_db):
        for a_idx in (1, 2):
            test_db.upsert_library_artist({"id": f"ar-{a_idx}", "name": f"Artist {a_idx}"})
            test_db.upsert_library_album({"id": f"al-{a_idx}", "artist_id": f"ar-{a_idx}", "title": "Double Vision"})
        for t_num in (1, 2, 3):
            for a_idx in (1, 2):
                test_db.upsert_library_track({
                    "id": f"t-{a_idx}-{t_num}",
                    "album_id": f"al-{a_idx}",
                    "artist_id": f"ar-{a_idx}",
                    "title": f"Song {a_idx}-{t_num}",
                    "disc_number": 1,
                    "track_number": t_num,
                })

        recs = _get(api, admin_h, "/api/library/tracks/paged", sort_key="album", sort_dir="asc", page_size=50)["records"]
        album_ids = [r["album_id"] for r in recs]
        assert album_ids[:3] == ["al-1", "al-1", "al-1"] or album_ids[:3] == ["al-2", "al-2", "al-2"]
        assert len(set(album_ids[:3])) == 1 and len(set(album_ids[3:])) == 1 and album_ids[0] != album_ids[3]

    def test_artist_sort_orders_albums_by_date_then_tracks(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "ar-1", "name": "Chrono Band"})
        test_db.upsert_library_album({
            "id": "al-new", "artist_id": "ar-1", "title": "Zebra 2009", "release_date": "2009-05-01", "year": 2009,
        })
        test_db.upsert_library_album({
            "id": "al-old", "artist_id": "ar-1", "title": "Alpha 1999", "release_date": "1999-01-15", "year": 1999,
        })
        for al_id in ("al-new", "al-old"):
            for num in (2, 1):
                test_db.upsert_library_track({
                    "id": f"t-{al_id}-{num}",
                    "album_id": al_id,
                    "artist_id": "ar-1",
                    "title": f"Song {num}",
                    "disc_number": 1,
                    "track_number": num,
                })

        recs = _get(api, admin_h, "/api/library/tracks/paged", sort_key="artist", sort_dir="asc", page_size=50)["records"]
        assert [r["id"] for r in recs] == ["t-al-old-1", "t-al-old-2", "t-al-new-1", "t-al-new-2"]

    def test_duration_sort(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "ar-1", "name": "Timer"})
        test_db.upsert_library_album({"id": "al-1", "artist_id": "ar-1", "title": "Lengths"})
        for idx, secs in enumerate((300.0, 100.0, 200.0), start=1):
            test_db.upsert_library_track({
                "id": f"t-{idx}",
                "album_id": "al-1",
                "artist_id": "ar-1",
                "title": f"Track {idx}",
                "duration_seconds": secs,
            })

        recs = _get(
            api, admin_h, "/api/library/tracks/paged", sort_key="duration", sort_dir="asc", page_size=50
        )["records"]
        assert [r["duration_seconds"] for r in recs] == [100.0, 200.0, 300.0]

    def test_track_genre_falls_back_to_artist(self, api, admin_h, test_db):
        test_db.upsert_library_artist({
            "id": "ar-1", "name": "Genre Artist", "genres": "alternative rock, grunge",
        })
        test_db.upsert_library_album({
            "id": "al-no-genre", "artist_id": "ar-1", "title": "No Genre Album",
        })
        test_db.upsert_library_album({
            "id": "al-with-genre", "artist_id": "ar-1", "title": "With Genre Album", "genres": "shoegaze",
        })
        test_db.upsert_library_track({
            "id": "t-fallback", "album_id": "al-no-genre", "artist_id": "ar-1", "title": "Fallback Track",
        })
        test_db.upsert_library_track({
            "id": "t-album", "album_id": "al-with-genre", "artist_id": "ar-1", "title": "Album Genre Track",
        })

        recs = {
            r["id"]: r
            for r in _get(api, admin_h, "/api/library/tracks/paged", page_size=50)["records"]
        }
        assert recs["t-fallback"]["genre"] == "alternative rock"
        assert recs["t-album"]["genre"] == "shoegaze"

    def test_track_rows_carry_year_and_genre(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "ar-1", "name": "Genre Band"})
        test_db.upsert_library_album({
            "id": "al-1",
            "artist_id": "ar-1",
            "title": "Tagged Album",
            "release_date": "2009-03-02",
            "genres": "Indie Rock, Dance",
        })
        test_db.upsert_library_album({
            "id": "al-empty",
            "artist_id": "ar-1",
            "title": "Bare Album",
        })
        test_db.upsert_library_track({
            "id": "t-with-album", "album_id": "al-1", "artist_id": "ar-1", "title": "A Track",
        })
        test_db.upsert_library_track({
            "id": "t-bare-album", "album_id": "al-empty", "artist_id": "ar-1", "title": "Bare Track",
        })

        recs = {
            r["id"]: r
            for r in _get(api, admin_h, "/api/library/tracks/paged", page_size=50)["records"]
        }
        assert recs["t-with-album"]["year"] == "2009"
        assert recs["t-with-album"]["genre"] == "indie rock"
        assert recs["t-bare-album"]["year"] is None
        assert recs["t-bare-album"]["genre"] is None


class TestOwnedArtistsAndYearNulls:
    def test_artists_has_file_filter(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "ar-owned", "name": "Artist A"})
        test_db.upsert_library_artist({"id": "ar-unowned", "name": "Artist B"})
        test_db.upsert_library_album({"id": "al-a", "artist_id": "ar-owned", "title": "Album A"})
        test_db.upsert_library_album({"id": "al-b", "artist_id": "ar-unowned", "title": "Album B"})
        test_db.upsert_library_track({"id": "t-a", "album_id": "al-a", "artist_id": "ar-owned", "title": "Track A"})
        test_db.upsert_library_track({"id": "t-b", "album_id": "al-b", "artist_id": "ar-unowned", "title": "Track B"})
        test_db.upsert_library_file(
            {"id": "f-a", "track_id": "t-a", "file_path": "/m/a.flac", "relative_path": "a.flac",
             "codec": "FLAC", "quality_name": "FLAC", "size_bytes": 100}
        )

        owned_paged = _get(api, admin_h, "/api/library/artists/paged", has_file="true")
        assert owned_paged["total"] == 1
        assert [r["id"] for r in owned_paged["records"]] == ["ar-owned"]
        owned_idx = _get(api, admin_h, "/api/library/artists/index", has_file="true")
        assert owned_idx["total"] == 1

        unowned_paged = _get(api, admin_h, "/api/library/artists/paged", has_file="false")
        assert unowned_paged["total"] == 1
        assert [r["id"] for r in unowned_paged["records"]] == ["ar-unowned"]
        unowned_idx = _get(api, admin_h, "/api/library/artists/index", has_file="false")
        assert unowned_idx["total"] == 1

    def test_artist_owned_album_count(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "ar-1", "name": "Artist One"})
        test_db.upsert_library_album({"id": "al-1", "artist_id": "ar-1", "title": "Owned Album"})
        test_db.upsert_library_album({"id": "al-2", "artist_id": "ar-1", "title": "Unowned Album"})
        test_db.upsert_library_track({"id": "t-1", "album_id": "al-1", "artist_id": "ar-1", "title": "Track One"})
        test_db.upsert_library_track({"id": "t-2", "album_id": "al-2", "artist_id": "ar-1", "title": "Track Two"})
        test_db.upsert_library_file(
            {"id": "f-1", "track_id": "t-1", "file_path": "/m/f1.flac", "relative_path": "f1.flac",
             "codec": "FLAC", "quality_name": "FLAC", "size_bytes": 100}
        )

        paged = _get(api, admin_h, "/api/library/artists/paged", has_file="true")
        assert paged["total"] == 1
        rec = paged["records"][0]
        assert rec["album_count"] == 2
        assert rec["owned_album_count"] == 1

    def test_owned_year_sort_puts_unknown_last(self, api, admin_h, test_db):
        test_db.upsert_library_artist({"id": "ar-1", "name": "Artist One"})
        test_db.upsert_library_album({"id": "al-2001", "artist_id": "ar-1", "title": "A2001", "year": 2001})
        test_db.upsert_library_album({"id": "al-none", "artist_id": "ar-1", "title": "ANone"})
        test_db.upsert_library_album({"id": "al-1999", "artist_id": "ar-1", "title": "A1999", "year": 1999})
        for idx, (alb_id, title) in enumerate([("al-2001", "T2001"), ("al-none", "TNone"), ("al-1999", "T1999")]):
            tid = f"t-{idx}"
            test_db.upsert_library_track({"id": tid, "album_id": alb_id, "artist_id": "ar-1", "title": title})
            test_db.upsert_library_file(
                {"id": f"f-{idx}", "track_id": tid, "file_path": f"/m/{idx}.flac", "relative_path": f"{idx}.flac",
                 "codec": "FLAC", "quality_name": "FLAC", "size_bytes": 100}
            )

        asc = _get(api, admin_h, "/api/library/tracks/paged", sort_key="year", sort_dir="asc", has_file="true")
        assert [r["year"] for r in asc["records"]] == ["1999", "2001", None]
        asc_groups = _assert_index(
            api, admin_h, "/api/library/tracks/paged",
            {"sort_key": "year", "sort_dir": "asc", "has_file": "true"},
            lambda r: r["year"], "date",
        )
        assert [g["label"] for g in asc_groups] == ["1999", "2001", NULL_LABEL]

        desc = _get(api, admin_h, "/api/library/tracks/paged", sort_key="year", sort_dir="desc", has_file="true")
        assert [r["year"] for r in desc["records"]] == ["2001", "1999", None]
        desc_groups = _assert_index(
            api, admin_h, "/api/library/tracks/paged",
            {"sort_key": "year", "sort_dir": "desc", "has_file": "true"},
            lambda r: r["year"], "date",
        )
        assert [g["label"] for g in desc_groups] == ["2001", "1999", NULL_LABEL]

        catalog_asc = _get(api, admin_h, "/api/library/tracks/paged", sort_key="year", sort_dir="asc")
        assert [r["year"] for r in catalog_asc["records"]] == [None, "1999", "2001"]
        catalog_groups = _assert_index(
            api, admin_h, "/api/library/tracks/paged",
            {"sort_key": "year", "sort_dir": "asc"},
            lambda r: r["year"], "date",
        )
        assert [g["label"] for g in catalog_groups] == [NULL_LABEL, "1999", "2001"]

    def test_artists_has_file_filter_uses_artist_index(self, test_db):
        from trackseerr import library_paging

        (page_sql, page_params), (count_sql, count_params) = library_paging.page_queries(
            "artists", 1, 50, "name", "asc", has_file=True
        )
        for sql, params in ((page_sql, page_params), (count_sql, count_params)):
            plan_rows = [
                str(row[-1])
                for row in test_db._conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
            ]
            assert any("idx_lib_tracks_artist" in r and "hf" in r for r in plan_rows), plan_rows
            assert not any("idx_lib_tracks_hf_" in r for r in plan_rows), plan_rows


class TestArtistFameAndGenreSorts:
    @staticmethod
    def _seed_fame(db):
        rows = [("f1", "Alpha", 80, "Rock, Pop"), ("f2", "Bravo", 20, "blues"), ("f3", "Charlie", None, None),
                ("f4", "Delta", 50, "Ambient")]
        for aid, name, fame, genres in rows:
            db.upsert_library_artist({"id": aid, "name": name, "genres": genres})
            db.upsert_library_album({"id": f"alb-{aid}", "artist_id": aid, "title": "X"})
            db.conn.execute("UPDATE library_artists SET fame = ? WHERE id = ?", (fame, aid))
        db.conn.commit()

    def test_artists_sort_by_popularity_uses_fame(self, api, test_db, admin_h):
        self._seed_fame(test_db)
        desc = _get(api, admin_h, "/api/library/artists/paged", sort_key="popularity", sort_dir="desc")["records"]
        assert [r["id"] for r in desc] == ["f1", "f4", "f2", "f3"]
        assert desc[0]["fame"] == 80 and desc[-1]["fame"] is None
        asc = _get(api, admin_h, "/api/library/artists/paged", sort_key="popularity", sort_dir="asc")["records"]
        assert [r["id"] for r in asc][0] == "f3"
        idx = _get(api, admin_h, "/api/library/artists/index", sort_key="popularity")
        assert idx["total"] == 4

    def test_artists_sort_by_genre(self, api, test_db, admin_h):
        self._seed_fame(test_db)
        recs = _get(api, admin_h, "/api/library/artists/paged", sort_key="genre", sort_dir="asc")["records"]
        assert [r["id"] for r in recs] == ["f4", "f2", "f1", "f3"]  # ambient, blues, rock; empty last
        assert _get(api, admin_h, "/api/library/artists/index", sort_key="genre")["total"] == 4
