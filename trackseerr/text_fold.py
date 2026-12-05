"""Shared Unicode accent, vulgar fraction, and initialism folding."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# Letters NFKD does not decompose; folded so e.g. "Ørsted" -> "Orsted", "Æon" -> "AEon".
LETTER_FOLD = str.maketrans(
    {
        "Ø": "O",
        "Æ": "AE",
        "Œ": "OE",
        "Đ": "D",
        "Ð": "D",
        "Ł": "L",
        "Þ": "TH",
        "ø": "o",
        "æ": "ae",
        "œ": "oe",
        "đ": "d",
        "ð": "d",
        "ł": "l",
        "þ": "th",
        "ß": "ss",
    }
)

_INITIALISM_RE = re.compile(r"\b(?:[^\W\d_]\.){2,}(?:[^\W\d_]\b)?")


def fold_text(text: Any) -> str:
    """Fold vulgar fractions, accents, non-decomposing Latin letters, and dotted initialisms.

    Preserves case and passes non-Latin scripts through unchanged. ``None`` and ``""`` return ``""``.
    """
    raw = str(text or "")
    if not raw:
        return ""
    expanded = "".join(
        f" {unicodedata.normalize('NFKD', ch)} " if unicodedata.name(ch, "").startswith("VULGAR FRACTION") else ch
        for ch in raw
    )
    expanded = expanded.replace("\u2044", "/")
    decomposed = unicodedata.normalize("NFKD", expanded)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).translate(LETTER_FOLD)
    return _INITIALISM_RE.sub(lambda m: m.group(0).replace(".", ""), stripped)
