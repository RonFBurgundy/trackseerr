"""Tests for Lidarr-style naming formats: optional blocks, full-path track formats, presets, previews."""

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.naming import (
    PRESETS,
    build_path_parts,
    build_track_path,
    legacy_to_track_formats,
    render_template,
    split_template_segments,
    validate_format,
)
from trackseerr.storage import Database

META = {
    "artist": "The Beatles",
    "album": "The White Album",
    "title": "Revolution 1",
    "album_type": "Album",
    "release_year": 1968,
    "track_number": 1,
    "disc_number": 2,
    "total_discs": 2,
    "extension": ".flac",
}


def settings_for(preset: str, **extra):
    s = dict(PRESETS[preset])
    s["root_folder_path"] = "/music"
    s.update(extra)
    return s


def test_trackseerr_preset_keeps_leading_article():
    assert render_template(PRESETS["Trackseerr"]["artist_folder_format"], {"artist": "The Offspring"}) == "The Offspring"
    assert render_template(PRESETS["Trackseerr"]["artist_folder_format"], {"artist": "AC/DC"}) == "AC/DC"


class TestOptionalBlocks:
    def test_nested_block_keeps_brackets(self):
        assert render_template("{Album Title}{ - [{Album Type}]}", META) == "The White Album - [Album]"

    def test_bare_block_keeps_literal_parens(self):
        assert render_template("{Album Title}{ (Release Year)}", META) == "The White Album (1968)"

    def test_blocks_vanish_when_token_missing(self):
        meta = {k: v for k, v in META.items() if k not in ("album_type", "release_year")}
        assert render_template("{Album Title}{ - [{Album Type}]}{ (Release Year)}", meta) == "The White Album"

    def test_bracketed_bare_block(self):
        meta = dict(META, album_disambiguation="Remastered")
        assert render_template("{Album Title}{ [Album Disambiguation]}", meta) == "The White Album [Remastered]"
        assert render_template("{Album Title}{ [Album Disambiguation]}", META) == "The White Album"

    def test_leading_space_block_is_not_a_plain_token(self):
        assert render_template("{Album Title}{ Medium Format}", dict(META, medium_format="Vinyl")) == (
            "The White Album Vinyl"
        )

    def test_legacy_forms_unchanged(self):
        assert render_template("{Album Title}{[ - Album Type]}", META) == "The White Album - Album"
        assert render_template("{Album Title} {(Release Year)}", META) == "The White Album (1968)"


class TestSegments:
    def test_split_ignores_slashes_inside_blocks_and_trailing_slash(self):
        assert split_template_segments("{A}{ / [{B}]}/Disc {medium:00}/{track:00}/") == [
            "{A}{ / [{B}]}",
            "Disc {medium:00}",
            "{track:00}",
        ]

    def test_slash_in_token_value_does_not_split(self):
        meta = dict(META, artist="AC/DC", total_discs=1, disc_number=1)
        path = build_track_path(meta, settings_for("Trackseerr"))
        assert path.startswith("/music/AC+DC/")


class TestPresets:
    def test_trackseerr_standard(self):
        meta = dict(META, total_discs=1, disc_number=1)
        assert build_track_path(meta, settings_for("Trackseerr")) == (
            "/music/The Beatles/The White Album - [Album] (1968)/01 - Revolution 1.flac"
        )

    def test_trackseerr_multi_disc(self):
        assert build_track_path(META, settings_for("Trackseerr")) == (
            "/music/The Beatles/The White Album - [Album] (1968)/Disc 02/01 - Revolution 1.flac"
        )

    def test_trackseerr_without_type_or_year(self):
        meta = {k: v for k, v in META.items() if k not in ("album_type", "release_year")}
        assert build_track_path(meta, settings_for("Trackseerr")) == (
            "/music/The Beatles/The White Album/Disc 02/01 - Revolution 1.flac"
        )

    def test_plex_multi_disc_uses_prefixed_track_numbers(self):
        assert build_track_path(META, settings_for("Plex")) == (
            "/music/The Beatles/The White Album/201 - Revolution 1.flac"
        )

    def test_trash_includes_artist_and_album_in_filename(self):
        meta = dict(META, total_discs=1, disc_number=1)
        assert build_track_path(meta, settings_for("TRaSH Guides")) == (
            "/music/The Beatles/The White Album (1968)/The Beatles - The White Album - 01 - Revolution 1.flac"
        )

    @pytest.mark.parametrize("name", list(PRESETS))
    def test_every_preset_renders_valid_paths(self, name):
        for meta in (META, dict(META, total_discs=1, disc_number=1)):
            path = build_track_path(meta, settings_for(name))
            assert path.startswith("/music/") and path.endswith(".flac")
            assert ".." not in path and "//" not in path.replace("/music/", "")

    def test_legacy_presets_match_legacy_composition(self):
        std, multi = legacy_to_track_formats(
            {
                "album_folder_format": "{Album Title}",
                "standard_track_format": "{track:00} - {Track Title}",
                "multi_disc_folder_format": "Disc {medium:0}",
            }
        )
        assert std == "{Album Title}/{track:00} - {Track Title}"
        assert multi == "{Album Title}/Disc {medium:0}/{track:00} - {Track Title}"
        assert PRESETS["Clean Minimal"]["multi_disc_track_format"] == (
            "{Album CleanTitle} ({Release Year})/Disc {medium:0}/{track:00} - {Track CleanTitle}"
        )

    def test_trailing_slash_in_multi_disc_format_is_harmless(self):
        s = settings_for(
            "Trackseerr",
            multi_disc_track_format=PRESETS["Trackseerr"]["multi_disc_track_format"] + "/",
        )
        assert build_track_path(META, s).endswith("/Disc 02/01 - Revolution 1.flac")


