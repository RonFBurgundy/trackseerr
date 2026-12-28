"""Spotify listening-history import: parsing, storage, discovery refresh, ListenBrainz push and the routes."""

from __future__ import annotations

import io
import json
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from trackseerr import for_me, spotify_history
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.scrobbler import ListenBrainzClient, ListenBrainzError
from trackseerr.config import Config
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.storage import Database

LB_TOKEN = "USERLBTOKEN-123"

ACCOUNT_ROWS = [
    {"endTime": "2024-03-01 12:10", "artistName": "Alpha", "trackName": "Song One", "msPlayed": 200000},
    {"endTime": "2024-03-01 12:12", "artistName": "Alpha", "trackName": "Skipped", "msPlayed": 12000},
    {"endTime": "2024-03-01 12:20", "artistName": "", "trackName": "No Artist", "msPlayed": 200000},
]
EXTENDED_ROWS = [
    {
        "ts": "2024-03-02T10:00:00Z",
        "ms_played": 180000,
        "master_metadata_track_name": "Song Two",
        "master_metadata_album_artist_name": "Beta",
        "master_metadata_album_album_name": "Album B",
        "spotify_track_uri": "spotify:track:6rqhFgbbKwnb9MLmUQDhG6",
    },
    {  # podcast episode
        "ts": "2024-03-02T11:00:00Z",
        "ms_played": 900000,
        "master_metadata_track_name": None,
        "master_metadata_album_artist_name": None,
        "episode_name": "Some Episode",
    },
    {
        "ts": "2024-03-02T11:05:00Z",
        "ms_played": 29999,
        "master_metadata_track_name": "Too Short",
        "master_metadata_album_artist_name": "Beta",
    },
]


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
    database = Database(str(tmp_path / "sh.db"))
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def uid(db: Database) -> str:
    return db.upsert_user("u1", "alice", "a@x.test", is_admin=False)["id"]


# ----------------------------------------------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------------------------------------------


def test_parse_account_data_format(tmp_path: Path) -> None:
    parsed = spotify_history.parse_history_file(_write(tmp_path, "StreamingHistory_music_0.json", json.dumps(ACCOUNT_ROWS).encode()))
    assert [(p.artist, p.title) for p in parsed.plays] == [("Alpha", "Song One")]
    assert parsed.skipped_short == 1
    assert parsed.skipped_other == 1
    # endTime is when the play ended; it is stored as when it began.
    assert parsed.plays[0].played_at == datetime(2024, 3, 1, 12, 10, tzinfo=timezone.utc) - timedelta(milliseconds=200000)


def test_parse_extended_format_skips_podcasts_and_short_plays(tmp_path: Path) -> None:
    parsed = spotify_history.parse_history_file(_write(tmp_path, "Streaming_History_Audio_2024.json", json.dumps(EXTENDED_ROWS).encode()))
    assert [(p.artist, p.title, p.album) for p in parsed.plays] == [("Beta", "Song Two", "Album B")]
    assert parsed.plays[0].spotify_id == "6rqhFgbbKwnb9MLmUQDhG6"
    assert parsed.skipped_short == 1
    assert parsed.skipped_other == 1  # the podcast row


def test_zip_reads_only_history_members(tmp_path: Path) -> None:
    data = _zip_bytes(
        {
            "Spotify Account Data/StreamingHistory_music_0.json": ACCOUNT_ROWS,
            "Spotify Extended Streaming History/Streaming_History_Audio_2024_0.json": EXTENDED_ROWS,
            "Spotify Extended Streaming History/Streaming_History_Video_2024.json": [{"ts": "2024-01-01T00:00:00Z", "ms_played": 99999, "master_metadata_track_name": "Vid", "master_metadata_album_artist_name": "V"}],
            "Spotify Account Data/Playlist1.json": {"playlists": []},
            "Spotify Account Data/Userdata.json": {"username": "x"},
        }
    )
    parsed = spotify_history.parse_history_file(_write(tmp_path, "my_spotify_data.zip", data))
    assert sorted(p.title for p in parsed.plays) == ["Song One", "Song Two"]


def test_zip_without_history_is_refused(tmp_path: Path) -> None:
    with pytest.raises(spotify_history.HistoryImportError, match="No streaming history"):
        spotify_history.parse_history_file(_write(tmp_path, "a.zip", _zip_bytes({"Userdata.json": {}})))


def test_zip_member_count_limit(tmp_path: Path) -> None:
    members = {f"StreamingHistory_music_{i}.json": [] for i in range(spotify_history.MAX_ZIP_MEMBERS + 1)}
    with pytest.raises(spotify_history.HistoryImportError, match="members"):
        spotify_history.parse_history_file(_write(tmp_path, "many.zip", _zip_bytes(members)))


def test_zip_uncompressed_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spotify_history, "MAX_ZIP_UNCOMPRESSED_BYTES", 100)
    data = _zip_bytes({"StreamingHistory_music_0.json": ACCOUNT_ROWS})
    with pytest.raises(spotify_history.HistoryImportError, match="uncompressed"):
        spotify_history.parse_history_file(_write(tmp_path, "big.zip", data))


def test_zip_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spotify_history, "MAX_ZIP_BYTES", 50)
    data = _zip_bytes({"StreamingHistory_music_0.json": ACCOUNT_ROWS})
    with pytest.raises(spotify_history.HistoryImportError, match="larger"):
        spotify_history.parse_history_file(_write(tmp_path, "big.zip", data))


def test_zip_compression_ratio_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spotify_history, "ARCHIVE_RATIO_MIN_COMPRESSED", 0)
    monkeypatch.setattr(spotify_history, "MAX_ARCHIVE_RATIO", 2)
    data = _zip_bytes({"StreamingHistory_music_0.json": "[" + " " * 5000 + "]"})
    with pytest.raises(spotify_history.HistoryImportError, match="ratio"):
        spotify_history.parse_history_file(_write(tmp_path, "bomb.zip", data))


