"""Inbox scan webhook API route."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from trackseerr.api.dependencies import get_config, get_db, require_admin, require_core_tier
from trackseerr.api.response_models import ApiModel
from trackseerr.api.routes.library._shared import native_only
from trackseerr.config import Config
from trackseerr.inbox import start_inbox_import_async
from trackseerr.storage import Database

router = APIRouter()


class InboxScanResponse(ApiModel):
    """Response from triggering an inbox scan."""

    started: bool
    message: str


@router.post(
    "/scan",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(require_admin)],
    response_model=InboxScanResponse,
)
def scan_inbox(
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> InboxScanResponse:
    """Scans the Inbox folder now. Point a ripper's after-rip hook or webhook here."""
    if not str(db.get_media_management_settings().get("inbox_folder_path") or "").strip():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No inbox folder set. Set one in Settings > Media Management.",
        )
    started = start_inbox_import_async(db, config)
    return InboxScanResponse(
        started=started,
        message="Inbox scan started" if started else "An inbox scan is already running",
    )
