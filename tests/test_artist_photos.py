"""Artist photos: Wikidata P18 batching, caching, URL building, and where the photo is used."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from trackseerr import artist_photos as ap
from trackseerr import for_me, similar_artists
from trackseerr.artist_fame import FameBudget
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "photos.db"))
    yield database
    database.close()


def _resp(entities):
    resp = MagicMock()
    resp.json.return_value = {"entities": entities}
    resp.raise_for_status.return_value = None
    return resp


def _entity(file_name=None):
    if file_name is None:
        return {"claims": {}}
    return {"claims": {"P18": [{"mainsnak": {"datavalue": {"value": file_name}}}]}}


def test_url_encodes_spaces_and_unicode():
    url = ap.photo_url("Björk 2012 (cropped).jpg")
    assert url == "https://commons.wikimedia.org/wiki/Special:FilePath/Bj%C3%B6rk_2012_%28cropped%29.jpg?width=300"


def test_batches_of_50_and_user_agent(db):
    qids = [f"Q{i}" for i in range(120)]
    with patch.object(ap.requests, "get", side_effect=lambda *a, **kw: _resp({q: _entity("A b.jpg") for q in kw["params"]["ids"].split("|")})) as get:
        photos = ap._qid_photos(db, qids)
    assert [len(c.kwargs["params"]["ids"].split("|")) for c in get.call_args_list] == [50, 50, 20]
    assert get.call_args.kwargs["params"]["props"] == "claims"
    assert get.call_args.kwargs["headers"]["User-Agent"].startswith("Trackseerr/")
    assert len(photos) == 120 and all(u.endswith("A_b.jpg?width=300") for u in photos.values())


def test_cache_hit_skips_request(db):
    with patch.object(ap.requests, "get", return_value=_resp({"Q1": _entity("x.jpg")})) as get:
        first = ap._qid_photos(db, ["Q1"])
        assert ap._qid_photos(db, ["Q1"]) == first
    assert get.call_count == 1


def test_negative_cache_for_no_photo(db):
    with patch.object(ap.requests, "get", return_value=_resp({"Q1": _entity(None)})) as get:
        assert ap._qid_photos(db, ["Q1"]) == {"Q1": ""}
        assert ap._qid_photos(db, ["Q1"]) == {"Q1": ""}
    assert get.call_count == 1


def test_failure_cached_twenty_minutes(db):
    with patch.object(ap.requests, "get", side_effect=requests.ConnectionError("down")) as get:
        assert ap._qid_photos(db, ["Q1"]) == {}
        assert ap._qid_photos(db, ["Q1"]) == {}
    assert get.call_count == 1


def test_no_network_makes_no_request(db):
    with patch.object(ap.requests, "get") as get, patch.object(ap, "_qids_for", return_value={"m1": "Q1"}) as qids:
        assert ap.artist_photo(db, "m1", allow_network=False) is None
    get.assert_not_called()
    assert qids.call_args.args[2] is False


def test_artist_photo_maps_mbid_and_passes_budget(db):
    budget = FameBudget(remaining=1)
    with patch.object(ap, "_qids_for", return_value={"m1": "Q1", "m2": "Q2"}) as qids, patch.object(
        ap.requests, "get", return_value=_resp({"Q1": _entity("Radiohead.jpg"), "Q2": _entity(None)})
    ):
        out = ap.artist_photos(db, ["m1", "m2", "m1"], True, budget)
    assert out == {"m1": "https://commons.wikimedia.org/wiki/Special:FilePath/Radiohead.jpg?width=300"}
    assert qids.call_args.args[3] is budget
    assert qids.call_args.args[1] == ["m1", "m2"]


def test_artist_picture_prefers_commons(db, monkeypatch):
    monkeypatch.setattr(similar_artists, "artist_photo", lambda *a, **k: "https://commons.wikimedia.org/p.jpg")
    top = MagicMock()
    monkeypatch.setattr(similar_artists, "artist_top_tracks", top)
    assert similar_artists.artist_picture(db, MagicMock(), "X", "m1") == "https://commons.wikimedia.org/p.jpg"
    top.assert_not_called()


def test_artist_picture_falls_back_to_cover(db, monkeypatch):
    monkeypatch.setattr(similar_artists, "artist_photo", lambda *a, **k: None)
    monkeypatch.setattr(
        similar_artists, "artist_top_tracks", lambda *a, **k: [similar_artists.TopTrack("t", "X", None, cover_url="https://cov/1.jpg")]
    )
    assert similar_artists.artist_picture(db, MagicMock(), "X", "m1") == "https://cov/1.jpg"


def test_card_prefers_commons_photo(db, monkeypatch):
    monkeypatch.setattr(for_me, "artist_photo", lambda _db, mbid, **k: "https://commons.wikimedia.org/c.jpg")
    monkeypatch.setattr(for_me, "_cached_discography_cover", lambda *a: "https://cov/rg.jpg")
    lookup = MagicMock()
    monkeypatch.setattr(for_me, "artist_picture", lookup)
    card = for_me._candidate_card(db, MagicMock(), {"mbid": "M-1"}, "Band")
    assert card["cover_url"] == "https://commons.wikimedia.org/c.jpg"
    lookup.assert_not_called()


def test_profile_header_uses_commons_photo(db, monkeypatch):
    enricher = MagicMock()
    enricher.get_artist_details.return_value = {"name": "Radiohead"}
    enricher.get_artist_discography.return_value = []
    monkeypatch.setattr("trackseerr.mb_metadata_store.get_shared_enricher", lambda _db: enricher)
    monkeypatch.setattr(similar_artists, "artist_photo", lambda *a, **k: "https://commons.wikimedia.org/r.jpg")
    client = DiscoveryClient.__new__(DiscoveryClient)
    client._store = SimpleNamespace(db=db)
    details = client._get_musicbrainz_artist_details("mbid-1")
    assert details["image_url"] == "https://commons.wikimedia.org/r.jpg"
