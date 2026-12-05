"""Regression tests for callers routed through trackseerr.text_fold.fold_text."""

from __future__ import annotations

from pathlib import Path

from trackseerr.clients.mbid_enricher import artist_name_key
from trackseerr.list_monitoring import _norm_title
from trackseerr.m3u import _norm as m3u_norm
from trackseerr.request_submission import submit_batch_requests
from trackseerr.storage import Database


def test_artist_name_key_folds_diacritics() -> None:
    assert artist_name_key("Mötley Crüe") == artist_name_key("Motley Crue")


def test_m3u_norm_folds_diacritics() -> None:
    assert m3u_norm("Sigur Rós") == m3u_norm("Sigur Ros")


def test_list_monitoring_norm_title_folds_accents() -> None:
    assert _norm_title("Café del Mar") == _norm_title("Cafe del Mar")


def test_request_submission_batch_dedupes_folded_artist(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    try:
        db.upsert_user("user-alice", "alice", "alice@example.com", is_admin=False)
        db.update_account_settings({"default_quota_tracks": 100, "default_quota_albums": 100})
        alice = db.get_user("user-alice")
        items = [
            {"title": "Halo", "artist": "Beyoncé", "item_type": "track"},
            {"title": "Halo", "artist": "Beyonce", "item_type": "track"},
        ]
        submissions = submit_batch_requests(db, None, alice, items)
        assert len(submissions) == 1
    finally:
        db.close()
