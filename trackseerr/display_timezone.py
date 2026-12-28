"""Display time zone validation and resolution helpers."""

import os
import zoneinfo


def is_valid_timezone(name: str) -> bool:
    """Return True if ``name`` is a non-empty IANA time zone accepted by ``zoneinfo.ZoneInfo``."""
    if not name:
        return False
    try:
        zoneinfo.ZoneInfo(name)
        return True
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return False


def server_timezone() -> str:
    """Return the container's ``TZ`` environment variable if it is a valid IANA time zone, else ``""``."""
    tz = os.environ.get("TZ", "").strip()
    return tz if is_valid_timezone(tz) else ""


def resolve_display_timezone(stored: str | None) -> str:
    """Resolve the effective display time zone: stored setting, else ``TZ``, else ``""``."""
    candidate = (stored or "").strip()
    if is_valid_timezone(candidate):
        return candidate
    return server_timezone()
