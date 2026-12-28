"""Shared base for typed API response models.

``ApiModel`` doubles as an output filter and a test-time completeness check:

* Production (``extra="ignore"``): keys not declared on a response model are dropped, so an
  undeclared key added to a handler's dict by accident is not serialised. This does not protect
  declared fields: a secret held in a declared field is still sent, so each route must keep
  redacting or masking those itself.
* Tests (``TRACKSEERR_STRICT_RESPONSES`` truthy, set in ``tests/conftest.py``):
  ``extra="forbid"`` makes any undeclared key raise, so an incomplete model fails the
  suite instead of silently dropping data.
"""

import os
import re
from typing import Any

from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

_TRUTHY = {"1", "true", "yes", "on"}
_NAIVE_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?$")


def _strict_enabled() -> bool:
    return os.environ.get("TRACKSEERR_STRICT_RESPONSES", "").strip().lower() in _TRUTHY


def _utc_marker(value: str) -> str:
    """Append 'Z' (and normalize space separator to 'T') on zone-less ISO-like timestamps."""
    if len(value) < 19 or value[4] != "-" or value[10] not in (" ", "T") or (len(value) > 19 and value[19] != "."):
        return value
    if _NAIVE_TS_RE.match(value):
        return f"{value[:10]}T{value[11:]}Z"
    return value


def _mark_naive_timestamps(obj: Any) -> Any:
    """Recursively attach UTC 'Z' markers to naive timestamp strings in serialized payloads."""
    if isinstance(obj, str):
        return _utc_marker(obj)
    if isinstance(obj, dict):
        return {k: _mark_naive_timestamps(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mark_naive_timestamps(item) for item in obj]
    if isinstance(obj, tuple):
        return tuple(_mark_naive_timestamps(item) for item in obj)
    return obj


_EXTRA = "forbid" if _strict_enabled() else "ignore"


class ApiModel(BaseModel):
    """Base for every response model."""

    model_config = ConfigDict(extra=_EXTRA, from_attributes=True)


class UtcJSONResponse(JSONResponse):
    """SQLite CURRENT_TIMESTAMP values are UTC without a zone; browsers read zone-less times as local, so every JSON response marks them."""

    def render(self, content: Any) -> bytes:
        return super().render(_mark_naive_timestamps(content))
