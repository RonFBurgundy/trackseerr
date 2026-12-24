#!/usr/bin/env python3
"""Build trackseerr/data/genre_graph.json from Wikidata (CC0) "subclass of" links between MusicBrainz genres.

Run by hand when you want a refresh: ``python scripts/build_genre_graph.py``.
"""
import json
import logging
import sys
import time
from datetime import date
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trackseerr import __version__  # noqa: E402
from trackseerr.text_fold import genre_key  # noqa: E402

logger = logging.getLogger("build_genre_graph")

OUT = ROOT / "trackseerr" / "data" / "genre_graph.json"
SPARQL_URL = "https://query.wikidata.org/sparql"
MB_BASES = ("https://api.brainzmash.cc", "https://musicbrainz.org")
SPARQL = """
SELECT ?mb ?pmb WHERE {
  ?g wdt:P8052 ?mb .
  ?g wdt:P279 ?p .
  ?p wdt:P8052 ?pmb .
}
"""


def fetch_edges() -> list[tuple[str, str]]:
    """(child MusicBrainz genre id, parent MusicBrainz genre id) pairs from Wikidata."""
    resp = requests.get(
        SPARQL_URL,
        params={"query": SPARQL, "format": "json"},
        headers={"User-Agent": f"Trackseerr/{__version__} (https://github.com/RonFBurgundy/trackseerr)"},
        timeout=120,
    )
    resp.raise_for_status()
    rows = resp.json()["results"]["bindings"]
    return [(r["mb"]["value"], r["pmb"]["value"]) for r in rows]


def _fetch_genre_page(base: str, offset: int) -> dict:
    """One page of the genre list; retries 429/5xx with backoff (musicbrainz.org sheds load with 503)."""
    agent = f"Trackseerr/{__version__}" if "brainzmash" in base else f"Trackseerr/{__version__} (https://github.com/RonFBurgundy/trackseerr)"
    for attempt in range(6):
        resp = requests.get(
            f"{base}/ws/2/genre/all",
            params={"limit": 100, "offset": offset, "fmt": "json"},
            headers={"User-Agent": agent},
            timeout=60,
        )
        if resp.status_code in (429, 502, 503, 504) and attempt < 5:
            time.sleep(2.0 * (attempt + 1))
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError("unreachable")


def fetch_genre_names() -> dict[str, str]:
    """MusicBrainz genre id -> name, paged at one request per second; mirror first, musicbrainz.org as fallback."""
    last_err: Exception | None = None
    for base in MB_BASES:
        names: dict[str, str] = {}
        offset = 0
        try:
            while True:
                data = _fetch_genre_page(base, offset)
                genres = data.get("genres", [])
                for g in genres:
                    names[g["id"]] = g["name"]
                offset += len(genres)
                if not genres or offset >= data.get("genre-count", 0):
                    return names
                time.sleep(1.0)
        except (requests.RequestException, ValueError, KeyError) as exc:
            logger.warning("genre list from %s failed at offset %d: %s", base, offset, exc)
            last_err = exc
    raise RuntimeError(f"could not fetch the MusicBrainz genre list: {last_err}")


def build_parents(edges: list[tuple[str, str]], names: dict[str, str]) -> dict[str, list[str]]:
    parents: dict[str, set[str]] = {}
    for child_id, parent_id in edges:
        child, parent = names.get(child_id), names.get(parent_id)
        if not child or not parent:
            continue
        ck, pk = genre_key(child), genre_key(parent)
        if ck and pk and ck != pk:
            parents.setdefault(ck, set()).add(pk)
    return {k: sorted(v) for k, v in sorted(parents.items())}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    edges = fetch_edges()
    logger.info("wikidata edges: %d", len(edges))
    names = fetch_genre_names()
    logger.info("musicbrainz genres: %d", len(names))
    parents = build_parents(edges, names)
    doc = {
        "source": "Wikidata P279 + MusicBrainz genre IDs",
        "generated": date.today().isoformat(),
        "parents": parents,
    }
    OUT.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    logger.info("wrote %s: %d keys, %d edges", OUT, len(parents), sum(len(v) for v in parents.values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
