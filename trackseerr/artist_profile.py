"""Unified artist profile: a discovery artist's full discography merged with what the library owns.

The library side is read through the same helpers ``api/routes/library.py`` uses for artist and album listing, so the
native and Lidarr library modes behave exactly as they do on the Library pages. On a gateway the local database holds no
library: availability is resolved on core per item (``annotate_item_statuses``) and the library section stays empty.
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Optional

import requests

from trackseerr import artist_links, lidarr_library, mb_metadata_store, similar_artists
from trackseerr.artist_links import ArtistLink, LibraryIndex, LidarrLibraryIndex, NativeLibraryIndex
from trackseerr.clients.lidarr import LidarrApiError, LidarrClient, LidarrNotFound
from trackseerr.lidarr_release import titles_match
from trackseerr.library_manager import MODE_LIDARR, get_library_mode
from trackseerr.storage import Database, clean_library_name

logger = logging.getLogger(__name__)

TOP_TRACKS_LIMIT = 10
_REQUEST_STATUSES = ("requested", "processing", "rejected", "monitored")
DISCOGRAPHY_GROUPS = ("albums", "singles_eps", "compilations")

# Words that make a trailing "(...)" / "[...]" / " - ..." an edition marker rather than part of the title.
_EDITION_WORDS = (
    r"deluxe|edition|remaster(?:ed)?|expanded|anniversary|bonus|single|ep|version|mono|stereo|explicit|"
    r"reissue|special|collector'?s?|digital|super|extended|bonus tracks?|standard|mix|live at"
)
_BRACKET_SUFFIX = re.compile(rf"\s*[\(\[][^\)\]]*\b(?:{_EDITION_WORDS})\b[^\)\]]*[\)\]]\s*$", re.IGNORECASE)
_DASH_SUFFIX = re.compile(rf"\s+[-–—]\s+[^-–—]*\b(?:{_EDITION_WORDS})\b[^-–—]*$", re.IGNORECASE)


def normalize_album_title(title: Optional[str]) -> str:
    """Comparison key for album titles.

    Lowercases, repeatedly strips trailing edition markers ("(Deluxe Edition)", "[Remastered 2011]", "- Single",
    "- EP"), turns "&" into "and", then folds punctuation and whitespace with ``clean_library_name``.
    """
    text = str(title or "").strip()
    for _ in range(4):
        stripped = _BRACKET_SUFFIX.sub("", text)
        stripped = _DASH_SUFFIX.sub("", stripped)
        if stripped == text:
            break
        text = stripped
    return clean_library_name(text.replace("&", " and "))


def _year(value: Any) -> Optional[int]:
    text = str(value or "")
    return int(text[:4]) if len(text) >= 4 and text[:4].isdigit() else None


# ---------------------------------------------------------------------------------------------------- library source


@dataclass
class LibrarySource:
    """The library as the active mode exposes it (native tables or Lidarr)."""

    db: Database
    mode: str
    lidarr: Optional[LidarrClient] = None

    def index(self) -> Optional[LibraryIndex]:
        """A lookup over library artists; None when the library cannot be read (e.g. Lidarr unconfigured/down)."""
        if self.mode != MODE_LIDARR:
            return NativeLibraryIndex(self.db)
        if self.lidarr is None:
            return None
        try:
            return LidarrLibraryIndex(row.record for row in lidarr_library.snapshot("artists", self.lidarr))
        except (LidarrApiError, LidarrNotFound, requests.RequestException) as exc:
            logger.warning("Lidarr artist list unavailable for artist profile: %s", exc)
            return None

    def artist_and_albums(self, artist_id: str) -> Optional[tuple[dict[str, Any], list[dict[str, Any]]]]:
        """``(summary, albums)`` for one library artist, or None when it does not exist / cannot be read.

        ``summary`` has ``artist_id, name, monitored, album_count, track_count, track_file_count``; each album has
        ``id, title, year, release_date, cover_url, track_count, track_file_count, monitored``.
        """
        if self.mode == MODE_LIDARR:
            return self._from_lidarr(artist_id)
        return self._from_native(artist_id)

    def _from_native(self, artist_id: str) -> Optional[tuple[dict[str, Any], list[dict[str, Any]]]]:
        from trackseerr.api.routes.library._shared import (
            _enrich_artists,
            _versioned_art_url,
        )
        from trackseerr.artist_refresh import _album_track_counts

        try:
            artist = self.db.get_library_artist(artist_id)
            if artist is None:
                return None
            albums: list[dict[str, Any]] = []
            offset = 0
            while True:
                page = self.db.list_library_albums(artist_id=artist_id, limit=500, offset=offset)
                albums.extend(page)
                if len(page) < 500:
                    break
                offset += 500
            stored, with_files = _album_track_counts(self.db, artist_id)
            counts = _enrich_artists(self.db, [artist])[0]
        except sqlite3.Error as exc:
            logger.warning("Could not read library artist %s for profile: %s", artist_id, exc)
            return None

        out_albums = [
            {
                "id": str(alb["id"]),
                "title": alb.get("title") or "",
                "year": alb.get("year") or _year(alb.get("release_date")),
                "release_date": alb.get("release_date"),
                "cover_url": _versioned_art_url(
                    "album", alb["id"], alb.get("art_version"), alb.get("cover_url")
                ),
                "track_count": int(alb.get("total_tracks") or stored.get(alb["id"], 0) or 0),
                "track_file_count": with_files.get(alb["id"], 0),
                "monitored": bool(alb.get("monitored", True)),
                "collecting": bool(alb.get("collecting_since")),
                "foreign_album_id": alb.get("foreign_album_id"),
            }
            for alb in albums
        ]
        summary = {
            "artist_id": str(artist["id"]),
            "name": artist.get("name") or "",
            "image_url": counts.get("image_url"),
            "monitored": bool(artist.get("monitored", True)),
            "album_count": int(counts.get("album_count") or len(out_albums)),
            "track_count": int(counts.get("track_count") or 0),
            "track_file_count": sum(a["track_file_count"] for a in out_albums),
        }
        return summary, out_albums

    def _from_lidarr(self, artist_id: str) -> Optional[tuple[dict[str, Any], list[dict[str, Any]]]]:
        if self.lidarr is None or not str(artist_id).isdigit():
            return None
        try:
            detail = lidarr_library.artist_detail(self.lidarr, int(artist_id))
        except LidarrNotFound:
            return None
        except (LidarrApiError, requests.RequestException) as exc:
            logger.warning("Lidarr artist %s unavailable for profile: %s", artist_id, exc)
            return None
        out_albums = [
            {
                "id": str(alb["id"]),
                "title": alb.get("title") or "",
                "year": alb.get("year"),
                "release_date": alb.get("release_date"),
                "cover_url": alb.get("cover_url"),
                "track_count": int(alb.get("track_count") or 0),
                "track_file_count": int(alb.get("track_file_count") or 0),
                "monitored": bool(alb.get("monitored", True)),
            }
            for alb in detail.get("albums", [])
        ]
        summary = {
            "artist_id": str(detail["id"]),
            "name": detail.get("name") or "",
            "image_url": detail.get("image_url"),
            "monitored": bool(detail.get("monitored", True)),
            "album_count": int(detail.get("album_count") or len(out_albums)),
            "track_count": int(detail.get("track_count") or 0),
            "track_file_count": int(detail.get("track_file_count") or sum(a["track_file_count"] for a in out_albums)),
        }
        return summary, out_albums


def make_library_source(db: Database, lidarr: Optional[LidarrClient]) -> LibrarySource:
    return LibrarySource(db=db, mode=get_library_mode(db), lidarr=lidarr)


# ---------------------------------------------------------------------------------------------------- album matching


def ownership_status(have: int, total: int) -> str:
    """``in_library`` when every known track has a file, ``partial`` when some do, ``missing`` when none."""
    if have <= 0:
        return "missing"
    if total <= 0 or have >= total:
        return "in_library"
    return "partial"


def _album_status(have: int, total: int, collecting: bool) -> str:
    """Ownership status, or ``collecting`` when the admin is getting a not fully owned album themselves."""
    status = ownership_status(have, total)
    if collecting and status != "in_library":
        return "collecting"
    return status


def match_discography(
    groups: dict[str, list[dict[str, Any]]], library_albums: list[dict[str, Any]]
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Matches discovery albums to library albums by normalised title (same-year match preferred among duplicates).

    Returns ``(groups, library_only)``: each matched item gains ``library_album_id``, ``have_tracks``,
    ``total_tracks`` and an ownership ``status`` (``in_library``/``partial``, or ``missing`` when owned without files,
    left for the caller to override from requests); library albums nothing matched are returned as new items.
    """
    by_title: dict[str, list[dict[str, Any]]] = {}
    for alb in library_albums:
        by_title.setdefault(normalize_album_title(alb["title"]), []).append(alb)

    claimed: set[str] = set()
    out: dict[str, list[dict[str, Any]]] = {}
    for group in DISCOGRAPHY_GROUPS:
        items: list[dict[str, Any]] = []
        for raw in groups.get(group, []):
            item = dict(raw)
            candidates = by_title.get(normalize_album_title(item.get("title")), [])
            if candidates:
                year = _year(item.get("release_date"))
                best = max(
                    candidates,
                    key=lambda c: (year is not None and c.get("year") == year, c["id"] not in claimed),
                )
                claimed.add(best["id"])
                total = int(best["track_count"] or item.get("track_count") or 0)
                have = int(best["track_file_count"])
                item.update(
                    library_album_id=best["id"],
                    have_tracks=have,
                    total_tracks=total,
                    status=_album_status(have, total, bool(best.get("collecting"))),
                )
            items.append(item)
        out[group] = items

    library_only: list[dict[str, Any]] = []
    for alb in library_albums:
        if alb["id"] in claimed:
            continue
        total = int(alb["track_count"] or 0)
        have = int(alb["track_file_count"])
        library_only.append(
            {
                "id": f"library:album:{alb['id']}",
                "item_type": "album",
                "title": alb["title"],
                "album": alb["title"],
                "year": alb.get("year") or _year(alb.get("release_date")),
                "cover_url": alb.get("cover_url"),
                "release_date": alb.get("release_date"),
                "library_album_id": alb["id"],
                "have_tracks": have,
                "total_tracks": total,
                "status": _album_status(have, total, bool(alb.get("collecting"))),
            }
        )
    return out, library_only