@pytest.mark.parametrize("payload", [b"not json", b'{"a": 1}'])
def test_garbage_is_refused(tmp_path: Path, payload: bytes) -> None:
    with pytest.raises(spotify_history.HistoryImportError):
        spotify_history.parse_history_file(_write(tmp_path, "x.json", payload))


# ----------------------------------------------------------------------------------------------------------
# Storage, dedupe, forwarder safety, cache invalidation
# ----------------------------------------------------------------------------------------------------------


def _plays(tmp_path: Path):
    return spotify_history.parse_history_file(_write(tmp_path, "h.json", json.dumps(ACCOUNT_ROWS + EXTENDED_ROWS).encode())).plays


def test_reupload_does_not_double_count(db: Database, uid: str, tmp_path: Path) -> None:
    plays = _plays(tmp_path)
    assert spotify_history.store_plays(db, uid, plays) == (2, 0)
    assert spotify_history.store_plays(db, uid, plays) == (0, 2)
    rows = db.list_listens(uid, limit=10)
    assert len(rows) == 2
    assert {r["source"] for r in rows} == {"spotify_import"}


def test_imported_rows_are_never_forwarded(db: Database, uid: str, tmp_path: Path) -> None:
    db.upsert_scrobble_config(uid, listenbrainz_token=LB_TOKEN, lastfm_session_key="sk")
    spotify_history.store_plays(db, uid, _plays(tmp_path))
    rows = db.list_listens(uid, limit=10)
    assert {(r["lastfm_status"], r["listenbrainz_status"]) for r in rows} == {("skipped", "skipped")}
    assert db.list_pending_forwards(max_age_days=100000) == []


def test_same_play_for_another_user_is_kept(db: Database, uid: str, tmp_path: Path) -> None:
    other = db.upsert_user("u2", "bob", "b@x.test", is_admin=False)["id"]
    plays = _plays(tmp_path)
    spotify_history.store_plays(db, uid, plays)
    assert spotify_history.store_plays(db, other, plays) == (2, 0)


def test_invalidate_drops_snapshot_and_taste_map_for_that_user_only(db: Database, uid: str) -> None:
    other = db.upsert_user("u2", "bob", "b@x.test", is_admin=False)["id"]
    store = MbMetadataStore(db)
    for u in (uid, other):
        for_me.save_snapshot(db, u, [{"key": "r"}])
        store.put(f"taste_map:v4:{u}:365d:abc", "taste_map", {"ok": 1}, 3600)
    spotify_history.invalidate_user_discovery(db, uid)
    assert for_me.load_snapshot(db, uid) is None
    assert store.get(f"taste_map:v4:{uid}:365d:abc") == (False, None)
    assert for_me.load_snapshot(db, other) is not None
    assert store.get(f"taste_map:v4:{other}:365d:abc")[0] is True


# ----------------------------------------------------------------------------------------------------------
# ListenBrainz push
# ----------------------------------------------------------------------------------------------------------


class FakeLB:
    """Stands in for ListenBrainzClient.submit_import; records (token, listen_type, size) per call."""

    def __init__(self, script: list[Any] | None = None) -> None:
        self.script = list(script or [])
        self.calls: list[tuple[str, int, list[dict[str, Any]]]] = []

    def submit_import(self, token: str, payload: list[dict[str, Any]]):
        self.calls.append((token, len(payload), payload))
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return (50, 1)


def _many(n: int) -> list[spotify_history.Play]:
    return [
        spotify_history.Play("Alpha", f"T{i}", "Alb", datetime.fromtimestamp(1_700_000_000 + i, timezone.utc), 200000, "abc123")
        for i in range(n)
    ]


