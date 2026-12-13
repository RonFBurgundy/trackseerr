"""Unit tests for trackseerr.discover_layout."""

import pytest

from trackseerr import discover_layout
from trackseerr.storage import Database


@pytest.fixture
def db() -> Database:
    instance = Database(":memory:")
    yield instance
    instance.close()


def test_default_order(db: Database) -> None:
    layout = discover_layout.get_layout(db, "u1")
    assert [(entry["key"], entry["title"]) for entry in layout] == list(discover_layout.ROW_GROUPS)
    assert all(entry["hidden"] is False for entry in layout)


def test_saved_order_and_hidden(db: Database) -> None:
    entries = [
        {"key": "similar", "hidden": False},
        {"key": "now", "hidden": True},
        {"key": "picks", "hidden": False},
    ]
    discover_layout.save_layout(db, "u1", entries)

    layout = discover_layout.get_layout(db, "u1")
    assert [entry["key"] for entry in layout[:3]] == ["similar", "now", "picks"]
    assert layout[0]["hidden"] is False
    assert layout[1]["hidden"] is True
    assert layout[2]["hidden"] is False

    rows = [
        {"key": "now", "title": "Right now"},
        {"key": "picks", "title": "Picks"},
        {"key": "similar", "title": "Similar"},
    ]
    applied = discover_layout.apply_layout(rows, layout)
    assert [row["key"] for row in applied] == ["similar", "picks"]


def test_new_group_appended(db: Database) -> None:
    discover_layout.save_layout(
        db,
        "u1",
        [
            {"key": "picks", "hidden": False},
            {"key": "now", "hidden": True},
        ],
    )
    layout = discover_layout.get_layout(db, "u1")
    expected_tail = [key for key, _ in discover_layout.ROW_GROUPS if key not in {"picks", "now"}]
    assert [entry["key"] for entry in layout] == ["picks", "now", *expected_tail]
    assert all(entry["hidden"] is False for entry in layout[2:])


def test_because_rows_move_and_hide_together(db: Database) -> None:
    assert discover_layout.group_of("because:0") == "because"
    assert discover_layout.group_of("because:2") == "because"
    assert discover_layout.group_of("picks") == "picks"

    discover_layout.save_layout(
        db,
        "u1",
        [
            {"key": "because", "hidden": False},
            {"key": "now", "hidden": False},
        ],
    )
    layout = discover_layout.get_layout(db, "u1")
    rows = [
        {"key": "now"},
        {"key": "because:0"},
        {"key": "because:1"},
        {"key": "because:2"},
    ]
    reordered = discover_layout.apply_layout(rows, layout)
    assert [row["key"] for row in reordered] == ["because:0", "because:1", "because:2", "now"]

    discover_layout.save_layout(
        db,
        "u1",
        [
            {"key": "because", "hidden": True},
            {"key": "now", "hidden": False},
        ],
    )
    hidden_applied = discover_layout.apply_layout(rows, discover_layout.get_layout(db, "u1"))
    assert [row["key"] for row in hidden_applied] == ["now"]


def test_invalid_key_rejected(db: Database) -> None:
    with pytest.raises(ValueError, match="Unknown discover row key"):
        discover_layout.save_layout(db, "u1", [{"key": "nonexistent_row", "hidden": False}])


def test_save_twice_replaces(db: Database) -> None:
    discover_layout.save_layout(
        db,
        "u1",
        [
            {"key": "trending", "hidden": True},
            {"key": "now", "hidden": False},
        ],
    )
    discover_layout.save_layout(
        db,
        "u1",
        [
            {"key": "new_releases", "hidden": False},
        ],
    )
    layout = discover_layout.get_layout(db, "u1")
    assert layout[0]["key"] == "new_releases"
    assert next(entry for entry in layout if entry["key"] == "trending")["hidden"] is False


def test_spotlight_group_after_trending_and_hideable(db: Database) -> None:
    keys = [key for key, _ in discover_layout.ROW_GROUPS]
    assert keys[keys.index("trending") + 1] == "spotlight"
    assert discover_layout.group_of("spotlight:0") == "spotlight"
    assert discover_layout.group_of("spotlight:1") == "spotlight"

    discover_layout.save_layout(
        db,
        "u1",
        [
            {"key": "spotlight", "hidden": True},
            {"key": "trending", "hidden": False},
        ],
    )
    rows = [
        {"key": "trending"},
        {"key": "spotlight:0"},
        {"key": "spotlight:1"},
    ]
    applied = discover_layout.apply_layout(rows, discover_layout.get_layout(db, "u1"))
    assert [row["key"] for row in applied] == ["trending"]


def test_shows_group_in_default_layout(db: Database) -> None:
    keys = [entry["key"] for entry in discover_layout.get_layout(db, "u1")]
    assert keys[keys.index("new") + 1] == "shows"
    entry = next(e for e in discover_layout.get_layout(db, "u1") if e["key"] == "shows")
    assert entry == {"key": "shows", "title": "Upcoming shows near you", "hidden": False}


def test_hidden_shows_group_drops_placeholder(db: Database) -> None:
    discover_layout.save_layout(
        db,
        "u1",
        [{"key": "shows", "hidden": True}, {"key": "trending", "hidden": False}],
    )
    rows = [
        {"key": "trending"},
        {"key": "shows", "kind": "shows", "items": [], "total": 0},
    ]
    applied = discover_layout.apply_layout(rows, discover_layout.get_layout(db, "u1"))
    assert [row["key"] for row in applied] == ["trending"]


def test_save_layout_accepts_shows_key(db: Database) -> None:
    discover_layout.save_layout(db, "u1", [{"key": "shows", "hidden": False}, {"key": "now", "hidden": False}])
    layout = discover_layout.get_layout(db, "u1")
    assert [entry["key"] for entry in layout[:2]] == ["shows", "now"]