# ---------------------------------------------------------------------------------------------------- profile


def _musicbrainz_top_tracks(db: Any, discovery: Any, discovery_id: str) -> list[dict[str, Any]]:
    mbid = discovery_id.removeprefix("musicbrainz:artist:")
    try:
        # ListenBrainz needs only the MBID; fetch details (for the Deezer fallback name) only when it is empty,
        # so a cold page does not fetch the same artist details twice in parallel.
        tracks = similar_artists._cached_listenbrainz_top(db, mbid, TOP_TRACKS_LIMIT) if mbid else []
        if not tracks:
            details = discovery.get_artist_details(discovery_id)
            name = str((details or {}).get("name") or "")
            tracks = similar_artists.artist_top_tracks(db, discovery, name, mbid, limit=TOP_TRACKS_LIMIT)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Top tracks unavailable for %s: %s", discovery_id, exc)
        return []
    return [
        {"id": f"musicbrainz:recording:{t.recording_mbid}" if t.recording_mbid else None,
         "recording_mbid": t.recording_mbid or None, "artist": t.artist or None,
         "title": t.title, "album": t.album, "duration": None, "preview_url": None}
        for t in tracks
    ]


def _fetch_top_tracks(db: Any, discovery: Any, discovery_id: Optional[str]) -> list[dict[str, Any]]:
    """Top tracks (up to 10) raw items: Deezer, or MusicBrainz/ListenBrainz for ``musicbrainz:artist:`` ids."""
    if discovery_id and discovery_id.startswith("musicbrainz:artist:"):
        return _musicbrainz_top_tracks(db, discovery, discovery_id)
    if not discovery_id or not discovery_id.startswith("deezer:artist:"):
        return []
    try:
        raw = discovery.get_artist_top_tracks_detailed(discovery_id, limit=TOP_TRACKS_LIMIT)
        return raw or []
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Top tracks unavailable for %s: %s", discovery_id, exc)
        return []