class TestValidation:
    def test_clean_formats_have_no_warnings(self):
        for preset in ("Trackseerr", "TRaSH Guides", "Plex"):
            p = PRESETS[preset]
            assert validate_format(p["standard_track_format"]) == []
            assert validate_format(p["multi_disc_track_format"]) == []
            assert validate_format(p["artist_folder_format"], "artist") == []

    def test_unknown_token_unbalanced_and_missing_track_token(self):
        assert any("Unknown token" in w for w in validate_format("{Album Titel}/{track:00} - {Track Title}"))
        assert any("Unbalanced" in w for w in validate_format("{Album Title/{track:00}"))
        assert any("overwrite" in w for w in validate_format("{Album Title}/Song"))
        assert any("single folder" in w for w in validate_format("{Artist Name}/x", "artist"))
        assert validate_format("") != []


def _headers(user, db, config):
    secret = get_or_create_secret_key(config.data_dir)
    token = create_session_token(
        user_id=user["id"], username=user["username"], is_admin=user["is_admin"], secret_key=secret
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


class TestPreviewApi:
    @pytest.fixture
    def env(self, tmp_path):
        db = Database(":memory:")
        config = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
        app = create_app(db=db, config=config)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_config] = lambda: config
        admin = db.upsert_user("admin-1", "admin_user", "a@plex.tv", is_admin=True)
        yield TestClient(app), _headers(admin, db, config), db
        db.close()

    def test_get_returns_new_presets_and_descriptions(self, env):
        client, headers, _ = env
        data = client.get("/api/settings/media-management", headers=headers).json()
        assert {"Trackseerr", "TRaSH Guides", "Plex"} <= set(data["presets"])
        assert data["preset_descriptions"]["Plex"]
        assert "multi_disc_track_format" in data["settings"]

    def test_migrated_defaults_are_full_paths(self, env):
        _, _, db = env
        s = db.get_media_management_settings()
        assert "/" in s["standard_track_format"] and s["multi_disc_track_format"]

    def test_preview_returns_per_format_samples_with_overrides(self, env):
        client, headers, _ = env
        body = {k: PRESETS["Trackseerr"][k] for k in ("artist_folder_format", "standard_track_format", "multi_disc_track_format")}
        data = client.post("/api/settings/media-management/preview", json=body, headers=headers).json()
        fp = data["format_previews"]
        assert set(fp) == {
            "artist_folder_format",
            "standard_track_format",
            "multi_disc_track_format",
            "compilation_track_format",
        }
        assert fp["artist_folder_format"]["format"] == "{Artist Name}"
        by_id = {s["sample_id"]: s["output"] for s in fp["artist_folder_format"]["samples"]}
        assert by_id["multi_disc"] == "The Beatles"
        typed = {s["sample_id"]: s["output"] for s in fp["standard_track_format"]["samples"]}
        assert typed["typed_release"] == "Twoism - [EP] (1995)/03 - Basefree.flac"
        multi = {s["sample_id"]: s["output"] for s in fp["multi_disc_track_format"]["samples"]}
        assert multi["standard"].endswith("/Disc 01/01 - Speak to Me.flac")
        assert all(f["warnings"] == [] for f in fp.values())

    def test_preview_surfaces_warnings(self, env):
        client, headers, _ = env
        data = client.post(
            "/api/settings/media-management/preview",
            json={"standard_track_format": "{Album Titel}/{track:00}"},
            headers=headers,
        ).json()
        assert any("Unknown token" in w for w in data["format_previews"]["standard_track_format"]["warnings"])

    def test_save_persists_multi_disc_track_format(self, env):
        client, headers, db = env
        resp = client.post(
            "/api/settings/media-management",
            json={"multi_disc_track_format": "{Album Title}/Disc {medium:00}/{track:00} - {Track Title}"},
            headers=headers,
        )
        assert resp.status_code == 200
        assert db.get_media_management_settings()["multi_disc_track_format"].startswith("{Album Title}/Disc")


