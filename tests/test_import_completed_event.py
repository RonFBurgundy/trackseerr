"""Tests for the import_completed notification event and payload."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from trackseerr.acquisition_import import (
    ImportPipelineMixin,
    _ImportJob,
    _PollContext,
)
from trackseerr.api.routes.library.manual_import import (
    _CommitRun,
    manual_import_commit,
)
from trackseerr.api.routes.library.models import (
    ManualImportCommitRequest,
    ManualImportItem,
)
from trackseerr.models import NotificationEvent
from trackseerr.notifications import (
    ADMIN_DEFAULT_OFF,
    ADMIN_EVENT_LINKS,
    USER_FACING_EVENTS,
    admin_pref_default,
    build_import_completed_payload,
    format_notification,
)


def test_payload_shape_and_schema_version() -> None:
    paths = [
        "/music/Daft Punk/Discovery/CD1/01 - One More Time.flac",
        "/music/Daft Punk/Discovery/CD2/01 - Harder, Better, Faster, Stronger.flac",
    ]
    replaced = ["/music/Daft Punk/Discovery/old/01.mp3"]
    payload = build_import_completed_payload(
        source="download",
        artist="Daft Punk",
        album="Discovery",
        imported_paths=paths,
        replaced_paths=replaced,
        download_id="dl-1",
        request_id="req-1",
        artist_mbid="art-mbid",
        release_group_mbid="rg-mbid",
    )

    assert payload == {
        "schema_version": 1,
        "source": "download",
        "artist": "Daft Punk",
        "album": "Discovery",
        "album_folder": "/music/Daft Punk/Discovery",
        "imported_paths": paths,
        "file_count": 2,
        "is_upgrade": True,
        "replaced_paths": replaced,
        "download_id": "dl-1",
        "request_id": "req-1",
        "artist_mbid": "art-mbid",
        "release_group_mbid": "rg-mbid",
    }

    non_upgrade = build_import_completed_payload(
        source="manual_import",
        artist="Daft Punk",
        album="Discovery",
        imported_paths=paths[:1],
        replaced_paths=[],
    )
    assert non_upgrade["is_upgrade"] is False
    assert non_upgrade["file_count"] == 1
    assert non_upgrade["album_folder"] == "/music/Daft Punk/Discovery/CD1"


def test_download_import_dispatches_import_completed() -> None:
    importer = ImportPipelineMixin()
    db = MagicMock()
    db.get_active_download.return_value = None
    db.get_issue.return_value = None

    ctx = _PollContext(
        media_settings={},
        write_tags=False,
        embed_art=False,
        save_cover=False,
        plex_client=None,
        lidarr_mode=False,
    )
    job = _ImportJob(
        item={
            "artist": "Daft Punk",
            "title": "Discovery",
            "item_type": "album",
            "request_id": "req-42",
        },
        download_id="dl-42",
        client_id="client-1",
        client_config={},
        driver=MagicMock(),
        driver_type="sabnzbd",
        import_mode="move",
        status_dict={},
        target_lookup={},
        imported_paths=[
            "/music/Daft Punk/Discovery/01 - One More Time.flac",
            "/music/Daft Punk/Discovery/02 - Aerodynamic.flac",
        ],
        replaced_retired=["/music/Daft Punk/Discovery/01 - One More Time.mp3"],
        target_album={"id": "alb-1", "title": "Discovery", "mb_release_group_id": "rg-42"},
        target_summary="/music/Daft Punk/Discovery",
    )
    stats = {"imported": 0}

    with (
        patch("trackseerr.acquisition_import.settle_transfer_after_import", return_value="imported"),
        patch("trackseerr.acquisition_import.request_library_refresh"),
        patch("trackseerr.acquisition_import.notification_dispatcher") as mock_disp,
    ):
        importer._settle_download(db, ctx, job, stats)

    import_completed_calls = [
        c for c in mock_disp.dispatch.call_args_list
        if c.args[0] == NotificationEvent.IMPORT_COMPLETED
    ]
    assert len(import_completed_calls) == 1
    data = import_completed_calls[0].kwargs["data"]
    assert data["source"] == "download"
    assert data["artist"] == "Daft Punk"
    assert data["album"] == "Discovery"
    assert data["file_count"] == 2
    assert data["is_upgrade"] is True
    assert data["download_id"] == "dl-42"
    assert data["request_id"] == "req-42"
    assert data["release_group_mbid"] == "rg-42"


def test_no_dispatch_when_nothing_imported() -> None:
    importer = ImportPipelineMixin()
    db = MagicMock()
    db.get_active_download.return_value = None
    db.get_issue.return_value = None

    ctx = _PollContext(
        media_settings={},
        write_tags=False,
        embed_art=False,
        save_cover=False,
        plex_client=None,
        lidarr_mode=False,
    )
    job = _ImportJob(
        item={"artist": "Daft Punk", "title": "Discovery", "item_type": "album"},
        download_id="dl-empty",
        client_id="client-1",
        client_config={},
        driver=MagicMock(),
        driver_type="sabnzbd",
        import_mode="move",
        status_dict={},
        target_lookup={},
        imported_paths=[],
    )
    stats = {"imported": 0}

    with (
        patch("trackseerr.acquisition_import.settle_transfer_after_import", return_value="imported"),
        patch("trackseerr.acquisition_import.request_library_refresh"),
        patch("trackseerr.acquisition_import.notification_dispatcher") as mock_disp,
    ):
        importer._settle_download(db, ctx, job, stats)

    import_completed_calls = [
        c for c in mock_disp.dispatch.call_args_list
        if c.args[0] == NotificationEvent.IMPORT_COMPLETED
    ]
    assert import_completed_calls == []


def test_manual_import_commit_dispatches_import_completed(tmp_path) -> None:
    db = MagicMock()
    db.get_library_artist.return_value = {
        "id": "art-1",
        "name": "Daft Punk",
        "mbid": "art-mbid-1",
    }
    db.get_library_album.return_value = {
        "id": "alb-1",
        "title": "Discovery",
        "mb_release_group_id": "rg-mbid-1",
    }
    db.get_request.return_value = {"id": "req-99", "status": "approved"}
    db.get_request_catalog_link.return_value = (None, None)
    db.get_library_file_for_track.return_value = {}

    body = ManualImportCommitRequest(
        items=[
            ManualImportItem(
                source_path="/staging/01.flac",
                artist_name="Daft Punk",
                album_title="Discovery",
            )
        ],
        download_id="dl-manual",
    )
    run = _CommitRun(
        db=db,
        body=body,
        media_settings={},
        root_dir=tmp_path,
        download_row={"id": "dl-manual", "status": "completed", "request_id": "req-99"},
        download_client_type=None,
        client_roots=[],
        replaced_retired=["/music/Daft Punk/Discovery/01.mp3"],
    )

    def _fake_commit_one(commit_run: _CommitRun, _item: ManualImportItem) -> None:
        commit_run.imported_count += 1
        commit_run.results.append({
            "source_path": "/staging/01.flac",
            "destination_path": "/music/Daft Punk/Discovery/01.flac",
            "artist_id": "art-1",
            "album_id": "alb-1",
            "track_id": "trk-1",
            "file_id": "file-1",
            "status": "imported",
            "mode": "move",
            "rematch": False,
        })

    with (
        patch("trackseerr.api.routes.library.manual_import._prepare_commit", return_value=run),
        patch("trackseerr.api.routes.library.manual_import._commit_one_item", side_effect=_fake_commit_one),
        patch("trackseerr.api.routes.library.manual_import.request_library_refresh"),
        patch("trackseerr.api.routes.library.manual_import.notification_dispatcher") as mock_disp,
    ):
        resp = manual_import_commit(body=body, db=db, plex_client=None, _admin={"id": "admin-1"})

    assert resp["imported_count"] == 1
    mock_disp.dispatch.assert_called_once()
    call_event = mock_disp.dispatch.call_args.args[0]
    data = mock_disp.dispatch.call_args.kwargs["data"]
    assert call_event == NotificationEvent.IMPORT_COMPLETED
    assert data["source"] == "manual_import"
    assert data["artist"] == "Daft Punk"
    assert data["album"] == "Discovery"
    assert data["album_folder"] == "/music/Daft Punk/Discovery"
    assert data["imported_paths"] == ["/music/Daft Punk/Discovery/01.flac"]
    assert data["file_count"] == 1
    assert data["is_upgrade"] is True
    assert data["download_id"] == "dl-manual"
    assert data["request_id"] == "req-99"
    assert data["artist_mbid"] == "art-mbid-1"
    assert data["release_group_mbid"] == "rg-mbid-1"


def test_import_completed_not_user_facing_and_default_off() -> None:
    ev = NotificationEvent.IMPORT_COMPLETED.value
    assert ev not in USER_FACING_EVENTS
    assert ev in ADMIN_DEFAULT_OFF
    assert admin_pref_default(ev) == (False, False)
    assert ADMIN_EVENT_LINKS[ev] == "#/activity/history"


def test_message_text_for_import_completed() -> None:
    ev = NotificationEvent.IMPORT_COMPLETED.value
    payload = build_import_completed_payload(
        source="download",
        artist="Daft Punk",
        album="Discovery",
        imported_paths=["/music/Daft Punk/Discovery/01.flac", "/music/Daft Punk/Discovery/02.flac"],
        replaced_paths=[],
    )
    subj, body = format_notification(ev, payload)
    assert subj == "Imported: Daft Punk - Discovery"
    assert body == "2 file(s) imported into /music/Daft Punk/Discovery"

    upgrade_payload = build_import_completed_payload(
        source="download",
        artist="Daft Punk",
        album="Discovery",
        imported_paths=["/music/Daft Punk/Discovery/01.flac"],
        replaced_paths=["/music/Daft Punk/Discovery/01.mp3"],
    )
    subj_up, body_up = format_notification(ev, upgrade_payload)
    assert subj_up == "Imported: Daft Punk - Discovery"
    assert body_up == "1 file(s) imported into /music/Daft Punk/Discovery (upgrade)"