def _shape_top_tracks(raw: list[dict[str, Any]], annotate: Any, artist_name: str = "") -> list[dict[str, Any]]:
    """Shapes and annotates raw top tracks with status.

    ``artist_name`` (the profile artist) is stamped on every track so the library lookup can match owned songs by
    artist + title; without an artist every top track would read as not owned.
    """
    items = []
    for t in (raw or [])[:TOP_TRACKS_LIMIT]:
        item = {**t, "item_type": "track"}
        if artist_name:
            item["artist"] = artist_name
        items.append(item)
    annotated = annotate(items)
    result = []
    for t in annotated:
        entry = {
            "id": t.get("id"),
            "title": t.get("title"),
            "album": t.get("album"),
            "duration": t.get("duration"),
            "preview_url": t.get("preview_url"),
            "status": t.get("status", "none"),
        }
        if t.get("request_id") is not None:
            entry["request_id"] = t["request_id"]
            entry["request_status"] = t.get("request_status")
        result.append(entry)
    return result


def _top_tracks(
    db: Any, discovery: Any, discovery_id: Optional[str], annotate: Any, artist_name: str = ""
) -> list[dict[str, Any]]:
    return _shape_top_tracks(_fetch_top_tracks(db, discovery, discovery_id), annotate, artist_name)


