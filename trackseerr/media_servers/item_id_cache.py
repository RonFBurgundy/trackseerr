"""Remembered server item ids for Jellyfin and Navidrome/Subsonic, mirroring ``PlexClient``'s item-id cache.

A song matched once through a library hit is saved as ``(server_key, "track", track_id) -> (item id, file tail)`` in
``server_item_ids``. The next playlist sync loads those ids up front and checks the song still ends in the same
album-folder/file tail, so matching skips the per-track searches. Anything stale is forgotten and searched again.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING, Any, Optional

from trackseerr.media_servers.base import MediaServerError
from trackseerr.media_servers.song_scoring import tail_two_components
from trackseerr.redaction import safe_exc
from trackseerr.server_item_store import tail_key

if TYPE_CHECKING:
    from trackseerr.media_servers.subsonic import _Song
    from trackseerr.playlist_identity import LibraryHit

logger = logging.getLogger(__name__)

_PREFETCH_CHUNK = 100


class RememberedSongIds:
    """Mixin for a ``MediaServer`` adapter: prefetch remembered song ids and save new ones.

    Subclasses set ``kind``, ``server_id`` and ``_path_field`` (the key in ``_Song.raw`` holding the file path) and
    implement :meth:`_fetch_songs_by_ids`.
    """

    kind: str
    server_id: Optional[str]
    _path_field: str = "path"
    _prefetched_songs: dict[str, "_Song"] = {}

    @property
    def server_key(self) -> Optional[str]:
        """Key for remembered item ids (``<kind>:<media_servers row id>``); None disables the cache."""
        server_id = str(self.server_id or "").strip()
        return f"{self.kind}:{server_id}" if server_id else None

    if TYPE_CHECKING:

        def _fetch_songs_by_ids(self, ids: list[str], found: "dict[str, _Song]") -> None:
            """Adapter hook: fill ``found`` (item id -> song) for ids the server still has; may raise ``MediaServerError``."""
            ...

    def _song_container_ids(self, song: "_Song") -> tuple[str, str]:
        """``(album item id, artist item id)`` of ``song`` on this server; empty strings when it does not say."""
        return "", ""

    def _song_tail(self, song: "_Song") -> Optional[tuple[str, str]]:
        return tail_two_components(str(song.raw.get(self._path_field) or ""))

    def prefetch_server_items(self, db: Optional[Any], hits: "list[LibraryHit]") -> None:
        """Load remembered songs for ``hits`` so matching can skip searching the server.

        Only songs whose path still ends in the remembered tail AND the hit's current tail are kept; anything else
        is forgotten so the normal search runs and re-learns it. Server/DB errors just skip the prefetch.
        """
        self._prefetched_songs = {}
        server_key = self.server_key
        if db is None or server_key is None:
            return
        by_track = {h.track_id: h for h in hits if h.track_id and h.file_path}
        if not by_track:
            return
        try:
            cached = db.get_server_item_ids(server_key, "track", list(by_track))
        except sqlite3.Error as e:
            logger.warning("Could not read remembered %s item ids: %s", self.kind, safe_exc(e))
            return
        stale: list[str] = []
        wanted: dict[str, tuple[str, tuple[str, str]]] = {}
        for track_id, (item_id, tail) in cached.items():
            current = tail_two_components(by_track[track_id].file_path)
            if current is None or not item_id or tail != tail_key(current):
                stale.append(track_id)
            else:
                wanted[track_id] = (item_id, current)
        self._resolve_cached_songs(wanted, stale)
        if stale:
            try:
                db.forget_server_item_ids(server_key, "track", stale)
            except sqlite3.Error as e:
                logger.warning("Could not forget stale %s item ids: %s", self.kind, safe_exc(e))

    def _resolve_cached_songs(self, wanted: dict[str, tuple[str, tuple[str, str]]], stale: list[str]) -> None:
        """Fetch ``wanted`` (track_id -> (item id, tail)); fill the prefetch map, append misses to ``stale``."""
        track_ids = list(wanted)
        for start in range(0, len(track_ids), _PREFETCH_CHUNK):
            chunk = track_ids[start : start + _PREFETCH_CHUNK]
            ids = list(dict.fromkeys(wanted[t][0] for t in chunk))
            found: dict[str, _Song] = {}
            try:
                self._fetch_songs_by_ids(ids, found)
            except MediaServerError as e:
                logger.warning("%s item prefetch failed, falling back to searching: %s", self.kind, safe_exc(e))
                return
            for track_id in chunk:
                item_id, tail = wanted[track_id]
                song = found.get(item_id)
                if song is not None and self._song_tail(song) == tail:
                    self._prefetched_songs[track_id] = song
                else:
                    stale.append(track_id)

    def _remember_song(self, db: Any, hit: "LibraryHit", tail: tuple[str, str], song: "_Song") -> None:
        server_key = self.server_key
        if server_key is None or not hit.track_id or not song.id:
            return
        try:
            db.save_server_item_id(server_key, "track", hit.track_id, str(song.id), tail_key(tail))
            album_item, artist_item = self._song_container_ids(song)
            db.remember_server_containers(server_key, hit.track_id, album_item, artist_item)
        except sqlite3.Error as e:
            logger.warning("Could not remember %s item id for track %s: %s", self.kind, hit.track_id, safe_exc(e))
