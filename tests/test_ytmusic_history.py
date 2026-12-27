"""YouTube Music listening history (Google Takeout watch-history.json): parsing, storage, batch jobs, push, routes."""

from __future__ import annotations

import io
import json
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from trackseerr import spotify_history, ytmusic_history
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database

LB_TOKEN = "USERLBTOKEN-123"
JOBS = "/api/account/spotify-history/jobs"


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def _zip_bytes(members: dict[str, Any]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content if isinstance(content, (bytes, str)) else json.dumps(content))
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _clear_jobs():
    spotify_history._JOBS.clear()
    spotify_history._BATCH_STARTS.clear()
    yield
    spotify_history._JOBS.clear()
    spotify_history._BATCH_STARTS.clear()


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "yt.db"))
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def uid(db: Database) -> str:
    return db.upsert_user("u1", "alice", "a@x.test", is_admin=False)["id"]


def _entry(title: str, channel: str | None, *, vid: str = "abc123XYZ_-", time_: str = "2024-03-01T18:22:05.123Z",
           header: str = "YouTube Music", host: str = "music.youtube.com", prefix: str = "Watched ", suffix: str = "") -> dict[str, Any]:
    row: dict[str, Any] = {
        "header": header,
        "title": f"{prefix}{title}{suffix}",
        "titleUrl": f"https://{host}/watch?v={vid}",
        "time": time_,
        "products": ["YouTube"],
        "activityControls": ["YouTube watch history"],
    }
    if channel is not None:
        row["subtitles"] = [{"name": channel, "url": "https://www.youtube.com/channel/UC1"}]
    return row


def _parse(tmp_path: Path, rows: list[Any]) -> spotify_history.ParsedHistory:
    return spotify_history.parse_history_file(_write(tmp_path, "watch-history.json", json.dumps(rows).encode()))


def _one(tmp_path: Path, row: dict[str, Any]) -> spotify_history.Play:
    parsed = _parse(tmp_path, [row])
    assert len(parsed.plays) == 1
    return parsed.plays[0]


# ----------------------------------------------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------------------------------------------


def test_parse_keeps_only_youtube_music_rows(tmp_path: Path) -> None:
    rows = [
        _entry("Tongues & Teeth", "The Crane Wives - Topic", time_="2024-03-01T18:00:00Z"),
        _entry("Cat video", "Some Channel", header="YouTube", host="www.youtube.com", time_="2024-03-01T18:05:00Z"),
        {"header": "YouTube", "title": "Watched a video that has been removed",
         "titleUrl": "https://www.youtube.com/watch?v=gone", "time": "2024-03-01T18:10:00Z"},
        {"header": "YouTube Music", "title": "Watched No Channel", "titleUrl": "https://music.youtube.com/watch?v=n1",
         "time": "2024-03-01T18:12:00Z"},
        _entry("Second Song", "Beta - Topic", time_="2024-03-01T18:20:00Z"),
        "not a dict",
    ]
    parsed = _parse(tmp_path, rows)
    assert [(p.artist, p.title) for p in parsed.plays] == [("The Crane Wives", "Tongues & Teeth"), ("Beta", "Second Song")]
    assert parsed.rows_seen == 5
    assert parsed.skipped_other == 4  # three rows dropped plus the non-dict row
    assert all(p.source == ytmusic_history.SOURCE and p.ms_played == 0 for p in parsed.plays)


def test_music_host_alone_is_enough(tmp_path: Path) -> None:
    row = _entry("Song", "Someone - Topic", header="YouTube")
    assert _one(tmp_path, row).title == "Song"


def test_topic_channel_artist_and_watched_prefix(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("Tongues & Teeth", "The Crane Wives - Topic"))
    assert (play.artist, play.title) == ("The Crane Wives", "Tongues & Teeth")


def test_music_video_title_split_and_tag_strip(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("Hozier - Take Me To Church (Official Video)", "HozierVEVO"))
    assert (play.artist, play.title) == ("Hozier", "Take Me To Church")


def test_stacked_tags_and_en_dash_split(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("Artist – Name [HD] (Lyrics)", "Some Uploader"))
    assert (play.artist, play.title) == ("Artist", "Name")


def test_split_swaps_when_channel_is_right_side(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("MAKEherSAY - Connor Gilbert", "Connor Gilbert"))
    assert (play.artist, play.title) == ("Connor Gilbert", "MAKEherSAY")
    other = _one(tmp_path, _entry("ASHS - 3AM (lyrics)", "MrSuicideSheep"))
    assert (other.artist, other.title) == ("ASHS", "3AM")


