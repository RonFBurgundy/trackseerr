"""Quiet Soulseek chat-challenge surfacing, auto-dismissal, and sole-source handling."""

import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from trackseerr import slskd_challenges as sc
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    NotificationEvent,
)
from trackseerr.storage import Database

REAL = (
    'Human check for your requested album "X". Reply only with this word / Antworte nur mit diesem Wort: '
    "NOTHIN. This unlocks downloads for 7 days. Valid for 2880 minutes. If this challenge expires, "
    "send !challenge to request a new one."
)
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


class FakeDriver:
    def __init__(self, messages=None, send_ok=True):
        self.messages = messages if messages is not None else {}
        self.send_ok = send_ok
        self.cancelled, self.sent, self.acked = [], [], []

    def list_conversations(self):
        return [
            {"username": u, "hasUnAcknowledgedMessages": any(not m["acknowledged"] for m in ms)}
            for u, ms in self.messages.items()
        ]

    def get_conversation_messages(self, username):
        return self.messages.get(username, [])

    def cancel(self, download_hash):
        self.cancelled.append(download_hash)
        return True

    def send_private_message(self, username, text):
        self.sent.append((username, text))
        return self.send_ok

    def acknowledge_conversation(self, username):
        self.acked.append(username)
        return True


class Research:
    def __init__(self):
        self.calls = []

    def __call__(self, db, item, reason):
        self.calls.append((item["id"], reason))


def _msg(text=REAL, direction="in", acknowledged=False, mid="1", username="Sharer", ts="2026-01-01T11:59:00Z"):
    return {
        "id": mid,
        "username": username,
        "message": text,
        "direction": direction,
        "timestamp": ts,
        "acknowledged": acknowledged,
    }


def _seed_client(db):
    db.create_download_client(
        DownloadClientConfig(id="cl-1", name="slskd", driver_type=DownloadDriverType.SLSKD, host_url="http://slskd:5030")
    )
    return {"id": "cl-1"}


def _seed_library_track(
    db, track_id="trk-1", album_id="alb-1", artist_id="art-1", has_file=0, monitored=1
):
    with db._lock:
        db.conn.execute(
            "INSERT OR IGNORE INTO library_artists (id, name, clean_name) VALUES (?, 'Artist', 'artist')",
            (artist_id,),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO library_albums (id, artist_id, title, clean_title) VALUES (?, ?, 'X', 'x')",
            (album_id, artist_id),
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO library_tracks (id, album_id, artist_id, title, clean_title, has_file, monitored) "
            "VALUES (?, ?, ?, 'Song', 'song', ?, ?)",
            (track_id, album_id, artist_id, has_file, monitored),
        )
        db.conn.commit()


def _seed_library_file(db, file_id="file-1", track_id="trk-1", cutoff_met=1):
    with db._lock:
        db.conn.execute(
            "INSERT INTO library_files "
            "(id, track_id, file_path, relative_path, codec, quality_name, cutoff_met) "
            "VALUES (?, ?, ?, ?, 'FLAC', 'FLAC', ?)",
            (file_id, track_id, f"/music/{file_id}.flac", f"{file_id}.flac", cutoff_met),
        )
        db.conn.commit()


def test_challenge_with_other_sources_is_hidden_and_silent(test_db):
    cfg = _seed_client(test_db)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-1",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer::Music/X/a.flac",
            status=DownloadStatus.QUEUED.value,
        )
    )
    driver, research = FakeDriver({"Sharer": [_msg()]}), Research()
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        assert sc.scan_client(test_db, cfg, driver, NOW, research) == 1
        mock_dispatch.assert_not_called()

    assert test_db.list_slskd_challenges() == []
    hidden = test_db.list_hidden_open_challenges()
    assert len(hidden) == 1
    assert hidden[0]["surfaced"] == 0
    assert test_db.get_active_download("dl-1")["status"] == DownloadStatus.FAILED.value
    assert driver.cancelled == ["sharer::Music/X/a.flac"]
    assert len(research.calls) == 1


