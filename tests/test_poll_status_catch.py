"""Regression tests for _poll_status exception handling."""

import logging
from unittest.mock import MagicMock

from trackseerr.acquisition_worker import _poll_status
from trackseerr.clients.acquisition.slskd import SlskdTransientError


class _FakeDriver:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def get_status(self, target_lookup: str) -> dict:
        raise self._exc


def test_poll_status_catches_unexpected_keyerror(caplog) -> None:
    db = MagicMock()
    driver = _FakeDriver(KeyError("x"))
    item = {"id": "dl-1", "status": "downloading"}

    with caplog.at_level(logging.ERROR):
        result = _poll_status(db, driver, item, "hash-123", {}, is_slskd=False)

    assert result is None
    assert "Unexpected error querying driver status for hash-123" in caplog.text


def test_poll_status_catches_slskd_transient_error(caplog) -> None:
    db = MagicMock()
    driver = _FakeDriver(SlskdTransientError("timeout"))
    item = {"id": "dl-2", "status": "downloading"}

    with caplog.at_level(logging.WARNING):
        result = _poll_status(db, driver, item, "hash-456", {}, is_slskd=True)

    assert result is None
    assert "Exception querying driver status for hash-456" in caplog.text
