"""CodeQL hardening: artwork paths stay in the cache, error details stay out of responses, keys stay out of logs."""

import logging
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

import trackseerr.concert_providers as cp
from trackseerr.mediacover import MediaCoverService

SECRET = "SECRET-DETAIL-9f3a"
URL = "https://coverartarchive.org/release-group/x/front-500"


def test_mediacover_rejects_path_outside_cache(tmp_path):
    service = MediaCoverService(base_dir=tmp_path)
    outside = tmp_path / "elsewhere" / "evil.jpg"
    with patch("trackseerr.mediacover.requests.get") as get:
        assert service.cache_image(outside, URL) is False
    get.assert_not_called()
    assert not outside.exists()
    with pytest.raises(ValueError):
        service._confine(tmp_path / "mediacover" / ".." / "escape.jpg")


def test_mediacover_rejects_symlink_escape(tmp_path):
    service = MediaCoverService(base_dir=tmp_path)
    secret_dir = tmp_path / "private"
    secret_dir.mkdir()
    os.symlink(secret_dir, service.artists_dir / "link")
    with pytest.raises(ValueError):
        service._confine(service.artists_dir / "link" / "x.jpg")


def test_mediacover_paths_stay_inside_cache(tmp_path):
    service = MediaCoverService(base_dir=tmp_path)
    for path in (service.get_artist_poster_path("abc-123"), service.get_album_cover_path("def")):
        assert path.is_relative_to((tmp_path / "mediacover").resolve())
    assert service.ensure_artwork("artist_poster", "../../etc/passwd", URL) is None


def test_concert_provider_logs_never_contain_api_key(caplog):
    class _Resp:
        status_code = 500
        headers: dict = {}

        def json(self):
            return {}

    class _Session:
        def get(self, url, params=None, headers=None, timeout=None):
            return _Resp()

    class _Boom:
        def get(self, url, params=None, headers=None, timeout=None):
            raise requests.ConnectionError(f"failed {url}?apikey={SECRET}")

    with caplog.at_level(logging.DEBUG):
        for session in (_Session(), _Boom()):
            with pytest.raises(cp.ConcertProviderError):
                cp._get_json(
                    session, "https://example.test/api", {"apikey": SECRET, "q": "x"}, None, retries=0, sleep=lambda _s: None
                )
    assert SECRET not in caplog.text


def test_rename_error_response_hides_exception_text():
    from trackseerr.api.routes.library import tagging

    db = MagicMock()
    db.get_media_management_settings.return_value = {"root_folder_path": "/music"}
    db.get_library_file.return_value = {"id": "f1", "file_path": "/music/a.flac", "track_id": "t1"}
    with patch.object(tagging, "validate_media_path", side_effect=RuntimeError(SECRET)), patch.object(
        tagging, "request_library_refresh"
    ):
        res = tagging.apply_renames(db, ["f1"])
    assert SECRET not in str(res)
    assert res["errors"] and "log" in res["errors"][0]

    with patch.object(tagging, "validate_media_path", return_value=MagicMock(exists=lambda: True, is_file=lambda: True)), patch.object(
        tagging, "_is_cosmetic_move", return_value=True
    ), patch.object(tagging, "rename_library_file", side_effect=RuntimeError(SECRET)), patch.object(
        tagging, "request_library_refresh"
    ):
        db.get_library_track.return_value = {"id": "t1"}
        res = tagging.apply_renames(db, ["f1"])
    assert SECRET not in str(res)
    assert res["errors"]


def test_stored_match_error_hides_exception_text():
    from trackseerr import match_suggestions

    db = MagicMock()
    db.get_match_suggestion.return_value = {"candidate": {"recordings": []}}
    with patch.object(match_suggestions, "apply_match", side_effect=requests.RequestException(SECRET)), patch.object(
        match_suggestions, "_recordings_from", return_value=[]
    ):
        res = match_suggestions.apply_stored_suggestions(db, MagicMock(), ["alb-1"])
    assert res[0]["status"] == "error"
    assert SECRET not in str(res)


def test_album_file_delete_reason_hides_exception_text(tmp_path):
    from trackseerr.api.routes.library import _shared

    db = MagicMock()
    db.get_media_management_settings.return_value = {}
    with patch.object(_shared, "_library_root", side_effect=OSError(SECRET)):
        reason = _shared._unlink_library_file(db, {"file_path": str(tmp_path)})
    assert reason is not None and SECRET not in reason


def test_manual_import_failure_hides_exception_text(tmp_path):
    from trackseerr.api.routes.library import manual_import
    from trackseerr.api.routes.library.models import ManualImportCommitRequest, ManualImportItem

    from trackseerr.storage import Database

    test_db = Database(str(tmp_path / "m.db"))
    body = ManualImportCommitRequest(items=[ManualImportItem(source_path="/nowhere/a.flac", mode="move")])
    with patch.object(manual_import, "_commit_one_item", side_effect=RuntimeError(SECRET)):
        res = manual_import.commit_manual_import(body, test_db, None, {"id": "admin-1", "username": "admin"})
    assert SECRET not in str(res)
    assert res["results"][0]["status"] == "failed"