_MB_ARTIST_PREFIX = "musicbrainz:artist:"


_MBID_LOOKUP_RETRY_SECONDS = 20 * 60.0
_MBID_OVERLAP_MIN = 2
_mbid_lookup_failed_at: dict[str, float] = {}


def _name_resolved_mbid(db: Any, name: str) -> tuple[str, bool]:
    """``(mbid, unambiguous)`` for a name-only MusicBrainz lookup; an unanswered lookup is not retried for 20 minutes."""
    key = clean_library_name(name)
    failed_at = _mbid_lookup_failed_at.get(key)
    if failed_at is not None and time.monotonic() - failed_at < _MBID_LOOKUP_RETRY_SECONDS:
        return "", False
    enricher = mb_metadata_store.get_shared_enricher(db)
    try:
        answered, resolved = enricher.resolve_artist_mbid(name)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("MBID lookup for artist page %r failed: %s", name, exc)
        answered, resolved = False, None
    if not answered:
        _mbid_lookup_failed_at[key] = time.monotonic()
        return "", False
    mbid = (resolved or "").strip()
    return mbid, bool(mbid) and enricher.artist_exact_hit_count(name) == 1


def _canonical_discovery_id(
    db: Any, link: ArtistLink, discovery_id: Optional[str], name: str
) -> tuple[Optional[str], bool]:
    """``(id, verified)``: the MusicBrainz artist id for this artist when one is known or cheaply resolvable, else None.

    Every entry point (Discover card, taste map, library) lands on the same page this way: the MusicBrainz id
    carries the discography and the ListenBrainz top tracks, while Deezer/iTunes ids are only a fallback.
    ``verified`` is False for an id resolved from the name alone when other artists share that name; the caller
    must then confirm it by discography overlap before switching pages.
    """
    if discovery_id and discovery_id.startswith(_MB_ARTIST_PREFIX):
        return discovery_id, True
    mbid = (link.mbid or "").strip()
    verified = True
    if not mbid and name:
        mbid, verified = _name_resolved_mbid(db, name)
    return (f"{_MB_ARTIST_PREFIX}{mbid}" if mbid else None), verified


def _discographies_overlap(mb_details: dict[str, Any], *others: Any) -> bool:
    """True when the MusicBrainz page shares at least two release-group titles with the other album lists."""
    theirs: list[str] = []
    for other in others:
        groups = other if isinstance(other, list) else [it for g in DISCOGRAPHY_GROUPS for it in ((other or {}).get(g) or [])]
        theirs.extend(str(it.get("title") or "") for it in groups if isinstance(it, dict))
    ours = [str(it.get("title") or "") for g in DISCOGRAPHY_GROUPS for it in (mb_details.get(g) or [])]
    shared = {i for i, mine in enumerate(ours) if any(titles_match(mine, t) for t in theirs)}
    return len(shared) >= _MBID_OVERLAP_MIN


def _fetch_details(discovery: Any, discovery_id: str) -> Optional[dict[str, Any]]:
    try:
        return discovery.get_artist_details(discovery_id)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Discovery artist %s unavailable: %s", discovery_id, exc)
        return None


