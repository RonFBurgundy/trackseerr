"""Library-wide cleanup of ``library_files`` rows whose files no longer exist on disk."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from trackseerr.item_history import emit
from trackseerr.redaction import safe_exc

logger = logging.getLogger(__name__)


def _check_root(root: Path) -> str | None:
    """Returns a plain skip reason if ``root`` is missing, not a directory, or empty."""
    try:
        if not root.exists():
            return f"music root does not exist: {root}"
        if not root.is_dir():
            return f"music root is not a directory: {root}"
        if next(root.iterdir(), None) is None:
            return f"music root is empty: {root}"
    except OSError as exc:
        logger.warning("MissingFileCleanup: could not inspect root %s: %s", root, safe_exc(exc))
        return f"could not access music root: {safe_exc(exc)}"
    return None


def _collect_missing_rows(
    db: Any, resolved_root: Path, batch_size: int
) -> tuple[int, int, list[dict[str, Any]]]:
    """Pass 1: walks all ``library_files`` rows and collects missing ones under ``resolved_root``."""
    total_under_root = 0
    outside_root = 0
    missing_rows: list[dict[str, Any]] = []

    for row in db.iter_library_file_rows(batch_size=batch_size):
        fpath_raw = row.get("file_path")
        if not fpath_raw:
            outside_root += 1
            continue
        fpath = Path(str(fpath_raw))
        try:
            resolved_fpath = fpath.resolve()
        except OSError as exc:
            logger.warning("MissingFileCleanup: could not resolve %s: %s", fpath_raw, safe_exc(exc))
            outside_root += 1
            continue
        if not resolved_fpath.is_relative_to(resolved_root):
            outside_root += 1
            continue

        total_under_root += 1
        try:
            exists = fpath.exists()
        except OSError as exc:
            logger.warning("MissingFileCleanup: stat failed for %s: %s", fpath_raw, safe_exc(exc))
            continue
        if not exists:
            missing_rows.append(row)

    return total_under_root, outside_root, missing_rows


def _delete_missing_rows(
    db: Any,
    missing_rows: list[dict[str, Any]],
    *,
    trigger: str,
    trigger_label: str,
) -> int:
    """Pass 2: re-checks existence, records ``file_missing`` item history, and deletes DB rows."""
    removed = 0
    for row in missing_rows:
        fpath_raw = row["file_path"]
        fpath = Path(str(fpath_raw))
        try:
            if fpath.exists():
                continue
        except OSError as exc:
            logger.warning("MissingFileCleanup: re-check stat failed for %s: %s", fpath_raw, safe_exc(exc))
            continue

        if row.get("track_id"):
            emit(
                db,
                "file_missing",
                track_id=str(row["track_id"]),
                dedupe_last=True,
                message="Scanner found the file gone from disk",
                details={
                    "path": str(fpath_raw),
                    "quality": row.get("quality_name"),
                    "codec": row.get("codec"),
                },
                trigger=trigger,
                trigger_label=trigger_label,
            )
        if db.delete_library_file(str(row["id"])):
            removed += 1
    return removed


def prune_missing_file_records(
    db: Any,
    *,
    root: Path,
    trigger: str,
    trigger_label: str,
    max_missing_ratio: float = 0.02,
    min_abort_count: int = 25,
    batch_size: int = 5000,
) -> dict[str, Any]:
    """Removes ``library_files`` rows under ``root`` whose files are gone from disk.

    Aborts without deleting anything when ``root`` is missing/empty or when the missing
    count exceeds ``max(min_abort_count, max_missing_ratio * total_under_root)``.
    """
    skip_reason = _check_root(root)
    if skip_reason is not None:
        return {"removed": 0, "skipped": skip_reason}

    try:
        resolved_root = root.resolve()
    except OSError as exc:
        logger.warning("MissingFileCleanup: could not resolve root %s: %s", root, safe_exc(exc))
        return {"removed": 0, "skipped": f"could not resolve music root: {safe_exc(exc)}"}

    total_under_root, outside_root, missing_rows = _collect_missing_rows(db, resolved_root, batch_size)
    missing_count = len(missing_rows)
    threshold = max(min_abort_count, max_missing_ratio * total_under_root)
    if missing_count > threshold:
        reason = (
            f"too many files missing at once ({missing_count} of {total_under_root}), "
            "the music folder may be offline"
        )
        logger.warning("MissingFileCleanup: %s", reason)
        return {"removed": 0, "missing": missing_count, "skipped": reason}

    removed = _delete_missing_rows(
        db,
        missing_rows,
        trigger=trigger,
        trigger_label=trigger_label,
    )
    logger.info(
        "MissingFileCleanup: checked=%d removed=%d outside_root=%d",
        total_under_root,
        removed,
        outside_root,
    )
    return {"removed": removed, "checked": total_under_root, "outside_root": outside_root}
