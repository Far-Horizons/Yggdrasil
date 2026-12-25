import time
import pytest
from Kuebiko.KuebikoPatterns import SHORT, Pattern, clean, tidy, version_from


def test_a_pattern_ignores_case_and_looks_anywhere():
    match = Pattern("jquery-([\\d.]+)").search("/js/JQuery-3.7.1.js")
    assert match.group(1) == "3.7.1." and Pattern("^jquery").search("/jquery") is None


def test_what_re2_cant_do_is_done_by_python_on_short_texts():
    pattern = Pattern("app(?!le)")
    assert pattern.short_only and pattern.search("an APP") and pattern.search("apple") is None
    assert pattern.search("x" * SHORT + "app") is None and pattern.search("x" * (SHORT - 3) + "app")
    assert not Pattern("app").short_only and Pattern("app").search("x" * SHORT + "app")


@pytest.mark.parametrize("text", ["(", "[a", "a{2,1}"])
def test_what_no_engine_can_read(text):
    with pytest.raises(ValueError, match="isn't a pattern"):
        Pattern(text)


def test_a_page_cant_make_a_pattern_hang():
    # with Python's own engine this one takes longer than anybody would wait
    started = time.monotonic()
    assert Pattern("^(a+)+$").search("a" * 100_000 + "b") is None
    assert time.monotonic() - started < 1


def test_half_a_character_doesnt_end_a_run():
    assert Pattern("b").search(clean("a\ud800b")) and clean("né") == "né"


@pytest.mark.parametrize("template, text, version", [
    ("", "v1", ""), ("\\1", "v1.2", "1.2"), ("\\1", "v", ""), ("5-\\1", "v2", "5-2"), ("7", "v", "7"), ("\\1?five:four", "v1", "five"), ("\\1?five:four", "v", "four"), ("\\1?:four", "v1", ""),
    ("\\1?\\1:4", "v3", "3"), ("a\\1?b:c", "v1", "ab"), ("\\9", "v1", ""), ("\\1?Next:", "v1", "Next"),
])
def test_reading_the_version(template, text, version):
    assert version_from(template, Pattern("v([\\d.]+)?").search(text)) == version


def test_a_version_without_a_pattern():
    assert (version_from("3", None), version_from("\\1", None)) == ("3", "")


@pytest.mark.parametrize("version, tidied", [
    (" 1.2. ", "1.2"), ("-1.2_", "1.2"), ("20261224", ""), ("10000", ""), ("9999", "9999"), ("1.20261224", "1.20261224"), ("1" * 31, ""), ("1." + "2" * 28, "1." + "2" * 28), ("1\x1b[31m", ""), ("...", ""), ("7.3-alpha", "7.3-alpha"),
])
def test_what_is_no_version(version, tidied):
    assert tidy(version) == tidied
