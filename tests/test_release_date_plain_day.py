"""Tests for storing album release dates as plain calendar dates and reading legacy timestamped forms."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import sqlite3
from unittest.mock import MagicMock

import pytest

from trackseerr.album_years import normalize_release_date
from trackseerr.artist_refresh import _queue_release_date_update
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.library_monitoring import (
    ALBUM_DATE_SQL,
    ALBUM_MONITORED_SQL,
    _album_date,
    album_day_sql,
    album_monitored_for_option,
)
from trackseerr.storage import SCHEMA_VERSION, Database


class TestNormalizeReleaseDate:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("2027-01-29T08:00:00Z", "2027-01-29"),
            ("  2027-01-29T00:00:00+00:00  ", "2027-01-29"),
            ("2027-01-29", "2027-01-29"),
            (" 2027-01-29 ", "2027-01-29"),
            ("2027-01", "2027-01"),
            ("2027", "2027"),
            (2027, "2027"),
            ("", None),
            ("   ", None),
            (None, None),
            (False, None),
            (True, None),
            ("0000", None),
            ("0000-00-00", None),
            ("0001-01-01T00:00:00Z", None),
            (0, None),
            (1, None),
            ("Spring 2026", "Spring 2026"),
            ("  circa 1970  ", "circa 1970"),
        ],
    )
    def test_cases(self, raw: object, expected: str | None) -> None:
        assert normalize_release_date(raw) == expected


def test_upsert_library_album_normalizes_timestamped_release_date(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "upsert.db"))
    try:
        artist = db.upsert_library_artist({"id": "art-1", "name": "Test Artist"})
        db.upsert_library_album(
            {
                "id": "alb-1",
                "artist_id": artist["id"],
                "title": "Future Album",
                "release_date": "2027-01-29T08:00:00Z",
                "year": 2027,
            }
        )
        stored = db.get_library_album("alb-1")
        assert stored is not None
        assert stored["release_date"] == "2027-01-29"

        db.upsert_library_album(
            {
                "id": "alb-placeholder",
                "artist_id": artist["id"],
                "title": "Placeholder Album",
                "release_date": "0001-01-01T00:00:00Z",
                "year": 0,
            }
        )
        stored_ph = db.get_library_album("alb-placeholder")
        assert stored_ph is not None
        assert stored_ph["release_date"] is None
    finally:
        db.close()


def test_queue_release_date_update_normalizes_value() -> None:
    upd_album: list[str] = []
    upd_params: list[object] = []
    _queue_release_date_update(
        {"release_date": "2026-09-10T07:00:00Z", "year": 2026, "total_tracks": 10},
        {"first_release_date": "2026-09-10T07:00:00Z", "year": 2026},
        upd_album,
        upd_params,
    )
    assert upd_album == ["release_date = ?"]
    assert upd_params == ["2026-09-10"]


def test_discovery_client_normalizes_itunes_release_dates() -> None:
    client = DiscoveryClient()

    def _mock_resp(payload: dict[str, object]) -> MagicMock:
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = payload
        return resp

    client.session = MagicMock()
    client.session.get.return_value = _mock_resp(
        {
            "results": [
                {
                    "wrapperType": "collection",
                    "collectionId": 101,
                    "collectionName": "Album X",
                    "artistName": "Artist X",
                    "artistId": 55,
                    "releaseDate": "2027-01-29T08:00:00Z",
                    "trackCount": 1,
                },
                {
                    "wrapperType": "track",
                    "kind": "song",
                    "trackId": 202,
                    "trackName": "Song 1",
                    "artistName": "Artist X",
                    "releaseDate": "2027-01-29T08:00:00Z",
                    "trackNumber": 1,
                    "discNumber": 1,
                    "trackTimeMillis": 200000,
                },
            ]
        }
    )
    details = client._get_itunes_album_details("101")
    assert details is not None
    assert details["release_date"] == "2027-01-29"
    assert details["tracks"][0]["release_date"] == "2027-01-29"

    track_details = client._get_itunes_track_details("202")
    assert track_details is not None
    assert track_details["release_date"] == "2027-01-29"


def test_album_date_parses_timestamped_and_plain_forms() -> None:
    assert _album_date("2026-09-10T07:00:00Z", 2026) == date(2026, 9, 10)
    assert _album_date("2026-09-10", 2026) == date(2026, 9, 10)
    assert _album_date("2026-09", 2026) == date(2026, 9, 1)
    assert _album_date("2026", 2026) == date(2026, 1, 1)
    assert _album_date(None, 2026) == date(2026, 1, 1)
    assert _album_date("2026-09-10garbage", 2026) == date(2026, 1, 1)


@pytest.mark.parametrize("sql_expr", [ALBUM_DATE_SQL, album_day_sql("a")])
def test_album_date_sql_resolves_timestamped_and_plain_forms(sql_expr: str) -> None:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE a (id TEXT, release_date TEXT, year INTEGER)")
        conn.executemany(
            "INSERT INTO a (id, release_date, year) VALUES (?, ?, ?)",
            [
                ("ts", "2026-09-10T07:00:00Z", 2026),
                ("day", "2026-09-10", 2026),
                ("ym", "2026-09", 2026),
                ("y", "2026", 2026),
                ("year_only", None, 2026),
                ("bad_suffix", "2026-09-10garbage", 2026),
            ],
        )
        rows = dict(conn.execute(f"SELECT a.id, {sql_expr} FROM a").fetchall())
        assert rows == {
            "ts": "2026-09-10",
            "day": "2026-09-10",
            "ym": "2026-09-01",
            "y": "2026-01-01",
            "year_only": "2026-01-01",
            "bad_suffix": "2026-01-01",
        }
    finally:
        conn.close()


def test_migration_v122_rewrites_timestamped_rows_and_is_idempotent(tmp_path: Path) -> None:
    assert SCHEMA_VERSION >= 122
    db = Database(str(tmp_path / "v122.db"))
    try:
        cur = db.conn.cursor()
        cur.execute("INSERT INTO users (id, username) VALUES ('u-1', 'tester')")
        cur.execute(
            "INSERT INTO library_artists (id, name, clean_name) VALUES ('art-1', 'Artist', 'artist')"
        )
        cur.executemany(
            "INSERT INTO library_albums (id, artist_id, title, clean_title, release_date, year) "
            "VALUES (?, 'art-1', ?, ?, ?, ?)",
            [
                ("alb-ts", "TS", "ts", "2027-01-29T08:00:00Z", 2027),
                ("alb-day", "Day", "day", "2025-05-10", 2025),
                ("alb-ym", "YM", "ym", "2024-03", 2024),
                ("alb-y", "Y", "y", "2023", 2023),
                ("alb-empty", "Empty", "empty", "", None),
                ("alb-null", "Null", "null", None, None),
                ("alb-other", "Other", "other", "Spring 2022", 2022),
            ],
        )
        cur.executemany(
            "INSERT INTO music_requests (id, user_id, item_type, title, artist, release_date) "
            "VALUES (?, 'u-1', 'album', ?, 'Artist', ?)",
            [
                ("req-ts", "TS", "2027-01-29T08:00:00Z"),
                ("req-day", "Day", "2025-05-10"),
                ("req-null", "Null", None),
            ],
        )
        db.conn.commit()

        db._migration_v122(cur)
        db.conn.commit()

        albums_after_first = dict(
            cur.execute("SELECT id, release_date FROM library_albums").fetchall()
        )
        assert albums_after_first == {
            "alb-ts": "2027-01-29",
            "alb-day": "2025-05-10",
            "alb-ym": "2024-03",
            "alb-y": "2023",
            "alb-empty": "",
            "alb-null": None,
            "alb-other": "Spring 2022",
        }
        reqs_after_first = dict(
            cur.execute("SELECT id, release_date FROM music_requests").fetchall()
        )
        assert reqs_after_first == {
            "req-ts": "2027-01-29",
            "req-day": "2025-05-10",
            "req-null": None,
        }

        # Second run is a no-op.
        db._migration_v122(cur)
        db.conn.commit()
        assert dict(cur.execute("SELECT id, release_date FROM library_albums").fetchall()) == albums_after_first
        assert dict(cur.execute("SELECT id, release_date FROM music_requests").fetchall()) == reqs_after_first
    finally:
        db.close()


def test_future_releases_monitoring_with_timestamped_release_date(tmp_path: Path) -> None:
    # Python helper: artist added 2026-03-01, album released 2026-09-10T07:00:00Z -> monitored.
    assert (
        album_monitored_for_option(
            "future",
            artist_monitored=True,
            album_type="album",
            has_files=False,
            release_date="2026-09-10T07:00:00Z",
            year=2026,
            artist_added_at="2026-03-01 00:00:00",
        )
        is True
    )
    assert (
        album_monitored_for_option(
            "future",
            artist_monitored=True,
            album_type="album",
            has_files=False,
            release_date="2026-01-15T08:00:00Z",
            year=2026,
            artist_added_at="2026-03-01 00:00:00",
        )
        is False
    )

    # SQL twin (ALBUM_MONITORED_SQL) on a real DB with raw pre-migration timestamp rows.
    db = Database(str(tmp_path / "future_sql.db"))
    try:
        cur = db.conn.cursor()
        cur.execute(
            "INSERT INTO library_artists (id, name, clean_name, monitored, monitor_option, created_at) "
            "VALUES ('art-f', 'Future Artist', 'future artist', 1, 'future', '2026-03-01 00:00:00')"
        )
        cur.executemany(
            "INSERT INTO library_albums (id, artist_id, title, clean_title, album_type, release_date, year, monitored) "
            "VALUES (?, 'art-f', ?, ?, 'album', ?, 2026, 0)",
            [
                ("alb-future", "Later In Year", "later in year", "2026-09-10T07:00:00Z"),
                ("alb-past", "Earlier In Year", "earlier in year", "2026-01-15T08:00:00Z"),
            ],
        )
        sql = ALBUM_MONITORED_SQL.format(opt="ar.monitor_option", art_mon="ar.monitored")
        rows = dict(
            cur.execute(
                f"SELECT a.id, ({sql}) FROM library_albums a "
                "JOIN library_artists ar ON ar.id = a.artist_id"
            ).fetchall()
        )
        assert rows == {"alb-future": 1, "alb-past": 0}
    finally:
        db.close()
