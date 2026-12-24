import logging
import threading
import time
from typing import List, Optional

import deezer
import httpx
from deezer.exceptions import DeezerAPIException, DeezerErrorResponse, DeezerForbiddenError, DeezerHTTPError

from ..models import Playlist, Track

logger = logging.getLogger(__name__)

DEEZER_UNAVAILABLE_MESSAGE = (
    "Deezer no longer allows apps to read playlists without signing in. "
    "This playlist can't be updated from Deezer."
)
# After a shutdown answer Deezer is left alone for this long so sync doesn't hammer it.
DEEZER_BACKOFF_SECONDS = 24 * 3600
_SHUTDOWN_HTTP_STATUSES = frozenset({401, 403, 410})
_SHUTDOWN_ERROR_CODES = frozenset({300})  # 300 = OAuthException; 4 (quota) and 800 (no data) are NOT shutdown
_SHUTDOWN_ERROR_TYPES = frozenset({"oauthexception"})
_SHUTDOWN_TEXT = ("no longer available", "no longer supported", "has been shut down", "deprecated")

_flag_lock = threading.Lock()
_unavailable_until = 0.0


class DeezerApiUnavailable(DeezerAPIException):
    """Deezer has stopped answering unauthenticated playlist reads (the January 2027 change)."""

    def __init__(self, message: str = DEEZER_UNAVAILABLE_MESSAGE) -> None:
        super().__init__(message)
        self.message = message


def playlists_unavailable() -> bool:
    """True while the 24-hour Deezer back-off from a shutdown answer is active."""
    with _flag_lock:
        return time.monotonic() < _unavailable_until


def reset_unavailable() -> None:
    global _unavailable_until
    with _flag_lock:
        _unavailable_until = 0.0


def _mark_unavailable() -> None:
    """Sets the back-off; logs the one warning only when the flag was not already set."""
    global _unavailable_until
    with _flag_lock:
        already = time.monotonic() < _unavailable_until
        _unavailable_until = time.monotonic() + DEEZER_BACKOFF_SECONDS
    if not already:
        logger.warning("%s Pausing Deezer playlist reads for 24 hours.", DEEZER_UNAVAILABLE_MESSAGE)


def _is_shutdown_answer(exc: BaseException) -> bool:
    if isinstance(exc, DeezerForbiddenError):
        return True
    if isinstance(exc, DeezerHTTPError):
        return bool(exc.args) and exc.args[0] in _SHUTDOWN_HTTP_STATUSES
    if isinstance(exc, DeezerErrorResponse):
        body = exc.json_data.get("error") if isinstance(exc.json_data, dict) else None
        if not isinstance(body, dict):
            return False
        code = body.get("code")
        if isinstance(code, int) and code in _SHUTDOWN_ERROR_CODES:
            return True
        if str(body.get("type", "")).lower() in _SHUTDOWN_ERROR_TYPES:
            return True
        message = str(body.get("message", "")).lower()
        return any(marker in message for marker in _SHUTDOWN_TEXT)
    return False


_PROBE_URL = "https://api.deezer.com/chart/0/playlists?limit=1"
PRIVATE_PLAYLIST_MESSAGE = "This Deezer playlist is private or unavailable."


def _public_probe_confirms_shutdown() -> bool:
    """One public request: only if it is refused too (or answers with an OAuth error) is Deezer really closed."""
    try:
        resp = httpx.get(_PROBE_URL, timeout=10.0)
    except httpx.HTTPError as exc:
        logger.warning("Deezer public probe failed (%s); not treating a 401/403 as a shutdown", exc)
        return False
    if resp.status_code in _SHUTDOWN_HTTP_STATUSES:
        return True
    try:
        body = resp.json()
    except ValueError:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return False
    return error.get("code") in _SHUTDOWN_ERROR_CODES or str(error.get("type", "")).lower() in _SHUTDOWN_ERROR_TYPES


def _is_auth_status_only(exc: BaseException) -> bool:
    """A bare 401/403 (could be one private playlist), as opposed to 410 or an OAuth body."""
    if isinstance(exc, DeezerForbiddenError):
        return True
    return isinstance(exc, DeezerHTTPError) and bool(exc.args) and exc.args[0] in (401, 403)


def _ensure_available() -> None:
    if playlists_unavailable():
        raise DeezerApiUnavailable()


def _raise_if_shutdown(exc: BaseException) -> None:
    """Turns a shutdown answer into DeezerApiUnavailable (and starts the back-off); other errors pass through."""
    if isinstance(exc, DeezerApiUnavailable):
        raise exc
    if _is_shutdown_answer(exc):
        if _is_auth_status_only(exc) and not _public_probe_confirms_shutdown():
            logger.warning("%s (Deezer answered %s)", PRIVATE_PLAYLIST_MESSAGE, exc)
            return
        _mark_unavailable()
        raise DeezerApiUnavailable() from exc


