"""Tests for release and album title normalization."""
from trackseerr.lidarr_release import norm_title, titles_match


def test_norm_title_drops_platinum_edition() -> None:
    assert norm_title("BEYONCÉ [Platinum Edition]") == norm_title("BEYONCÉ")


def test_norm_title_drops_anniversary_edition() -> None:
    assert norm_title("Thriller (25th Anniversary Edition)") == norm_title("Thriller")
    assert norm_title("(25th Anniversary Edition)") == ""


def test_norm_title_keeps_live() -> None:
    assert norm_title("Partition (Live)") != norm_title("Partition")


def test_norm_title_drops_streaming_qualifiers() -> None:
    base = norm_title("Hotel California")
    assert norm_title("Hotel California (Hi-Res Version)") == base
    assert norm_title("Hotel California (Hi Res)") == base
    assert norm_title("Hotel California - 2013 Remaster") == base
    assert norm_title("Hotel California (Remastered 2011)") == base
    assert norm_title("Hotel California (24 bit Remaster)") == base
    assert norm_title("Hotel California (Deluxe)") == base
    assert norm_title("Hotel California (Expanded Edition)") == base


def test_mixed_bracket_drops_noise_part() -> None:
    assert titles_match("Happiest Girl (Jack mix)", "Happiest Girl (Jack Mix; 2006 Remaster)")


def test_mixed_bracket_keeps_identity_part() -> None:
    assert not titles_match("Happiest Girl", "Happiest Girl (Jack Mix; 2006 Remaster)")


def test_mixed_bracket_live_and_remaster() -> None:
    assert titles_match("Song (Live)", "Song (Live, 2011 Remaster)")
    assert not titles_match("Song", "Song (Live, 2011 Remaster)")


def test_all_noise_bracket_still_dropped() -> None:
    assert titles_match("Song", "Song (2011 Remaster; Explicit)")


def test_norm_title_drops_label_single_version() -> None:
    assert norm_title("My Son Calls Another Man Daddy - MGM Single Version") == norm_title(
        "My Son Calls Another Man Daddy"
    )


def test_norm_title_drops_soundtrack_source() -> None:
    assert norm_title('Baby Your Baby - From "Pure Country" Soundtrack') == "baby your baby"


def test_norm_title_keeps_full_length_and_year_version() -> None:
    assert norm_title("Common People - Full Length Version") != norm_title("Common People")
    assert norm_title("Whole Lot of BS - 1972 Version") != norm_title("Whole Lot of BS")


def test_norm_title_unicode_fraction_matches_ascii() -> None:
    assert titles_match("War at 33⅓", "War At 33 1/3")
    assert norm_title("½ Full") == norm_title("1/2 Full")


def test_is_noise_whole_soundtrack_label_with_slash() -> None:
    from trackseerr.lidarr_release import _is_noise

    assert _is_noise('from "pure country/" soundtrack') is True
    assert norm_title('Baby Your Baby - From "Pure Country/" Soundtrack') == "baby your baby"


def test_norm_title_drops_from_source_label() -> None:
    assert norm_title("Sexy Magic (from GTAVI: The Album)") == "sexy magic"
    assert norm_title("Song - From the Motion Picture Barbie") == "song"


def test_norm_title_drops_dash_year_remaster() -> None:
    assert titles_match("Hand of Doom - 2012 - Remaster", "Hand of Doom")
    assert titles_match("Electric Funeral - 2012 - Remaster", "Electric Funeral")
    assert titles_match("Planet Caravan - 2012 - Remaster", "Planet Caravan")


def test_norm_title_drops_bracket_year() -> None:
    assert titles_match("Song (2012)", "Song")
    assert titles_match("Song - 2009", "Song")


def test_norm_title_drops_from_tail_with_inner_dash() -> None:
    assert titles_match("Draw You Out - From The Hunger Games: Sunrise on the Reaping - The Album", "Draw You Out")


def test_norm_title_keeps_year_only_title() -> None:
    assert norm_title("1999") == "1999"
    assert not titles_match("1999", "")
    assert norm_title("2012 - Remaster") == "2012"


def test_norm_title_keeps_version_after_year() -> None:
    assert not titles_match("Song - 2012 - Live", "Song")
    assert not titles_match("Song (2012 Remix)", "Song")


def test_norm_title_keeps_version_on_from_tails() -> None:
    assert not titles_match("Song - From Barbie - Live", "Song")
    assert not titles_match("Song - From The Album - Acoustic", "Song")
    assert not titles_match("Song - From The Soundtrack (Remix)", "Song")
    assert not titles_match("Song (From Barbie - Live)", "Song")


def test_norm_title_nested_parens_and_original_album_version() -> None:
    assert titles_match('Song (From "A" (B) Soundtrack)', "Song")
    assert norm_title("Song - Original Album Version") == "song"