def _fetch_details_and_top(
    db: Any, discovery: Any, discovery_id: Optional[str]
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    if not discovery_id:
        return None, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        fut_details = executor.submit(_fetch_details, discovery, discovery_id)
        fut_top = executor.submit(_fetch_top_tracks, db, discovery, discovery_id)
        details = fut_details.result()
        top_raw = fut_top.result()
    return details, top_raw


def _annotate_pending_albums(
    matched: dict[str, list[dict[str, Any]]],
    library_only: list[dict[str, Any]],
    library_albums: list[dict[str, Any]],
    artist_name: str,
    annotate: Any,
) -> None:
    """Annotates unmatched discovery albums and 0-file owned albums (including library_only) with request/monitored status."""
    pending = [
        it
        for items in (*matched.values(), library_only)
        for it in items
        if it.get("status") in (None, "missing")
    ]
    if not pending:
        return

    monitored_by_id = {alb["id"]: bool(alb.get("monitored")) for alb in library_albums}
    foreign_by_id = {alb["id"]: alb.get("foreign_album_id") for alb in library_albums if alb.get("foreign_album_id")}

    annotate_inputs: list[dict[str, Any]] = []
    for it in pending:
        probe = dict(it)
        if artist_name and not probe.get("artist"):
            probe["artist"] = artist_name
        lib_alb_id = it.get("library_album_id")
        if lib_alb_id and str(probe.get("id") or "").startswith("library:album:") and lib_alb_id in foreign_by_id:
            probe["id"] = foreign_by_id[lib_alb_id]
        annotate_inputs.append(probe)

    for original, fresh in zip(pending, annotate(annotate_inputs)):
        fresh_status = fresh.get("status") or "none"
        lib_alb_id = original.get("library_album_id")
        if lib_alb_id:
            if fresh.get("request_id") is not None and fresh_status in _REQUEST_STATUSES:
                original["status"] = fresh_status
                original["request_id"] = fresh["request_id"]
                original["request_status"] = fresh.get("request_status")
            elif fresh_status in ("requested", "rejected", "monitored"):
                original["status"] = fresh_status
            elif fresh_status == "processing" and not monitored_by_id.get(lib_alb_id):
                original["status"] = fresh_status
            elif monitored_by_id.get(lib_alb_id):
                original["status"] = "monitored"
            if fresh.get("quality") is not None:
                original["quality"] = fresh["quality"]
            continue
        original["status"] = fresh_status
        if fresh.get("request_id") is not None:
            original["request_id"] = fresh["request_id"]
            original["request_status"] = fresh.get("request_status")
        if fresh.get("quality") is not None:
            original["quality"] = fresh["quality"]


def build_profile(  # noqa: C901
    db: Database,
    discovery: Any,
    source: Optional[LibrarySource],
    annotate: Any,
    discovery_id: Optional[str] = None,
    library_artist_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Assembles the profile; None when neither side resolves to an artist.

    ``source`` is None on a gateway (no local library). ``annotate(items)`` annotates discovery items with
    request/availability status (``annotate_item_statuses`` bound to the request's dependencies).
    """
    index = source.index() if source is not None else None
    link = ArtistLink(name="")
    details: Optional[dict[str, Any]] = None
    prefetched_raw: list[dict[str, Any]] = []
    prefetch_id: Optional[str] = None

    if discovery_id:
        prefetch_id = discovery_id
        details, prefetched_raw = _fetch_details_and_top(db, discovery, discovery_id)
        if index is not None:
            link = artist_links.resolve_from_discovery(db, discovery, discovery_id, library=index, details=details)
        else:
            link = ArtistLink(name=(details or {}).get("name", ""), discovery_id=discovery_id)
        if not details and not link.library_artist_id:
            return None
    else:
        if index is None or source is None:
            return None
        link = artist_links.resolve_from_library(db, discovery, str(library_artist_id), library=index)
        if not link.name:
            return None
        if link.discovery_id:
            mb_first = f"{_MB_ARTIST_PREFIX}{link.mbid.strip()}" if (link.mbid or "").strip() else None
            if mb_first and mb_first != link.discovery_id:  # the library already knows the MusicBrainz id: skip the detour
                details, prefetched_raw = _fetch_details_and_top(db, discovery, mb_first)
                if details:
                    link.discovery_id = mb_first
            if not details:
                details, prefetched_raw = _fetch_details_and_top(db, discovery, link.discovery_id)
            prefetch_id = link.discovery_id

    library_data = None
    if source is not None and link.library_artist_id:
        library_data = source.artist_and_albums(link.library_artist_id)

    effective_discovery_id = link.discovery_id or discovery_id
    canonical_id, verified = _canonical_discovery_id(
        db, link, discovery_id, link.name or (details or {}).get("name") or ""
    )
    if canonical_id and canonical_id != effective_discovery_id:
        mb_details, mb_top = _fetch_details_and_top(db, discovery, canonical_id)
        library_titles = (library_data[1] if library_data else []) or []
        if mb_details and (verified or _discographies_overlap(mb_details, details, library_titles)):
            effective_discovery_id, details, prefetched_raw, prefetch_id = canonical_id, mb_details, mb_top, canonical_id
    if effective_discovery_id != prefetch_id:
        if effective_discovery_id:
            details, prefetched_raw = _fetch_details_and_top(db, discovery, effective_discovery_id)
        else:
            details, prefetched_raw = None, []

    raw_groups = {g: list((details or {}).get(g) or []) for g in DISCOGRAPHY_GROUPS}
    for items in raw_groups.values():
        for it in items:
            it.setdefault("item_type", "album")
            if effective_discovery_id:
                it.setdefault("artist_discovery_id", effective_discovery_id)

    name = link.name or (details or {}).get("name") or (library_data[0]["name"] if library_data else "")
    image_url = (details or {}).get("image_url") or (library_data[0].get("image_url") if library_data else None)
    summary = library_data[0] if library_data else None

    library_albums = library_data[1] if library_data else []
    matched, library_only = match_discography(raw_groups, library_albums)

    # Unmatched items, and owned albums with no files (including library_only), still need request/monitored status.
    _annotate_pending_albums(matched, library_only, library_albums, name, annotate)

    return {
        "artist": {
            "name": name,
            "image_url": image_url,
            "discovery_id": effective_discovery_id,
            "library_artist_id": link.library_artist_id,
            "mbid": link.mbid,
            "link_confidence": link.confidence,
        },
        "library": (
            {
                "artist_id": summary["artist_id"],
                "monitored": summary["monitored"],
                "album_count": summary["album_count"],
                "track_count": summary["track_count"],
                "track_file_count": summary["track_file_count"],
            }
            if summary
            else None
        ),
        "top_tracks": _shape_top_tracks(prefetched_raw, annotate, name),
        "discography": {**matched, "library_only": library_only},
    }


def warm_profile_cache(db: Database, discovery: Any, library_artist_id: str) -> bool:
    """Run by the nightly artist refresh so the first visit to an artist page is served from cache."""
    try:
        source = make_library_source(db, None)
        index = source.index()
        link = artist_links.resolve_from_library(db, discovery, str(library_artist_id), library=index)
        if not link.discovery_id:
            return False
        discovery.get_artist_details(link.discovery_id)
        _fetch_top_tracks(db, discovery, link.discovery_id)
        return True
    except (requests.RequestException, ValueError) as exc:
        logger.warning("warm_profile_cache failed for %s: %s", library_artist_id, exc)
        return False


# Fields a non-admin may see on a discography item: discovery metadata plus ownership status and counts. Anything that
# identifies or manages a library object (library ids, paths, files, quality, monitoring) is deliberately absent.
_REQUESTER_ITEM_KEYS = (
    "id", "item_type", "title", "artist", "album", "cover_url", "release_date", "record_type", "track_count",
    "status", "request_id", "request_status", "have_tracks", "total_tracks", "artist_discovery_id",
)


def _public_url(url: Any) -> Optional[str]:
    """The URL only when it is an absolute http(s) address (never one of our own ``/api/...`` art endpoints)."""
    text = str(url or "")
    return text if text.startswith(("http://", "https://")) else None


def shape_for_requester(profile: dict[str, Any]) -> dict[str, Any]:
    """Reduces a full profile to what a non-admin may see (no library ids, MBID, link data or library section)."""
    artist = profile["artist"]
    discography: dict[str, list[dict[str, Any]]] = {
        group: [{k: it[k] for k in _REQUESTER_ITEM_KEYS if k in it} for it in profile["discography"].get(group, [])]
        for group in DISCOGRAPHY_GROUPS
    }
    for items in discography.values():
        for it in items:
            if it.get("status") == "collecting":
                it["status"] = "monitored"  # "getting it myself" is an admin detail
    owned = [
        {"title": it["title"], "year": it.get("year"), "status": "in_library"}
        for it in profile["discography"].get("library_only", [])
        if int(it.get("have_tracks") or 0) > 0
    ]
    discography["library_only"] = owned
    top_tracks = [
        {**t, "status": "monitored"} if t.get("status") == "collecting" else t for t in profile["top_tracks"]
    ]
    return {
        "artist": {
            "name": artist["name"],
            "image_url": _public_url(artist.get("image_url")),
            "discovery_id": artist.get("discovery_id"),
        },
        "library": None,
        "top_tracks": top_tracks,
        "discography": discography,
    }