class TestArtistTokens:
    def test_the_variants_and_first_character(self):
        meta = dict(META, artist_genre="Pop", artist_mbid="db92a151-1ac2-438b-bc43-b82e149ddd50")
        assert render_template("{Artist NameThe}", meta) == "Beatles, The"
        assert render_template("{Artist CleanNameThe}", meta) == "Beatles, The"
        assert render_template("{Artist NameFirstCharacter}", meta) == "B"
        assert render_template("{Artist Genre}", meta) == "Pop"
        assert render_template("{Artist MbId}", meta) == "db92a151-1ac2-438b-bc43-b82e149ddd50"
        assert render_template("{Artist NameThe}", dict(META, artist="Queen")) == "Queen"

    def test_genre_and_mbid_optional_blocks_vanish_when_missing(self):
        assert render_template("{Artist Name}{ [Artist Genre]}", META) == "The Beatles"

    def test_every_token_is_documented(self):
        from trackseerr.naming import SUPPORTED_TOKENS, TOKEN_HELP

        documented = {t.strip("{}") for g in TOKEN_HELP for t, _, _ in g["tokens"]}
        assert set(SUPPORTED_TOKENS) <= documented
        for g in TOKEN_HELP:
            for t, _, _ in g["tokens"]:
                assert t.strip("{}") in SUPPORTED_TOKENS


class TestExtraTokens:
    def test_album_track_and_original_tokens(self):
        meta = dict(META, album_genre="Rock", album_mbid="abc", track_artist="The Who", file_path="/dl/01 rev.flac")
        meta["title"] = "The Fool on the Hill"
        assert render_template("{Album TitleThe}", meta) == "White Album, The"
        assert render_template("{Album CleanTitleThe}", meta) == "White Album, The"
        assert render_template("{Album TitleFirstCharacter}", meta) == "W"
        assert render_template("{Album Genre}/{Album MbId}", meta) == "Rock/abc"
        assert render_template("{Track TitleThe}", meta) == "Fool on the Hill, The"
        assert render_template("{Track ArtistName}|{Track ArtistCleanName}|{Track ArtistNameThe}", meta) == (
            "The Who|The Who|Who, The"
        )
        assert render_template("{Original Filename}", meta) == "01 rev"
        assert render_template("{Track ArtistName}", META) == "The Beatles"  # falls back to artist


def test_clean_name_keeps_article_and_drops_illegal_chars():
    assert render_template("{Artist CleanName}", {"artist": "The Offspring"}) == "The Offspring"
    assert render_template("{Artist CleanName}", {"artist": "AC/DC"}) == "AC DC"
    assert render_template("{Album CleanTitle}", {"album": "Re: Stacks"}) == "Re Stacks"
    assert render_template("{Track CleanTitle}", {"title": 'A "Quoted"  Song?'}) == 'A "Quoted" Song'
    assert render_template("{Track ArtistCleanName}", {"track_artist": "The Who/Live"}) == "The Who Live"
    assert render_template("{Artist CleanNameThe}", {"artist": "The Who/Live"}) == "Who Live, The"
    assert render_template("{Artist NameThe}", {"artist": "The Who"}) == "Who, The"


def test_sanitize_matches_lidarr_character_map():
    from trackseerr.naming import sanitize_component

    assert sanitize_component("Warface (D*Minds remix)") == "Warface (D-Minds remix)"
    assert sanitize_component("Why?") == "Why!"
    assert sanitize_component("a\\b") == "a+b"
    assert sanitize_component("AC/DC") == "AC+DC"
    assert sanitize_component('<a>"b"|c') == "abc"
    assert sanitize_component("a\x00b\x1fc") == "abc"


