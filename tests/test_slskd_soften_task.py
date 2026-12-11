"""Tests for the manual slskd_soften_peer_blocks system task."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from tests.test_system_status import (  # noqa: F401
    app_and_client,
    create_auth_cookies,
    secret_key,
    seeded_users,
    test_config,
    test_db,
)


def _iso_since(days: int = -1) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def test_manual_run_slskd_soften_peer_blocks(app_and_client, seeded_users, secret_key, test_db):
    _, client = app_and_client
    admin = create_auth_cookies(test_db, seeded_users["admin"], secret_key)

    list_resp = client.get("/api/system/tasks", cookies=admin)
    assert list_resp.status_code == 200
    assert any(t["id"] == "slskd_soften_peer_blocks" for t in list_resp.json())

    b1 = test_db.add_to_blocklist(
        source_title="Track 1 [FLAC]",
        release_guid="bob::%2F1.flac",
        reason="Peer never started the transfer (Queued, Remotely) after 15 min",
    )
    b2 = test_db.add_to_blocklist(
        source_title="Track 2 [FLAC]",
        release_guid="ann::%2F2.flac",
        reason="Soulseek transfer Rejected",
    )
    b3 = test_db.add_to_blocklist(
        source_title="Track 3 [FLAC]",
        release_guid="dan::%2F3.flac",
        reason="Wrong song (duration mismatch)",
    )
    b4 = test_db.add_to_blocklist(
        source_title="Track 4 [FLAC]",
        release_guid="torrent-guid-123",
        reason="Peer never started the transfer",
    )

    def _run_and_wait() -> list[dict]:
        resp = client.post("/api/system/tasks/slskd_soften_peer_blocks/run", cookies=admin)
        assert resp.status_code == 200
        deadline = time.monotonic() + 5
        rows: list[dict] = []
        while time.monotonic() < deadline:
            rows = test_db.list_task_runs("slskd_soften_peer_blocks", _iso_since(-1))
            if rows and rows[0]["status"] != "running":
                break
            time.sleep(0.05)
        return rows

    rows1 = _run_and_wait()
    assert rows1 and rows1[0]["trigger"] == "manual" and rows1[0]["status"] == "success"
    assert "converted=2" in (rows1[0]["message"] or "")

    assert test_db.get_blocklist_item(b1["id"]) is None
    assert test_db.get_blocklist_item(b2["id"]) is None
    assert test_db.slskd_cooldown("bob::%2F1.flac") is not None
    assert test_db.slskd_cooldown("ann::%2F2.flac") is not None
    assert test_db.get_blocklist_item(b3["id"])["scope"] == "release"
    assert test_db.get_blocklist_item(b4["id"])["scope"] == "release"

    rows2 = _run_and_wait()
    assert rows2 and rows2[0]["trigger"] == "manual" and rows2[0]["status"] == "success"
    assert "converted=0" in (rows2[0]["message"] or "")