def test_push_batches_of_500_with_user_token(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeLB()
    progress: list[int] = []
    sent = spotify_history.push_to_listenbrainz(fake, LB_TOKEN, _many(1201), progress.append, sleep=lambda s: None)  # type: ignore[arg-type]
    assert sent == 1201
    assert [c[1] for c in fake.calls] == [500, 500, 201]
    assert {c[0] for c in fake.calls} == {LB_TOKEN}
    assert progress == [500, 1000, 1201]
    entry = fake.calls[0][2][0]
    assert entry["listened_at"] == 1_700_000_000
    assert entry["track_metadata"]["additional_info"] == {
        "submission_client": "TrackSeerr",
        "music_service": "spotify.com",
        "spotify_id": "https://open.spotify.com/track/abc123",
    }


def test_push_waits_on_rate_limit_headers_and_429() -> None:
    sleeps: list[float] = []
    fake = FakeLB([(0, 7), ListenBrainzError(429, "slow down"), (10, 1)])
    sent = spotify_history.push_to_listenbrainz(fake, LB_TOKEN, _many(1000), lambda n: None, sleep=sleeps.append)  # type: ignore[arg-type]
    assert sent == 1000
    assert sleeps[0] == 7  # remaining = 0 -> wait the reset seconds
    assert len(sleeps) == 2 and sleeps[1] > 0  # 429 backoff
    assert len(fake.calls) == 3  # the 429 batch was retried, not skipped


def test_push_gives_up_after_repeated_429_keeping_progress() -> None:
    fake = FakeLB([(10, 1)] + [ListenBrainzError(429, "no")] * 10)
    progress: list[int] = []
    with pytest.raises(ListenBrainzError):
        spotify_history.push_to_listenbrainz(fake, LB_TOKEN, _many(600), progress.append, sleep=lambda s: None)  # type: ignore[arg-type]
    assert progress == [500]


def test_submit_import_uses_import_type_and_reads_headers() -> None:
    class Resp:
        status_code = 200
        headers = {"X-RateLimit-Remaining": "3", "X-RateLimit-Reset": "9"}

    class Sess:
        def __init__(self) -> None:
            self.kwargs: dict[str, Any] = {}

        def request(self, method: str, url: str, **kwargs: Any):
            self.kwargs = {"method": method, "url": url, **kwargs}
            return Resp()

    sess = Sess()
    out = ListenBrainzClient(session=sess).submit_import(LB_TOKEN, [{"listened_at": 1}])  # type: ignore[arg-type]
    assert out == (3, 9)
    assert sess.kwargs["json"]["listen_type"] == "import"
    assert sess.kwargs["headers"]["Authorization"] == f"Token {LB_TOKEN}"
    assert sess.kwargs["url"].endswith("/1/submit-listens")


# ----------------------------------------------------------------------------------------------------------
# Job runner
# ----------------------------------------------------------------------------------------------------------


def _run(db: Database, uid: str, path: Path, send: bool, client: Any = None) -> dict[str, Any]:
    job = spotify_history.start_job(uid)
    assert job
    spotify_history.run_import(db, job, uid, path, send, client)
    progress = spotify_history.get_job(job, uid)
    assert progress is not None
    return progress


def test_job_import_without_push_ignores_the_flag_gracefully(db: Database, uid: str, tmp_path: Path) -> None:
    path = _write(tmp_path, "h.json", json.dumps(ACCOUNT_ROWS + EXTENDED_ROWS).encode())
    fake = FakeLB()
    progress = _run(db, uid, path, False, fake)
    assert progress["status"] == "completed"
    assert (progress["parsed"], progress["imported"], progress["duplicates"], progress["skipped_short"]) == (2, 2, 0, 2)
    assert fake.calls == []
    assert not path.exists()


def test_job_push_skipped_without_user_token(db: Database, uid: str, tmp_path: Path) -> None:
    path = _write(tmp_path, "h.json", json.dumps(EXTENDED_ROWS).encode())
    fake = FakeLB()
    progress = _run(db, uid, path, True, fake)
    assert fake.calls == []
    assert progress["sent_to_listenbrainz"] == 0
    assert "no ListenBrainz token" in progress["message"]


def test_job_push_uses_the_users_token(db: Database, uid: str, tmp_path: Path) -> None:
    db.upsert_scrobble_config(uid, listenbrainz_token=LB_TOKEN)
    path = _write(tmp_path, "h.json", json.dumps(EXTENDED_ROWS).encode())
    fake = FakeLB()
    progress = _run(db, uid, path, True, fake)
    assert [c[0] for c in fake.calls] == [LB_TOKEN]
    assert progress["sent_to_listenbrainz"] == 1
    assert progress["status"] == "completed"


def test_job_fails_cleanly_on_bad_file(db: Database, uid: str, tmp_path: Path) -> None:
    progress = _run(db, uid, _write(tmp_path, "x.json", b"nope"), False)
    assert progress["status"] == "failed"
    assert "JSON" in progress["message"]


def test_job_ids_are_private_and_one_running_per_user(db: Database, uid: str) -> None:
    job = spotify_history.start_job(uid)
    assert job
    assert spotify_history.start_job(uid) is None
    assert spotify_history.get_job(job, "someone-else") is None
    spotify_history.abandon_job(job)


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


def _wait(client: TestClient, headers: dict[str, str], job_id: str) -> dict[str, Any]:
    for _ in range(100):
        body = client.get(f"/api/account/spotify-history/{job_id}", headers=headers).json()
        if body["status"] != "running":
            return body
        time.sleep(0.05)
    raise AssertionError("import job did not finish")


def test_route_imports_and_reports_progress(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)
    resp = client.post("/api/account/spotify-history", headers=headers, content=json.dumps(ACCOUNT_ROWS + EXTENDED_ROWS).encode())
    assert resp.status_code == 202
    done = _wait(client, headers, resp.json()["job_id"])
    assert done["status"] == "completed" and done["imported"] == 2
    assert len(db.list_listens(alice["id"], limit=10)) == 2


def test_route_job_belongs_to_the_caller(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    bob = db.upsert_user("u2", "bob", "b@x.test", is_admin=False)
    resp = client.post("/api/account/spotify-history", headers=_auth(db, config, alice), content=json.dumps(EXTENDED_ROWS).encode())
    job_id = resp.json()["job_id"]
    assert client.get(f"/api/account/spotify-history/{job_id}", headers=_auth(db, config, bob)).status_code == 404
    _wait(client, _auth(db, config, alice), job_id)
    assert db.list_listens(bob["id"], limit=10) == []


def test_route_requires_a_signed_in_user(client_env) -> None:
    client, _ = client_env
    assert client.post("/api/account/spotify-history", content=b"[]").status_code in (401, 403)
    assert client.get("/api/account/spotify-history/abc").status_code in (401, 403)


def test_route_refused_in_read_only(db: Database, client_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    monkeypatch.setenv("READ_ONLY", "1")
    resp = client.post("/api/account/spotify-history", headers=_auth(db, config, alice), content=b"[]")
    assert resp.status_code == 403
    assert db.list_listens(alice["id"], limit=10) == []


def test_route_rejects_empty_and_oversize(db: Database, client_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)
    assert client.post("/api/account/spotify-history", headers=headers, content=b"").status_code == 400
    monkeypatch.setattr(spotify_history, "MAX_ZIP_BYTES", 10)
    assert client.post("/api/account/spotify-history", headers=headers, content=b"x" * 50).status_code == 413
    # a failed upload leaves no running job behind
    assert spotify_history.start_job(alice["id"])


# ----------------------------------------------------------------------------------------------------------
# Audit fixes: lockouts, memory
# ----------------------------------------------------------------------------------------------------------


def test_client_disconnect_does_not_lock_user(db: Database, client_env, monkeypatch: pytest.MonkeyPatch) -> None:
    from starlette.requests import ClientDisconnect, Request

    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)

    async def boom(self: Request):
        yield b"abc"
        raise ClientDisconnect()

    monkeypatch.setattr(Request, "stream", boom)
    try:
        client.post("/api/account/spotify-history", headers=headers, content=b"abc")
    except ClientDisconnect:
        pass
    monkeypatch.undo()
    assert not list(Path(config.data_dir).glob("spotify-history-*.upload"))
    job = spotify_history.start_job(alice["id"])
    assert job
    spotify_history.abandon_job(job)


def test_unexpected_error_marks_job_failed(db: Database, uid: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(path: Path):
        raise RuntimeError("surprise")

    monkeypatch.setattr(spotify_history, "parse_history_file", boom)
    path = tmp_path / "x.json"
    path.write_bytes(b"[]")
    progress = _run(db, uid, path, False)
    assert progress["status"] == "failed"
    assert progress["message"] == "Import failed"
    assert not path.exists()


def test_deeply_nested_json_rejected(tmp_path: Path) -> None:
    path = tmp_path / "deep.json"
    path.write_bytes(b"[" * 200000 + b"]" * 200000)
    with pytest.raises(spotify_history.HistoryImportError):
        spotify_history.parse_history_file(path)


def test_stale_job_does_not_block(uid: str) -> None:
    job = spotify_history.start_job(uid)
    assert job
    with spotify_history._JOBS_LOCK:
        spotify_history._JOBS[job]["started"] -= spotify_history.JOB_STALE_SECONDS + 5
    new = spotify_history.start_job(uid)
    assert new and new != job
    assert spotify_history.get_job(job, uid)["status"] == "failed"
    spotify_history.abandon_job(new)
    spotify_history.abandon_job(job)


def test_only_one_import_parses_at_a_time(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    active = 0
    peak = 0
    lock = threading.Lock()

    def slow_parse(path: Path):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.15)
        with lock:
            active -= 1
        return spotify_history.ParsedHistory()

    monkeypatch.setattr(spotify_history, "parse_history_file", slow_parse)
    threads = []
    for n in range(3):
        user = f"user-{n}"
        job = spotify_history.start_job(user)
        path = tmp_path / f"{n}.json"
        path.write_bytes(b"[]")
        threads.append(threading.Thread(target=spotify_history.run_import, args=(db, job, user, path, False)))
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert peak == 1


# ----------------------------------------------------------------------------------------------------------
# Plays parsed on the device and sent in batches
# ----------------------------------------------------------------------------------------------------------

JOBS = "/api/account/spotify-history/jobs"


def _row(n: int = 0, **over: Any) -> dict[str, Any]:
    base = {"a": "Alpha", "t": f"Song {n}", "l": "Album", "p": f"2024-03-01T12:{n % 60:02d}:00+00:00", "ms": 200000}
    base.update(over)
    return base


def _start(client: TestClient, headers: dict[str, str], **body: Any) -> str:
    resp = client.post(JOBS, headers=headers, json={"send_to_listenbrainz": False, "total_plays": 3, **body})
    assert resp.status_code == 202, resp.text
    return resp.json()["job_id"]


def test_job_batch_finish_flow(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)
    job_id = _start(client, headers)
    r1 = client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(0), _row(1)]})
    assert r1.status_code == 200 and r1.json() == {"accepted": 2, "duplicates": 0, "rejected": 0}
    r2 = client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(2)]})
    assert r2.json()["accepted"] == 1
    mid = client.get(f"/api/account/spotify-history/{job_id}", headers=headers).json()
    assert mid["status"] == "running" and mid["imported"] == 3 and mid["total_plays"] == 3
    done = client.post(f"{JOBS}/{job_id}/finish", headers=headers)
    assert done.status_code == 200 and done.json()["status"] == "completed"
    listens = db.list_listens(alice["id"], limit=10)
    assert len(listens) == 3
    assert {row["source"] for row in listens} == {"spotify_import"}
    assert client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(5)]}).status_code == 409


