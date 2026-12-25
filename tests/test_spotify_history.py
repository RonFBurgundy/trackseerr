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
    yield
    spotify_history._JOBS.clear()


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
    assert client.post(f"{JOBS}/{job_id}/plays", headers=headers, json={"plays": rows}).status_code == 413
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
