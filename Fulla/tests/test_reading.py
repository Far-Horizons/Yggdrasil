# What a collection remembers next to the copies: which pages use one, and which were read by whom (Seshat's decisions RD10 and RD11)
import pytest
from Fulla.FullaCollection import Collection
from Fulla.FullaCopy import ANSWER, FINISHED_PAGE, FROM_BEFORE, NOT_SENT
from Fulla.FullaDelete import Choice, delete
from Fulla.tests.helpers import a_copy

KINDS = (ANSWER, FROM_BEFORE)


@pytest.fixture
def copies(tmp_path):
    with Collection(tmp_path) as made:
        yield made


def unread(copies, reader="seshat", version=1, kinds=KINDS) -> list[int]:
    return [copy.number for copy in copies.unread(reader, version, kinds)]


def test_the_pages_that_use_a_copy(copies):
    for url in ("https://a.example.com/x.js", "https://a.example.com/y.js"):
        copies.keep(a_copy(url))
    for page in ("https://b.example.com/", "https://a.example.com/", "https://b.example.com/"):
        copies.used_by(1, page)
    copies.used_by(2, "half a \ud800 character")
    assert (copies.pages_of(1), copies.pages_of(2), copies.pages_of(3)) == (["https://a.example.com/", "https://b.example.com/"], ["half a ? character"], [])


def test_two_processes_that_write_down_the_same_page(copies, monkeypatch):
    copies.keep(a_copy())
    copies.used_by(1, "https://a.example.com/")
    ask = copies.index.ask
    monkeypatch.setattr(copies.index, "ask", lambda question, *values: [] if question.startswith("SELECT 1") else ask(question, *values))      # the other one was just before us
    copies.used_by(1, "https://a.example.com/")
    assert copies.pages_of(1) == ["https://a.example.com/"]


def test_what_is_read_isnt_read_again(copies):
    for _ in range(3):
        copies.keep(a_copy())
    assert unread(copies) == [1, 2, 3]
    assert copies.mark("seshat", 1, [(1, 0), (3, 0)]) == 2
    assert unread(copies) == [2]
    assert unread(copies, reader="secrets") == [1, 2, 3]        # somebody else didn't
    assert unread(copies, version=2) == [1, 2, 3]               # and a better one reads everything again
    copies.mark("seshat", 2, [(1, 0)])
    assert unread(copies, version=2) == [2, 3] and unread(copies) == [1, 2]


def test_another_page_that_uses_it_makes_it_unread(copies):
    copies.keep(a_copy())
    copies.used_by(1, "https://a.example.com/")
    copies.mark("seshat", 1, [(1, 1)])
    assert unread(copies) == []
    copies.used_by(1, "https://a.example.com/")         # the same one
    assert unread(copies) == []
    copies.used_by(1, "https://b.example.com/")
    assert unread(copies) == [1]


def test_a_page_that_came_while_it_was_read_isnt_lost(copies):
    copies.keep(a_copy())
    copies.used_by(1, "https://a.example.com/")
    copies.mark("seshat", 1, [(1, 0)])                  # read before that page was known
    assert unread(copies) == [1]


def test_what_there_is_nothing_to_read_in(copies):
    copies.keep(a_copy(status=None, error="timeout"))
    copies.keep(a_copy(testing=True))
    copies.keep(a_copy(kind=FINISHED_PAGE))
    copies.keep(a_copy(kind=FROM_BEFORE, key=None))
    copies.keep(a_copy(status=404, whole=False))
    copies.keep(a_copy(kind=NOT_SENT, status=None, key=None))      # nobody answered that, and that is the point of it
    assert unread(copies, kinds=(NOT_SENT,)) == [6]
    assert unread(copies) == [4, 5] and unread(copies, kinds=(FINISHED_PAGE,)) == [3] and unread(copies, kinds=()) == []


def test_a_copy_that_is_gone_is_forgotten_altogether(copies):
    copies.keep(a_copy("https://a.example.com/"))
    copies.keep(a_copy("https://b.example.com/"))
    for number in (1, 2):
        copies.used_by(number, "https://a.example.com/")
    copies.mark("seshat", 1, [(1, 1), (2, 1)])
    delete(copies, Choice(site="a.example.com"))
    assert [[row["copy"] for row in copies.index.ask(f"SELECT copy FROM {table}")] for table in ("pages", "readings")] == [[2], [2]]
    assert copies.mark("seshat", 1, [(1, 0), (2, 1), (9, 0)]) == 1      # deleted while it was read, or never there
    assert [row["copy"] for row in copies.index.ask("SELECT copy FROM readings")] == [2]
