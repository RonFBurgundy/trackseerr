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

_INITIALISM_SEPS = ".\u2022\u00b7\u2219\u2027"
_INITIALISM_RE = re.compile(rf"\b(?:[^\W\d_][{_INITIALISM_SEPS}]){{2,}}(?:[^\W\d_]\b)?")
_INITIALISM_SEP_RE = re.compile(rf"[{_INITIALISM_SEPS}]")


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
    kept: list[str] = []
    base = ""
    for ch in decomposed:
        if unicodedata.combining(ch):
            if not (base and unicodedata.name(base, "").startswith(("LATIN", "GREEK", "CYRILLIC"))):
                kept.append(ch)
        else:
            base = ch
            kept.append(ch)
    stripped = unicodedata.normalize("NFC", "".join(kept)).translate(LETTER_FOLD)
    return _INITIALISM_RE.sub(lambda m: _INITIALISM_SEP_RE.sub("", m.group(0)), stripped)
