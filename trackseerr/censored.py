"""Matching helpers for titles whose explicit words are masked with asterisk runs (Spotify embed: "F**k")."""

from __future__ import annotations

import re
from typing import Optional

from trackseerr.storage_common import clean_library_name
from trackseerr.text_limits import cap

CENSOR_RUN = re.compile(r"(?<=\w)\*+(?=\w)|\*{2,}")


def is_censored(title: str) -> bool:
    """True when the title contains an asterisk censor mask."""
    return bool(title and CENSOR_RUN.search(cap(title)))


def _token_pattern(token: str) -> str:
    """Regex for one whitespace-delimited raw token ('' when nothing of it survives cleaning)."""
    token = cap(token)
    if not CENSOR_RUN.search(token):
        return re.escape(clean_library_name(token))
    parts = [clean_library_name(p) for p in CENSOR_RUN.split(token)]
    literals = [p for p in parts if p]
    if not literals:
        return r"\S+"
    # A mask glued to letters may stand for zero or more characters; a standalone mask is one whole word.
    return r"\S*".join(re.escape(p) for p in parts)


def censored_pattern(title: str) -> Optional["re.Pattern[str]"]:
    """Pattern over the clean_library_name form of an uncensored title, or None when not censored/matchable."""
    if not is_censored(title):
        return None
    pieces = [_token_pattern(tok) for tok in cap(title).split()]
    pieces = [p for p in pieces if p]
    if not any(p != r"\S+" for p in pieces):
        return None
    return re.compile("^" + " ".join(pieces) + "$")


def search_text(title: str) -> str:
    """Longest run of consecutive unmasked words, for media-server search queries ('' when all are masked)."""
    best: list[str] = []
    run: list[str] = []
    for tok in (title or "").split():
        if CENSOR_RUN.search(tok):
            run = []
            continue
        run.append(tok)
        if len(run) > len(best):
            best = list(run)
    return " ".join(best)
