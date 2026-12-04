"""Pure ASGI middleware refusing state-changing ``/api/`` requests when ``read_only`` is enabled."""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SIGN_IN_PATHS = frozenset(
    {
        "/api/auth/local/login",
        "/api/auth/logout",
        "/api/auth/plex/pin",
        "/api/auth/plex/verify",
    }
)


class ReadOnlyMiddleware:
    """Block mutating ``/api/`` requests with HTTP 403 when ``app.state.config.read_only`` is true."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            app_obj = scope.get("app")
            state = getattr(app_obj, "state", None)
            config = getattr(state, "config", None)
            if getattr(config, "read_only", False):
                method = str(scope.get("method", "")).upper()
                path = str(scope.get("path", ""))
                if (
                    method in _WRITE_METHODS
                    and path.startswith("/api/")
                    and path.rstrip("/") not in _SIGN_IN_PATHS
                ):
                    await JSONResponse(
                        {"detail": "This is a read-only preview. Changes are turned off."},
                        status_code=403,
                    )(scope, receive, send)
                    return

        await self.app(scope, receive, send)