class DeezerClient:
    """Manages interactions with Deezer API using modern deezer-python."""

    def __init__(self):
        self.client = deezer.Client()
        logger.info("Initialized Deezer API client")

    def get_user_playlists(self, user_id: str, suffix: str = "") -> List[Playlist]:
        """Fetch all public playlists for a Deezer numerical user ID."""
        _ensure_available()
        playlists = []
        logger.info("Fetching playlists for Deezer user: %s", user_id)
        try:
            user = self.client.get_user(user_id)
            for item in user.get_playlists():
                title = getattr(item, "title", None) or (item.as_dict().get("title") if hasattr(item, "as_dict") else "")
                pl_id = str(getattr(item, "id", None) or (item.as_dict().get("id") if hasattr(item, "as_dict") else ""))
                desc = getattr(item, "description", None) or (item.as_dict().get("description", "") if hasattr(item, "as_dict") else "")
                poster = (
                    getattr(item, "picture_big", None)
                    or getattr(item, "picture_medium", "")
                    or (item.as_dict().get("picture_big", "") if hasattr(item, "as_dict") else "")
                )

                if pl_id and title:
                    playlists.append(
                        Playlist(
                            id=pl_id,
                            name=f"{title}{suffix}",
                            description=desc or "",
                            poster=poster or "",
                        )
                    )
            logger.info("Retrieved %d playlists for Deezer user '%s'", len(playlists), user_id)
        except Exception as e:
            _raise_if_shutdown(e)
            logger.error("Failed to retrieve Deezer playlists for user '%s': %s", user_id, e)

        return playlists

    def get_playlist_by_id(self, playlist_id: str, suffix: str = "") -> Optional[Playlist]:
        """Fetch metadata for a single Deezer playlist by numerical ID."""
        _ensure_available()
        try:
            pl = self.client.get_playlist(playlist_id)
            title = getattr(pl, "title", None) or (pl.as_dict().get("title") if hasattr(pl, "as_dict") else "")
            desc = getattr(pl, "description", None) or (pl.as_dict().get("description", "") if hasattr(pl, "as_dict") else "")
            poster = (
                getattr(pl, "picture_big", None)
                or getattr(pl, "picture_medium", "")
                or (pl.as_dict().get("picture_big", "") if hasattr(pl, "as_dict") else "")
            )
            return Playlist(
                id=str(playlist_id),
                name=f"{title}{suffix}",
                description=desc or "",
                poster=poster or "",
            )
        except Exception as e:
            _raise_if_shutdown(e)
            logger.error("Failed to fetch Deezer playlist with ID '%s': %s", playlist_id, e)
            return None

    def get_playlist_tracks(self, playlist_id: str) -> List[Track]:
        """Fetch all tracks for a Deezer playlist."""
        _ensure_available()
        tracks = []
        try:
            pl = self.client.get_playlist(playlist_id)
            raw_tracks = getattr(pl, "tracks", None)
            if raw_tracks is None and hasattr(pl, "get_tracks"):
                raw_tracks = pl.get_tracks()

            if raw_tracks:
                for item in raw_tracks:
                    title = getattr(item, "title", None) or (item.as_dict().get("title") if hasattr(item, "as_dict") else "")
                    artist_obj = getattr(item, "artist", None)
                    if artist_obj and hasattr(artist_obj, "name"):
                        artist = artist_obj.name
                    elif isinstance(artist_obj, dict):
                        artist = artist_obj.get("name", "Unknown Artist")
                    else:
                        artist = "Unknown Artist"

                    album_obj = getattr(item, "album", None)
                    if album_obj and hasattr(album_obj, "title"):
                        album = album_obj.title
                    elif isinstance(album_obj, dict):
                        album = album_obj.get("title", "")
                    else:
                        album = ""

                    url = getattr(item, "link", None) or (item.as_dict().get("link", "") if hasattr(item, "as_dict") else "")

                    if title:
                        raw_duration = getattr(item, "duration", None)
                        duration = float(raw_duration) if isinstance(raw_duration, (int, float)) else None
                        raw_isrc = getattr(item, "isrc", None)
                        if not raw_isrc and hasattr(item, "as_dict"):
                            raw_isrc = item.as_dict().get("isrc")
                        isrc = raw_isrc.strip().upper() if isinstance(raw_isrc, str) and raw_isrc.strip() else None
                        tracks.append(
                            Track(
                                title=title,
                                artist=artist,
                                album=album,
                                url=url or "",
                                duration_seconds=duration,
                                isrc=isrc,
                            )
                        )

            logger.debug("Fetched %d tracks for Deezer playlist '%s'", len(tracks), playlist_id)
        except Exception as e:
            _raise_if_shutdown(e)
            logger.error("Failed to fetch tracks for Deezer playlist '%s': %s", playlist_id, e)

        return tracks

    def fetch_all_playlists(
        self,
        user_id: Optional[str] = None,
        playlist_ids: Optional[List[str]] = None,
        suffix: str = "",
    ) -> List[Playlist]:
        """Fetch all targeted playlists (user + explicit IDs) and populate tracks."""
        collected: List[Playlist] = []
        seen_ids = set()

        if user_id:
            user_playlists = self.get_user_playlists(user_id, suffix=suffix)
            for p in user_playlists:
                if p.id not in seen_ids:
                    seen_ids.add(p.id)
                    collected.append(p)

        if playlist_ids:
            for pid in playlist_ids:
                if pid not in seen_ids:
                    p = self.get_playlist_by_id(pid, suffix=suffix)
                    if p:
                        seen_ids.add(p.id)
                        collected.append(p)

        for pl in collected:
            pl.tracks = self.get_playlist_tracks(pl.id)

        return collected