def test_smart_colon_replacement():
    from trackseerr.naming import sanitize_component

    assert sanitize_component("45:33") == "45-33"
    assert sanitize_component("Live: Tokyo") == "Live - Tokyo"
    assert sanitize_component("45:33", colon_replacement="_") == "45_33"
    assert sanitize_component("Live: Tokyo", colon_replacement="_") == "Live_Tokyo"


def test_clean_name_matches_lidarr_clean_title():
    from trackseerr.naming import clean_name

    expected = {
        "Blunts & Blondes": "Blunts and Blondes",
        "AC/DC": "AC DC",
        "Tanerélle": "Tanerelle",
        "Hüsker Dü": "Husker Du",
        "Lightnin' Luke": "Lightnin Luke",
        "Crosby, Stills & Nash": "Crosby Stills and Nash",
        "Río": "Rio",
        "The Offspring": "The Offspring",
        "KAS:ST": "KAS:ST",
        "Code: Pandorum": "Code Pandorum",
    }
    for raw, clean in expected.items():
        assert clean_name(raw) == clean, raw


def test_sanitize_replace_illegal_off_removes_characters():
    from trackseerr.naming import sanitize_component

    assert sanitize_component("Voodoo?", replace_illegal=False) == "Voodoo"
    assert sanitize_component("D*Minds", replace_illegal=False) == "DMinds"
    assert sanitize_component("a/b", replace_illegal=False) == "ab"
    assert sanitize_component("a/b", replace_illegal=True) == "a+b"


def test_sanitize_strips_leading_dots():
    from trackseerr.naming import sanitize_component

    assert sanitize_component(".WAV Theory") == "WAV Theory"
    assert sanitize_component(" . .Hidden") == "Hidden"


def test_all_presets_replace_illegal_characters():
    assert all(p["replace_illegal_characters"] for p in PRESETS.values())
    meta = dict(META, title="Why? Not", total_discs=1, disc_number=1)
    path = build_track_path(meta, settings_for("Trackseerr"))
    assert path.endswith("/01 - Why! Not.flac")


OFFSPRING = {
    "artist": "The Offspring",
    "album": "Smash",
    "title": "Come Out and Play?",
    "album_type": "Album",
    "release_year": 1994,
    "track_number": 3,
    "disc_number": 1,
    "total_discs": 1,
    "extension": ".flac",
}
NAMING_KEYS = (
    "artist_folder_format",
    "standard_track_format",
    "multi_disc_track_format",
    "compilation_track_format",
    "colon_replacement_format",
    "replace_illegal_characters",
)


def test_defaults_equal_trackseerr_preset():
    from_empty = build_track_path(OFFSPRING, {"root_folder_path": "/music"})
    from_preset = build_track_path(OFFSPRING, settings_for("Trackseerr"))
    assert from_empty == from_preset
    multi = dict(OFFSPRING, disc_number=2, total_discs=2)
    assert build_track_path(multi, {"root_folder_path": "/music"}) == build_track_path(multi, settings_for("Trackseerr"))


def test_fresh_db_settings_equal_trackseerr_preset(tmp_path):
    db = Database(str(tmp_path / "fresh.db"))
    try:
        settings = db.get_media_management_settings()
    finally:
        db.close()
    for key in NAMING_KEYS:
        assert settings[key] == PRESETS["Trackseerr"][key], key
    assert "clean_artist_names" not in settings
    assert build_track_path(OFFSPRING, dict(settings, root_folder_path="/music")) == build_track_path(
        OFFSPRING, settings_for("Trackseerr")
    )


def test_lidarr_default_preset_paths():
    assert "Lidarr Standard" not in PRESETS
    settings = settings_for("Lidarr Default")
    assert build_track_path(OFFSPRING, settings) == (
        "/music/The Offspring/Smash (1994)/The Offspring - Smash - 03 - Come Out and Play.flac"
    )
    multi = dict(OFFSPRING, disc_number=2, total_discs=2)
    assert build_track_path(multi, settings) == (
        "/music/The Offspring/Smash (1994)/CD 02/The Offspring - Smash - 03 - Come Out and Play.flac"
    )


