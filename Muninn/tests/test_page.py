import pytest
from Muninn.MuninnPage import LONGEST_TITLE, TOP, read


@pytest.mark.parametrize("page, title, icon", [
    (b"<html><head><title> Our\n  intranet </title><link rel='icon' href='/i.png'>", "Our intranet", "/i.png"),
    (b"<TITLE>A &amp; B</TITLE><link REL='shortcut ICON' HREF=' x.ico '>", "A & B", "x.ico"),
    (b"<title>First</title><svg><title>Second</title></svg><link rel=icon href=a><link rel=icon href=b>", "First", "a"),
    (b"<!-- <title>no</title> --><title></title>", None, None), (b"<link rel=apple-touch-icon href=a><link rel=stylesheet href=b><link rel=icon><link rel=icon href=c>", None, "c"),
    (b"", None, None), (b"\x00\xff\xfe binary", None, None), (b"<title>never closed", "never closed", None),
    (b"<title>\x1b[31mred\x07\xc2\x9b</title>", "[31mred", None),       # nothing a terminal would act on
])
def test_title_and_icon(page, title, icon):
    assert read(page) == (title, icon)


def test_a_long_title_is_cut_and_only_the_top_is_looked_at():
    assert len(read(b"<title>" + b"x" * 5000)[0]) == LONGEST_TITLE
    assert read(b" " * TOP + b"<title>below</title>") == (None, None)


@pytest.mark.parametrize("page, encoding, content_type, title", [
    ("<title>café</title>".encode("latin-1"), "latin-1", "text/html; charset=latin-1", "café"),
    ("<meta charset='windows-1252'><title>café</title>".encode("latin-1"), "utf-8", "text/html", "café"),
    ("<meta charset=latin-1><title>café</title>".encode(), "utf-8", "text/html; Charset=utf-8", "café"),       # the server goes first
    ("<meta charset=nonsense><title>café</title>".encode(), "utf-8", "", "café"), (b"<title>x</title>", "hex", "charset=hex", "x"), (b"<meta charset=hex><title>x</title>", "utf-8", "", "x"),
])
def test_the_encoding(page, encoding, content_type, title):
    assert read(page, encoding, content_type)[0] == title


@pytest.mark.parametrize("name", ["idna", "undefined"])
def test_an_encoding_that_isnt_for_pages(name):
    assert read(f"<meta charset={name}><title>x</title>".encode())[0] == "x" and read(b"<title>x</title>", name, f"charset={name}")[0] == "x"
