"""Rejecting the release behind an item's current files: blocklist it, then search for a replacement.

Shared by the issue fix action ``blocklist_and_research`` and ``POST /api/library/{entity}/{id}/reject-current``.
The current files are never deleted here; the replacement's import swaps them (and records ``upgraded``).
"""

import logging
from typing import Any, Literal, Optional

from trackseerr.backlog_worker import ReplacementSpec, backlog_worker
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

REJECT_REASON = "Rejected from the library"


def blocklist_current_release(
    db: Database, album_id: str, track_ids: list[str], request_id: Optional[str], reason: str,
    track_first: bool = False,
    track_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Blocklists the release whose import produced the album's/tracks' files.

    Returns ``{"blocklist_id", "release"}``, or None when the import history does not name a release.
    """
    source = db.get_imported_release_source(album_id, track_ids, request_id, track_first=track_first)
    if source is None:
        return None
    item = db.add_to_blocklist(
        source_title=str(source["release_title"]),
        artist=source.get("artist"),
        album=source.get("album"),
        release_guid=source.get("release_guid"),
        info_hash=source.get("info_hash"),
        protocol=source.get("protocol"),
        indexer=source.get("indexer"),
        reason=reason,
        download_id=source.get("download_id"),
        track_id=track_id,
        album_id=album_id if track_id else None,
    )
    return {"blocklist_id": item["id"], "release": item["source_title"]}


def blocklist_album_releases(
    db: Database,
    album_id: str,
    track_ids: list[str],
    reason: str,
    sources: Optional[list[dict[str, Any]]] = None,
) -> list[str]:
    """Blocklists every release behind an album's current files (skipping ones already blocklisted).

    Returns the titles of the releases blocklisted by this call.
    """
    titles: list[str] = []
    if sources is None:
        sources = db.list_current_release_sources(album_id, track_ids)
    for source in sources:
        title = str(source["release_title"])
        if db.find_blocklist_entry(
            release_title=title, release_guid=source.get("release_guid"), info_hash=source.get("info_hash")
        ):
            continue
        item = db.add_to_blocklist(
            source_title=title,
            artist=source.get("artist"),
            album=source.get("album"),
            release_guid=source.get("release_guid"),
            info_hash=source.get("info_hash"),
            protocol=source.get("protocol"),
            indexer=source.get("indexer"),
            reason=reason,
            download_id=source.get("download_id"),
            album_id=album_id,
        )
        titles.append(str(item["source_title"]))
    return titles


def _album_reject(db: Database, album_id: str, track_ids: list[str], actor_user_id: Optional[str]) -> dict[str, Any]:
    """Album reject: blocklist every source of the current files, then search for the album as one release."""
    sources = db.list_current_release_sources(album_id, track_ids)
    titles = blocklist_album_releases(db, album_id, track_ids, REJECT_REASON, sources=sources)
    search = backlog_worker.queue_album_replacement(db, album_id, actor_user_id)
    queued = int(search.get("queued") or 0)
    if titles:
        noun = "release" if len(titles) == 1 else "releases"
        message = f"Blocklisted {len(titles)} {noun}."
    elif sources:
        message = "Every release behind these files was already blocklisted."
    else:
        logger.info("Reject-current on album %s: no imported release on record, nothing blocklisted", album_id)
        message = "The release that produced these files could not be identified, so nothing was blocklisted."
    if queued:
        message += " Searching for the whole album as one release; if none turns up, it searches song by song."
    else:
        message += f" {search.get('message') or 'No replacement search was queued.'}"
    return {
        "blocklisted": bool(titles),
        "release": titles[0] if titles else None,
        "releases": titles,
        "queued": queued,
        "message": message,
    }


def reject_current_release(
    db: Database, entity: Literal["album", "track"], entity_id: str, actor_user_id: Optional[str]
) -> dict[str, Any]:
    """Blocklists the release(s) behind an album's or track's files and queues a replacement search.

    An album reject blocklists every source of its files and searches for the whole album first; a track reject
    blocklists the track's own release and searches for the song.

    Raises ``LookupError`` when the entity does not exist. When no source release is on record nothing is
    blocklisted, but the replacement search still runs.
    """
    if entity == "album":
        album_id: Optional[str] = str(entity_id)
        if db.get_library_album(album_id) is None:
            raise LookupError("Album not found")
        track_ids = [str(t["id"]) for t in db.list_library_tracks(album_id=album_id, limit=1000)]
    else:
        track = db.get_library_track(str(entity_id))
        if track is None:
            raise LookupError("Track not found")
        album_id = str(track["album_id"]) if track.get("album_id") else None
        track_ids = [str(entity_id)]

    if entity == "album":
        return _album_reject(db, str(album_id), track_ids, actor_user_id)

    blocklisted = (
        blocklist_current_release(
            db, album_id, track_ids, None, REJECT_REASON,
            track_first=True, track_id=str(entity_id),
        )
        if album_id
        else None
    )
    targets = db.list_wanted_search_targets(track_ids=track_ids)
    search = backlog_worker.queue_wanted_search(
        db, targets, replacement=ReplacementSpec(issue_id=None, require_better=False), actor_user_id=actor_user_id
    )
    queued = int(search.get("queued") or 0)
    if blocklisted is None:
        logger.info("Reject-current on %s %s: no imported release on record, nothing blocklisted", entity, entity_id)
        message = "The release that produced these files could not be identified, so nothing was blocklisted."
    else:
        message = f"Blocklisted {blocklisted['release']}."
    if queued:
        message += f" Searching for a replacement ({queued} queued)."
    else:
        message += f" {search.get('message') or 'No replacement search was queued.'}"
    return {
        "blocklisted": blocklisted is not None,
        "release": blocklisted["release"] if blocklisted else None,
        "releases": [blocklisted["release"]] if blocklisted else [],
        "queued": queued,
        "message": message,
    }