def test_preset_order_and_descriptions():
    from trackseerr.naming import PRESET_DESCRIPTIONS

    assert list(PRESETS) == [
        "Trackseerr",
        "TRaSH Guides",
        "Plex",
        "Lidarr Default",
        "Clean Minimal",
        "Audiophile / Detailed",
        "beets / Picard",
    ]
    assert set(PRESET_DESCRIPTIONS) == set(PRESETS)
    assert PRESET_DESCRIPTIONS["Trackseerr"].startswith("Default.")
    assert PRESET_DESCRIPTIONS["Audiophile / Detailed"].endswith("such as after an upgrade.")


def test_sanitize_normalizes_to_nfc():
    import unicodedata

    from trackseerr.naming import sanitize_component

    composed = "H\u00fcsker D\u00fc"
    decomposed = unicodedata.normalize("NFD", composed)
    assert composed != decomposed
    assert sanitize_component(decomposed).encode() == sanitize_component(composed).encode() == composed.encode()


@pytest.mark.parametrize(
    ("artist", "folder"),
    [("Ti\u00ebsto", "Ti\u00ebsto"), ("Mumford & Sons", "Mumford & Sons"), ("R\u00dcF\u00dcS DU SOL", "R\u00dcF\u00dcS DU SOL"), ("AC/DC", "AC+DC")],
)
def test_trackseerr_preset_keeps_artist_names_as_written(artist, folder):
    path = build_track_path(dict(OFFSPRING, artist=artist), settings_for("Trackseerr"))
    assert path.startswith(f"/music/{folder}/")


def test_track_title_trailing_question_mark_trimmed():
    assert render_template("{Track Title}", {"title": "Voodoo?"}) == "Voodoo"
    assert render_template("{Track Title}", {"title": "How Do You Sleep?"}) == "How Do You Sleep"
    assert render_template("{Track TitleThe}", {"title": "The Voodoo?"}) == "Voodoo, The"
    path = build_track_path(dict(OFFSPRING, title="Why? Not"), settings_for("Trackseerr"))
    assert path.endswith("03 - Why! Not.flac")


def test_sanitize_keeps_interior_dots_and_rejects_dot_only_components():
    from trackseerr.naming import sanitize_component

    assert sanitize_component("Flashdance... What a Feeling") == "Flashdance... What a Feeling"
    for bad in ("..", "...", ". .", "/..", "../"):
        assert sanitize_component(bad) not in (".", "..")
        assert sanitize_component(bad).strip(".") == sanitize_component(bad)
    assert sanitize_component("..") == ""


def test_sanitize_colon_handling_depends_on_replace_flag():
    from trackseerr.naming import sanitize_component

    assert sanitize_component("Part: One 12:30", replace_illegal=False) == "Part One 1230"
    assert sanitize_component("Part: One 12:30", replace_illegal=False, colon_replacement="_") == "Part One 1230"
    assert sanitize_component("Part: One 12:30", replace_illegal=True) == "Part - One 12-30"


def test_clean_title_apostrophe_rules():
    from trackseerr.naming import clean_name

    assert clean_name("Lightnin' Luke") == "Lightnin Luke"
    assert clean_name("Don't Stop") == "Don't Stop"
    assert clean_name("Rock 'n' Roll") == "Rock 'n Roll"


def test_trackseerr_preset_compilation_file_has_track_artist() -> None:
    meta = {
        "artist": "Yvonne Elliman",
        "album_artist": "Various Artists",
        "album": "Saturday Night Fever",
        "release_year": 1977,
        "track_number": 3,
        "title": "If I Can't Have You",
        "is_compilation": True,
        "extension": ".flac",
        "track_credits": [
            {"artist_name": "Yvonne Elliman", "role": "primary", "join_phrase": "", "position": 1},
        ],
    }
    settings = dict(PRESETS["Trackseerr"])
    settings["root_folder_path"] = "/music"
    parts = build_path_parts(meta, settings)
    assert parts["artist"] == "Various Artists"
    assert parts["folders"] == ["Saturday Night Fever (1977)"]
    assert parts["file"] == "03 - Yvonne Elliman - If I Can't Have You.flac"
    path = build_track_path(meta, settings)
    assert path == "/music/Various Artists/Saturday Night Fever (1977)/03 - Yvonne Elliman - If I Can't Have You.flac"


