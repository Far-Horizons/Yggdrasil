import pytest
from common.text import plain, safe

ODD = "a\x1b[2Jb\x9b2Jc\u202egpj\x07\x00"      # clears the screen, twice; reads backwards; rings


@pytest.mark.parametrize("text, on_one_line", [(ODD, "a[2Jb2Jcgpj"), ("  two \n\t words\r\n ", "two words"), ("a\xa0b", "a b"), ("é → 企業 ✔", "é → 企業 ✔"), ("", ""), ("\ud800x", "x")])
def test_plain(text, on_one_line):
    assert plain(text) == on_one_line


@pytest.mark.parametrize("text, cleaned", [(ODD, "a[2Jb2Jcgpj"), ("  one\n  two\n", "  one\n  two\n"), ("a\tb\rc", "a b c"), ("a\xa0b", "a b"), ("é → 企業 ✔", "é → 企業 ✔")])
def test_safe_keeps_the_lines(text, cleaned):
    assert safe(text) == cleaned
