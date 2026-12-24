"""Fame score: Wikidata sitelink counting, batching, caching and the max-of-two score."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from trackseerr import artist_fame as af
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "fame.db"))
    yield database
    database.close()


def _resp(entities):
    resp = MagicMock()
    resp.json.return_value = {"entities": entities}
    resp.raise_for_status.return_value = None
    return resp


def _entity(*sites):
    return {"sitelinks": {s: {"site": s, "title": "x"} for s in sites}}


def test_counts_only_wikipedia_language_editions():
    links = {"enwiki": 1, "dewiki": 1, "frwiki": 1, "commonswiki": 1, "enwikiquote": 1, "wikidatawiki": 1, "enwikisource": 1}
    assert af.count_wikipedias(links) == 3
    assert af.count_wikipedias(None) == 0


def test_batches_of_50(db):
    qids = [f"Q{i}" for i in range(120)]
    with patch.object(af.requests, "get", side_effect=lambda *a, **kw: _resp({q: _entity("enwiki") for q in kw["params"]["ids"].split("|")})) as get:
        langs = af._qid_langs(db, qids)
    assert get.call_count == 3
    assert [len(c.kwargs["params"]["ids"].split("|")) for c in get.call_args_list] == [50, 50, 20]
    assert len(langs) == 120 and set(langs.values()) == {1}
    assert get.call_args.kwargs["headers"]["User-Agent"].startswith("Trackseerr/")


def test_cache_hit_skips_request(db):
    with patch.object(af.requests, "get", return_value=_resp({"Q1": _entity("enwiki", "dewiki")})) as get:
        assert af._qid_langs(db, ["Q1"]) == {"Q1": 2}
        assert af._qid_langs(db, ["Q1"]) == {"Q1": 2}
    assert get.call_count == 1


def test_failure_negative_cached(db):
    with patch.object(af.requests, "get", side_effect=requests.ConnectionError("down")) as get:
        assert af._qid_langs(db, ["Q1"]) == {}
        assert af._qid_langs(db, ["Q1"]) == {}
    assert get.call_count == 1  # the second call hit the 20 minute failure cache


def test_missing_entity_is_not_stored(db):
    with patch.object(af.requests, "get", return_value=_resp({"Q9": {"missing": ""}})) as get:
        assert af._qid_langs(db, ["Q9"]) == {}
        assert af._qid_langs(db, ["Q9"]) == {}
    assert get.call_count == 2


def test_qid_from_details():
    assert af._qid_of({"urls": {"wikidata": "https://www.wikidata.org/wiki/Q42"}}) == "Q42"
    assert af._qid_of({"urls": {}}) is None
    assert af._qid_of(None) is None


def test_score_is_max_of_two_signals():
    low_users_big_wiki = af.score_of(300, 80)
    assert low_users_big_wiki == pytest.approx(af.score_of(None, 80))
    assert low_users_big_wiki > af.score_of(300, None)
    high_users_no_wiki = af.score_of(400_000, 2)
    assert high_users_no_wiki == pytest.approx(af.score_of(400_000, None))
    assert af.score_of(None, None) is None
    assert af.score_of(10_000_000, 500) == 1.0


def test_fame_combines_signals_and_omits_unknown(db, monkeypatch):
    monkeypatch.setattr(af, "_wiki_langs", lambda _db, mbids, *_a: {"m-wiki": 40})
    out = af.fame(db, ["m-wiki", "m-users", "m-none"], users={"m-wiki": 100, "m-users": 50_000})
    assert out["m-wiki"].wiki_langs == 40 and out["m-wiki"].users == 100
    assert out["m-wiki"].score == pytest.approx(af.score_of(100, 40))
    assert out["m-users"].wiki_langs is None and out["m-users"].score == pytest.approx(af.score_of(50_000, None))
    assert "m-none" not in out


def test_wiki_langs_maps_mbid_to_qid(db, monkeypatch):
    monkeypatch.setattr(af, "_qids_for", lambda _db, mbids, *_a: {"m1": "Q1", "m2": "Q2"})
    with patch.object(af.requests, "get", return_value=_resp({"Q1": _entity("enwiki", "dewiki", "frwiki"), "Q2": _entity("enwiki")})):
        assert af._wiki_langs(db, ["m1", "m2", "m3"]) == {"m1": 3, "m2": 1}


def test_qids_use_cached_details_and_bound_live_lookups(db, monkeypatch):
    enricher = MagicMock()
    enricher._store = None
    cached = {"urls": {"wikidata": "https://www.wikidata.org/wiki/Q7"}}
    enricher._lookup.side_effect = lambda key: (True, cached) if key.endswith("m-cached") else (False, None)
    enricher.get_artist_details.return_value = None
    monkeypatch.setattr(af, "get_shared_enricher", lambda _db: enricher)
    mbids = ["m-cached"] + [f"m{i}" for i in range(60)]
    assert af._qids_for(db, mbids) == {"m-cached": "Q7"}
    assert enricher.get_artist_details.call_count == af.MB_LOOKUP_BUDGET


def test_users_are_discounted_against_wikipedia_reach():
    assert af.score_of(30_561, 4) == pytest.approx(0.47, abs=0.01)  # DJ Koze: users dominate, discounted
    assert af.score_of(4_247, 5) == pytest.approx(0.39, abs=0.01)  # Boy Harsher
    assert af.score_of(13_460, 38) == pytest.approx(0.79, abs=0.01)  # Migos: Wikipedia reach dominates
    assert af.score_of(13_460, 38) > af.score_of(30_561, 4) > af.score_of(4_247, 5)
    assert af.score_of(500_000, None) == pytest.approx(0.6, abs=0.01)  # users alone never exceed 0.6


def test_fame_live_budget_shared_per_build(db, monkeypatch):
    enricher = MagicMock()
    enricher._store = None
    enricher._lookup.return_value = (False, None)
    enricher.get_artist_details.return_value = None
    monkeypatch.setattr(af, "get_shared_enricher", lambda _db: enricher)
    budget = af.FameBudget(remaining=5)
    af._qids_for(db, [f"a{i}" for i in range(4)], budget=budget)
    af._qids_for(db, [f"b{i}" for i in range(4)], budget=budget)
    assert enricher.get_artist_details.call_count == 5 and budget.remaining == 0


def test_fame_cache_only_no_network(db, monkeypatch):
    enricher = MagicMock()
    enricher._store = None
    cached = {"urls": {"wikidata": "https://www.wikidata.org/wiki/Q7"}}
    enricher._lookup.side_effect = lambda key: (True, cached) if key.endswith("m-cached") else (False, None)
    monkeypatch.setattr(af, "get_shared_enricher", lambda _db: enricher)
    with patch.object(af.requests, "get") as get:
        assert af._wiki_langs(db, ["m-cached", "m-new"], allow_network=False) == {}
        assert af.fame(db, ["m-cached"], users={}, allow_network=False) == {}
    get.assert_not_called()
    enricher.get_artist_details.assert_not_called()


def test_fame_sqlite_error_degrades(db, monkeypatch, caplog):
    import sqlite3

    def boom(*_a, **_kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(af, "_qids_for", boom)
    assert af._wiki_langs(db, ["m1"]) == {}
    assert "metadata cache error" in caplog.text


def test_wikidata_redirect_counts(db):
    entities = {"Q2": {**_entity("enwiki", "dewiki"), "redirects": {"from": "Q1", "to": "Q2"}}, "Q3": {"missing": ""}}
    with patch.object(af.requests, "get", return_value=_resp(entities)):
        langs = af._qid_langs(db, ["Q1", "Q3"])
    assert langs == {"Q1": 2}
    store = af.MbMetadataStore(db)
    assert store.get(af._cache_key("Q1"))[1] == {"langs": 2}
    assert store.get(af._cache_key("Q3"))[0] is False