def test_compilation_artist_folder_setting() -> None:
    meta = {
        "artist": "Yvonne Elliman",
        "album_artist": "Various Artists",
        "album": "Saturday Night Fever",
        "is_compilation": True,
    }
    settings = dict(PRESETS["Trackseerr"], compilation_artist_folder="Compilations")
    parts = build_path_parts(meta, settings)
    assert parts["artist"] == "Compilations"


def test_real_album_artist_beats_compilation_folder() -> None:
    meta = {
        "artist": "Bee Gees",
        "album_artist": "Bee Gees",
        "album": "Greatest Hits",
        "is_compilation": True,
    }
    settings = dict(PRESETS["Trackseerr"], compilation_artist_folder="Compilations")
    parts = build_path_parts(meta, settings)
    assert parts["artist"] == "Bee Gees"


def test_every_preset_has_va_keys() -> None:
    from trackseerr.track_credits import FEATURED_ARTIST_MODES, REMIX_CREDIT_MODES

    assert len(PRESETS) == 7
    for name, preset in PRESETS.items():
        assert "remix_credit" in preset, f"Missing remix_credit in preset {name}"
        assert preset["remix_credit"] in REMIX_CREDIT_MODES, f"Invalid remix_credit in {name}"
        assert "featured_artists" in preset, f"Missing featured_artists in preset {name}"
        assert preset["featured_artists"] in FEATURED_ARTIST_MODES, f"Invalid featured_artists in {name}"
        assert "compilation_artist_folder" in preset, f"Missing compilation_artist_folder in {name}"
        assert preset["compilation_artist_folder"].strip(), f"Empty compilation_artist_folder in {name}"


def test_clean_minimal_and_audiophile_compilation_formats() -> None:
    assert "{Track ArtistCleanName}" in PRESETS["Clean Minimal"]["compilation_track_format"]
    assert "{Artist CleanName}" not in PRESETS["Clean Minimal"]["compilation_track_format"]
    assert "{Track ArtistName}" in PRESETS["Audiophile / Detailed"]["compilation_track_format"]
    assert "{Artist Name}" not in PRESETS["Audiophile / Detailed"]["compilation_track_format"]


def test_album_type_casing_normalised():
    assert render_template("{Album Type}", {"album_type": "ep"}) == "EP"
    assert render_template("{Album Type}", {"album_type": "album"}) == "Album"
    assert render_template("{Album Type}", {"album_type": "Weird"}) == "Weird"


def test_album_type_folder_falls_back_to_album():
    settings = {
        "root_folder_path": "/music",
        "artist_folder_format": "{Artist Name}",
        "standard_track_format": "{Album Type}/{Album Title}/{medium:00}-{track:00} - {Track Title}",
    }
    meta = {
        "artist": "Radiohead",
        "album": "Kid A",
        "title": "Everything in Its Right Place",
        "track_number": 8,
        "disc_number": 1,
        "total_discs": 1,
        "extension": ".flac",
    }
    path = build_track_path(meta, settings)
    assert "/Album/Kid A/01-08 - Everything in Its Right Place.flac" in path
    assert "Unknown Album" not in path


def test_album_type_optional_block_still_empty_without_type():
    meta = {
        "album": "Kid A",
    }
    res = render_template("{Album Title}{ - [{Album Type}]}", meta)
    assert res == "Kid A"


def test_medium_track_tokens_in_standard_format():
    meta = {
        "artist": "Radiohead",
        "album": "Kid A",
        "title": "Idioteque",
        "track_number": 8,
        "disc_number": 1,
        "total_discs": 1,
        "extension": ".flac",
    }
    settings = {
        "root_folder_path": "/music",
        "artist_folder_format": "{Artist Name}",
        "standard_track_format": "{Album Title}/{medium:00}-{track:00} - {Track Title}",
    }
    path = build_track_path(meta, settings)
    assert path.endswith("01-08 - Idioteque.flac")


def test_render_add_to_title_puts_feat_in_file_name() -> None:
    meta = {
        "artist": "A",
        "album_artist": "A",
        "album": "Album",
        "release_year": 2024,
        "track_number": 1,
        "title": "Song",
        "extension": ".flac",
        "track_credits": [
            {"artist_name": "A", "role": "primary", "join_phrase": " feat. ", "position": 1},
            {"artist_name": "B", "role": "featured", "join_phrase": "", "position": 2},
        ],
    }
    settings = dict(PRESETS["Trackseerr"], root_folder_path="/music", featured_artists="add_to_title")
    parts = build_path_parts(meta, settings)
    assert "Song (feat. B)" in parts["file"]

