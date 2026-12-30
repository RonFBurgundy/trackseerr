import csv
import logging
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Optional, Tuple

import plexapi
import requests
import urllib.parse
import urllib3
from plexapi.exceptions import BadRequest, NotFound, PlexApiException, Unauthorized
from plexapi.myplex import MyPlexAccount
from plexapi.server import PlexServer

import trackseerr
import trackseerr.auth
import trackseerr.config

from ..censored import censored_pattern, search_text
from ..models import Playlist, SyncResult, Track
from ..security import is_safe_image_url, safe_data_path
from ..server_item_store import tail_key

if TYPE_CHECKING:
    from ..playlist_identity import LibraryHit, MusicBrainzBudget
from ..media_match import artist_matches, norm_name, title_rank
from ..missing_csv import delete_missing_csv, write_missing_csv
from ..redaction import redact_text, safe_exc
from ..storage_common import clean_library_name

logger = logging.getLogger(__name__)


def clean_title(title: str) -> str:
    """Strip remaster info, feature tags, and bracketed metadata for fallback search."""
    # Remove text in parentheses or brackets mentioning remaster, live, bonus, feat, etc.
    cleaned = re.sub(
        r"[\(\[](.*?)(remaster|remix|feat|ft\.|live|deluxe|version|edition|mono|stereo|anniversary)(.*?)[\)\]]",
        "",
        title,
        flags=re.IGNORECASE,
    )
    # Remove trailing ' - Remastered...' or ' - 2011 Remaster' or ' - Live...'
    cleaned = re.sub(
        r"\s*-\s*(?:\d{4}\s+)?(remastered|remaster|live|deluxe|radio edit|mono|stereo).*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    # If title has parentheses without tags, also strip for clean fallback
    cleaned = re.sub(r"[\(\[].*?[\)\]]", "", cleaned)
    return cleaned.strip()


PLEX_ERRORS = (NotFound, BadRequest, Unauthorized, requests.exceptions.RequestException)


class PlaylistProtectedError(Exception):
    """Raised when a sync/copy would overwrite a playlist TrackSeerr must not touch."""


class MixNotFoundError(Exception):
    """Raised when a Plexamp mix cannot be resolved (or has no tracks)."""


def is_smart_playlist(playlist: Any) -> bool:
    """True only when Plex explicitly reports the playlist as smart."""
    return getattr(playlist, "smart", False) is True


def _as_utc(value: datetime) -> datetime:
    """Normalise to an aware UTC datetime. Naive values: Plex's are local time, so treat naive as local."""
    if value.tzinfo is None:
        value = value.astimezone()
    return value.astimezone(timezone.utc)


def _parse_sqlite_utc(value: Any) -> Optional[datetime]:
    """Parse a SQLite CURRENT_TIMESTAMP string (UTC) into an aware datetime, or None when unparseable."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def classify_playlist_owner(
    db: Any, plex_user: str, title: str, smart: bool, added_at: Optional[datetime] = None
) -> str:
    """Classify a first-seen playlist.

    smart -> plexamp. A title match against a TrackSeerr playlist targeting this user counts only when that row
    was actually synced before (``last_synced_at`` set) and the Plex playlist (when ``added_at`` is known) was not
    created before the row. Otherwise -> user.
    """
    if smart:
        return "plexamp"
    try:
        match = db.find_playlist_by_name_for_username(title, plex_user) if db is not None else None
    except sqlite3.Error as e:
        logger.warning("Could not check legacy TrackSeerr playlists for '%s': %s", title, e)
        return "user"
    if not match or not match.get("last_synced_at"):
        return "user"
    if isinstance(added_at, datetime):
        created = _parse_sqlite_utc(match.get("created_at"))
        if created is not None and _as_utc(added_at) < created:
            return "user"
    return "trackseerr"


_WARNED_MISSING_SECTIONS: set[tuple[str, str]] = set()


def music_sections(server: Any, preferred: Optional[str] = None) -> list[Any]:
    """Return all artist sections from server.

    If ``preferred`` is set and matches a music section title (case-insensitive),
    return it first (or only it, where callers use one section). If ``preferred`` is set
    but not found, log a WARNING once naming the available music section titles and fall back
    to the first music section.
    """
    if server is None or not hasattr(server, "library"):
        return []
    sections = [s for s in server.library.sections() if getattr(s, "type", "") == "artist"]
    if not sections:
        return []
    pref = (preferred or "").strip()
    if not pref:
        return sections
    target = pref.lower()
    matching: list[Any] = []
    others: list[Any] = []
    for s in sections:
        title = str(getattr(s, "title", "") or "").strip().lower()
        if title == target:
            matching.append(s)
        else:
            others.append(s)
    if matching:
        return matching + others

    server_key = str(getattr(server, "machineIdentifier", "") or getattr(server, "_baseurl", "") or id(server))
    warn_key = (server_key, target)
    if warn_key not in _WARNED_MISSING_SECTIONS:
        _WARNED_MISSING_SECTIONS.add(warn_key)
        available = [str(getattr(s, "title", "") or "") for s in sections]
        logger.warning(
            "Configured Plex music section '%s' not found. Available music sections: %s. Falling back to '%s'.",
            pref,
            ", ".join(repr(t) for t in available) if available else "none",
            getattr(sections[0], "title", "") if sections else "none",
        )
    return sections


def _search_section_tracks(section: Any, clean_query: str, limit: int) -> list[Any]:
    """Execute split, title, and artist queries against a Plex music section."""
    results: list[Any] = []
    words = clean_query.split()

    # (c) multi-word split queries: artist prefix and title suffix (at most 3 splits)
    if len(words) > 1:
        num_splits = min(len(words) - 1, 3)
        for i in range(1, num_splits + 1):
            artist_prefix = " ".join(words[:i])
            title_suffix = " ".join(words[i:])
            try:
                split_res = section.searchTracks(title=title_suffix, filters={"artist.title": artist_prefix})
                if split_res:
                    results.extend(split_res)
            except PLEX_ERRORS as e:
                logger.warning(
                    "Plex split search ('%s' / '%s') failed: %s",
                    artist_prefix,
                    title_suffix,
                    safe_exc(e),
                )

    # (a) title matches
    try:
        title_res = section.searchTracks(title=clean_query, maxresults=limit)
        if title_res:
            results.extend(title_res)
    except PLEX_ERRORS as e:
        logger.warning("Plex title search ('%s') failed: %s", clean_query, safe_exc(e))

    # (b) artist matches
    try:
        artist_res = section.searchTracks(filters={"artist.title": clean_query}, maxresults=limit)
        if artist_res:
            results.extend(artist_res)
    except PLEX_ERRORS as e:
        logger.warning("Plex artist search ('%s') failed: %s", clean_query, safe_exc(e))

    return results


_PLEXAPI_IDENTITY_SET = False
_LOCAL_ACCOUNT_TTL = 600.0
_SERVER_TOKEN_WARNING = (
    "PLEX_TOKEN is the Plex server's own token. "
    "Use a token from your own Plex sign-in instead; see docs/CONFIGURATION.md"
)
_UNCONFIRMED_TOKEN_WARNING = (
    "TrackSeerr can't confirm PLEX_TOKEN is your own Plex sign-in token, so it won't contact plex.tv with it. "
    "Home users come from your Plex server only. To fix this, use Sign in with Plex under "
    "Settings → Media Management → Media Server."
)


class PlexCloudCallsBlocked(PlexApiException):
    """Raised when a plex.tv call is blocked because PLEX_TOKEN is not confirmed as an account token."""


class PlexAccountNotOwner(PlexApiException):
    """Raised when a signed-in Plex account does not own the Plex server TrackSeerr uses."""


def _set_plexapi_identity() -> None:
    """Configure PlexAPI's client identity headers once per process."""
    global _PLEXAPI_IDENTITY_SET
    if _PLEXAPI_IDENTITY_SET:
        return
    plexapi.X_PLEX_PRODUCT = "TrackSeerr"
    plexapi.X_PLEX_DEVICE_NAME = "TrackSeerr"
    plexapi.X_PLEX_VERSION = trackseerr.__version__
    plexapi.X_PLEX_PROVIDES = "controller"
    plexapi.X_PLEX_IDENTIFIER = trackseerr.auth.DEFAULT_CLIENT_IDENTIFIER
    # Mutate in place because plexapi.server and plexapi.myplex bind BASE_HEADERS at import time.
    plexapi.BASE_HEADERS.clear()
    plexapi.BASE_HEADERS.update(plexapi.reset_base_headers())
    _PLEXAPI_IDENTITY_SET = True


class PlexClient:
    """Manages interactions with the Plex Media Server."""

    server_id: Optional[str] = None
    legacy_overrides: bool = True

    def __init__(
        self,
        base_url: str,
        token: str,
        verify_ssl: bool = True,
        timeout: int = 30,
        music_section: Optional[str] = None,
        account_token: Optional[str] = None,
    ):
        self.base_url = base_url
        self.token = token
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self.music_section = music_section
        self._account_token_override = account_token
        self._local_account_cache: Optional[tuple[float, dict[str, str]]] = None
        self._cloud_names_cache: Optional[tuple[float, frozenset[str]]] = None
        self._sections_cache: Optional[list[Any]] = None
        self._prefetched_items: dict[str, object] = {}
        self._server_token_warned = False
        self._token_confirmed: bool = (
            os.environ.get("PLEX_TOKEN_CONFIRMED", "").strip().lower() in ("1", "true", "yes", "on")
        )

        _set_plexapi_identity()

        session = requests.Session()
        if not verify_ssl:
            session.verify = False
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            logger.warning("Plex SSL verification disabled (verify=False)")
        self._session = session

        try:
            self.server = PlexServer(base_url, token, session=session, timeout=timeout)
            logger.info("Successfully connected to Plex Server: %s", getattr(self.server, "friendlyName", base_url))
        except Exception as e:
            logger.error("Failed to connect to Plex Server at %s: %s", redact_text(base_url), safe_exc(e))
            raise

    @property
    def account_token(self) -> str:
        """Signed-in Plex owner account token for plex.tv calls (empty when none is connected)."""
        if self._account_token_override is not None:
            return self._account_token_override
        return trackseerr.config.get_plex_account_token()

    @property
    def machine_identifier(self) -> str:
        """Return the unique machine identifier of the Plex Media Server."""
        return str(getattr(self.server, "machineIdentifier", "") or "")

    def _local_account(self) -> dict[str, str]:
        """Query the local PMS /myplex/account endpoint (never plex.tv), cached for 10 minutes."""
        now = time.monotonic()
        if self._local_account_cache is not None:
            cached_at, cached_val = self._local_account_cache
            if now - cached_at < _LOCAL_ACCOUNT_TTL:
                return cached_val
        try:
            el = self.server.query("/myplex/account")
            attrib = getattr(el, "attrib", None)
            def _str_attr(key: str) -> str:
                val = attrib.get(key) if isinstance(attrib, dict) else None
                return val if isinstance(val, str) else ""

            result = {
                "username": _str_attr("username"),
                "auth_token": _str_attr("authToken"),
            }
            if email := _str_attr("email"):
                result["email"] = email
            if title := _str_attr("title"):
                result["title"] = title
        except (PlexApiException, requests.RequestException, AttributeError) as e:
            logger.warning("Could not query local /myplex/account: %s", safe_exc(e))
            result = {}
        self._local_account_cache = (now, result)
        return result

    @property
    def token_kind(self) -> str:
        """Classify PLEX_TOKEN as 'server', 'account', or 'unknown' (fail-closed)."""
        auth_token = self._local_account().get("auth_token", "")
        if auth_token:
            if auth_token == self.token:
                return "server"
            return "account"
        if self._token_confirmed:
            return "account"
        return "unknown"

    @property
    def cloud_calls_allowed(self) -> bool:
        """True when an account token is connected or PLEX_TOKEN is known (or confirmed) not to be the server's own token."""
        return bool(self.account_token) or self.token_kind == "account"

    @property
    def uses_server_token(self) -> bool:
        """True when PLEX_TOKEN matches the Plex server's own PlexOnlineToken."""
        return self.token_kind == "server"

    def token_warning(self) -> Optional[str]:
        """Return a warning message if PLEX_TOKEN is the server's own token or unconfirmed, else None."""
        kind = self.token_kind
        if kind == "server":
            if self.account_token:
                return (
                    "PLEX_TOKEN is the Plex server's own token. "
                    "Local server calls with it are fine and plex.tv calls use your signed-in Plex account, "
                    "but replacing PLEX_TOKEN with a sign-in token is still recommended; see docs/CONFIGURATION.md"
                )
            return _SERVER_TOKEN_WARNING
        if self.account_token:
            return None
        if kind == "unknown":
            return _UNCONFIRMED_TOKEN_WARNING
        return None

    def _cloud_account(self) -> MyPlexAccount:
        """Return a MyPlexAccount built with the connected account token, or the server's token when allowed."""
        if not self.cloud_calls_allowed:
            raise PlexCloudCallsBlocked(
                "plex.tv calls are blocked because no Plex account is connected and PLEX_TOKEN is unconfirmed."
            )
        token = self.account_token
        if token:
            return MyPlexAccount(token=token, session=self._session, timeout=self.timeout)
        return self.server.myPlexAccount()

    def verify_account_owns_server(self, token: str) -> str:
        """Verify ``token`` belongs to the Plex account owning this Plex server. Returns ``account.username``."""
        account = MyPlexAccount(token=token, session=self._session, timeout=self.timeout)
        target_id = str(getattr(self.server, "machineIdentifier", "") or "").strip()
        resources = account.resources() or []
        match = next(
            (r for r in resources if str(getattr(r, "clientIdentifier", "") or "").strip() == target_id),
            None,
        )
        owned_val = getattr(match, "owned", False) if match is not None else False
        is_owner = (
            owned_val.strip().lower() in ("1", "true")
            if isinstance(owned_val, str)
            else bool(owned_val)
        )
        if not target_id or match is None or not is_owner:
            raise PlexAccountNotOwner(
                "This Plex account doesn't own the Plex server TrackSeerr uses. Sign in as the server owner."
            )
        return str(getattr(account, "username", "") or "")

    def _get_home_users_local(self) -> List[dict]:
        """Build home users list from local PMS endpoints without contacting plex.tv."""
        if not self._server_token_warned:
            warning = _SERVER_TOKEN_WARNING if self.token_kind == "server" else _UNCONFIRMED_TOKEN_WARNING
            logger.warning(warning)
            self._server_token_warned = True

        local_username = self._local_account().get("username", "")
        admin_name = local_username or str(getattr(self.server, "friendlyName", "Admin") or "Admin")
        home_users: List[dict] = [
            {
                "id": trackseerr.config.PLEX_PLACEHOLDER_OWNER_ID,
                "username": admin_name,
                "email": "",
                "thumb": "",
                "is_admin": True,
            }
        ]
        try:
            accounts = self.server.systemAccounts()
        except Exception as e:
            logger.warning("Could not retrieve local systemAccounts: %s", safe_exc(e))
            return home_users

        for acct in accounts or []:
            acct_id = getattr(acct, "id", None)
            if acct_id in (0, 1, "0", "1"):
                continue
            name = str(getattr(acct, "name", "") or "")
            if not name or name.lower() == admin_name.lower():
                continue
            home_users.append(
                {
                    "id": str(acct_id) if acct_id is not None else name,
                    "username": name,
                    "email": "",
                    "thumb": "",
                    "is_admin": False,
                }
            )
        return home_users

    def list_account_user_ids(self) -> Tuple[set[str], set[str]]:
        """Every Plex account on the sign-in server's plex.tv account: (ids, lowercase usernames).

        Unlike ``get_home_users`` this never degrades to "just the admin": any plex.tv failure raises
        (``PlexApiException`` / ``requests.RequestException`` / ``PlexCloudCallsBlocked``), so a caller can tell
        "Plex could not be reached" from "these users are gone".
        """
        account = self._cloud_account()
        ids: set[str] = {str(getattr(account, "id", "") or "")}
        names: set[str] = {str(getattr(account, "username", "") or "").lower()}
        users_attr = getattr(account, "users", None)
        users_list = users_attr() if callable(users_attr) else list(users_attr or [])
        for u in users_list:
            ids.add(str(getattr(u, "id", "") or ""))
            for attr in ("username", "title", "name"):
                value = getattr(u, attr, None)
                if value:
                    names.add(str(value).lower())
        ids.discard("")
        names.discard("")
        return ids, names

    def get_home_users(self) -> List[dict]:
        """Retrieve all Plex Home and managed users including the admin user.

        Queries self.server.myPlexAccount().users and includes the admin user
        (self.server.myPlexAccount().username). Handles non-PlexPass or non-PlexHome
        configurations gracefully.

        Returns:
            List of dicts: [{'id': ..., 'username': ..., 'email': ..., 'thumb': ..., 'is_admin': ...}, ...]
        """
        if not self.cloud_calls_allowed:
            return self._get_home_users_local()

        home_users: List[dict] = []
        try:
            account = self._cloud_account()
        except Exception as e:
            logger.warning("Could not access myPlexAccount (non-PlexPass or offline): %s", safe_exc(e))
            admin_name = str(getattr(self.server, "friendlyName", "Admin") or "Admin")
            return [
                {
                    "id": trackseerr.config.PLEX_PLACEHOLDER_OWNER_ID,
                    "username": admin_name,
                    "email": "",
                    "thumb": "",
                    "is_admin": True,
                }
            ]

        # Admin user
        admin_username = str(getattr(account, "username", "") or "Admin")
        admin_id = str(getattr(account, "id", "") or trackseerr.config.PLEX_PLACEHOLDER_OWNER_ID)
        admin_email = str(getattr(account, "email", "") or "")
        admin_thumb = str(getattr(account, "thumb", "") or "")
        home_users.append(
            {
                "id": admin_id,
                "username": admin_username,
                "email": admin_email,
                "thumb": admin_thumb,
                "is_admin": True,
            }
        )

        # Home / managed users
        try:
            users_attr = getattr(account, "users", None)
            if callable(users_attr):
                users_list = users_attr()
            elif isinstance(users_attr, (list, tuple)):
                users_list = list(users_attr)
            else:
                users_list = []

            for u in users_list:
                u_name = (
                    getattr(u, "username", None)
                    or getattr(u, "title", None)
                    or getattr(u, "name", "")
                )
                if not u_name:
                    continue
                # Skip duplicate admin entry if present in users
                if str(u_name).lower() == admin_username.lower():
                    continue
                u_id = str(getattr(u, "id", "") or u_name)
                u_email = str(getattr(u, "email", "") or "")
                u_thumb = str(getattr(u, "thumb", "") or "")
                home_users.append(
                    {
                        "id": u_id,
                        "username": str(u_name),
                        "email": u_email,
                        "thumb": u_thumb,
                        "is_admin": False,
                    }
                )
        except Exception as e:
            logger.warning("Could not retrieve home users from myPlexAccount: %s", safe_exc(e))

        return home_users

    @staticmethod
    def _tail_two_components(path: str) -> Optional[Tuple[str, str]]:
        """Return the last two path components (album folder, file name) after normalising separators."""
        parts = [p for p in str(path).replace("\\", "/").split("/") if p]
        if len(parts) < 2:
            return None
        return (parts[-2], parts[-1])

    def _sections(self) -> list[Any]:
        """Return cached Plex music sections, or an empty list on Plex/network error."""
        if self._sections_cache is not None:
            return self._sections_cache
        try:
            sections = music_sections(self.server, self.music_section)
        except (PlexApiException, requests.RequestException) as e:
            logger.warning("Failed to list Plex music sections: %s", safe_exc(e))
            return []
        self._sections_cache = sections
        return sections

    def _artist_scoped_tracks(self, title: str, artist: str) -> list[object]:
        """Search each music section for tracks matching title and artist, falling back if filters fail."""
        if not title:
            return []
        results: list[object] = []
        for section in self._sections():
            try:
                if artist:
                    try:
                        found = section.searchTracks(
                            title=title,
                            filters={"artist.title": artist},
                            maxresults=25,
                        )
                    except (BadRequest, TypeError):
                        found = section.searchTracks(title=title, maxresults=50)
                else:
                    found = section.searchTracks(title=title, maxresults=50)
                if found:
                    results.extend(found)
            except (PlexApiException, requests.RequestException) as e:
                logger.debug("Section track search failed for '%s' - '%s': %s", artist, title, safe_exc(e))
        return results

    def _match_tail(self, candidates: Any, target_tail: Tuple[str, str]) -> Optional[object]:
        """Return the first candidate track whose media part shares ``target_tail``."""
        for candidate in candidates or []:
            for media in getattr(candidate, "media", None) or []:
                for part in getattr(media, "parts", None) or []:
                    part_file = getattr(part, "file", None)
                    if part_file and self._tail_two_components(str(part_file)) == target_tail:
                        return candidate
        return None

    def _plex_item_from_albums(self, hit: "LibraryHit", target_tail: Tuple[str, str]) -> Optional[object]:
        """Look up ``hit.album`` in music sections and match track media part tails."""
        if not hit.album:
            return None
        for section in self._sections():
            try:
                albums = section.searchAlbums(title=hit.album, maxresults=10)
            except (PlexApiException, requests.RequestException) as e:
                logger.debug("Section album search failed for '%s': %s", hit.album, safe_exc(e))
                continue
            for album in albums or []:
                parent_title = str(getattr(album, "parentTitle", "") or "")
                if hit.artist and not artist_matches(parent_title, hit.artist):
                    continue
                try:
                    tracks = album.tracks()
                except (PlexApiException, requests.RequestException) as e:
                    logger.debug("Album tracks fetch failed for '%s': %s", hit.album, safe_exc(e))
                    continue
                matched = self._match_tail(tracks, target_tail)
                if matched is not None:
                    return matched
        return None

    @property
    def server_key(self) -> Optional[str]:
        """Key for remembered item ids (``plex:<machineIdentifier>``); None disables the cache."""
        machine_id = self.machine_identifier.strip()
        return f"plex:{machine_id}" if machine_id else None

    def _fetch_items_by_key(self, keys: list[str]) -> list[object]:
        """Fetch Plex items by ratingKey in one request; per-key fetch when the batch is rejected."""
        try:
            return list(self.server.fetchItems("/library/metadata/" + ",".join(keys)) or [])
        except Unauthorized:
            raise  # a subclass of BadRequest, but never a per-item problem
        except (NotFound, BadRequest) as e:
            logger.debug("Batch Plex item fetch rejected (%s); fetching %d item(s) one by one", safe_exc(e), len(keys))
        items: list[object] = []
        for key in keys:
            try:
                items.append(self.server.fetchItem(int(key)))
            except Unauthorized:
                raise
            except (NotFound, BadRequest, ValueError):
                continue
        return items

    def prefetch_server_items(self, db: Optional[Any], hits: List["LibraryHit"]) -> None:
        """Load remembered Plex items for ``hits`` (100 per request) so matching can skip searching Plex.

        Only items whose media part still ends in the remembered tail AND the hit's current tail are kept; anything
        else is forgotten so the normal search runs and re-learns it. Plex/DB errors just skip the prefetch.
        """
        self._prefetched_items = {}
        server_key = self.server_key
        if db is None or server_key is None:
            return
        by_track = {h.track_id: h for h in hits if h.track_id and h.file_path}
        if not by_track:
            return
        try:
            cached = db.get_server_item_ids(server_key, "track", list(by_track))
        except sqlite3.Error as e:
            logger.warning("Could not read remembered Plex item ids: %s", safe_exc(e))
            return
        stale: list[str] = []
        wanted: dict[str, Tuple[str, Tuple[str, str]]] = {}
        for track_id, (item_id, tail) in cached.items():
            current = self._tail_two_components(by_track[track_id].file_path)
            if current is None or not item_id or tail != tail_key(current):
                stale.append(track_id)
            else:
                wanted[track_id] = (item_id, current)
        self._resolve_cached_items(wanted, stale)
        if stale:
            try:
                db.forget_server_item_ids(server_key, "track", stale)
            except sqlite3.Error as e:
                logger.warning("Could not forget stale Plex item ids: %s", safe_exc(e))

    def _resolve_cached_items(self, wanted: dict[str, Tuple[str, Tuple[str, str]]], stale: list[str]) -> None:
        """Fetch ``wanted`` (track_id -> (ratingKey, tail)) from Plex; fill the prefetch map, append misses to ``stale``."""
        track_ids = list(wanted)
        for start in range(0, len(track_ids), 100):
            chunk = track_ids[start : start + 100]
            keys = list(dict.fromkeys(wanted[t][0] for t in chunk))
            try:
                fetched = self._fetch_items_by_key(keys)
            except (PlexApiException, requests.RequestException) as e:
                logger.warning("Plex item prefetch failed, falling back to searching: %s", safe_exc(e))
                return
            by_key = {str(getattr(i, "ratingKey", "")): i for i in fetched}
            for track_id in chunk:
                item_id, tail = wanted[track_id]
                item = by_key.get(item_id)
                if item is not None and self._match_tail([item], tail) is not None:
                    self._prefetched_items[track_id] = item
                else:
                    stale.append(track_id)

    def _remember_item(self, db: Any, hit: "LibraryHit", tail: Tuple[str, str], item: object) -> None:
        server_key = self.server_key
        rating_key = getattr(item, "ratingKey", None)
        if server_key is None or not hit.track_id or rating_key in (None, ""):
            return
        try:
            db.save_server_item_id(server_key, "track", hit.track_id, str(rating_key), tail_key(tail))
            db.remember_server_containers(
                server_key,
                hit.track_id,
                str(getattr(item, "parentRatingKey", "") or ""),
                str(getattr(item, "grandparentRatingKey", "") or ""),
            )
        except sqlite3.Error as e:
            logger.warning("Could not remember Plex item id for track %s: %s", hit.track_id, safe_exc(e))

    def _plex_item_for_file(self, hit: "LibraryHit", db: Optional[Any] = None) -> Optional[object]:
        """Find the Plex track for ``hit``: prefetched/remembered id first, else search by album-folder/file tail."""
        target_tail = self._tail_two_components(hit.file_path)
        if target_tail is None or not hit.title:
            return None
        prefetched = self._prefetched_items.get(hit.track_id)
        if prefetched is not None:
            return prefetched
        item = self._search_item_for_file(hit, target_tail)
        if item is not None and db is not None:
            self._remember_item(db, hit, target_tail, item)
        return item

    def _search_item_for_file(self, hit: "LibraryHit", target_tail: Tuple[str, str]) -> Optional[object]:
        """Search Plex for the track whose media part file shares ``target_tail``."""
        album_match = self._plex_item_from_albums(hit, target_tail)
        if album_match is not None:
            return album_match
        scoped_match = self._match_tail(self._artist_scoped_tracks(hit.title, hit.artist), target_tail)
        if scoped_match is not None:
            return scoped_match
        try:
            candidates = self.server.search(hit.title, mediatype="track", limit=10)
        except BadRequest as e:
            logger.debug("BadRequest searching for library hit %s: %s", hit.title, safe_exc(e))
            return None
        return self._match_tail(candidates, target_tail)

    def _match_by_isrc(self, track: Track, db: Optional[Any]) -> Optional[object]:
        if db is None or not track.isrc:
            return None
        from ..playlist_identity import find_by_isrc

        try:
            hit = find_by_isrc(db, track.isrc)
        except sqlite3.Error as e:
            logger.debug("ISRC lookup failed for '%s': %s", track.title, safe_exc(e))
            return None
        if hit is None:
            return None
        item = self._plex_item_for_file(hit, db)
        if item is not None:
            logger.debug("Matched '%s - %s' by ISRC", track.artist, track.title)
        return item

    def _match_override(self, track: Track, db: Optional[Any]) -> Optional[object]:
        if db is None:
            return None
        try:
            override = db.get_match_override(
                track.title,
                track.artist,
                server_id=self.server_id,
                use_legacy=self.legacy_overrides,
            )
            if override and override.get("plex_rating_key"):
                target_key = int(override["plex_rating_key"])
                fetched = self.server.fetchItem(target_key)
                if fetched:
                    logger.debug("Applied match memory override for '%s - %s'", track.artist, track.title)
                    return fetched
        except Exception as e:
            logger.debug("Failed match override fetch for '%s': %s", track.title, safe_exc(e))
        return None

    def _match_library_pin(self, track: Track, db: Optional[Any]) -> Optional[object]:
        if db is None or not hasattr(db, "get_library_pin"):
            return None
        try:
            hit = db.get_library_pin(track.title, track.artist)
        except (sqlite3.Error, AttributeError, TypeError, ValueError) as e:
            logger.debug("Library pin lookup failed for '%s': %s", track.title, safe_exc(e))
            return None
        if hit is None:
            return None
        try:
            item = self._plex_item_for_file(hit, db)
        except (PlexApiException, requests.RequestException) as e:
            logger.warning("Library pin resolution failed for '%s': %s", track.title, safe_exc(e))
            return None
        if item is not None:
            logger.debug("Applied library match pin for '%s - %s'", track.artist, track.title)
        return item

    def _search_plex_track(self, track: Track, threshold: float) -> Optional[object]:
        """Search Plex by title, cleaned title, artist-scoped title, and censored pattern."""
        candidates = []
        try:
            candidates = self.server.search(track.title, mediatype="track", limit=10)
        except BadRequest as e:
            logger.debug("BadRequest searching for %s: %s", track.title, safe_exc(e))

        matched = self._eval_candidates(candidates, track, threshold)
        if matched:
            return matched

        stripped_title = clean_title(track.title)
        if stripped_title and stripped_title.lower() != track.title.lower():
            logger.debug("Retrying search with sanitized title: '%s' -> '%s'", track.title, stripped_title)
            try:
                fallback_candidates = self.server.search(stripped_title, mediatype="track", limit=10)
                matched = self._eval_candidates(fallback_candidates, track, threshold)
                if matched:
                    return matched
            except BadRequest as e:
                logger.debug("BadRequest searching for sanitized title %s: %s", stripped_title, safe_exc(e))

        scoped_candidates = self._artist_scoped_tracks(stripped_title or track.title, track.artist)
        matched = self._eval_candidates(scoped_candidates, track, threshold)
        if matched:
            return matched

        return self._match_censored(track, threshold)

    def match_track(
        self,
        track: Track,
        threshold: float = 0.9,
        db: Optional[Any] = None,
        enricher: Optional[Any] = None,
        budget: Optional["MusicBrainzBudget"] = None,
        library_hit: Optional["LibraryHit"] = None,
        skip_search: bool = False,
    ) -> Optional[object]:
        """Search Plex library for a matching track using overrides, library hits, ISRC, fuzzy match, or MusicBrainz."""
        # 1. Match Memory override check
        override_match = self._match_override(track, db)
        if override_match is not None:
            return override_match

        # 2. Cross-server library pin check
        pin_match = self._match_library_pin(track, db)
        if pin_match is not None:
            return pin_match

        # 3. Pre-resolved native library hit: map file path directly before falling back to search
        if library_hit is not None:
            item = self._plex_item_for_file(library_hit, db)
            if item is not None:
                return item

        # 3. Local library ISRC lookup before fuzzy search
        isrc_match = self._match_by_isrc(track, db)
        if isrc_match is not None:
            return isrc_match

        if skip_search:
            cleaned = clean_title(track.title)
            queries = [q for q in dict.fromkeys([cleaned, track.title]) if q]
            for query in queries:
                try:
                    candidates = self.server.search(query, mediatype="track", limit=10)
                except BadRequest as e:
                    logger.debug("BadRequest searching for %s: %s", query, safe_exc(e))
                    continue
                match = self._eval_candidates(candidates, track, threshold)
                if match is not None:
                    return match
            return None

        searched = self._search_plex_track(track, threshold)
        if searched is not None:
            return searched

        if db is not None and enricher is not None and budget is not None:
            from ..playlist_identity import resolve_with_musicbrainz

            hit = resolve_with_musicbrainz(db, enricher, track, budget)
            if hit is not None:
                item = self._plex_item_for_file(hit, db)
                if item is not None:
                    logger.debug("Matched '%s - %s' via %s", track.artist, track.title, hit.via)
                    return item

        return None

    def _match_censored(self, track: Track, threshold: float) -> Optional[object]:
        """Fallback for masked titles ("F**k"): search the uncensored text and filter by the mask pattern."""
        pattern = censored_pattern(track.title)
        query = search_text(track.title)
        if pattern is None or not query:
            return None
        try:
            found = self.server.search(query, mediatype="track", limit=10)
        except BadRequest as e:
            logger.debug("BadRequest searching for censored title %s: %s", query, safe_exc(e))
            return None
        kept = [c for c in found if pattern.fullmatch(clean_library_name(str(getattr(c, "title", "") or "")))]
        return self._eval_candidates(kept, track, threshold)

    def _eval_candidates(self, candidates: List[object], track: Track, threshold: float) -> Optional[object]:
        sorted_candidates = sorted(
            candidates,
            key=lambda c: title_rank(str(getattr(c, "title", "") or ""), track.title),
        )
        norm_target_album = norm_name(track.album)

        for candidate in sorted_candidates:
            try:
                cand_orig = getattr(candidate, "originalTitle", None)
                cand_grand = getattr(candidate, "grandparentTitle", None)
                cand_artists: list[str] = []
                if cand_orig:
                    cand_artists.append(str(cand_orig))
                if cand_grand:
                    cand_artists.append(str(cand_grand))

                if not cand_artists:
                    cand_artist_obj = candidate.artist() if callable(getattr(candidate, "artist", None)) else None
                    if cand_artist_obj and getattr(cand_artist_obj, "title", None):
                        cand_artists.append(str(cand_artist_obj.title))

                matched_artist = any(
                    artist_matches(cand_art, track.artist, threshold=threshold)
                    for cand_art in cand_artists
                )
                if matched_artist:
                    return candidate

                cand_album_obj = candidate.album() if callable(getattr(candidate, "album", None)) else None
                cand_album = cand_album_obj.title if cand_album_obj and getattr(cand_album_obj, "title", None) else ""
                norm_cand_album = norm_name(cand_album)
                if norm_cand_album and norm_target_album:
                    album_ratio = SequenceMatcher(None, norm_cand_album, norm_target_album).quick_ratio()
                    if album_ratio >= threshold:
                        return candidate
            except (AttributeError, IndexError, PlexApiException, requests.exceptions.RequestException) as e:
                logger.debug("Candidate comparison error for track '%s': %s", track.title, safe_exc(e))
                continue

        return None

    def match_playlist_tracks(
        self,
        tracks: List[Track],
        threshold: float = 0.9,
        db: Optional[Any] = None,
        enricher: Optional[Any] = None,
        library_hits: Optional[dict[int, "LibraryHit"]] = None,
        library_missing: Optional[set[int]] = None,
    ) -> Tuple[List[object], List[Track]]:
        """Match a list of tracks against the Plex library."""
        from ..playlist_identity import DEFAULT_SYNC_MB_LOOKUPS, MusicBrainzBudget

        budget = MusicBrainzBudget(DEFAULT_SYNC_MB_LOOKUPS)
        available_tracks = []
        missing_tracks = []

        self.prefetch_server_items(db, list(library_hits.values()) if library_hits else [])
        try:
            for idx, track in enumerate(tracks):
                hit = library_hits.get(idx) if library_hits else None
                skip_search = bool(library_missing and idx in library_missing)
                match = self.match_track(
                    track,
                    threshold=threshold,
                    db=db,
                    enricher=enricher,
                    budget=budget,
                    library_hit=hit,
                    skip_search=skip_search,
                )
                if match is not None:
                    available_tracks.append(match)
                else:
                    missing_tracks.append(track)
        finally:
            self._prefetched_items = {}

        return available_tracks, missing_tracks

    def update_or_create_playlist(  # noqa: C901
        self,
        name: str,
        tracks: List[object],
        description: str = "",
        poster_url: str = "",
        append: bool = False,
        add_description: bool = True,
        add_poster: bool = True,
        server: Optional[object] = None,
        admin_server: Optional[object] = None,
        db: Optional[Any] = None,
        username: Optional[str] = None,
        skip_rating_keys: Optional[set] = None,
    ) -> object:
        """Create or update a playlist on Plex with given tracks and metadata.

        Overwrite protection: smart playlists are never touched; when ``db`` and ``username`` are given,
        playlists registered as owned by the user or Plexamp are never touched either. Unregistered,
        collisions without a registry row are classified first and only claimed when legacy-TrackSeerr.
        Raises PlaylistProtectedError when the existing playlist must not be modified.
        """
        srv = server if server is not None else self.server
        admin = admin_server if admin_server is not None else self.server
        who = (username or "").lower()
        if db is not None and not who:
            raise ValueError("username is required when db is provided")

        try:
            plex_playlist = srv.playlist(name)
        except NotFound:
            plex_playlist = None

        if plex_playlist is not None:
            rating_key = str(getattr(plex_playlist, "ratingKey", "") or "")
            if skip_rating_keys and rating_key in {str(k) for k in skip_rating_keys}:
                raise PlaylistProtectedError(
                    f"Skipped: '{name}' is the adopted source playlist in {username}'s profile"
                )
            if is_smart_playlist(plex_playlist):
                logger.warning("Refusing to overwrite smart playlist '%s' in %s's profile", name, username)
                raise PlaylistProtectedError(
                    f"Protected: '{name}' is owned by plexamp in {username}'s profile"
                )
            if db is not None:
                row = db.get_plex_registry_row(who, rating_key)
                if row and row["owner"] in ("user", "plexamp"):
                    logger.warning(
                        "Refusing to overwrite '%s' (owner=%s) in %s's profile", name, row["owner"], username
                    )
                    raise PlaylistProtectedError(
                        f"Protected: '{name}' is owned by {row['owner']} in {username}'s profile"
                    )
                if not row:
                    owner = classify_playlist_owner(
                        db, who, name, False, added_at=getattr(plex_playlist, "addedAt", None)
                    )
                    if owner != "trackseerr":
                        logger.warning(
                            "Refusing to overwrite unregistered '%s' (owner=%s) in %s's profile", name, owner, username
                        )
                        raise PlaylistProtectedError(
                            f"Protected: '{name}' is owned by {owner} in {username}'s profile"
                        )
                    logger.info("Claiming legacy playlist '%s' for TrackSeerr in %s's profile", name, username)
            logger.info("Found existing Plex playlist '%s'", name)
            if not append:
                plex_playlist.removeItems(plex_playlist.items())
            plex_playlist.addItems(tracks)
            logger.info("Updated tracks for playlist '%s'", name)
        else:
            logger.info("Creating new Plex playlist '%s'", name)
            srv.createPlaylist(title=name, items=tracks)
            plex_playlist = srv.playlist(name)

        if db is not None:
            try:
                db.upsert_plex_registry(
                    who,
                    str(getattr(plex_playlist, "ratingKey", "") or ""),
                    name,
                    "regular",
                    "trackseerr",
                )
            except sqlite3.Error as e:
                logger.warning("Failed to record registry row for '%s': %s", name, e)

        if add_description and description:
            try:
                # Strip raw HTML tags if present in description
                clean_desc = re.sub(r"<[^>]+>", "", description).strip()
                plex_playlist.edit(summary=clean_desc)
                logger.debug("Updated summary for playlist '%s'", name)
            except Exception as e:
                logger.warning("Failed to update summary for '%s': %s", name, safe_exc(e))

        if add_poster and poster_url and is_safe_image_url(poster_url):
            try:
                plex_playlist.uploadPoster(url=poster_url)
                logger.debug("Updated poster for playlist '%s'", name)
            except Exception as e:
                logger.warning(
                    "Failed to upload poster for '%s' via user session: %s. Attempting admin fallback...",
                    name,
                    e,
                )
                # Injects poster using admin server session if user upload fails
                # (bypassing managed user 401 permission bug via admin /library/metadata/<ratingKey>/posters?url=...)
                rating_key = getattr(plex_playlist, "ratingKey", None)
                if rating_key and admin is not None:
                    try:
                        encoded_url = urllib.parse.quote_plus(poster_url)
                        key = f"/library/metadata/{rating_key}/posters?url={encoded_url}"
                        post_method = getattr(getattr(admin, "_session", requests), "post", requests.post)
                        admin.query(key, method=post_method)
                        logger.info("Successfully injected poster for playlist '%s' via admin session", name)
                    except Exception as admin_err:
                        logger.warning(
                            "Failed to inject poster for '%s' via admin fallback: %s",
                            name,
                            safe_exc(admin_err),
                        )

        return plex_playlist

    def write_missing_csv(self, missing_tracks: List[Track], playlist_name: str, data_dir: str = "/data") -> None:
        """Write missing tracks to CSV file in data directory with formula injection defense."""
        write_missing_csv(missing_tracks, playlist_name, data_dir)

    def delete_missing_csv(self, playlist_name: str, data_dir: str = "/data") -> None:
        """Delete previously written missing CSV if all tracks now match."""
        delete_missing_csv(playlist_name, data_dir)

    def sync_playlist(
        self,
        playlist: Playlist,
        append: bool = False,
        add_description: bool = True,
        add_poster: bool = True,
        write_missing_as_csv: bool = False,
        data_dir: str = "/data",
        threshold: float = 0.9,
        db: Optional[Any] = None,
        enricher: Optional[Any] = None,
        library_hits: Optional[dict[int, "LibraryHit"]] = None,
        library_missing: Optional[set[int]] = None,
    ) -> SyncResult:
        """Execute full match and sync for a single playlist."""
        logger.info("Syncing playlist '%s' (%d tracks)", playlist.name, len(playlist.tracks))
        matched, missing = self.match_playlist_tracks(
            playlist.tracks,
            threshold=threshold,
            db=db,
            enricher=enricher,
            library_hits=library_hits,
            library_missing=library_missing,
        )

        if not matched:
            logger.warning("No tracks in playlist '%s' could be matched in Plex library", playlist.name)
            if write_missing_as_csv and missing:
                self.write_missing_csv(missing, playlist.name, data_dir=data_dir)
            return SyncResult(
                playlist_name=playlist.name,
                total_tracks=len(playlist.tracks),
                matched_tracks=0,
                missing_tracks=len(missing),
                success=False,
                error="Zero tracks matched in Plex library",
                missing=list(missing),
            )

        try:
            self.update_or_create_playlist(
                name=playlist.name,
                tracks=matched,
                description=playlist.description,
                poster_url=playlist.poster,
                append=append,
                add_description=add_description,
                add_poster=add_poster,
            )

            if write_missing_as_csv:
                if missing:
                    self.write_missing_csv(missing, playlist.name, data_dir=data_dir)
                else:
                    self.delete_missing_csv(playlist.name, data_dir=data_dir)

            return SyncResult(
                playlist_name=playlist.name,
                total_tracks=len(playlist.tracks),
                matched_tracks=len(matched),
                missing_tracks=len(missing),
                success=True,
                missing=list(missing),
            )
        except Exception as e:
            logger.error("Error creating/updating playlist '%s': %s", playlist.name, safe_exc(e))
            logger.debug("Playlist create/update traceback", exc_info=True)
            return SyncResult(
                playlist_name=playlist.name,
                total_tracks=len(playlist.tracks),
                matched_tracks=len(matched),
                missing_tracks=len(missing),
                success=False,
                error=safe_exc(e),
                missing=list(missing),
            )

    def sync_playlist_to_users(
        self,
        playlist: Playlist,
        target_usernames: List[str],
        append: bool = False,
        add_description: bool = True,
        add_poster: bool = True,
        write_missing_as_csv: bool = False,
        data_dir: str = "/data",
        threshold: float = 0.9,
        db: Optional[Any] = None,
        skip_rating_keys: Optional[set] = None,
        enricher: Optional[Any] = None,
        library_hits: Optional[dict[int, "LibraryHit"]] = None,
        library_missing: Optional[set[int]] = None,
    ) -> List[SyncResult]:
        """Synchronize a playlist across multiple Plex user profiles.

        Matches tracks once against the server library.
        For each target user:
          - If admin username, syncs to admin.
          - If managed/home user, uses user_server = self.server.switchUser(username)
            and creates/updates playlist in that profile.
          - Injects poster using admin server session if user upload fails (bypassing
            managed user 401 permission bug via admin /library/metadata/<ratingKey>/posters?url=...).
        """
        if not target_usernames:
            logger.info("No target users specified for playlist '%s'", playlist.name)
            return []

        logger.info(
            "Syncing playlist '%s' (%d tracks) to %d user(s): %s",
            playlist.name,
            len(playlist.tracks),
            len(target_usernames),
            target_usernames,
        )

        matched, missing = self.match_playlist_tracks(
            playlist.tracks,
            threshold=threshold,
            db=db,
            enricher=enricher,
            library_hits=library_hits,
            library_missing=library_missing,
        )

        if not matched:
            logger.warning(
                "No tracks in playlist '%s' could be matched in Plex library",
                playlist.name,
            )
            if write_missing_as_csv and missing:
                self.write_missing_csv(missing, playlist.name, data_dir=data_dir)

            return [
                SyncResult(
                    playlist_name=playlist.name,
                    total_tracks=len(playlist.tracks),
                    matched_tracks=0,
                    missing_tracks=len(missing),
                    success=False,
                    error="Zero tracks matched in Plex library",
                    missing=list(missing),
                )
                for _ in target_usernames
            ]

        if write_missing_as_csv:
            if missing:
                self.write_missing_csv(missing, playlist.name, data_dir=data_dir)
            else:
                self.delete_missing_csv(playlist.name, data_dir=data_dir)

        admin_username = self._get_admin_username()

        results: List[SyncResult] = []
        for username in target_usernames:
            try:
                try:
                    user_server = self.get_user_server(username, admin_username=admin_username)
                except NotFound:
                    logger.info("Skipping Plex target '%s' for playlist '%s': no Plex account", username, playlist.name)
                    reason = f"No Plex account for {username}"
                    results.append(
                        SyncResult(
                            playlist_name=playlist.name,
                            total_tracks=len(playlist.tracks),
                            matched_tracks=len(matched),
                            missing_tracks=len(missing),
                            success=False,
                            error=reason,
                            missing=list(missing),
                            skipped=True,
                            skip_reason=reason,
                        )
                    )
                    continue
                if db is not None:
                    self.refresh_playlist_registry(user_server, username, db)

                self.update_or_create_playlist(
                    name=playlist.name,
                    tracks=matched,
                    description=playlist.description,
                    poster_url=playlist.poster,
                    append=append,
                    add_description=add_description,
                    add_poster=add_poster,
                    server=user_server,
                    admin_server=self.server,
                    db=db,
                    username=username,
                    skip_rating_keys=skip_rating_keys,
                )
                results.append(
                    SyncResult(
                        playlist_name=playlist.name,
                        total_tracks=len(playlist.tracks),
                        matched_tracks=len(matched),
                        missing_tracks=len(missing),
                        success=True,
                        missing=list(missing),
                    )
                )
            except (PlaylistProtectedError, PlexCloudCallsBlocked) as e:
                logger.warning("Playlist '%s' not synced to '%s': %s", playlist.name, username, redact_text(str(e)))
                results.append(
                    SyncResult(
                        playlist_name=playlist.name,
                        total_tracks=len(playlist.tracks),
                        matched_tracks=len(matched),
                        missing_tracks=len(missing),
                        success=False,
                        error=redact_text(str(e)),
                        missing=list(missing),
                    )
                )
            except Exception as e:
                logger.error("Failed to sync playlist '%s' to user '%s': %s", playlist.name, username, safe_exc(e))
                logger.debug("Playlist user-sync traceback", exc_info=True)
                results.append(
                    SyncResult(
                        playlist_name=playlist.name,
                        total_tracks=len(playlist.tracks),
                        matched_tracks=len(matched),
                        missing_tracks=len(missing),
                        success=False,
                        error=f"User {username}: {safe_exc(e)}",
                        missing=list(missing),
                    )
                )

        return results

    # -------------------------------------------------------------------------
    # Plex Playlist Control: identity helpers
    # -------------------------------------------------------------------------

    def _cloud_admin_names(self) -> frozenset[str]:
        """Return lower-cased cloud account names (username, email, title), cached for 10 minutes."""
        if not self.cloud_calls_allowed:
            return frozenset()
        now = time.monotonic()
        if self._cloud_names_cache is not None:
            cached_at, cached_val = self._cloud_names_cache
            if now - cached_at < _LOCAL_ACCOUNT_TTL:
                return cached_val
        try:
            account = self._cloud_account()
            cloud_names = frozenset(
                val.lower()
                for attr in ("username", "email", "title")
                if isinstance((val := getattr(account, attr, None)), str) and val
            )
        except (PlexApiException, requests.RequestException, Exception) as e:
            logger.warning("Could not determine cloud admin names: %s", safe_exc(e))
            cloud_names = frozenset()
        self._cloud_names_cache = (now, cloud_names)
        return cloud_names

    def _admin_names(self) -> frozenset[str]:
        """Return all lower-cased names that identify the Plex server owner."""
        local = self._local_account()
        local_names = frozenset(
            val.lower()
            for key in ("username", "email", "title")
            if (val := local.get(key, ""))
        )
        return local_names | self._cloud_admin_names()

    def _get_admin_username(self) -> str:
        """Return the Plex admin account username, or '' when it cannot be determined."""
        if self.account_token and self.cloud_calls_allowed:
            try:
                account = self._cloud_account()
                cloud_username = str(getattr(account, "username", "") or "")
                if cloud_username:
                    return cloud_username
            except (PlexApiException, requests.RequestException) as e:
                logger.warning("Could not determine admin username from myPlexAccount: %s", safe_exc(e))
        local_username = self._local_account().get("username", "")
        if local_username:
            return local_username
        if not self.cloud_calls_allowed:
            return ""
        try:
            account = self._cloud_account()
            return str(getattr(account, "username", "") or "")
        except Exception as e:
            logger.warning("Could not determine admin username from myPlexAccount: %s", safe_exc(e))
            return ""

    def is_admin_username(self, username: str, admin_username: Optional[str] = None) -> bool:
        """True when ``username`` is the Plex admin account (case-insensitive)."""
        lower = username.lower()
        if admin_username and lower == admin_username.lower():
            return True
        names = self._admin_names()
        if lower in names:
            return True
        if not names and not admin_username and lower in (
            "admin",
            str(getattr(self.server, "friendlyName", "") or "").lower(),
        ):
            return True
        return False

    def get_user_server(self, username: str, admin_username: Optional[str] = None) -> Any:
        """Resolve a Plex username to a server handle: admin -> self.server, else switchUser / account token."""
        if self.is_admin_username(username, admin_username):
            return self.server
        if not self.cloud_calls_allowed:
            raise PlexCloudCallsBlocked(
                f"Switching to Plex user '{username}' needs plex.tv. "
                "TrackSeerr can't confirm PLEX_TOKEN is your own sign-in token, so it won't contact plex.tv with it. "
                "See docs/CONFIGURATION.md."
            )
        if self.account_token:
            user_token = self._cloud_account().user(username).get_token(self.server.machineIdentifier)
            return PlexServer(self.base_url, token=user_token, session=self._session, timeout=self.timeout)
        return self.server.switchUser(username)

    # -------------------------------------------------------------------------
    # Plex Playlist Control: playlists
    # -------------------------------------------------------------------------

    @staticmethod
    def list_audio_playlists(server: Any) -> List[Any]:
        """List audio playlists (regular and smart) visible to the given server handle."""
        playlists = server.playlists(playlistType="audio")
        return [p for p in playlists if getattr(p, "playlistType", "audio") == "audio"]

    @staticmethod
    def get_playlist(server: Any, rating_key: str) -> Any:
        """Fetch one audio playlist by ratingKey. Raises NotFound when absent or not an audio playlist."""
        try:
            playlist = server.fetchItem(f"/playlists/{int(rating_key)}")
        except ValueError as e:
            raise NotFound(f"Invalid playlist key '{rating_key}'") from e
        if getattr(playlist, "playlistType", "audio") != "audio":
            raise NotFound(f"Playlist {rating_key} is not an audio playlist")
        return playlist

    @staticmethod
    def get_playlist_items(playlist: Any) -> List[Any]:
        return list(playlist.items())

    @staticmethod
    def rename_playlist(playlist: Any, title: str) -> None:
        playlist.edit(title=title)

    @staticmethod
    def delete_playlist(playlist: Any) -> None:
        playlist.delete()

    @staticmethod
    def find_playlist_item(playlist: Any, playlist_item_id: int) -> Any:
        """Locate an item by its playlistItemID. Raises NotFound when absent."""
        for item in playlist.items():
            try:
                if int(getattr(item, "playlistItemID", -1)) == int(playlist_item_id):
                    return item
            except (TypeError, ValueError):
                continue
        raise NotFound(f"Playlist item {playlist_item_id} not found")

    def add_tracks_to_playlist(self, server: Any, playlist: Any, track_rating_keys: List[str]) -> None:
        """Append library tracks (by ratingKey) to a regular playlist."""
        tracks = []
        for key in track_rating_keys:
            item = server.fetchItem(int(key))
            if getattr(item, "type", None) != "track":
                raise ValueError(f"Item {key} is not a track")
            tracks.append(item)
        if tracks:
            playlist.addItems(tracks)

    def remove_playlist_item(self, playlist: Any, playlist_item_id: int) -> None:
        playlist.removeItems([self.find_playlist_item(playlist, playlist_item_id)])

    def move_playlist_item(
        self, playlist: Any, playlist_item_id: int, after_playlist_item_id: Optional[int]
    ) -> None:
        """Move an item after another item, or to the top when ``after_playlist_item_id`` is None."""
        item = self.find_playlist_item(playlist, playlist_item_id)
        if after_playlist_item_id is None:
            playlist.moveItem(item)
        else:
            after_item = self.find_playlist_item(playlist, after_playlist_item_id)
            playlist.moveItem(item, after=after_item)

    def refresh_playlist_registry(self, server: Any, username: str, db: Any) -> List[Tuple[Any, dict]]:
        """Sync the registry with the user's audio playlists; classify first-seen ones, prune vanished ones.

        Returns [(plex_playlist, registry_row), ...].
        """
        who = username.lower()
        out: List[Tuple[Any, dict]] = []
        keys: List[str] = []
        for pl in self.list_audio_playlists(server):
            key = str(getattr(pl, "ratingKey", ""))
            title = str(getattr(pl, "title", "") or "")
            smart = is_smart_playlist(pl)
            kind = "smart" if smart else "regular"
            keys.append(key)
            existing = db.get_plex_registry_row(who, key)
            if existing is None:
                owner = classify_playlist_owner(db, who, title, smart, added_at=getattr(pl, "addedAt", None))
                row = db.upsert_plex_registry(who, key, title, kind, owner)
            else:
                owner = "plexamp" if smart else existing["owner"]
                row = db.upsert_plex_registry(who, key, title, kind, owner)
            out.append((pl, row))
        db.prune_plex_registry(who, keys)
        return out

    def copy_playlist_to_user(
        self,
        source_items: List[Any],
        title: str,
        target_username: str,
        db: Any,
        description: str = "",
    ) -> Tuple[Any, int, int]:
        """Create a static copy of ``source_items`` in the target user's profile (protected path).

        Returns ``(playlist, copied_tracks, omitted_tracks)``; omitted tracks are not visible in the target library
        or have an unusable ratingKey. Raises PlaylistProtectedError on a name collision with a non-TrackSeerr playlist.
        """
        admin_username = self._get_admin_username()
        target_server = self.get_user_server(target_username, admin_username=admin_username)
        # Make sure collisions are classified before the protected write.
        self.refresh_playlist_registry(target_server, target_username, db)
        if target_server is self.server:
            tracks = list(source_items)
        else:
            tracks = []
            for item in source_items:
                item_title = str(getattr(item, "title", "") or "")
                try:
                    tracks.append(target_server.fetchItem(int(item.ratingKey)))
                except NotFound:
                    logger.warning(
                        "Skipping track '%s' (%s) for %s: not visible in the target library",
                        item_title, getattr(item, "ratingKey", "?"), target_username,
                    )
                except (ValueError, TypeError) as e:
                    logger.warning(
                        "Skipping track '%s' (%s) for %s: invalid ratingKey (%s)",
                        item_title, getattr(item, "ratingKey", "?"), target_username, e,
                    )
        omitted = len(source_items) - len(tracks)
        if not tracks:
            raise NotFound("No copyable tracks found in the target profile")
        playlist = self.update_or_create_playlist(
            name=title,
            tracks=tracks,
            description=description,
            add_description=False,
            add_poster=False,
            server=target_server,
            admin_server=self.server,
            db=db,
            username=target_username,
        )
        return playlist, len(tracks), omitted

    # -------------------------------------------------------------------------
    # Plex Playlist Control: Plexamp mixes
    # -------------------------------------------------------------------------

    def _iter_mix_items(self, server: Any) -> List[Tuple[Any, Any]]:
        """Return [(hub, hub_item)] for every 'mix' hub across music sections. Never raises on Plex errors."""
        pairs: List[Tuple[Any, Any]] = []
        try:
            sections = music_sections(server, getattr(self, "music_section", None))
        except PLEX_ERRORS as e:
            logger.warning("Could not list Plex library sections for mixes: %s", safe_exc(e))
            return pairs
        for section in sections:
            try:
                hubs = section.hubs()
            except PLEX_ERRORS as e:
                logger.warning("Could not load hubs for section '%s': %s", getattr(section, "title", "?"), safe_exc(e))
                continue
            for hub in hubs:
                ident = str(getattr(hub, "hubIdentifier", "") or "").lower()
                hub_title = str(getattr(hub, "title", "") or "").lower()
                if "mix" not in ident and "mix" not in hub_title:
                    continue
                try:
                    hub_items = list(getattr(hub, "items", []) or [])
                except PLEX_ERRORS as e:
                    logger.warning("Could not read items of hub '%s': %s", hub_title, safe_exc(e))
                    continue
                for item in hub_items:
                    pairs.append((hub, item))
        return pairs

    def get_user_mixes(self, username: str, server: Optional[Any] = None) -> List[dict]:
        """List Plexamp mixes (read-only recommendation hubs) for a user. Returns [] on Plex failure."""
        try:
            srv = server if server is not None else self.get_user_server(username)
        except (*PLEX_ERRORS, PlexCloudCallsBlocked) as e:
            logger.warning("Could not resolve Plex server for '%s' while listing mixes: %s", username, safe_exc(e))
            return []
        mixes: List[dict] = []
        seen: set = set()
        for hub, item in self._iter_mix_items(srv):
            key = str(getattr(item, "key", "") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            count = getattr(item, "leafCount", None)
            mixes.append(
                {
                    "mix_key": key,
                    "title": str(getattr(item, "title", "") or ""),
                    "hub_title": str(getattr(hub, "title", "") or ""),
                    "track_count": int(count) if isinstance(count, int) else None,
                    "thumb_url": None,
                }
            )
        return mixes

    def get_mix_tracks(self, username: str, mix_key: str, server: Optional[Any] = None) -> List[Any]:
        """Resolve a mix by key and return its track objects. Raises MixNotFoundError when unavailable."""
        try:
            srv = server if server is not None else self.get_user_server(username)
        except (*PLEX_ERRORS, PlexCloudCallsBlocked) as e:
            raise MixNotFoundError(f"Could not open Plex profile for '{username}': {safe_exc(e)}") from e
        for _hub, item in self._iter_mix_items(srv):
            if str(getattr(item, "key", "") or "") != mix_key:
                continue
            try:
                items_fn = getattr(item, "items", None)
                if callable(items_fn):
                    tracks = list(items_fn())
                else:
                    tracks = list(srv.fetchItems(item.key))
            except PLEX_ERRORS as e:
                raise MixNotFoundError(f"Could not load tracks for mix '{mix_key}': {safe_exc(e)}") from e
            tracks = [t for t in tracks if getattr(t, "type", "track") == "track"]
            if not tracks:
                raise MixNotFoundError(f"Mix '{mix_key}' has no tracks")
            return tracks
        raise MixNotFoundError(f"Mix '{mix_key}' not found for '{username}'")

    def save_mix_as_playlist(
        self, db: Any, username: str, mix_key: str, playlist_title: str, server: Optional[Any] = None
    ) -> Any:
        """Create or replace a regular playlist from a mix through the protected write path."""
        srv = server if server is not None else self.get_user_server(username)
        tracks = self.get_mix_tracks(username, mix_key, server=srv)
        self.refresh_playlist_registry(srv, username, db)
        return self.update_or_create_playlist(
            name=playlist_title,
            tracks=tracks,
            add_description=False,
            add_poster=False,
            server=srv,
            admin_server=self.server,
            db=db,
            username=username,
        )

    def refresh_auto_mix_snapshots(self, db: Any) -> int:
        """Re-resolve every auto_refresh snapshot. Missing mixes leave the playlist alone. Returns count refreshed."""
        refreshed = 0
        for snap in db.list_mix_snapshots(auto_refresh_only=True):
            try:
                pl = self.save_mix_as_playlist(
                    db, snap["plex_user"], snap["mix_key"], snap["playlist_title"]
                )
                db.mark_mix_snapshot_refreshed(snap["id"], str(getattr(pl, "ratingKey", "") or "") or None)
                refreshed += 1
            except MixNotFoundError as e:
                logger.warning("Mix snapshot '%s' not refreshed: %s", snap["playlist_title"], redact_text(str(e)))
            except PlaylistProtectedError as e:
                logger.warning("Mix snapshot '%s' not refreshed: %s", snap["playlist_title"], redact_text(str(e)))
            except (*PLEX_ERRORS, PlexCloudCallsBlocked) as e:
                logger.warning("Mix snapshot '%s' refresh failed: %s", snap["playlist_title"], safe_exc(e))
        return refreshed

    def search_library_tracks(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Search tracks in Plex music library for manual matching."""
        if not query or not query.strip():
            return []
        clean_query = query.strip()
        sections = music_sections(self.server, getattr(self, "music_section", None))
        if not sections:
            return []

        seen_keys: set[str] = set()
        tracks_out: list[dict[str, Any]] = []

        for section in sections:
            results = _search_section_tracks(section, clean_query, limit)
            for item in results:
                rk = str(getattr(item, "ratingKey", ""))
                if not rk or rk in seen_keys:
                    continue
                seen_keys.add(rk)

                artist_name = getattr(item, "grandparentTitle", "") or getattr(item, "originalTitle", "")
                album_name = getattr(item, "parentTitle", "")

                tracks_out.append(
                    {
                        "rating_key": rk,
                        "title": getattr(item, "title", "Unknown"),
                        "artist": artist_name or "Unknown Artist",
                        "album": album_name or "",
                        "duration": getattr(item, "duration", 0),
                        "thumb": getattr(item, "thumb", ""),
                    }
                )
                if len(tracks_out) >= limit:
                    return tracks_out

        return tracks_out

    def refresh_music_library(self, section_name: Optional[str] = None) -> bool:
        """Triggers a library section refresh on Plex Media Server."""
        sec_name = section_name or getattr(self, "music_section", None)
        try:
            if hasattr(self.server, "library"):
                secs = music_sections(self.server, sec_name)
                if secs:
                    secs[0].update()
                    logger.info("Triggered Plex section update for '%s'", getattr(secs[0], "title", ""))
                    return True
                if sec_name:
                    try:
                        sec = self.server.library.section(sec_name)
                        sec.update()
                        logger.info("Triggered Plex section update for '%s'", sec_name)
                        return True
                    except Exception:
                        pass
                self.server.library.update()
                logger.info("Triggered general Plex library update")
                return True
        except Exception as e:
            logger.warning("Could not refresh Plex library '%s': %s", sec_name or "default", safe_exc(e))
        return False

    def refresh_music_paths(self, paths: list[str], section_name: Optional[str] = None) -> int:
        """Triggers path-scoped library section refreshes on Plex Media Server."""
        if not paths:
            return 0
        sec_name = section_name or getattr(self, "music_section", None)
        secs = music_sections(self.server, sec_name)
        if not secs:
            return 0

        def _pick_section(target_path: str) -> Any:
            norm_target = target_path.replace("\\", "/")
            target_parts = [c for c in norm_target.split("/") if c]
            for s in secs:
                for loc in getattr(s, "locations", []) or []:
                    loc_norm = str(loc).replace("\\", "/")
                    loc_parts = [c for c in loc_norm.split("/") if c]
                    if len(target_parts) >= len(loc_parts) and target_parts[:len(loc_parts)] == loc_parts:
                        return s
            return None

        sent = 0
        skipped = 0
        for p in paths:
            sec = _pick_section(p)
            if sec is None:
                skipped += 1
                continue
            try:
                sec.update(path=p)
                sent += 1
            except (PlexApiException, requests.RequestException) as exc:
                logger.warning(
                    "Could not refresh Plex path '%s' on section '%s': %s",
                    p,
                    getattr(sec, "title", ""),
                    safe_exc(exc),
                )
        if skipped:
            logger.warning(
                "Skipped %d path(s) outside any music section locations",
                skipped,
            )
        logger.info("Triggered Plex path updates for %d folder(s)", sent)
        return sent

    def test_connection(self) -> tuple[bool, str]:
        """Tests connectivity and responsiveness of the Plex Media Server."""
        try:
            if hasattr(self.server, "query"):
                self.server.query("/", timeout=4.0)
            friendly_name = getattr(self.server, "friendlyName", "Plex Server")
            version = getattr(self.server, "version", "unknown")
            return True, f"Connected to {friendly_name} (v{version})"
        except Exception as e:
            logger.warning("Plex connection test failed: %s", safe_exc(e))
            return False, safe_exc(e)

