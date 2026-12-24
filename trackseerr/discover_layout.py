"""Per-user Discover feed row ordering and visibility preferences."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from trackseerr.storage import Database

ROW_GROUPS: tuple[tuple[str, str], ...] = (
    ("now", "Right now"),
    ("soon", "Out soon from your artists"),
    ("new", "New from your artists"),
    ("shows", "Upcoming shows near you"),
    ("hot", "What's hot"),
    ("hot_songs", "Hot songs"),
    ("trending", "Trending"),
    ("spotlight", "Spotlight: you like…"),
    ("lb_recordings", "Top songs on ListenBrainz"),
    ("lb_release_groups", "Top albums on ListenBrainz"),
    ("lb_artists", "Top artists on ListenBrainz"),
    ("new_releases", "New releases"),
    ("played", "Songs you play but don't own"),
    ("picks", "ListenBrainz picks for you"),
    ("recommended", "Recommended for you"),
    ("because", "Because you listen to…"),
    ("genre", "Because you listen to [genre]"),
    ("similar", "Similar to your library"),
)

_GROUP_TITLES: dict[str, str] = dict(ROW_GROUPS)


def group_of(row_key: str) -> str:
    """Return the layout group key for a Discover row key."""
    if row_key.startswith("because:"):
        return "because"
    if row_key.startswith("genre:"):
        return "genre"
    if row_key.startswith("spotlight:"):
        return "spotlight"
    return row_key


def get_layout(db: Database, user_id: str) -> list[dict[str, Any]]:
    """Return the user's Discover row groups in display order, appending any unsaved defaults."""
    with db._lock:
        saved = db.conn.execute(
            "SELECT row_key, hidden FROM discover_row_prefs WHERE user_id = ? ORDER BY position ASC",
            (user_id,),
        ).fetchall()

    layout: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row_key, hidden in saved:
        if row_key not in _GROUP_TITLES or row_key in seen:
            continue
        seen.add(row_key)
        layout.append({"key": row_key, "title": _GROUP_TITLES[row_key], "hidden": bool(hidden)})

    for row_key, title in ROW_GROUPS:
        if row_key not in seen:
            layout.append({"key": row_key, "title": title, "hidden": False})

    return layout


def save_layout(db: Database, user_id: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate and replace the user's Discover row preferences in one transaction."""
    seen: set[str] = set()
    records: list[tuple[str, str, int, int]] = []
    for idx, entry in enumerate(entries):
        key = str(entry.get("key", ""))
        if key not in _GROUP_TITLES:
            raise ValueError(f"Unknown discover row key: {key}")
        if key in seen:
            raise ValueError(f"Duplicate discover row key: {key}")
        seen.add(key)
        records.append((user_id, key, idx, 1 if entry.get("hidden") else 0))

    with db._lock, db.conn:
        db.conn.execute("DELETE FROM discover_row_prefs WHERE user_id = ?", (user_id,))
        if records:
            db.conn.executemany(
                "INSERT INTO discover_row_prefs (user_id, row_key, position, hidden) VALUES (?, ?, ?, ?)",
                records,
            )

    return get_layout(db, user_id)


def apply_layout(rows: list[dict[str, Any]], layout: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop rows whose group is hidden and stable-sort remaining rows by group position."""
    position_by_group = {entry["key"]: idx for idx, entry in enumerate(layout)}
    hidden_groups = {entry["key"] for entry in layout if entry.get("hidden")}
    fallback_pos = len(layout)

    visible = [row for row in rows if group_of(str(row.get("key", ""))) not in hidden_groups]
    return sorted(
        visible,
        key=lambda row: position_by_group.get(group_of(str(row.get("key", ""))), fallback_pos),
    )
