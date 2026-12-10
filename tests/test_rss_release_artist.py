"""Regression tests for RSS/backlog _matches_request artist-lead filtering."""

from trackseerr.backlog_worker import _matches_request
from trackseerr.models import AcquisitionSearchResult


def _make_candidate(title: str) -> AcquisitionSearchResult:
    return AcquisitionSearchResult(
        download_id=f"rss-{hash(title)}",
        title=title,
        artist="",
        protocol="usenet",
        source="newznab",
        item_type="album",
    )


def test_matches_request_drops_featured_after_dash_and_wrong_lead():
    featured_req = {"artist": "Drake", "title": "Forever", "album": ""}
    assert _matches_request(_make_candidate("Other Artist - Forever feat. Drake - 2024 - FLAC"), featured_req) is False

    album_req = {"artist": "The Coup", "title": "", "album": "Steal This Album"}
    assert _matches_request(_make_candidate("Other Artist - Steal This Album [FLAC]"), album_req) is False
    assert _matches_request(_make_candidate("[2024] The Coup - Steal This Album [FLAC]"), album_req) is True

    rem_req = {"artist": "R.E.M.", "title": "", "album": "Automatic for the People"}
    assert _matches_request(_make_candidate("R.E.M. - Automatic for the People (1992) [FLAC]"), rem_req) is True
