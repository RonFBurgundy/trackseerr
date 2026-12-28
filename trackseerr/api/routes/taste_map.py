"""The signed-in user's taste map (genre islands, artist lights, links)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends

from trackseerr import taste_map
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client
from trackseerr.api.routes.account import account_user_or_acting_key
from trackseerr.api.schemas.taste_map import TasteMap, TasteMapTimeline
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.config import Config
from trackseerr.storage import Database

router = APIRouter()


@router.get("", response_model=TasteMap)
def get_taste_map(
    window: Literal["30d", "365d", "all", "time"] = "365d",
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Genre islands, artist lights and similarity links built from this user's own taste profile."""
    return taste_map.get_taste_map(db, discovery, str(user["id"]), window, config)


@router.get("/timeline", response_model=TasteMapTimeline)
def get_taste_map_timeline(
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Monthly snapshots of the trailing three months, keyed to the Through time map (window=time)."""
    return taste_map.get_taste_map_timeline(db, discovery, str(user["id"]), config)