def test_hidden_challenge_dismissed_when_song_arrives_elsewhere(test_db, caplog):
    cfg = _seed_client(test_db)
    _seed_library_track(test_db, track_id="trk-1", has_file=0)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-1",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer::Music/X/a.flac",
            status=DownloadStatus.QUEUED.value,
            track_id="trk-1",
        )
    )
    driver = FakeDriver({"Sharer": [_msg()]})
    assert sc.scan_client(test_db, cfg, driver, NOW, Research()) == 1
    assert len(test_db.list_hidden_open_challenges()) == 1

    # Another source finishes importing for the same track.
    test_db.create_active_download(
        ActiveDownload(
            id="dl-2",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="other::Music/X/a.flac",
            status=DownloadStatus.IMPORTED.value,
            track_id="trk-1",
        )
    )
    with caplog.at_level(logging.INFO, logger=sc.logger.name), patch(
        "trackseerr.notifications.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=5))
        mock_dispatch.assert_not_called()

    assert test_db.list_hidden_open_challenges() == []
    assert test_db.list_slskd_challenges(status="open") == []
    dismissed = test_db.list_slskd_challenges(status="dismissed", include_hidden=True)
    assert len(dismissed) == 1
    assert "Dismissed Sharer's chat check: the song came from another source" in caplog.text

    # Also verify surfaced open challenges auto-dismiss when a cutoff-met library file arrives.
    _seed_library_track(test_db, track_id="trk-2", has_file=1)
    _seed_library_file(test_db, file_id="file-2", track_id="trk-2", cutoff_met=1)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-3",
            title="Artist - Song 2",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer2::Music/X/b.flac",
            status=DownloadStatus.FAILED.value,
            track_id="trk-2",
        )
    )
    surfaced = test_db.record_slskd_challenge(
        "cl-1",
        "Sharer2",
        "m-2",
        REAL,
        NOW.isoformat(),
        download_id="dl-3",
        download_title="Artist - Song 2",
        surfaced=True,
    )
    assert surfaced is not None
    sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=6))
    assert test_db.get_slskd_challenge(surfaced["id"])["status"] == "dismissed"


def test_hidden_challenge_surfaces_after_grace_with_notification(test_db):
    cfg = _seed_client(test_db)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-1",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer::Music/X/a.flac",
            status=DownloadStatus.QUEUED.value,
        )
    )
    driver = FakeDriver({"Sharer": [_msg(ts=NOW.isoformat())]})
    assert sc.scan_client(test_db, cfg, driver, NOW, Research()) == 1

    # Before grace expires: stays hidden and silent.
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES - 1))
        mock_dispatch.assert_not_called()
    assert test_db.list_slskd_challenges() == []
    assert len(test_db.list_hidden_open_challenges()) == 1

    # After grace expires: surfaces and notifies admins.
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES))
        mock_dispatch.assert_called_once_with(
            NotificationEvent.SLSKD_CHALLENGE,
            {"username": "Sharer", "download_title": "Artist - Song"},
            db=test_db,
        )
    assert test_db.list_hidden_open_challenges() == []
    surfaced = test_db.list_slskd_challenges()
    assert len(surfaced) == 1
    assert surfaced[0]["surfaced"] == 1


def test_sole_source_challenge_surfaces_now_and_keeps_waiting(test_db):
    cfg = _seed_client(test_db)
    pinned_hash = "sharer::Music/Rare/only.flac"
    other_hash = "sharer::Music/Common/other.flac"
    test_db.pin_slskd_source(
        release_id=pinned_hash,
        username="sharer",
        filename="Music/Rare/only.flac",
        title="Artist - Rare",
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-pinned",
            title="Artist - Rare",
            artist="Artist",
            client_id="cl-1",
            download_hash=pinned_hash,
            status=DownloadStatus.QUEUED.value,
        )
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-other",
            title="Artist - Common",
            artist="Artist",
            client_id="cl-1",
            download_hash=other_hash,
            status=DownloadStatus.DOWNLOADING.value,
        )
    )
    driver, research = FakeDriver({"Sharer": [_msg()]}), Research()
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        assert sc.scan_client(test_db, cfg, driver, NOW, research) == 1
        mock_dispatch.assert_called_once_with(
            NotificationEvent.SLSKD_CHALLENGE,
            {"username": "Sharer", "download_title": "Artist - Rare"},
            db=test_db,
        )

    # Pinned transfer stays queued and is NOT cancelled; non-pinned item IS routed around.
    assert test_db.get_active_download("dl-pinned")["status"] == DownloadStatus.QUEUED.value
    assert test_db.get_active_download("dl-other")["status"] == DownloadStatus.FAILED.value
    assert driver.cancelled == [other_hash]
    assert [call[0] for call in research.calls] == ["dl-other"]
    surfaced = test_db.list_slskd_challenges()
    assert len(surfaced) == 1
    assert surfaced[0]["download_id"] == "dl-pinned"
    assert surfaced[0]["surfaced"] == 1


def test_all_items_from_challenging_sharer_routed_around(test_db):
    cfg = _seed_client(test_db)
    for idx in (1, 2, 3):
        test_db.create_active_download(
            ActiveDownload(
                id=f"dl-{idx}",
                title=f"Artist - Track {idx}",
                artist="Artist",
                client_id="cl-1",
                download_hash=f"sharer::Music/X/{idx}.flac",
                status=DownloadStatus.QUEUED.value if idx != 2 else DownloadStatus.DOWNLOADING.value,
            )
        )
    driver, research = FakeDriver({"Sharer": [_msg()]}), Research()
    assert sc.scan_client(test_db, cfg, driver, NOW, research) == 1

    for idx in (1, 2, 3):
        assert test_db.get_active_download(f"dl-{idx}")["status"] == DownloadStatus.FAILED.value
    assert set(driver.cancelled) == {f"sharer::Music/X/{idx}.flac" for idx in (1, 2, 3)}
    assert {call[0] for call in research.calls} == {"dl-1", "dl-2", "dl-3"}


