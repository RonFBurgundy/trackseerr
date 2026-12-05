"""Guard test ensuring all text/name/title folding uses trackseerr.text_fold.fold_text."""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PACKAGE_ROOT = _REPO_ROOT / "trackseerr"

_ALLOWLIST: dict[str, str] = {
    "trackseerr/text_fold.py": "the shared fold",
    "trackseerr/naming.py": "file-name output, NFC/NFD for filesystem safety",
    "trackseerr/list_index.py": "persisted sort keys",
    "trackseerr/exclusions.py": "own NFKC policy",
    "trackseerr/path_mapping.py": "NFC path keys",
    "trackseerr/itunes_import.py": "NFC path keys",
}

_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("unicodedata.normalize(NFKD/NFD)", re.compile(r"""unicodedata\.normalize\(\s*["'](?:NFKD|NFD)["']""")),
    ("encode('ascii', 'ignore')", re.compile(r"""encode\(\s*["']ascii["']\s*,\s*["']ignore["']\s*\)""")),
    ('"VULGAR FRACTION"', re.compile(r"""["']VULGAR FRACTION["']""")),
)

_FAIL_MSG = "Use trackseerr.text_fold.fold_text (see CLAUDE.md invariant 9 and scripts/agy_naming_audit.sh)"


def test_single_text_fold_guard() -> None:
    """No module outside the allowlist may define its own NFKD/NFD/ascii-ignore/vulgar-fraction fold."""
    violations: list[str] = []
    for path in sorted(_PACKAGE_ROOT.rglob("*.py")):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        if rel in _ALLOWLIST:
            continue
        text = path.read_text(encoding="utf-8")
        for label, pattern in _FORBIDDEN_PATTERNS:
            if pattern.search(text):
                violations.append(f"{rel} ({label})")
    assert not violations, f"{_FAIL_MSG}. Violations: {', '.join(violations)}"