def test_batch_validation_rejects_bad_rows(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)
    job_id = _start(client, headers)
    future = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    bad = [
        _row(1, a=""),
        _row(2, t="x" * 501),
        _row(3, p="not a date"),
        _row(4, p="2005-12-31T00:00:00+00:00"),
        _row(5, p=future),
        _row(6, ms=29999),
        _row(7, ms=86_400_001),
        _row(8, ms=None),
    ]
    resp = client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(0)] + bad})
    assert resp.json() == {"accepted": 1, "duplicates": 0, "rejected": len(bad)}
    assert len(db.list_listens(alice["id"], limit=20)) == 1


def test_batch_over_limit_413(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)
    job_id = _start(client, headers)
    rows = [_row(i) for i in range(spotify_history.MAX_BATCH_PLAYS + 1)]
    # the schema stops an oversize list at the door; the service guards the same limit for direct callers
    assert client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": rows}).status_code == 422
    with pytest.raises(spotify_history.BatchJobError) as err:
        spotify_history.add_batch(db, job_id, alice["id"], rows)
    assert err.value.status == 413
    assert db.list_listens(alice["id"], limit=10) == []


def test_batch_other_users_job_404(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    bob = db.upsert_user("u2", "bob", "b@x.test", is_admin=False)
    job_id = _start(client, _auth(db, config, alice))
    other = _auth(db, config, bob)
    assert client.post(f"{JOBS}/{job_id}/plays", headers=other, json={"plays": [_row(0)]}).status_code == 404
    assert client.post(f"{JOBS}/{job_id}/finish", headers=other).status_code == 404
    assert db.list_listens(bob["id"], limit=10) == []


def test_finish_invalidates_and_starts_push(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "get_scrobble_config", lambda user_id: {"listenbrainz_token": LB_TOKEN})
    invalidated: list[str] = []
    monkeypatch.setattr(spotify_history, "invalidate_user_discovery", lambda _db, user: invalidated.append(user))
    sent: list[Any] = []

    class FakeClient:
        def submit_import(self, token: str, payload: list[dict[str, Any]]) -> tuple[None, None]:
            sent.append((token, payload))
            return None, None

    job_id = spotify_history.start_job(uid, batch=True, send_to_listenbrainz=True, total_plays=2)
    assert job_id
    assert spotify_history.add_batch(db, job_id, uid, [_row(0), _row(1)])["accepted"] == 2
    # a second batch repeating row 0 must not be pushed twice
    assert spotify_history.add_batch(db, job_id, uid, [_row(0)])["duplicates"] == 1
    spotify_history.finish_batch(db, job_id, uid, client=FakeClient())  # type: ignore[arg-type]
    for _ in range(100):
        progress = spotify_history.get_job(job_id, uid)
        if progress and progress["status"] == "completed":
            break
        time.sleep(0.05)
    assert progress and progress["status"] == "completed"
    assert invalidated == [uid]
    assert progress["sent_to_listenbrainz"] == 2
    assert sent and sent[0][0] == LB_TOKEN and len(sent[0][1]) == 2


def test_batches_dedupe_across_batches(db: Database, client_env) -> None:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    headers = _auth(db, config, alice)
    job_id = _start(client, headers)
    client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(0), _row(1)]})
    resp = client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(1), _row(2)]})
    assert resp.json() == {"accepted": 1, "duplicates": 1, "rejected": 0}
    assert len(db.list_listens(alice["id"], limit=10)) == 3


