"""Where a library file came from: the one mapping from grab provenance to a file source."""

from __future__ import annotations

from typing import Optional

from trackseerr.item_history import TRIGGER_MANUAL_IMPORT, GrabTrigger

SOURCES: tuple[str, ...] = ("download", "purchase", "rip", "manual", "inbox")


def source_from_provenance(trigger: Optional[GrabTrigger]) -> tuple[Optional[str], Optional[str]]:
    """Map the ambient grab trigger to ``(source, store)``; ``(None, None)`` when nothing is known (library scans)."""
    if trigger is None:
        return None, None
    if trigger.kind != TRIGGER_MANUAL_IMPORT:
        return "download", None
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
