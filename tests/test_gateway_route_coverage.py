"""Regression guard ensuring every require_user API route has an explicit gateway decision."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

from fastapi.routing import APIRoute

from trackseerr.api import tier_middleware as tm
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import require_admin, require_user
from trackseerr.config import Config
from trackseerr.storage import Database

# require_user routes intentionally NOT exposed on the gateway, with a reason per entry.
# Adding a new require_user route without adding it to a gateway allowlist or here fails CI.
GATEWAY_NOT_EXPOSED: dict[tuple[str, str], str] = {
    ("GET", "/api/library/{entity}/{entity_id}/history"): "Core-only library audit trail (Depends(require_core_tier)).",
    ("GET", "/api/library/artists/{artist_id}/server-links"): "Core-only Open in… media server links (Depends(require_core_tier)); library is not exposed on the gateway.",
    ("GET", "/api/library/albums/{album_id}/server-links"): "Core-only Open in… media server links (Depends(require_core_tier)); library is not exposed on the gateway.",
    ("GET", "/api/library/tracks/{track_id}/server-links"): "Core-only Open in… media server links (Depends(require_core_tier)); library is not exposed on the gateway.",
    ("GET", "/api/system/changelog"): "Changelog/build metadata endpoint is not exposed on the gateway.",
    ("POST", "/api/library/availability/annotate"): "Core-only batch annotation called server-side by the gateway; never served to browsers on the gateway.",
}


def _collect_dependant_calls(dependant: Any) -> set[Any]:
    calls: set[Any] = set()
    if dependant is None:
        return calls
    if dependant.call is not None:
        calls.add(dependant.call)
    for sub in dependant.dependencies:
        calls.update(_collect_dependant_calls(sub))
    return calls


def _iter_api_routes(
    routes: list[Any],
    prefix: str = "",
    inherited_deps: tuple[Any, ...] = (),
) -> Iterator[tuple[str, APIRoute, set[Any]]]:
    for route in routes:
        if hasattr(route, "original_router") and hasattr(route, "include_context"):
            sub_prefix = prefix + (route.include_context.prefix or "")
            router_deps = (
                inherited_deps
                + tuple(getattr(route.include_context, "dependencies", ()) or ())
                + tuple(getattr(route.original_router, "dependencies", ()) or ())
            )
            yield from _iter_api_routes(route.original_router.routes, sub_prefix, router_deps)
        elif isinstance(route, APIRoute):
            dep_calls = _collect_dependant_calls(route.dependant)
            for dep in inherited_deps:
                if getattr(dep, "dependency", None) is not None:
                    dep_calls.add(dep.dependency)
            yield prefix + route.path, route, dep_calls


def _is_gateway_matched(method: str, route_path: str) -> bool:
    sample_path = re.sub(r"\{[^}]+\}", "sample", route_path).rstrip("/") or "/"
    if tm._allowed(tm.GATEWAY_LOCAL_ALLOWLIST, method, sample_path):
        return True
    if tm._allowed(tm.GATEWAY_FORWARD_SERVICE_ALLOWLIST, method, sample_path):
        return True
    return tm._allowed(tm.GATEWAY_FORWARD_ALLOWLIST, method, sample_path) and not tm._allowed(
        tm.GATEWAY_FORWARD_DENYLIST, method, sample_path
    )


def test_every_require_user_api_route_has_gateway_decision(tmp_path: Path) -> None:
    """Every /api/... require_user (non-admin) route must be gateway-matched or in GATEWAY_NOT_EXPOSED."""
    db = Database(str(tmp_path / "coverage.db"))
    try:
        cfg = Config(
            plex_url="http://127.0.0.1:32400",
            plex_token="token",
            data_dir=str(tmp_path),
            role="all-in-one",
            internal_core_secret="s" * 40,
        )
        app = create_app(db=db, config=cfg)
    finally:
        db.close()

    for entry, reason in GATEWAY_NOT_EXPOSED.items():
        assert reason.strip(), f"Missing reason for GATEWAY_NOT_EXPOSED entry {entry}"

    uncovered: list[tuple[str, str]] = []
    for full_path, route, dep_calls in _iter_api_routes(app.routes):
        if not full_path.startswith("/api/"):
            continue
        if require_user not in dep_calls or require_admin in dep_calls:
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            if _is_gateway_matched(method, full_path):
                continue
            if (method, full_path) not in GATEWAY_NOT_EXPOSED:
                uncovered.append((method, full_path))

    assert not uncovered, f"require_user routes without a gateway decision: {uncovered}"
