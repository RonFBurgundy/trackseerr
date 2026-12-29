"""Library health: server-vs-disk findings and weak import matches ("Needs review"). Admin only, core tier.

Server paths reveal the host layout, so none of these endpoints are reachable by non-admins.
"""

import logging
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from trackseerr import library_health
from trackseerr.api.dependencies import get_active_media_server, get_config, get_db, require_admin, require_core_tier
from trackseerr.api.schemas.library_health import (
    LibraryHealthCount,
    LibraryHealthDismissed,
    LibraryHealthMappingResponse,
    LibraryHealthResponse,
    LibraryHealthShortened,
    LibraryHealthStarted,
    LibraryHealthWeekly,
)
from trackseerr.config import Config
from trackseerr.media_servers import capabilities_for, registry
from trackseerr.media_servers.base import MediaServer
from trackseerr.redaction import safe_exc
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(require_admin), Depends(require_core_tier)])


class DismissRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    scope: Literal["file", "folder"]


class MappingRequest(BaseModel):
    server_prefix: str = Field(max_length=4096)
    local_prefix: str = Field(min_length=1, max_length=4096)
    server_id: Optional[str] = None


def _music_root(db: Database) -> Path:
    return Path(db.get_media_management_settings().get("root_folder_path") or "/music")


def _overview_server(active_server: Optional[MediaServer]) -> Optional[MediaServer]:
    if registry.is_installed():
        for _, srv in registry.media_servers(registry.ROLE_REFRESH):
            if srv.capabilities.file_paths:
                return srv
        return None
    return active_server


def _single_file_path_server_row(db: Database) -> Optional[dict[str, Any]]:
    rows = [r for r in db.list_media_server_rows() if capabilities_for(r["kind"]).file_paths]
    return rows[0] if len(rows) == 1 else None


@router.get("", response_model=LibraryHealthResponse, response_model_exclude_unset=True, summary="Library health findings, grouped, with the last run")
def get_library_health(
    db: Database = Depends(get_db),
    server: Optional[MediaServer] = Depends(get_active_media_server),
) -> dict[str, Any]:
    findings = db.list_library_health_findings()
    overview_server = _overview_server(server)
    return {
        "findings": [library_health.finding_view(f) for f in findings],
        "groups": library_health.group_findings(findings),
        "last_run": library_health.run_view(db.get_last_library_health_run()),
        "running": library_health.is_running(),
        "mapping": library_health.mapping_view(db),
        "mappings": library_health.mappings_view(db),
        "server": (
            {"kind": overview_server.kind, "file_paths": bool(overview_server.capabilities.file_paths)}
            if overview_server
            else None
        ),
        "count": len(findings),
        "weekly": db.get_library_health_weekly(),
    }


@router.get("/count", response_model=LibraryHealthCount, response_model_exclude_unset=True, summary="Number of open findings (nav badge)")
def get_library_health_count(db: Database = Depends(get_db)) -> dict[str, int]:
    return {"count": db.count_library_health_findings()}


@router.post("/check", response_model=LibraryHealthStarted, response_model_exclude_unset=True, status_code=status.HTTP_202_ACCEPTED, summary="Start a check in the background")
def start_library_health_check(
    db: Database = Depends(get_db),
    server: Optional[MediaServer] = Depends(get_active_media_server),
) -> Any:
    if not library_health.start_check_async(db, server, music_root=_music_root(db)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A library health check is already running")
    return JSONResponse({"started": True}, status_code=status.HTTP_202_ACCEPTED)


@router.post("/dismiss", response_model=LibraryHealthDismissed, response_model_exclude_unset=True, summary="Ignore a file or folder from now on")
def dismiss_library_health(body: DismissRequest, db: Database = Depends(get_db)) -> dict[str, Any]:
    path = body.path.strip()
    if not path.startswith("/"):
        raise HTTPException(status_code=422, detail="Only a file or folder path can be dismissed.")
    path = path.rstrip("/") if len(path) > 1 else path
    db.add_library_health_dismissal(body.scope, path)
    removed = (
        db.delete_library_health_finding_by_path(path)
        if body.scope == "file"
        else db.delete_library_health_findings_under(path)
    )
    return {"dismissed": True, "removed": removed}


@router.post(
    "/findings/{finding_id}/shorten",
    response_model=LibraryHealthShortened,
    response_model_exclude_unset=True,
    summary="Shorten a file or folder name exceeding the length limit",
)
def shorten_finding(
    finding_id: str,
    db: Database = Depends(get_db),
    server: Optional[MediaServer] = Depends(get_active_media_server),
) -> dict[str, Any]:
    finding = db.get_library_health_finding(finding_id)
    if not finding:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Finding not found")
    try:
        return library_health.shorten_long_name(db, finding, music_root=_music_root(db), server=server)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The file or folder is gone; the finding was removed.",
        ) from exc
    except OSError as exc:
        logger.exception("Failed to shorten %s: %s", finding.get("path"), safe_exc(exc))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to shorten path: {safe_exc(exc)}",
        ) from exc


@router.put("/mapping", response_model=LibraryHealthMappingResponse, response_model_exclude_unset=True, summary="Save the media-server path mapping")
def put_library_health_mapping(
    body: MappingRequest,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    target_row: Optional[dict[str, Any]] = None
    if body.server_id:
        target_row = db.get_media_server_row(body.server_id)
        if target_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media server not found")
    else:
        target_row = _single_file_path_server_row(db)

    if target_row is not None:
        db.set_media_server_row_path_mapping(
            target_row["id"],
            {"server_prefix": body.server_prefix, "local_prefix": body.local_prefix, "auto": False, "server_kind": target_row["kind"]},
        )
        registry.reload(config, db)
        return {
            "mapping": {"server_prefix": body.server_prefix, "local_prefix": body.local_prefix, "auto": False},
            "mappings": library_health.mappings_view(db),
        }

    kind = ""
    existing = db.get_media_server_path_mapping()
    if existing:
        kind = existing.get("server_kind") or ""
    db.set_media_server_path_mapping(
        {"server_prefix": body.server_prefix, "local_prefix": body.local_prefix, "auto": False, "server_kind": kind}
    )
    return {"mapping": library_health.mapping_view(db)}


@router.delete("/mapping", response_model=LibraryHealthMappingResponse, response_model_exclude_unset=True, summary="Clear the media-server path mapping")
def delete_library_health_mapping(
    server_id: Optional[str] = None,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    target_row: Optional[dict[str, Any]] = None
    if server_id:
        target_row = db.get_media_server_row(server_id)
        if target_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media server not found")
    else:
        target_row = _single_file_path_server_row(db)

    if target_row is not None:
        db.set_media_server_row_path_mapping(target_row["id"], None)
        registry.reload(config, db)
        return {"mapping": None, "mappings": library_health.mappings_view(db)}

    db.set_media_server_path_mapping(None)
    return {"mapping": None}


class WeeklyRequest(BaseModel):
    enabled: bool


@router.put("/weekly", response_model=LibraryHealthWeekly, response_model_exclude_unset=True, summary="Turn the weekly check on or off")
def put_library_health_weekly(body: WeeklyRequest, db: Database = Depends(get_db)) -> dict[str, bool]:
    db.set_library_health_weekly(body.enabled)
    return {"weekly": db.get_library_health_weekly()}