def test_never_prefills_or_sends_reply(test_db):
    cfg = _seed_client(test_db)
    pinned_hash = "sharer::Music/Rare/only.flac"
    test_db.pin_slskd_source(
        release_id=pinned_hash,
        username="sharer",
        filename="Music/Rare/only.flac",
        title="Artist - Rare",
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-1",
            title="Artist - Rare",
            artist="Artist",
            client_id="cl-1",
            download_hash=pinned_hash,
            status=DownloadStatus.QUEUED.value,
        )
    )
    driver = FakeDriver({"Sharer": [_msg(ts=NOW.isoformat())]})
    sc.scan_client(test_db, cfg, driver, NOW, Research())
    sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES + 1))
    assert driver.sent == []
    assert driver.acked == []


def test_upgrade_sole_source_challenge_not_dismissed_by_old_file(test_db):
    cfg = _seed_client(test_db)
    _seed_library_track(test_db, track_id="trk-1", has_file=1)
    _seed_library_file(test_db, file_id="file-old", track_id="trk-1", cutoff_met=0)

    pinned_hash = "sharer::Music/Rare/upgrade.flac"
    test_db.pin_slskd_source(
        release_id=pinned_hash,
        username="sharer",
        filename="Music/Rare/upgrade.flac",
        title="Artist - Rare",
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-upgrade",
            title="Artist - Rare",
            artist="Artist",
            client_id="cl-1",
            download_hash=pinned_hash,
            status=DownloadStatus.QUEUED.value,
            track_id="trk-1",
        )
    )
    driver = FakeDriver({"Sharer": [_msg(ts=NOW.isoformat())]})
    with patch("trackseerr.notifications.notification_dispatcher.dispatch"):
        assert sc.scan_client(test_db, cfg, driver, NOW, Research()) == 1

    # One minute later, the old below-cutoff file must NOT auto-dismiss the surfaced challenge.
    sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=1))
    open_challenges = test_db.list_slskd_challenges(status="open")
    assert len(open_challenges) == 1
    assert open_challenges[0]["download_id"] == "dl-upgrade"

    # Once a cutoff-met file lands, the surfaced challenge auto-dismisses.
    _seed_library_file(test_db, file_id="file-new", track_id="trk-1", cutoff_met=1)
    sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=2))
    assert test_db.list_slskd_challenges(status="open") == []
    assert test_db.get_slskd_challenge(open_challenges[0]["id"])["status"] == "dismissed"


def test_hidden_challenge_waits_while_alternative_downloads(test_db):
    cfg = _seed_client(test_db)
    _seed_library_track(test_db, track_id="trk-1", has_file=0)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-1",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer::Music/X/a.flac",
            status=DownloadStatus.QUEUED.value,
            track_id="trk-1",
        )
    )
    driver = FakeDriver({"Sharer": [_msg(ts=NOW.isoformat())]})
    assert sc.scan_client(test_db, cfg, driver, NOW, Research()) == 1

    test_db.create_active_download(
        ActiveDownload(
            id="dl-2",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="other::Music/X/a.flac",
            status=DownloadStatus.DOWNLOADING.value,
            track_id="trk-1",
        )
    )
    # Even past QUIET_GRACE_MINUTES, the hidden challenge stays hidden and is neither dismissed nor surfaced.
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES + 15))
        mock_dispatch.assert_not_called()

    assert len(test_db.list_hidden_open_challenges()) == 1
    assert test_db.list_slskd_challenges(status="open") == []
    assert test_db.list_slskd_challenges(status="dismissed", include_hidden=True) == []


def test_hidden_challenge_surfaces_when_alternative_failed(test_db):
    cfg = _seed_client(test_db)
    _seed_library_track(test_db, track_id="trk-1", has_file=0)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-1",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer::Music/X/a.flac",
            status=DownloadStatus.QUEUED.value,
            track_id="trk-1",
        )
    )
    driver = FakeDriver({"Sharer": [_msg(ts=NOW.isoformat())]})
    assert sc.scan_client(test_db, cfg, driver, NOW, Research()) == 1

    test_db.create_active_download(
        ActiveDownload(
            id="dl-2",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="other::Music/X/a.flac",
            status=DownloadStatus.DOWNLOADING.value,
            track_id="trk-1",
        )
    )
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES + 5))
        mock_dispatch.assert_not_called()
    assert len(test_db.list_hidden_open_challenges()) == 1

    # Alternative download fails -> hidden challenge now surfaces and notifies admins.
    test_db.update_download_status("dl-2", DownloadStatus.FAILED.value)
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES + 6))
        mock_dispatch.assert_called_once_with(
            NotificationEvent.SLSKD_CHALLENGE,
            {"username": "Sharer", "download_title": "Artist - Song"},
            db=test_db,
        )

    assert test_db.list_hidden_open_challenges() == []
    surfaced = test_db.list_slskd_challenges(status="open")
    assert len(surfaced) == 1
    assert surfaced[0]["surfaced"] == 1
