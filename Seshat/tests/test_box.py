import json
import os
import signal
import time
import pytest
from Seshat import SeshatBox
from Seshat.SeshatBox import Box
from Seshat.SeshatFound import Found
from Seshat.SeshatReader import Text
from Seshat.SeshatResults import ADDRESS, CALL, NAME, TEXT
from tests.separate_process import environment

DOMAINS, URL = ("example.com",), "https://www.example.com/a.js"
GOOD = Text(URL, b'fetch("/x", {method: "POST", body: {a: 1}})', "text/javascript")
READ = [Found(ADDRESS, "/x", CALL, None, "POST", ("a",))]
SLOW = b'see("/x") ' + b"[" * 200_000       # takes the parser 20 seconds


@pytest.fixture(autouse=True)
def no_network_in_the_box(monkeypatch):
    # the process a box starts can't send anything, like every process a test starts
    for name, value in environment().items():
        monkeypatch.setenv(name, value)


def test_one_process_reads_one_text_after_another():
    with Box(20, 1024) as box:
        assert box.read(GOOD, DOMAINS) == (READ, []) == box.read(GOOD, DOMAINS) and box.started == 1
        process = box._process
    assert box._process is None
    with pytest.raises(ValueError):         # it was ended and let go of
        process.is_alive()


def test_a_text_that_takes_too_long_is_only_searched_and_the_next_one_is_fine():
    with Box(0.7, 1024) as box:
        began = time.monotonic()
        found, notes = box.read(Text(URL, SLOW, "text/javascript"), DOMAINS)
        assert time.monotonic() - began < 10
        assert found == [Found(ADDRESS, "/x", TEXT, None)] and notes == ["reading it took longer than 0.7 seconds, so it was only searched as text"]
        assert box.read(GOOD, DOMAINS) == (READ, []) and box.started == 2


def test_a_text_that_takes_too_much_memory():
    with Box(20, 256) as box:
        found, notes = box.read(Text(URL, b'see("/x") ' + b"[" * 3_000_000 + b"]" * 3_000_000, "text/javascript"), DOMAINS)
        assert found == [Found(ADDRESS, "/x", TEXT, None)] and len(notes) == 1 and ("more than 256 MB of memory" in notes[0] or "crashed on it" in notes[0])
        assert box.read(GOOD, DOMAINS) == (READ, [])


def test_a_process_that_is_gone():
    with Box(20, 1024) as box:
        box.read(GOOD, DOMAINS)
        os.kill(box._process.pid, signal.SIGKILL)
        box._process.join()
        assert box.read(GOOD, DOMAINS) == (READ, []) and box.started == 2


def test_a_process_that_goes_while_it_is_asked(monkeypatch):
    box = Box(20, 1024)

    def gone(text):
        raise BrokenPipeError
    monkeypatch.setattr(box, "_ready", lambda: type("Gone", (), {"send": staticmethod(gone)}))
    assert box.read(GOOD, DOMAINS) == ([], ["what reads it crashed on it, and it couldn't be searched as text either"])


class Pipe:
    """What the process does, without one: gives these answers."""
    def __init__(self, *texts):
        self.texts, self.sent = list(texts), []

    def recv(self):
        if not self.texts:
            raise EOFError
        return self.texts.pop(0)

    def send_bytes(self, data):
        self.sent.append(data)


def answers(monkeypatch, reader, *texts):
    monkeypatch.setattr(SeshatBox.resource, "setrlimit", lambda *_: None)
    monkeypatch.setattr(SeshatBox, "read", reader)
    pipe = Pipe(*texts)
    SeshatBox.work(pipe, 256)
    assert pipe.sent[0] == b"ready"
    return [json.loads(one) for one in pipe.sent[1:]]


def test_what_the_process_says_when_something_goes_wrong(monkeypatch):
    def reader(text, domains):
        raise {b"large": MemoryError(), b"odd": KeyError("x" * 500)}[text.body]
    large, odd = answers(monkeypatch, reader, ((URL, b"large"), DOMAINS, False), ((URL, b"odd"), DOMAINS, False))
    assert large == {"problem": "large"} and odd["problem"].startswith("mistake: KeyError: 'xxx") and len(odd["problem"]) == 300


def test_what_is_said_about_each(monkeypatch):
    box = Box(20, 1024)
    said = iter([("large", []), ("well", READ), ("died", []), ("slow", []), ("mistake: KeyError: 1", []), ("well", [])])
    monkeypatch.setattr(box, "_ask", lambda text, domains, as_text: next(said))
    assert box.read(GOOD, DOMAINS) == (READ, ["reading it took more than 1,024 MB of memory, so it was only searched as text"])
    assert box.read(GOOD, DOMAINS) == ([], ["what reads it crashed on it, and it couldn't be searched as text either"])
    assert box.read(GOOD, DOMAINS) == ([], ["a mistake in Seshat (mistake: KeyError: 1), so it was only searched as text"])


def test_half_a_character_gets_through():
    with Box(20, 1024) as box:
        found, notes = box.read(Text(URL, b'x = "\\ud800/a db.example.com"', "text/javascript"), DOMAINS)
        assert Found(NAME, "db.example.com", TEXT) in found and notes == []