# ----------------------------------------------------------------------------------------------------------
# Audit fixes: lockout, bad text, caps, retries, races, access
# ----------------------------------------------------------------------------------------------------------


def _alice(db: Database, client_env) -> tuple[TestClient, dict[str, Any], dict[str, str]]:
    client, config = client_env
    alice = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)
    return client, alice, _auth(db, config, alice)


def test_new_job_supersedes_abandoned_batch_job(db: Database, client_env) -> None:
    client, alice, headers = _alice(db, client_env)
    first = _start(client, headers)
    second = _start(client, headers)
    assert second != first
    old = client.get(f"/api/account/spotify-history/{first}", headers=headers).json()
    assert old["status"] == "failed" and old["message"] == "Replaced by a new import"
    assert client.post(f"{JOBS}/{second}/plays", headers=headers, json={"plays": [_row(0)]}).status_code == 200
    assert client.post(f"{JOBS}/{first}/plays", headers=headers, json={"plays": [_row(1)]}).status_code == 409


def test_raw_upload_job_is_not_superseded(db: Database, uid: str) -> None:
    raw = spotify_history.start_job(uid)
    assert raw
    assert spotify_history.start_job(uid, batch=True) is None
    assert spotify_history.get_job(raw, uid)["status"] == "running"  # type: ignore[index]


def test_closing_batch_job_is_not_superseded(db: Database, uid: str) -> None:
    job_id = spotify_history.start_job(uid, batch=True)
    assert job_id
    spotify_history._JOBS[job_id]["closing"] = True
    assert spotify_history.start_job(uid, batch=True) is None


def test_abort_route_owner_only(db: Database, client_env) -> None:
    client, alice, headers = _alice(db, client_env)
    _, config = client_env
    bob = db.upsert_user("u2", "bob", "b@x.test", is_admin=False)
    job_id = _start(client, headers)
    assert client.post(f"{JOBS}/{job_id}/abort", headers=_auth(db, config, bob)).status_code == 404
    assert client.get(f"/api/account/spotify-history/{job_id}", headers=headers).json()["status"] == "running"
    resp = client.post(f"{JOBS}/{job_id}/abort", headers=headers)
    assert resp.status_code == 200 and resp.json()["status"] == "failed"
    assert _start(client, headers)  # no longer blocked


def test_lone_surrogate_rejected_not_500(db: Database, client_env) -> None:
    client, alice, headers = _alice(db, client_env)
    job_id = _start(client, headers)
    body = (
        '{"plays": [' + json.dumps(_row(0)) + ', {"a": "A", "t": "bad\\ud800", '
        '"p": "2024-03-01T12:00:00+00:00", "ms": 200000}]}'
    )
    resp = client.post(
        f"{JOBS}/{job_id}/plays", headers={**headers, "Content-Type": "application/json"}, content=body.encode()
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"accepted": 1, "duplicates": 0, "rejected": 1}
    assert spotify_history._batch_row_to_play(_row(2, a="x\ud800"), datetime.now(timezone.utc) + timedelta(days=1)) is None


