"""Tests for trackseerr.display_timezone validation and precedence."""

from trackseerr.display_timezone import (
    is_valid_timezone,
    resolve_display_timezone,
    server_timezone,
)


def test_is_valid_timezone():
    assert is_valid_timezone("UTC") is True
    assert is_valid_timezone("America/Regina") is True
    assert is_valid_timezone("Europe/London") is True
    assert is_valid_timezone("") is False
    assert is_valid_timezone("   ") is False
    assert is_valid_timezone("Mars/Olympus_Mons") is False
    assert is_valid_timezone("America/Regina\x00") is False


def test_server_timezone_reads_valid_tz(monkeypatch):
    monkeypatch.setenv("TZ", "  America/Toronto  ")
    assert server_timezone() == "America/Toronto"

    monkeypatch.setenv("TZ", "Not/A_Zone")
    assert server_timezone() == ""

    monkeypatch.delenv("TZ", raising=False)
    assert server_timezone() == ""


def test_resolve_display_timezone_precedence(monkeypatch):
    monkeypatch.setenv("TZ", "America/Toronto")
    assert resolve_display_timezone("America/Regina") == "America/Regina"
    assert resolve_display_timezone("  Europe/Berlin  ") == "Europe/Berlin"
    assert resolve_display_timezone("") == "America/Toronto"
    assert resolve_display_timezone(None) == "America/Toronto"
    assert resolve_display_timezone("Bogus/Zone") == "America/Toronto"

    monkeypatch.delenv("TZ", raising=False)
    assert resolve_display_timezone("") == ""
    assert resolve_display_timezone(None) == ""
    assert resolve_display_timezone("Bogus/Zone") == ""