def test_em_dash_split(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("L'Impératrice \u2014 SONATE PACIFIQUE", "L'Impératrice"))
    assert (play.artist, play.title) == ("L'Impératrice", "SONATE PACIFIQUE")


def test_pipe_split_only_when_left_is_channel(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("Great Mountain Fire || CAROLINE [OFFICIAL VIDEO]", "Great Mountain Fire"))
    assert (play.artist, play.title) == ("Great Mountain Fire", "CAROLINE")
    grease = _one(tmp_path, _entry("Summer Nights | Grease | CLIP", "Paramount Movies"))
    assert (grease.artist, grease.title) == ("Paramount Movies", "Summer Nights | Grease | CLIP")


def test_surrounding_quotes_removed(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry('Deca - "Mammon\'s Mantra"', "Deca Music"))
    assert (play.artist, play.title) == ("Deca", "Mammon's Mantra")
    curly = _one(tmp_path, _entry("Deca - \u201cMammon\u2019s Mantra\u201d", "Deca Music"))
    assert curly.title == "Mammon\u2019s Mantra"


def test_vevo_fallback_when_no_split(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("Shake It Off", "TaylorSwiftVEVO"))
    assert (play.artist, play.title) == ("TaylorSwift", "Shake It Off")


def test_version_tags_are_kept(tmp_path: Path) -> None:
    rows = [
        _entry("Song A (Live)", "Band - Topic", time_="2024-03-01T10:00:00Z"),
        _entry("Song B (Acoustic)", "Band - Topic", time_="2024-03-01T10:05:00Z"),
        _entry("Song C (feat. Guest) (Official Audio)", "Band - Topic", time_="2024-03-01T10:10:00Z"),
    ]
    assert [p.title for p in _parse(tmp_path, rows).plays] == ["Song A (Live)", "Song B (Acoustic)", "Song C (feat. Guest)"]


def test_localized_prefix_known(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("Canción Uno", "Artista - Topic", prefix="Has visto "))
    assert (play.artist, play.title) == ("Artista", "Canción Uno")


def test_localized_prefix_detected_from_file(tmp_path: Path) -> None:
    titles = ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]
    rows = [
        _entry(titles[i % 5], "Band - Topic", prefix="Zzz qqq ", time_=f"2024-03-01T10:{i:02d}:00Z") for i in range(10)
    ]
    plays = _parse(tmp_path, rows).plays
    assert {p.title for p in plays} == set(titles)


def test_affix_detection_needs_a_shared_wording() -> None:
    assert ytmusic_history._affix_strippers(["Alpha", "Bravo", "Charlie", "Delta"]) == ("", "")
    assert ytmusic_history._affix_strippers(["Watched A", "Watched B"]) == ("Watched ", "")


def test_german_suffix_stripped(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("Lied Eins", "Kuenstler - Topic", prefix="", suffix=" angesehen"))
    assert (play.artist, play.title) == ("Kuenstler", "Lied Eins")


def test_video_id_and_start_time(tmp_path: Path) -> None:
    play = _one(tmp_path, _entry("Song", "Band - Topic", vid="dQw4w9WgXcQ", time_="2024-03-01T18:22:05.123Z"))
    assert play.video_id == "dQw4w9WgXcQ"
    assert play.played_at == datetime(2024, 3, 1, 18, 22, 5, 123000, tzinfo=timezone.utc)
    row = _entry("Song", "Band - Topic")
    row["titleUrl"] = "https://music.youtube.com/playlist"
    assert _one(tmp_path, row).video_id is None


def test_duplicate_rows_in_file_kept_once(tmp_path: Path) -> None:
    row = _entry("Song", "Band - Topic")
    parsed = _parse(tmp_path, [row, dict(row)])
    assert len(parsed.plays) == 1 and parsed.skipped_other == 1


def test_is_takeout_history_rejects_spotify_shapes() -> None:
    assert ytmusic_history.is_takeout_history([_entry("S", "B - Topic")])
    assert not ytmusic_history.is_takeout_history([{"ts": "x", "titleUrl": "u", "time": "t"}])
    assert not ytmusic_history.is_takeout_history([{"endTime": "x", "artistName": "a"}])
    assert not ytmusic_history.is_takeout_history([])


