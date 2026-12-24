"""ListenBrainz saved-token headers and the 401/429 cool-down."""

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from trackseerr import listenbrainz_auth as lba
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "lb.db"))
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _reset():
    lba.reset()
    yield
    lba.reset()


def test_admin_token_preferred(db):
    db.upsert_user("a-user", "aaa", "a@x.io", is_admin=False)
    db.upsert_user("z-admin", "zzz", "z@x.io", is_admin=True)
    db.upsert_scrobble_config("a-user", listenbrainz_token="user-tok")
    db.upsert_scrobble_config("z-admin", listenbrainz_token="admin-tok")
    assert lba.service_headers(db) == {"Authorization": "Token admin-tok"}


def test_non_admin_token_used_when_no_admin_has_one(db):
    db.upsert_user("u1", "bob", "b@x.io", is_admin=False)
    db.upsert_scrobble_config("u1", listenbrainz_token="user-tok")
    assert lba.service_headers(db) == {"Authorization": "Token user-tok"}


def test_no_token_empty_headers(db):
    db.upsert_user("u1", "bob", "b@x.io", is_admin=True)
    assert lba.service_headers(db) == {}


def test_token_memoised_for_ten_minutes(db):
    db.upsert_user("u1", "bob", "b@x.io", is_admin=True)
    db.upsert_scrobble_config("u1", listenbrainz_token="t1")
    assert lba.service_headers(db) == {"Authorization": "Token t1"}
    db.upsert_scrobble_config("u1", listenbrainz_token="t2")
    assert lba.service_headers(db) == {"Authorization": "Token t1"}
    with patch.object(lba.time, "monotonic", return_value=lba._token_memo[0] + lba.TOKEN_MEMO_SECONDS + 1):
        assert lba.service_headers(db) == {"Authorization": "Token t2"}


def test_cooldown_after_401_skips_calls():
    assert not lba.cooling_down()
    lba.note_failure(500)
    assert not lba.cooling_down()
    lba.note_failure(401)
    assert lba.cooling_down()


def test_cooldown_expires():
    lba.note_failure(429)
    start = lba._cooldown_until
    with patch.object(lba.time, "monotonic", return_value=start + 1):
        assert not lba.cooling_down()


def test_token_never_logged(db, caplog):
    db.upsert_user("u1", "bob", "b@x.io", is_admin=True)
    db.upsert_scrobble_config("u1", listenbrainz_token="super-secret-token")
    with caplog.at_level(logging.DEBUG):
        lba.service_headers(db)
        lba.note_failure(401)
    assert "super-secret-token" not in caplog.text
