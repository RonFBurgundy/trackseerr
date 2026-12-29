"""Listen & buy store link classification, ranking, and search fallbacks for the main stores."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional
from urllib.parse import quote_plus, urlsplit

STORE_ORDER: tuple[str, ...] = (
    "bandcamp",
    "qobuz",
    "hdtracks",
    "7digital",
    "beatport",
    "juno",
    "boomkat",
)

_STORE_INDEX: dict[str, int] = {store: idx for idx, store in enumerate(STORE_ORDER)}

_HOST_MAP: dict[str, tuple[str, str]] = {
    "bandcamp.com": ("bandcamp", "Bandcamp"),
    "qobuz.com": ("qobuz", "Qobuz"),
    "hdtracks.com": ("hdtracks", "HDtracks"),
    "7digital.com": ("7digital", "7digital"),
    "beatport.com": ("beatport", "Beatport"),
    "junodownload.com": ("juno", "Juno Download"),
    "boomkat.com": ("boomkat", "Boomkat"),
    "music.apple.com": ("apple", "Apple Music"),
    "itunes.apple.com": ("apple", "Apple Music"),
}

# Stores whose pages play audio samples, so the "Listen & buy" menu can mark them.
_LISTEN_STORES: frozenset[str] = frozenset(
    {"bandcamp", "qobuz", "7digital", "beatport", "juno", "boomkat", "apple", "hdtracks", "youtube_music"}
)

_MAX_LINKS_PER_STORE = 1
_MAX_TOTAL_LINKS = 8
_MAX_VISIBLE_LINKS = 10

# Search fallbacks for stores with no direct link: (store, label, url prefix, listen), in display order after Bandcamp.
_SEARCH_STORES: tuple[tuple[str, str, str, bool], ...] = (
    ("qobuz", "Search Qobuz", "https://www.qobuz.com/us-en/search?q=", True),
    ("apple", "Search Apple Music", "https://music.apple.com/us/search?term=", True),
    ("beatport", "Search Beatport", "https://www.beatport.com/search?q=", True),
    ("7digital", "Search 7digital", "https://us.7digital.com/search?q=", True),
    ("juno", "Search Juno Download", "https://www.junodownload.com/search/?q%5Ball%5D%5B%5D=", True),
    ("amazon", "Search Amazon Music", "https://www.amazon.com/s?i=digital-music&k=", False),
)


@dataclass(frozen=True)
class StoreLink:
    """A purchase or search link for an album or artist."""

    store: str
    label: str
    url: str
    kind: str  # "direct" | "search"
    listen: bool = False

    def to_dict(self) -> dict[str, str | bool]:
        """Serialize this store link to a JSON-friendly dictionary."""
        return {
            "store": self.store,
            "label": self.label,
            "url": self.url,
            "kind": self.kind,
            "listen": self.listen,
        }


def classify_store(url: str) -> Optional[tuple[str, str]]:
    """Map an HTTP(S) store URL to ``(store_key, label)``, or ``None`` if invalid."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None

    if parsed.scheme.lower() not in ("http", "https"):
        return None

    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return None

    if host in _HOST_MAP:
        return _HOST_MAP[host]
    # Known stores match on their registered domain, so any subdomain (open.qobuz.com, geo.music.apple.com) counts.
    for domain, found in _HOST_MAP.items():
        if host.endswith("." + domain):
            return found
    if host.startswith("amazon.") and len(host) > len("amazon."):
        return ("amazon", "Amazon")
    return (host, host)


def _rank_key(link: StoreLink) -> tuple[int, int, str]:
    if link.store in _STORE_INDEX:
        return (0, _STORE_INDEX[link.store], "")
    if link.store == "apple":
        return (2, 0, "")
    if link.store == "amazon":
        return (3, 0, "")
    return (1, 0, link.store)


def build_store_links(
    urls: Iterable[str],
    artist: Optional[str],
    album: Optional[str],
) -> list[StoreLink]:
    """Classify, deduplicate, rank, and cap store URLs, then add search links for the main stores with no direct link.

    YouTube Music comes first, direct links next, then searches (Bandcamp, Qobuz, Apple Music, Beatport, 7digital,
    Juno, Amazon); at most ``_MAX_VISIBLE_LINKS`` in all, direct links kept first.
    """
    seen_urls: set[str] = set()
    store_counts: dict[str, int] = {}
    links: list[StoreLink] = []

    for raw_url in urls:
        if not isinstance(raw_url, str):
            continue
        clean_url = raw_url.strip()
        if not clean_url or clean_url in seen_urls:
            continue
        classified = classify_store(clean_url)
        if classified is None:
            continue
        store_key, label = classified
        if store_counts.get(store_key, 0) >= _MAX_LINKS_PER_STORE:
            continue
        seen_urls.add(clean_url)
        store_counts[store_key] = store_counts.get(store_key, 0) + 1
        links.append(
            StoreLink(
                store=store_key,
                label=label,
                url=clean_url,
                kind="direct",
                listen=store_key in _LISTEN_STORES,
            )
        )

    links = sorted(links, key=_rank_key)[:_MAX_TOTAL_LINKS]

    artist_clean = (artist or "").strip()
    album_clean = (album or "").strip()
    if not artist_clean:
        return links[:_MAX_VISIBLE_LINKS]

    query = f"{artist_clean} {album_clean}" if album_clean else artist_clean
    have = {link.store for link in links}
    if "bandcamp" not in have:
        item_type = "&item_type=a" if album_clean else "&item_type=b"
        links.append(
            StoreLink(
                store="bandcamp",
                label="Search Bandcamp",
                url=f"https://bandcamp.com/search?q={quote_plus(query)}{item_type}",
                kind="search",
                listen=True,
            )
        )
    for store, label, prefix, listen in _SEARCH_STORES:
        if store not in have:
            links.append(
                StoreLink(store=store, label=label, url=f"{prefix}{quote_plus(query)}", kind="search", listen=listen)
            )

    youtube = StoreLink(
        store="youtube_music",
        label="Listen on YouTube Music",
        url=f"https://music.youtube.com/search?q={quote_plus(query)}",
        kind="search",
        listen=True,
    )
    return [youtube, *links][:_MAX_VISIBLE_LINKS]