def test_html_export_refused_with_help(tmp_path: Path) -> None:
    with pytest.raises(spotify_history.HistoryImportError, match="choose JSON"):
        spotify_history.parse_history_file(_write(tmp_path, "watch-history.html", b"\xef\xbb\xbf  <html><body></body></html>"))
    zpath = _write(tmp_path, "takeout.zip", _zip_bytes({"Takeout/YouTube and YouTube Music/history/watch-history.html": "<html></html>"}))
    with pytest.raises(spotify_history.HistoryImportError, match="choose JSON"):
        spotify_history.parse_history_file(zpath)


def test_zip_with_watch_history_json(tmp_path: Path) -> None:
    rows = [_entry("Song", "Band - Topic")]
    zpath = _write(tmp_path, "takeout.zip", _zip_bytes({
        "Takeout/YouTube and YouTube Music/history/Watch-History.json": rows,
        "Takeout/YouTube and YouTube Music/history/search-history.json": [{"x": 1}],
    }))
    parsed = spotify_history.parse_history_file(zpath)
    assert [(p.artist, p.title) for p in parsed.plays] == [("Band", "Song")]


def test_not_a_history_file_message(tmp_path: Path) -> None:
    with pytest.raises(spotify_history.HistoryImportError, match="Spotify or YouTube Music"):
        spotify_history.parse_history_file(_write(tmp_path, "x.json", b'{"a": 1}'))


# ----------------------------------------------------------------------------------------------------------
# Storage
# ----------------------------------------------------------------------------------------------------------


def test_stored_with_ytmusic_source_and_null_duration(db: Database, uid: str, tmp_path: Path) -> None:
    parsed = _parse(tmp_path, [_entry("Song", "Band - Topic")])
    assert spotify_history.store_plays(db, uid, parsed.plays) == (1, 0)
    assert spotify_history.store_plays(db, uid, parsed.plays) == (0, 1)
    with db._lock:
        row = db.conn.execute(
            "SELECT source, duration_ms, lastfm_status, listenbrainz_status FROM user_listens WHERE user_id = ?", (uid,)
        ).fetchone()
    assert tuple(row) == ("ytmusic_import", None, "skipped", "skipped")


def test_spotify_plays_still_store_their_length(db: Database, uid: str) -> None:
    play = spotify_history.Play("A", "T", None, datetime(2024, 1, 1, tzinfo=timezone.utc), 200000)
    spotify_history.store_plays(db, uid, [play])
    with db._lock:
        row = db.conn.execute("SELECT source, duration_ms FROM user_listens WHERE user_id = ?", (uid,)).fetchone()
    assert tuple(row) == ("spotify_import", 200000)


# ----------------------------------------------------------------------------------------------------------
# Batch jobs and ListenBrainz
# ----------------------------------------------------------------------------------------------------------


def _row(n: int = 0, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"a": "Alpha", "t": f"Song {n}", "p": f"2024-03-01T12:{n % 60:02d}:00+00:00"}
    base.update(over)
    return base


def test_batch_job_ytmusic_accepts_missing_ms(db: Database, uid: str) -> None:
    job = spotify_history.start_job(uid, batch=True, service="ytmusic")
    assert job
    result = spotify_history.add_batch(
        db, job, uid, [_row(0), _row(1, ms=0), _row(2, ms=None), _row(3, ms=True), _row(4, ms=-1), _row(5, v="abc_-1")]
    )
    assert result == {"accepted": 4, "duplicates": 0, "rejected": 2}
    with db._lock:
        sources = {r[0] for r in db.conn.execute("SELECT source FROM user_listens WHERE user_id = ?", (uid,))}
    assert sources == {"ytmusic_import"}


def test_batch_job_spotify_still_needs_real_ms(db: Database, uid: str) -> None:
    job = spotify_history.start_job(uid, batch=True)
    assert job
    result = spotify_history.add_batch(db, job, uid, [_row(0), _row(1, ms=0), _row(2, ms=200000)])
    assert result == {"accepted": 1, "duplicates": 0, "rejected": 2}


def test_batch_video_id_validation() -> None:
    latest = datetime(2030, 1, 1, tzinfo=timezone.utc)
    ok = spotify_history._batch_row_to_play(_row(0, v="abc_-123"), latest, ytmusic_history.SOURCE)
    assert ok is not None and ok.video_id == "abc_-123"
    for bad in ("bad id!", "x" * 33, 5, ""):
        play = spotify_history._batch_row_to_play(_row(0, v=bad), latest, ytmusic_history.SOURCE)
        assert play is not None and play.video_id is None