def test_store_plays_rolls_back_on_error(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    good = spotify_history.Play("A", "One", None, datetime(2024, 3, 1, tzinfo=timezone.utc), 200000)
    bad = spotify_history.Play("A", "Two\ud800", None, datetime(2024, 3, 2, tzinfo=timezone.utc), 200000)
    with pytest.raises(UnicodeEncodeError):
        spotify_history.store_plays(db, uid, [good, bad])
    assert db.list_listens(uid, limit=10) == []
    assert db.conn.in_transaction is False
    assert spotify_history.store_plays(db, uid, [good]) == (1, 0)


def test_wrong_types_rejected_per_row(db: Database, client_env) -> None:
    client, alice, headers = _alice(db, client_env)
    job_id = _start(client, headers)
    rows = [_row(0), {"a": 5, "t": "x", "p": "2024-03-01T12:00:00+00:00", "ms": 200000}, _row(1, ms="200000"), "junk", _row(2, l=7)]
    resp = client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": rows})
    assert resp.status_code == 200, resp.text
    assert resp.json()["rejected"] == 3 and resp.json()["accepted"] == 2


def test_job_play_cap(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spotify_history, "MAX_JOB_PLAYS", 3)
    job_id = spotify_history.start_job(uid, batch=True)
    assert job_id
    assert spotify_history.add_batch(db, job_id, uid, [_row(0), _row(1)])["accepted"] == 2
    with pytest.raises(spotify_history.BatchJobError) as err:
        spotify_history.add_batch(db, job_id, uid, [_row(2), _row(3)])
    assert err.value.status == 413 and "larger than TrackSeerr accepts" in err.value.message
    assert len(db.list_listens(uid, limit=10)) == 2


def test_job_call_cap(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spotify_history, "MAX_JOB_CALLS", 2)
    job_id = spotify_history.start_job(uid, batch=True)
    assert job_id
    spotify_history.add_batch(db, job_id, uid, [_row(0)])
    spotify_history.add_batch(db, job_id, uid, [_row(1)])
    with pytest.raises(spotify_history.BatchJobError) as err:
        spotify_history.add_batch(db, job_id, uid, [_row(2)])
    assert err.value.status == 413


def test_daily_job_limit(db: Database, client_env) -> None:
    client, alice, headers = _alice(db, client_env)
    for _ in range(spotify_history.MAX_JOBS_PER_DAY):
        _start(client, headers)
    resp = client.post(JOBS, headers=headers, json={"send_to_listenbrainz": False, "total_plays": 1})
    assert resp.status_code == 429
    spotify_history._BATCH_STARTS[alice["id"]] = [time.time() - 25 * 3600] * 3
    assert _start(client, headers)


def test_lb_push_reads_rows_from_db(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "get_scrobble_config", lambda user_id: {"listenbrainz_token": LB_TOKEN})
    monkeypatch.setattr(spotify_history, "LB_BATCH_SIZE", 2)
    sent: list[list[dict[str, Any]]] = []

    class FakeClient:
        def submit_import(self, token: str, payload: list[dict[str, Any]]) -> tuple[None, None]:
            sent.append(payload)
            return None, None

    job_id = spotify_history.start_job(uid, batch=True, send_to_listenbrainz=True)
    assert job_id
    spotify_history.add_batch(db, job_id, uid, [_row(i) for i in range(5)])
    assert "lb_plays" not in spotify_history._JOBS[job_id]
    spotify_history.finish_batch(db, job_id, uid, client=FakeClient())  # type: ignore[arg-type]
    for _ in range(100):
        progress = spotify_history.get_job(job_id, uid)
        if progress and progress["status"] == "completed":
            break
        time.sleep(0.05)
    assert progress and progress["sent_to_listenbrainz"] == 5
    assert [len(p) for p in sent] == [2, 2, 1]


def test_retried_batch_idempotent_and_pushed(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "get_scrobble_config", lambda user_id: {"listenbrainz_token": LB_TOKEN})
    sent: list[Any] = []

    class FakeClient:
        def submit_import(self, token: str, payload: list[dict[str, Any]]) -> tuple[None, None]:
            sent.extend(payload)
            return None, None

    job_id = spotify_history.start_job(uid, batch=True, send_to_listenbrainz=True)
    assert job_id
    first = spotify_history.add_batch(db, job_id, uid, [_row(0), _row(1)], batch_no=0)
    again = spotify_history.add_batch(db, job_id, uid, [_row(0), _row(1)], batch_no=0)
    assert first == again == {"accepted": 2, "duplicates": 0, "rejected": 0}
    assert spotify_history.get_job(job_id, uid)["imported"] == 2  # type: ignore[index]
    spotify_history.finish_batch(db, job_id, uid, client=FakeClient())  # type: ignore[arg-type]
    for _ in range(100):
        progress = spotify_history.get_job(job_id, uid)
        if progress and progress["status"] == "completed":
            break
        time.sleep(0.05)
    assert len(sent) == 2


def test_failed_first_attempt_then_retry_still_pushed(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first attempt stored the rows but its answer was lost; the retry sees duplicates yet they are pushed."""
    monkeypatch.setattr(db, "get_scrobble_config", lambda user_id: {"listenbrainz_token": LB_TOKEN})
    sent: list[Any] = []

    class FakeClient:
        def submit_import(self, token: str, payload: list[dict[str, Any]]) -> tuple[None, None]:
            sent.extend(payload)
            return None, None

    job_id = spotify_history.start_job(uid, batch=True, send_to_listenbrainz=True)
    assert job_id
    spotify_history.add_batch(db, job_id, uid, [_row(0)])  # no batch_no: client lost the answer
    assert spotify_history.add_batch(db, job_id, uid, [_row(0), _row(1)])["duplicates"] == 1
    spotify_history.finish_batch(db, job_id, uid, client=FakeClient())  # type: ignore[arg-type]
    for _ in range(100):
        progress = spotify_history.get_job(job_id, uid)
        if progress and progress["status"] == "completed":
            break
        time.sleep(0.05)
    assert len(sent) == 2


def test_batch_after_finish_409(db: Database, client_env) -> None:
    client, alice, headers = _alice(db, client_env)
    job_id = _start(client, headers)
    client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(0)]})
    assert client.post(f"{JOBS}/{job_id}/finish", headers=headers).status_code == 200
    assert client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(1)]}).status_code == 409


def test_double_finish_409(db: Database, client_env) -> None:
    client, alice, headers = _alice(db, client_env)
    job_id = _start(client, headers)
    assert client.post(f"{JOBS}/{job_id}/finish", headers=headers).status_code == 200
    assert client.post(f"{JOBS}/{job_id}/finish", headers=headers).status_code == 409


def test_closing_flag_blocks_batches_and_finish(db: Database, uid: str) -> None:
    job_id = spotify_history.start_job(uid, batch=True)
    assert job_id
    spotify_history._JOBS[job_id]["closing"] = True
    for call in (
        lambda: spotify_history.add_batch(db, job_id, uid, [_row(0)]),
        lambda: spotify_history.finish_batch(db, job_id, uid),
    ):
        with pytest.raises(spotify_history.BatchJobError) as err:
            call()
        assert err.value.status == 409


def test_finish_waits_for_inflight_batch_before_invalidating(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    real_store = spotify_history.store_plays

    def slow_store(*args: Any, **kwargs: Any) -> tuple[int, int]:
        time.sleep(0.3)
        result = real_store(*args, **kwargs)
        order.append("stored")
        return result

    monkeypatch.setattr(spotify_history, "store_plays", slow_store)
    monkeypatch.setattr(spotify_history, "invalidate_user_discovery", lambda _db, _u: order.append("invalidated"))
    job_id = spotify_history.start_job(uid, batch=True)
    assert job_id
    import threading

    t = threading.Thread(target=lambda: spotify_history.add_batch(db, job_id, uid, [_row(0)]))
    t.start()
    time.sleep(0.1)
    spotify_history.finish_batch(db, job_id, uid)
    t.join()
    assert order == ["stored", "invalidated"]


def test_unauthenticated_401(client_env) -> None:
    client, _ = client_env
    assert client.post(JOBS, json={"send_to_listenbrainz": False, "total_plays": 1}).status_code == 401
    assert client.post(f"{JOBS}/x/plays", json={"plays": []}).status_code == 401
    assert client.post(f"{JOBS}/x/finish").status_code == 401
    assert client.post(f"{JOBS}/x/abort").status_code == 401


def test_api_key_without_user_403(db: Database, client_env) -> None:
    client, config = client_env
    headers = {"X-Api-Key": db.get_api_key()}
    for resp in (
        client.post(JOBS, headers=headers, json={"send_to_listenbrainz": False, "total_plays": 1}),
        client.post(f"{JOBS}/x/plays", headers=headers, json={"plays": []}),
        client.post(f"{JOBS}/x/finish", headers=headers),
        client.post(f"{JOBS}/x/abort", headers=headers),
    ):
        assert resp.status_code == 403, resp.text


def test_read_only_403_batch_routes(db: Database, client_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, alice, headers = _alice(db, client_env)
    job_id = _start(client, headers)
    monkeypatch.setenv("READ_ONLY", "1")
    assert client.post(JOBS, headers=headers, json={"send_to_listenbrainz": False, "total_plays": 1}).status_code == 403
    assert client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": [_row(0)]}).status_code == 403
    assert client.post(f"{JOBS}/{job_id}/finish", headers=headers).status_code == 403
    assert client.post(f"{JOBS}/{job_id}/abort", headers=headers).status_code == 403
    assert db.list_listens(alice["id"], limit=10) == []


def test_finish_other_users_job_404(db: Database, client_env) -> None:
    client, alice, headers = _alice(db, client_env)
    _, config = client_env
    bob = db.upsert_user("u2", "bob", "b@x.test", is_admin=False)
    job_id = _start(client, headers)
    assert client.post(f"{JOBS}/{job_id}/finish", headers=_auth(db, config, bob)).status_code == 404
    assert client.get(f"/api/account/spotify-history/{job_id}", headers=headers).json()["status"] == "running"


def test_lb_push_uses_own_token_only(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    other = db.upsert_user("u2", "bob", "b@x.test", is_admin=False)["id"]
    tokens = {uid: LB_TOKEN, other: "BOBTOKEN"}
    monkeypatch.setattr(db, "get_scrobble_config", lambda user_id: {"listenbrainz_token": tokens[user_id]})
    seen: list[tuple[str, int]] = []

    class FakeClient:
        def submit_import(self, token: str, payload: list[dict[str, Any]]) -> tuple[None, None]:
            seen.append((token, len(payload)))
            return None, None

    job_a = spotify_history.start_job(uid, batch=True, send_to_listenbrainz=True)
    job_b = spotify_history.start_job(other, batch=True, send_to_listenbrainz=False)
    assert job_a and job_b
    spotify_history.add_batch(db, job_a, uid, [_row(0), _row(1)])
    spotify_history.add_batch(db, job_b, other, [_row(5), _row(6), _row(7)])
    spotify_history.finish_batch(db, job_a, uid, client=FakeClient())  # type: ignore[arg-type]
    spotify_history.finish_batch(db, job_b, other, client=FakeClient())  # type: ignore[arg-type]
    for _ in range(100):
        progress = spotify_history.get_job(job_a, uid)
        if progress and progress["status"] == "completed":
            break
        time.sleep(0.05)
    assert seen == [(LB_TOKEN, 2)]


def test_finding_1a_store_plays_dedups_case_and_ten_min_window(db: Database, uid: str) -> None:
    t0 = datetime(2025, 1, 10, 12, 0, 5, tzinfo=timezone.utc)
    db.insert_listen(uid, "Daft Punk", "One More Time", played_at=t0)
    plays = [
        spotify_history.Play("daft punk", "one more time", None, t0 - timedelta(seconds=25), 180_000),
        spotify_history.Play("Daft Punk", "One More Time", None, t0 + timedelta(minutes=15), 180_000),
    ]
    new_plays: list[spotify_history.Play] = []
    imported, duplicates = spotify_history.store_plays(db, uid, plays, new_plays=new_plays)
    assert (imported, duplicates) == (1, 1)
    assert len(new_plays) == 1
    assert new_plays[0].played_at == t0 + timedelta(minutes=15)


def test_store_plays_dedupe_finds_space_format_row(db: Database, uid: str) -> None:
    with db._lock:
        db.conn.execute(
            """
            INSERT INTO user_listens
                (user_id, artist, title, album, duration_ms, played_at, source,
                 lastfm_status, listenbrainz_status)
            VALUES (?, 'Daft Punk', 'One More Time', NULL, 180000, '2025-01-10 12:00:05+00:00',
                    'spotify_import', 'skipped', 'skipped')
            """,
            (uid,),
        )
        db.conn.commit()
    t1 = datetime(2025, 1, 10, 12, 3, 5, tzinfo=timezone.utc)
    play = spotify_history.Play("daft punk", "one more time", None, t1, 180_000)
    assert spotify_history.store_plays(db, uid, [play]) == (0, 1)


def test_store_plays_dedupe_query_uses_played_at_index(db: Database, uid: str) -> None:
    t0 = datetime(2025, 1, 10, 12, 0, 5, tzinfo=timezone.utc)
    played = t0.isoformat(timespec="seconds")
    lo = (t0 - timedelta(minutes=11)).isoformat(timespec="seconds")
    hi = (t0 + timedelta(minutes=11)).isoformat(timespec="seconds")
    rows = db.conn.execute(
        """
        EXPLAIN QUERY PLAN
        SELECT 1 FROM user_listens
        WHERE user_id = ?
          AND (played_at BETWEEN ? AND ? OR played_at BETWEEN ? AND ?)
          AND lower(artist) = lower(?) AND lower(title) = lower(?)
          AND ABS(julianday(played_at) - julianday(?)) * 1440.0 <= 10.0
        """,
        (uid, lo, hi, lo.replace("T", " "), hi.replace("T", " "), "Daft Punk", "One More Time", played),
    ).fetchall()
    plan = " ".join(str(r[-1]) for r in rows)
    assert "idx_user_listens_lookup" in plan


def test_finding_1b_run_import_pushes_only_new_plays(
    db: Database, uid: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db, "get_scrobble_config", lambda user_id: {"listenbrainz_token": LB_TOKEN})
    existing = datetime(2024, 3, 1, 12, 6, 40, tzinfo=timezone.utc)
    db.insert_listen(uid, "Alpha", "Song One", played_at=existing)
    rows = [
        {"endTime": "2024-03-01 12:10", "artistName": "alpha", "trackName": "song one", "msPlayed": 200000},
        {"endTime": "2024-03-01 13:10", "artistName": "Beta", "trackName": "Song Two", "msPlayed": 200000},
    ]
    path = _write(tmp_path, "StreamingHistory_music_0.json", json.dumps(rows).encode())
    sent: list[Any] = []

    class FakeClient:
        def submit_import(self, token: str, payload: list[dict[str, Any]]) -> tuple[None, None]:
            sent.extend(payload)
            return None, None

    job_id = spotify_history.start_job(uid, send_to_listenbrainz=True)
    assert job_id
    spotify_history.run_import(db, job_id, uid, path, True, client=FakeClient())  # type: ignore[arg-type]
    assert len(sent) == 1
    assert sent[0]["track_metadata"]["track_name"] == "Song Two"


def test_finding_4_raw_upload_row_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    future = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    rows = [
        {"ts": "2024-03-02T10:00:00Z", "ms_played": 10**16, "master_metadata_track_name": "Huge Ms", "master_metadata_album_artist_name": "A"},
        {"ts": "2024-03-02T10:05:00Z", "ms_played": 60_000, "master_metadata_track_name": "Too Long", "master_metadata_album_artist_name": "A" * 501},
        {"ts": "2024-03-02T10:10:00Z", "ms_played": 60_000, "master_metadata_track_name": "Bad\ud800Utf8", "master_metadata_album_artist_name": "A"},
        {"ts": "1970-01-01T00:05:00Z", "ms_played": 60_000, "master_metadata_track_name": "Too Old", "master_metadata_album_artist_name": "A"},
        {"ts": future, "ms_played": 60_000, "master_metadata_track_name": "Too Future", "master_metadata_album_artist_name": "A"},
        {"ts": "2024-03-02T10:15:00Z", "ms_played": 60_000, "master_metadata_track_name": "Valid 1", "master_metadata_album_artist_name": "B"},
        {"ts": "2024-03-02T10:20:00Z", "ms_played": 60_000, "master_metadata_track_name": "Valid 2", "master_metadata_album_artist_name": "C"},
    ]
    raw = json.dumps(rows, ensure_ascii=False).encode("utf-8", errors="surrogatepass")
    # Write raw JSON with escaped surrogate for valid JSON
    raw = raw.replace(b"Bad\xed\xa0\x80Utf8", b"Bad\\ud800Utf8")
    monkeypatch.setattr(spotify_history, "MAX_JOB_PLAYS", 2)
    parsed = spotify_history.parse_history_file(_write(tmp_path, "Streaming_History_Audio_0.json", raw))
    assert len(parsed.plays) == 2
    assert parsed.plays[0].ms_played == spotify_history.MAX_MS_PLAYED
    assert parsed.plays[1].title == "Valid 1"


def test_finding_11_finish_batch_timeout_resets_closing_and_raises_409(
    db: Database, uid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = spotify_history.start_job(uid, batch=True)
    assert job_id
    spotify_history._JOBS[job_id]["inflight"] = 1
    monkeypatch.setattr(spotify_history._JOBS_COND, "wait_for", lambda *args, **kwargs: False)
    with pytest.raises(spotify_history.BatchJobError) as err:
        spotify_history.finish_batch(db, job_id, uid)
    assert err.value.status == 409
    assert spotify_history._JOBS[job_id]["closing"] is False
