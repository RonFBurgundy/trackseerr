"""In-flight download activity flags for native library records."""

from dataclasses import dataclass
from typing import Any, Literal

from trackseerr.models import DownloadStatus
from trackseerr.storage import Database

IN_PROGRESS_STATUSES: tuple[str, ...] = (
    DownloadStatus.QUEUED.value,
    DownloadStatus.DOWNLOADING.value,
    DownloadStatus.COMPLETED.value,
    DownloadStatus.IMPORTING.value,
)

_IN_PROGRESS_SQL = """
SELECT
    'track' AS kind,
    d.track_id AS track_id,
    COALESCE(t.album_id, d.album_id) AS album_id,
    COALESCE(t.artist_id, a.artist_id) AS artist_id
FROM active_downloads d
LEFT JOIN library_tracks t ON t.id = d.track_id
LEFT JOIN library_albums a ON a.id = COALESCE(t.album_id, d.album_id)
WHERE d.status IN (?, ?, ?, ?) AND d.track_id IS NOT NULL
UNION ALL
SELECT
    'album' AS kind,
    NULL AS track_id,
    d.album_id AS album_id,
    a.artist_id AS artist_id
FROM active_downloads d
LEFT JOIN library_albums a ON a.id = d.album_id
WHERE d.status IN (?, ?, ?, ?) AND d.track_id IS NULL AND d.album_id IS NOT NULL
"""


@dataclass(frozen=True)
class InProgressIds:
    """IDs of library artists, albums, and tracks with an in-flight download."""

    track_ids: set[str]
    album_ids: set[str]
    artist_ids: set[str]
    direct_album_ids: set[str]


def in_progress_ids(db: Database) -> InProgressIds:
    """Queries active_downloads once and returns IDs of all in-progress library items."""
    track_ids: set[str] = set()
    album_ids: set[str] = set()
    artist_ids: set[str] = set()
    direct_album_ids: set[str] = set()

    params = IN_PROGRESS_STATUSES + IN_PROGRESS_STATUSES
    with db.reader() as conn:
        rows = conn.execute(_IN_PROGRESS_SQL, params).fetchall()

    for row in rows:
        kind, tid, aid, arid = row[0], row[1], row[2], row[3]
        if kind == "track" and tid is not None:
            track_ids.add(str(tid))
        elif kind == "album" and aid is not None:
            direct_album_ids.add(str(aid))
        if aid is not None:
            album_ids.add(str(aid))
        if arid is not None:
            artist_ids.add(str(arid))

    return InProgressIds(
        track_ids=track_ids,
        album_ids=album_ids,
        artist_ids=artist_ids,
        direct_album_ids=direct_album_ids,
    )


def annotate_in_progress(
    db: Database,
    kind: Literal["artist", "album", "track"],
    rows: list[dict[str, Any]],
    ids: InProgressIds | None = None,
) -> None:
    """Sets row['in_progress'] in place on native library artist, album, or track dicts."""
    if not rows:
        return
    resolved = ids if ids is not None else in_progress_ids(db)
    for row in rows:
        row_id = row.get("id")
        if kind == "track":
            alb_id = row.get("album_id")
            row["in_progress"] = (
                (row_id is not None and str(row_id) in resolved.track_ids)
                or (alb_id is not None and str(alb_id) in resolved.direct_album_ids)
            )
        elif kind == "album":
            row["in_progress"] = row_id is not None and str(row_id) in resolved.album_ids
        elif kind == "artist":
            row["in_progress"] = row_id is not None and str(row_id) in resolved.artist_ids
        else:
            raise ValueError(f"Unknown library kind: {kind!r}")
