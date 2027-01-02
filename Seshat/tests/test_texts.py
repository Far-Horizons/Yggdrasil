import pytest
from Fulla.FullaBodies import name_of
from Fulla.FullaCollection import Collection
from Fulla.FullaCopy import FINISHED_PAGE, FROM_BEFORE
from Fulla.tests.helpers import a_copy
from Seshat.SeshatResults import Read
from Seshat.SeshatTexts import READER, sources

WWW, CDN = "https://www.example.com/", "https://cdn.example.net/a.js"


@pytest.fixture
def copies(tmp_path):
    with Collection(tmp_path) as made:
        yield made


def everything(url):
    return True


def test_the_same_text_at_the_same_address_is_one(copies):
    for at, body in ((1, b"one"), (2, b"one"), (3, b"two")):
        copies.keep(a_copy(WWW, at), body)
    copies.keep(a_copy(WWW + "other", 4), b"one")
    copies.keep(a_copy(WWW, 5, kind=FINISHED_PAGE), b"one")
    found, outside = sources(copies, 1, everything)
    assert [(one.url, one.kind, one.body, [copy.number for copy in one.copies], one.read) for one in found] == [
        (WWW, "answer", name_of(b"one"), [1, 2], [Read(1), Read(2)]), (WWW, "answer", name_of(b"two"), [3], [Read(3)]), (WWW + "other", "answer", name_of(b"one"), [4], [Read(4)]),
        (WWW, "finished page", name_of(b"one"), [5], [Read(5)])]
    assert outside == 0 and found[0].last.fetched_at == 2


def test_the_pages_of_every_copy_together(copies):
    for _ in range(2):
        copies.keep(a_copy(CDN, began=WWW + "start"), b"script")
    copies.used_by(1, WWW + "a")
    copies.used_by(1, WWW + "b")
    copies.used_by(2, WWW + "b")
    copies.used_by(2, WWW + "c")
    [one] = sources(copies, 1, everything)[0]
    assert one.pages == [WWW + "a", WWW + "b", WWW + "c"] and one.read == [Read(1, 2), Read(2, 2)]


def test_before_the_pages_were_kept_the_visit_tells(copies):
    copies.keep(a_copy(CDN, began=WWW), b"script")
    copies.keep(a_copy(WWW, kind=FROM_BEFORE), b"page")
    assert [(one.pages, one.read) for one in sources(copies, 1, everything)[0]] == [([WWW], [Read(1, 0)]), ([], [Read(2)])]


def test_whose_visit_it_was_decides_and_what_is_left_out_stays_unread(copies):
    copies.keep(a_copy(CDN, began=WWW), b"script")
    copies.keep(a_copy("https://old.example.org/"), b"page")
    asked = []
    found, outside = sources(copies, 1, lambda url: asked.append(url) or "example.com" in url)
    assert [one.url for one in found] == [CDN] and outside == 1 and asked == [WWW, "https://old.example.org/"]


def test_a_note_has_headers_and_no_text(copies):
    copies.keep(a_copy(WWW, whole=False), b"not kept")
    [one] = sources(copies, 1, everything)[0]
    assert one.body is None and one.copies[0].body is not None


def test_what_was_read_by_this_version_is_left_out(copies):
    copies.keep(a_copy(WWW), b"page")
    copies.mark(READER, 1, [(1, 0)])
    assert sources(copies, 1, everything) == ([], 0) and len(sources(copies, 2, everything)[0]) == 1
