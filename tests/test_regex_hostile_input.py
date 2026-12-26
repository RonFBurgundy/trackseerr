"""Long adversarial inputs must not make the flagged regexes run in polynomial time."""
import time

from trackseerr import album_titles, censored, library, security

N = 50_000
LIMIT_S = 1.0


def _fast(fn, *args):
    start = time.perf_counter()
    fn(*args)
    assert time.perf_counter() - start < LIMIT_S


def test_album_titles_regex_handles_long_hostile_input():
    for text in (" " * N + "x", "(" * N, "a" + " - " * N, "a" + "[" * N):
        _fast(album_titles.strip_album_junk, text)
        _fast(album_titles.strip_edition, text)


def test_censored_regex_handles_long_hostile_input():
    for text in ("a" + "*" * N, "*" * N + "a", "a*" * (N // 2)):
        _fast(censored.is_censored, text)
        _fast(censored.censored_pattern, text)


def test_library_regex_handles_long_hostile_input():
    fn = library.primary_artist
    for text in (" " * N + "x", "(" * N, " " * N + "/" * 3):
        _fast(fn, text)


def test_security_regex_handles_long_hostile_input():
    for text in ("<" * N, "<>" + "<" * N, "<a" * (N // 2)):
        _fast(security.sanitize_text, text)


def test_sanitize_text_output_unchanged():
    assert security.sanitize_text("a<b>c<d") == "ac<d"
    assert security.sanitize_text("<a<b>c") == "c"
    assert security.sanitize_text("x < y") == "x < y"
    assert security.sanitize_text("<p>hi</p>\x00there") == "hithere"
