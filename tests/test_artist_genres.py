"""Clean genre names and per-artist genre lookup (library first, then MusicBrainz)."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from trackseerr.artist_genres import artist_genres, genres_hit, genres_to_store, known_genres
from trackseerr.storage import Database
from trackseerr.tag_options import clean_genres
from trackseerr.text_fold import genre_key

RAW = "disco, nu disco, pop, nu-disco, odyssée, parfum thérémine, paris, vanille fraise"


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


def _add_artist(db, name, genres, mbid=None):
    from trackseerr.storage_common import clean_library_name

    with db._lock:
        db.conn.execute(
            "INSERT INTO library_artists (id, name, clean_name, genres, mbid) VALUES (?, ?, ?, ?, ?)",
            (f"a-{name}", name, clean_library_name(name), genres, mbid),
        )
        db.conn.commit()


def test_genre_key_folds_spelling():
    assert genre_key("Nu-Disco") == genre_key("nu_disco") == genre_key("NU  disco") == "nu disco"
    assert genre_key("Électro/Pop") == "electro pop"
    assert genre_key(None) == ""


def test_clean_genres_drops_places_and_junk():
    assert clean_genres(RAW) == ["disco", "nu disco", "pop"]


def test_clean_genres_accepts_list_and_limit():
    assert clean_genres(["Rock", "rock", "paris", "Nu-Disco", "pop"]) == ["rock", "nu disco", "pop"]
    assert clean_genres(["rock", "pop", "disco"], limit=2) == ["rock", "pop"]
    assert clean_genres(None) == [] and clean_genres("") == []


def test_clean_genres_empty_when_list_unavailable():
    with patch("trackseerr.tag_options._genre_lookup", return_value={}):
        assert clean_genres("rock, pop") == []


def test_artist_genres_from_library_first(db):
    _add_artist(db, "Disco Act", RAW)
    enricher = MagicMock()
    with patch("trackseerr.artist_genres.get_shared_enricher", return_value=enricher):
        assert artist_genres(db, "Disco Act") == ["disco", "nu disco", "pop"]
    enricher.get_artist_details.assert_not_called()
    enricher.resolve_artist_mbid.assert_not_called()


def test_artist_genres_falls_back_to_musicbrainz(db):
    _add_artist(db, "Junk Only", "paris, vanille fraise")
    enricher = MagicMock()
    enricher.resolve_artist_mbid.return_value = (True, "mb-1")
    enricher.get_artist_details.return_value = {"genres": ["Rock", "paris", "indie rock"]}
    with patch("trackseerr.artist_genres.get_shared_enricher", return_value=enricher):
        assert artist_genres(db, "Junk Only") == ["rock", "indie rock"]
        assert artist_genres(db, "Unknown", mbid="mb-2") == ["rock", "indie rock"]
    enricher.get_artist_details.assert_any_call("mb-1")
    enricher.get_artist_details.assert_any_call("mb-2")


def test_artist_genres_enricher_failure_returns_empty(db):
    enricher = MagicMock()
    enricher.resolve_artist_mbid.side_effect = requests.ConnectionError("down")
    with patch("trackseerr.artist_genres.get_shared_enricher", return_value=enricher):
        assert artist_genres(db, "Nobody") == []
    enricher.resolve_artist_mbid.side_effect = None
    enricher.resolve_artist_mbid.return_value = (False, None)
    with patch("trackseerr.artist_genres.get_shared_enricher", return_value=enricher):
        assert artist_genres(db, "Nobody") == []


def test_genres_hit_top3_only():
    wanted = {"metal"}
    assert genres_hit(["pop", "rock", "Metal"], wanted)
    assert not genres_hit(["pop", "rock", "disco", "metal"], wanted)
    assert not genres_hit([], wanted)


def test_genre_family_examples():
    from trackseerr.artist_genres import genre_family

    cases = {
        "pop punk": "punk", "hardcore punk": "punk", "punk rock": "punk", "dance-pop": "pop",
        "east coast hip hop": "hip hop", "metalcore": "metal", "deep house": "electronic",
        "nu disco": "electronic", "art rock": "rock", "chamber pop": "pop", "R&B": "soul",
        "Drum and Bass": "electronic", "unknown thing": None, "": None,
    }
    for genre, family in cases.items():
        assert genre_family(genre) == family, genre


def test_artist_type_reads_cached_details_and_handles_failures():
    from unittest.mock import MagicMock, patch

    import requests

    from trackseerr import artist_genres as ag

    enricher = MagicMock()
    enricher.get_artist_details.return_value = {"artist_type": "Character "}
    with patch.object(ag, "get_shared_enricher", return_value=enricher):
        assert ag.artist_type(MagicMock(), "m1") == "character"
        assert ag.artist_type(MagicMock(), None) is None
        enricher.get_artist_details.return_value = None
        assert ag.artist_type(MagicMock(), "m1") is None
        enricher.get_artist_details.side_effect = requests.ConnectionError("down")
        assert ag.artist_type(MagicMock(), "m1") is None


from trackseerr import artist_genres as ag  # noqa: E402


def _install_graph(monkeypatch, parents):
    monkeypatch.setattr(ag, "_parents", None)
    monkeypatch.setattr(ag, "_children", {})
    monkeypatch.setattr(ag, "_neighbour_cache", {})
    ag._set_graph(parents)


def test_genre_neighbours_from_graph(monkeypatch):
    _install_graph(monkeypatch, {
        "alpha wave": ["base"], "beta wave": ["base"], "gamma wave": ["alpha wave"], "base": ["root"],
    })
    assert ag.genre_neighbours("alpha wave") == {"base", "root", "gamma wave", "beta wave"}
    assert ag.genre_neighbours("Gamma-Wave") == {"alpha wave", "base", "root"}
    assert "alpha wave" not in ag.genre_neighbours("alpha wave")
    assert ag.genre_neighbours("unknown") == frozenset()
    assert ag.genres_adjacent(["alpha wave"], ["beta wave"])
    assert ag.genres_adjacent(["alpha wave"], ["Alpha Wave"])
    assert not ag.genres_adjacent(["alpha wave"], ["zzz"])


def test_broad_root_not_sibling_connector(monkeypatch):
    graph = {f"child {i}": ["bigroot"] for i in range(41)}
    graph["small a"] = ["tiny"]
    graph["small b"] = ["tiny"]
    _install_graph(monkeypatch, graph)
    near = ag.genre_neighbours("child 0")
    assert "bigroot" in near
    assert "child 1" not in near
    assert ag.genre_neighbours("small a") == {"tiny", "small b"}


def test_genre_graph_file_loads(monkeypatch):
    monkeypatch.setattr(ag, "_parents", None)
    monkeypatch.setattr(ag, "_children", {})
    monkeypatch.setattr(ag, "_neighbour_cache", {})
    assert "house" in ag.genre_neighbours("deep house")
    assert "hardcore punk" in ag.genre_neighbours("metalcore")


def test_artist_type_cache_only_never_requests():
    from unittest.mock import MagicMock, patch

    from trackseerr import artist_genres as ag

    enricher = MagicMock()
    enricher._store = None
    enricher._lookup.return_value = (False, None)
    with patch.object(ag, "get_shared_enricher", return_value=enricher):
        assert ag.artist_type(MagicMock(), "m1", cache_only=True) is None
        enricher.get_artist_details.assert_not_called()
        enricher._lookup.return_value = (True, {"artist_type": "Group"})
        assert ag.artist_type(MagicMock(), "m1", cache_only=True) == "group"
    enricher.get_artist_details.assert_not_called()


def test_known_genres_keeps_graph_genres_in_order():
    from trackseerr import artist_genres as ag

    ag._set_graph({"post punk": ["punk rock"], "punk rock": ["rock"]})
    assert known_genres(["Relic Inn", "Post-Punk", "rock", "1980s", "Post-Punk"]) == ["post-punk", "rock"]
    assert known_genres([]) == []
    ag._parents = None  # reload the real graph for later tests


def test_store_rule_top_five_official_by_votes():
    details = {
        "official_genres": ["rock", "pop", "jazz", "blues", "folk", "metal", "paris"],
        "tag_genres": ["post-punk"],
    }
    assert genres_to_store(details) == ["rock", "pop", "jazz", "blues", "folk"]


def test_store_rule_falls_back_to_known_tags_then_nothing():
    from trackseerr import artist_genres as ag

    ag._set_graph({"post punk": ["rock"]})
    try:
        assert genres_to_store({"official_genres": [], "tag_genres": ["relic inn", "post-punk", "1980s"]}) == ["post-punk"]
        assert genres_to_store({"official_genres": [], "tag_genres": ["relic inn"]}) == []
        assert genres_to_store(None) == [] and genres_to_store({}) == []
    finally:
        ag._parents = None


def test_store_rule_filters_current_genres_when_no_mb_data():
    current = "dance-punk, alternative rock, rock, rock and indie, sillyname, warp"
    assert genres_to_store(None, current) == ["dance-punk", "alternative rock", "rock"]
    assert genres_to_store({"official_genres": [], "tag_genres": ["relic inn"]}, current) == [
        "dance-punk", "alternative rock", "rock",
    ]
    # MusicBrainz data still wins over the stored list
    assert genres_to_store({"official_genres": ["jazz"]}, current) == ["jazz"]
    from trackseerr.artist_genres import genres_text_to_store

    assert genres_text_to_store(None, current) == "dance-punk, alternative rock, rock"


def test_store_rule_keeps_current_when_filter_leaves_nothing():
    from trackseerr.artist_genres import genres_text_to_store

    assert genres_to_store(None, "sillyname, warp") == []
    assert genres_text_to_store(None, "sillyname, warp") is None  # caller leaves the stored value as it is
    assert genres_to_store(None, "") == [] and genres_to_store(None, None) == []


def test_known_genres_dedupes_case_variants():
    from trackseerr.artist_genres import known_genres

    assert known_genres(["House", "house", "Deep House", "Hip-Hop", "hip hop"]) == [
        "house",
        "deep house",
        "hip-hop",
    ]
