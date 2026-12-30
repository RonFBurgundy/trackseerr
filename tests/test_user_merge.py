"""Merging a duplicate user into the real account (``Database.merge_user_into``)."""

import pytest

from trackseerr.storage import Database


@pytest.fixture
def db():
    d = Database(":memory:")
    d.upsert_user("admin", "owner@x.tv", None, is_admin=True)
    d.upsert_user("1001", "owner", "owner@x.tv", is_admin=True)
    with d._lock:
        d.conn.execute("INSERT INTO media_servers (id, kind, name) VALUES ('srv1', 'plex', 'Plex')")
        d.conn.commit()
    yield d
    d.close()


def _issue(db, issue_id: str, user_id: str) -> None:
    db.create_issue(
        {
            "id": issue_id,
            "media_title": "Song",
            "artist": "Artist",
            "issue_type": "other",
            "problem_details": "bad",
            "user_id": user_id,
        }
    )


def _flag(db, user_id: str, item_id: str, stars: float) -> None:
    with db._lock:
        db.conn.execute(
            "INSERT INTO media_rating_flags (server_id, user_id, item_id, stars) VALUES ('srv1', ?, ?, ?)",
            (user_id, item_id, stars),
        )
        db.conn.commit()


def _rows(db, sql: str) -> list[tuple]:
    return [tuple(r) for r in db.conn.execute(sql).fetchall()]


def test_merge_moves_issues_flags_links_and_tombstones(db):
    _issue(db, "i1", "admin")
    _flag(db, "admin", "item-1", 1.0)
    db.link_server_user("admin", "srv1", "9", "owner")
    db.add_favorite_artist("admin", "Boards of Canada")
    db.upsert_playlist("pl-1", name="Mine", service="spotify", creator_id="admin")
    db.create_session("tok", "admin", {})

    counts = db.merge_user_into("admin", "1001", merged_by="1001")

    assert db.get_user("admin") is None
    assert db.is_tombstoned("admin")
    assert _rows(db, "SELECT deleted_by FROM user_tombstones WHERE user_id = 'admin'") == [("1001",)]
    assert _rows(db, "SELECT user_id FROM media_issues") == [("1001",)]
    assert _rows(db, "SELECT user_id FROM media_rating_flags") == [("1001",)]
    assert _rows(db, "SELECT user_id, server_user_id FROM server_user_links") == [("1001", "9")]
    assert db.favorite_artist_names("1001") == ["Boards of Canada"]
    assert _rows(db, "SELECT creator_id FROM playlists") == [("1001",)]
    assert _rows(db, "SELECT user_id FROM sessions") == []
    assert counts["media_issues.moved"] == 1 and counts["user_favorite_artists.moved"] == 1
    assert not any(k.endswith(".dropped") for k in counts)


def test_merge_conflicting_rows_keep_target(db):
    db.add_favorite_artist("admin", "Low", rating=5)
    db.add_favorite_artist("1001", "Low", rating=4)
    _flag(db, "admin", "item-1", 1.0)
    _flag(db, "1001", "item-1", 2.0)

    counts = db.merge_user_into("admin", "1001", merged_by=None)

    assert _rows(db, "SELECT user_id, rating FROM user_favorite_artists") == [("1001", 4)]
    assert _rows(db, "SELECT user_id, stars FROM media_rating_flags") == [("1001", 2.0)]
    assert counts["user_favorite_artists.dropped"] == 1 and counts["media_rating_flags.dropped"] == 1
    assert db.get_user("1001")["is_admin"]


def test_merge_refuses_self_and_missing(db):
    for source, target in (("admin", "admin"), ("nope", "1001"), ("admin", "nope")):
        with pytest.raises(ValueError):
            db.merge_user_into(source, target, merged_by="1001")
    with db._lock:
        db.conn.execute("UPDATE users SET disabled = 1 WHERE id = '1001'")
        db.conn.commit()
    with pytest.raises(ValueError):
        db.merge_user_into("admin", "1001", merged_by="1001")
    assert db.get_user("admin") is not None and not db.is_tombstoned("admin")


def test_merge_is_safe_to_repeat(db):
    _issue(db, "i1", "admin")
    db.merge_user_into("admin", "1001", merged_by="1001")
    before = _rows(db, "SELECT * FROM media_issues") + _rows(db, "SELECT * FROM users")
    with pytest.raises(ValueError):
        db.merge_user_into("admin", "1001", merged_by="1001")
    assert _rows(db, "SELECT * FROM media_issues") + _rows(db, "SELECT * FROM users") == before
