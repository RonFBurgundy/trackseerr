"""The signed-in user's taste map (genre islands, artist lights, links)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends

from trackseerr import taste_map
from trackseerr.api.dependencies import get_db, get_discovery_client, require_user
from trackseerr.api.schemas.taste_map import TasteMap
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.storage import Database

router = APIRouter()


@router.get("", response_model=TasteMap)
def get_taste_map(
    window: Literal["30d", "365d", "all"] = "365d",
    db: Database = Depends(get_db),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Genre islands, artist lights and similarity links built from this user's own taste profile."""
    return taste_map.build_taste_map(db, discovery, str(user["id"]), window)