def test_batch_job_unknown_service_refused(uid: str) -> None:
    with pytest.raises(spotify_history.BatchJobError) as err:
        spotify_history.start_job(uid, batch=True, service="napster")
    assert err.value.status == 422


def test_lb_payload_youtube_music_service_and_origin_url() -> None:
    when = datetime(2024, 3, 1, tzinfo=timezone.utc)
    plays = [
        spotify_history.Play("A", "T", None, when, 0, source=ytmusic_history.SOURCE, video_id="vid1"),
        spotify_history.Play("A", "U", None, when, 0, source=ytmusic_history.SOURCE),
        spotify_history.Play("A", "V", None, when, 200000, "sp1"),
    ]
    info = [e["track_metadata"]["additional_info"] for e in spotify_history._lb_payload(plays)]
    assert info[0] == {"submission_client": "TrackSeerr", "music_service": "music.youtube.com",
                       "origin_url": "https://music.youtube.com/watch?v=vid1"}
    assert info[1] == {"submission_client": "TrackSeerr", "music_service": "music.youtube.com"}
    assert info[2]["music_service"] == "spotify.com" and info[2]["spotify_id"].endswith("/sp1")


def test_finish_push_reads_ytmusic_rows(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "get_scrobble_config", lambda user_id: {"listenbrainz_token": LB_TOKEN})
    spotify_history.store_plays(db, uid, [spotify_history.Play("Old", "Old Song", None, datetime(2023, 1, 1, tzinfo=timezone.utc), 200000)])
    sent: list[tuple[str, list[dict[str, Any]]]] = []

    class FakeClient:
        def submit_import(self, token: str, payload: list[dict[str, Any]]) -> tuple[None, None]:
            sent.append((token, payload))
            return None, None

    job_id = spotify_history.start_job(uid, batch=True, send_to_listenbrainz=True, service="ytmusic")
    assert job_id
    assert spotify_history.add_batch(db, job_id, uid, [_row(0), _row(1)])["accepted"] == 2
    spotify_history.finish_batch(db, job_id, uid, client=FakeClient())  # type: ignore[arg-type]
    progress = None
    for _ in range(100):
        progress = spotify_history.get_job(job_id, uid)
        if progress and progress["status"] == "completed":
            break
        time.sleep(0.05)
    assert progress and progress["status"] == "completed"
    assert progress["sent_to_listenbrainz"] == 2
    assert len(sent) == 1 and sent[0][0] == LB_TOKEN
    assert {e["track_metadata"]["artist_name"] for e in sent[0][1]} == {"Alpha"}
    assert {e["track_metadata"]["additional_info"]["music_service"] for e in sent[0][1]} == {"music.youtube.com"}


def test_raw_upload_job_imports_takeout(db: Database, uid: str, tmp_path: Path) -> None:
    path = _write(tmp_path, "watch-history.json", json.dumps([_entry("Song", "Band - Topic")]).encode())
    job = spotify_history.start_job(uid)
    assert job
    spotify_history.run_import(db, job, uid, path, False)
    progress = spotify_history.get_job(job, uid)
    assert progress and progress["status"] == "completed" and progress["imported"] == 1


# ----------------------------------------------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def client_env(tmp_path: Path, db: Database):
    config = Config(plex_url="http://plex", plex_token="tok", data_dir=str(tmp_path))
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    return TestClient(app), config


def _auth(db: Database, config: Config, user: dict[str, Any]) -> dict[str, str]:
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(user_id=user["id"], username=user["username"], is_admin=user["is_admin"], secret_key=secret)
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def test_route_job_service_ytmusic_and_invalid(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)
    assert client.post(JOBS, headers=headers, json={"service": "napster"}).status_code == 422
    resp = client.post(JOBS, headers=headers, json={"service": "ytmusic", "total_plays": 2})
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    plays = client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(0), _row(1)]})
    assert plays.status_code == 200 and plays.json()["accepted"] == 2
    assert client.post(f"{JOBS}/{job_id}/finish", headers=headers).json()["status"] == "completed"


def test_route_job_defaults_to_spotify(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)
    job_id = client.post(JOBS, headers=headers, json={}).json()["job_id"]
    plays = client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(0)]})
    assert plays.json() == {"accepted": 0, "duplicates": 0, "rejected": 1}
