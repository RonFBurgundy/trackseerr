"""Where a library file came from: the one mapping from grab provenance to a file source."""

from __future__ import annotations

from typing import Optional

from trackseerr.item_history import (
    TRIGGER_ISSUE,
    TRIGGER_IMPORT_LIST,
    TRIGGER_MANUAL,
    TRIGGER_MANUAL_IMPORT,
    TRIGGER_MIX,
    TRIGGER_PLAYLIST,
    TRIGGER_REQUEST,
    TRIGGER_REQUEST_APPROVED,
    TRIGGER_RETRY,
    TRIGGER_RSS,
    TRIGGER_UPGRADE,
    TRIGGER_WANTED,
    GrabTrigger,
)

SOURCES: tuple[str, ...] = ("download", "purchase", "rip", "manual", "inbox")

# Only these triggers mean a file was fetched by a grab; scans, admin actions and system work say nothing about origin.
DOWNLOAD_TRIGGERS: frozenset[str] = frozenset(
    {
        TRIGGER_REQUEST, TRIGGER_REQUEST_APPROVED, TRIGGER_WANTED, TRIGGER_RSS, TRIGGER_PLAYLIST, TRIGGER_MIX,
        TRIGGER_IMPORT_LIST, TRIGGER_MANUAL, TRIGGER_ISSUE, TRIGGER_UPGRADE, TRIGGER_RETRY,
    }
)


def source_from_provenance(trigger: Optional[GrabTrigger]) -> tuple[Optional[str], Optional[str]]:
    """Map the ambient grab trigger to ``(source, store)``; ``(None, None)`` when nothing is known (library scans)."""
    if trigger is None:
        return None, None
    if trigger.kind != TRIGGER_MANUAL_IMPORT:
        return ("download", None) if trigger.kind in DOWNLOAD_TRIGGERS else (None, None)
    ref = (trigger.ref or "").strip()
    if ref == "rip":
        return "rip", None
    if ref == "purchase":
        return "purchase", None
    if ref.startswith("purchase:"):
        return "purchase", ref.split(":", 1)[1].strip() or None
    if ref == "inbox":
        return "inbox", None
    return "manual", None
