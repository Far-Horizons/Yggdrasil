import concurrent.futures
import dataclasses
import fcntl
import sqlite3
import subprocess
import sys
import time
import pytest
from Fulla import FullaIndex
from Fulla.FullaCollection import Collection, NotKept, site_of
from Fulla.FullaBodies import name_of
from Fulla.FullaCopy import FINISHED_PAGE, Copy
from Fulla.FullaIndex import INDEX_VERSION, Unusable
from Fulla.tests.helpers import a_copy
from tests.separate_process import REPO_ROOT, environment

FULL = Copy(url="https://www.example.com/a?b=%41", fetched_at=1766900000.25, key="the key", kind=FINISHED_PAGE, method="OPTIONS", status=301, error="why", redirect="/x", headers={"vary": "Origin", "x": "é\udc80"},
            cookies=["a=1", "b=2; Path=/"], encoding="latin-1", address="192.0.2.1", tls_version="TLSv1.3", tls_error="wrong name", most=500, cut=True, broken="timeout", sent={"Accept": "*/*"},
            reason="part of a visit", began="https://www.example.com/app", testing=True, account="one", asked_by="Muninn", whole=True)


def test_a_copy_comes_back_as_it_went_in(tmp_path):
    with Collection(tmp_path / "copies") as fulla:
        kept = fulla.keep(FULL, b"<html>", b"certificate")
        assert kept == dataclasses.replace(FULL, number=1, body=name_of(b"<html>"), size=6, certificate=name_of(b"certificate"))
    # by another process, later
    with Collection(tmp_path / "copies", create=False) as fulla:
        assert fulla.copy(1) == kept and fulla.copy(2) is None
        assert (fulla.read(kept.body), fulla.read(kept.certificate), fulla.read(None)) == (b"<html>", b"certificate", None)


def test_every_field_is_tried_above():
    # one that is left out of the table would come back as its default
    same = {field.name for field in dataclasses.fields(Copy) if getattr(FULL, field.name) == field.default}
    assert same == {"certificate", "body", "size", "whole", "number"}


def test_a_copy_without_a_body_has_no_name_for_it(tmp_path):
    with Collection(tmp_path) as fulla:
        kept = fulla.keep(a_copy(status=None, error="timeout"))
        assert (kept.body, kept.size, kept.certificate) == (None, 0, None)


def test_a_note_says_what_the_body_was_and_doesnt_keep_it(tmp_path):
    with Collection(tmp_path) as fulla:
        note = fulla.keep(a_copy(whole=False), b"not found", b"certificate")
        assert (note.body, note.size, note.whole, fulla.read(note.body)) == (name_of(b"not found"), 9, False, None)
        assert fulla.copy(note.number).whole is False


def test_the_same_body_is_kept_once_for_many_copies(tmp_path):
    with Collection(tmp_path) as fulla:
        copies = [fulla.keep(a_copy(f"https://www.example.com/{n}"), b"<html>") for n in range(3)]
        assert [copy.number for copy in copies] == [1, 2, 3] and len({copy.body for copy in copies}) == 1
        assert len(list((tmp_path / "bodies").rglob("*.gz"))) == 1


def test_finding_by_key_gives_the_newest_first_and_nothing_older(tmp_path):
    with Collection(tmp_path) as fulla:
        for at in (100.0, 300.0, 200.0, 300.0):
            fulla.keep(a_copy(at=at))
        fulla.keep(a_copy("https://www.example.com/other", at=400.0))
        key = "GET https://www.example.com/"
        assert [(copy.fetched_at, copy.number) for copy in fulla.with_key(key, 200.0)] == [(300.0, 4), (300.0, 2), (200.0, 3)]
        assert fulla.with_key(key, 300.1) == [] == fulla.with_key("GET https://www.example.com", 0)


def test_one_without_a_key_is_never_found_by_one(tmp_path):
    with Collection(tmp_path) as fulla:
        fulla.keep(a_copy(key=None))
        assert fulla.with_key(None, 0) == [] == fulla.with_key("", 0) and fulla.copy(1) is not None


def test_a_number_is_never_given_out_twice(tmp_path):
    with Collection(tmp_path) as fulla:
        fulla.keep(a_copy())
        fulla.index.ask("DELETE FROM copies")
        assert fulla.keep(a_copy()).number == 2


@pytest.mark.parametrize("url, site", [("https://WWW.Example.com:8443/a", "www.example.com"), ("http://example.com./", "example.com"), ("https://[/", ""), ("nothing", "")])
def test_the_site_of_an_address(url, site):
    assert site_of(url) == site


# --- when something is wrong ---

def test_without_a_collection_there_is_nothing_to_read(tmp_path):
    with pytest.raises(Unusable, match="there is no collection in"):
        Collection(tmp_path / "copies", create=False)
    assert not (tmp_path / "copies").exists()


def test_what_isnt_an_index_is_refused_and_left_alone(tmp_path):
    (tmp_path / "index.db").write_text("something of mine, longer than a header of a database would be. " * 4)
    with pytest.raises(Unusable, match="can't be used"):
        Collection(tmp_path)
    assert (tmp_path / "index.db").read_text().startswith("something of mine")


OLD_INDEX = """
CREATE TABLE copies (
    number      INTEGER PRIMARY KEY AUTOINCREMENT,
    site        TEXT NOT NULL,
    url, fetched_at, key, kind, method, status, error, redirect, headers, cookies, encoding, address, tls_version, tls_error, certificate, body, size, most, cut, broken, sent, reason, began, testing, account, asked_by, whole
);
CREATE INDEX copies_by_key ON copies (key, fetched_at);
CREATE INDEX copies_by_time ON copies (fetched_at);
CREATE INDEX copies_by_body ON copies (body);
CREATE INDEX copies_by_certificate ON copies (certificate);
PRAGMA user_version = 1;
"""


def test_a_collection_of_version_1_gets_the_new_tables_and_keeps_everything(tmp_path):
    db = sqlite3.connect(tmp_path / "index.db")
    db.executescript(OLD_INDEX)
    db.execute("INSERT INTO copies (site, url, fetched_at, kind, method, status, headers, cookies, sent, encoding, size, cut, testing, whole) VALUES ('a', 'https://a/', 5.0, 'answer', 'GET', 200, '{}', '[]', '{}', 'utf-8', 0, 0, 0, 1)")
    db.commit()
    db.close()
    for _ in range(2):                  # and the second time there is nothing left to do
        with Collection(tmp_path) as fulla:
            assert fulla.copy(1).url == "https://a/" and [copy.number for copy in fulla.unread("seshat", 1, ["answer"])][0] == 1 and fulla.pages_of(1) == []
            assert fulla.index.ask("PRAGMA user_version")[0][0] == INDEX_VERSION
            assert fulla.keep(a_copy()).number in (2, 3)


def test_an_upgraded_collection_is_like_a_new_one(tmp_path):
    (tmp_path / "old").mkdir()
    db = sqlite3.connect(tmp_path / "old" / "index.db")
    db.executescript(OLD_INDEX)
    db.close()
    made = []
    for folder in ("old", "new"):
        with Collection(tmp_path / folder) as fulla:
            made.append({row["name"]: [tuple(column) for column in fulla.index.ask(f"PRAGMA table_info({row['name']})")] for row in fulla.index.ask("SELECT name FROM sqlite_master ORDER BY name")})
    assert made[0] == made[1] and {"copies", "pages", "readings"} <= set(made[0])


def test_another_version_is_refused(tmp_path):
    Collection(tmp_path).close()
    db = sqlite3.connect(tmp_path / "index.db")
    db.execute(f"PRAGMA user_version = {INDEX_VERSION + 1}")
    db.close()
    with pytest.raises(Unusable, match=f"has index version {INDEX_VERSION + 1}, and this Fulla uses {INDEX_VERSION}"):
        Collection(tmp_path)


def test_a_database_of_something_else_is_refused(tmp_path):
    db = sqlite3.connect(tmp_path / "index.db")
    db.execute("CREATE TABLE mine (a)")
    db.close()
    with pytest.raises(Unusable, match="has index version 0"):
        Collection(tmp_path)


def test_a_folder_that_cant_be_made_is_unusable(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(Unusable):
        Collection(tmp_path / "file" / "copies")


def test_a_copy_whose_body_cant_be_kept_isnt_in_the_index(tmp_path, monkeypatch):
    with Collection(tmp_path) as fulla:
        with monkeypatch.context() as broken:
            broken.setattr(fulla.bodies, "keep", lambda body: (_ for _ in ()).throw(OSError("No space left on device")))
            with pytest.raises(NotKept, match="https://www.example.com/ couldn't be kept in .*: No space left"):
                fulla.keep(a_copy(), b"<html>")
        assert fulla.copy(1) is None
        assert fulla.keep(a_copy(), b"<html>").number == 1      # and it goes on


def test_an_index_that_cant_be_written_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(FullaIndex, "BUSY", 0.01)
    with Collection(tmp_path) as fulla, Collection(tmp_path) as other, other.index.writing():
        with pytest.raises(NotKept, match="locked"):
            fulla.keep(a_copy())


def test_what_goes_wrong_halfway_is_undone_as_a_whole(tmp_path):
    with Collection(tmp_path) as fulla:
        with pytest.raises(ZeroDivisionError), fulla.index.writing():
            fulla.index.add(a_copy(), "www.example.com")
            1 / 0
        assert fulla.copy(1) is None


def test_half_a_character_in_a_text_doesnt_cost_the_copy(tmp_path):
    with Collection(tmp_path) as fulla:
        assert fulla.copy(fulla.keep(a_copy(error="odd \udc80")).number).error == "odd ?"


# --- several processes ---

def test_opening_waits_for_who_is_opening_it(tmp_path):
    with open(tmp_path / "index.lock", "w") as lock, concurrent.futures.ThreadPoolExecutor() as pool:
        fcntl.flock(lock, fcntl.LOCK_EX)
        opening = pool.submit(lambda: Collection(tmp_path).close())
        assert not concurrent.futures.wait([opening], timeout=0.1).done and not (tmp_path / "index.db").exists()
        fcntl.flock(lock, fcntl.LOCK_UN)
        opening.result(timeout=10)
        assert (tmp_path / "index.db").exists()


WRITER = """
import sys
from Fulla.FullaCollection import Collection
from Fulla.FullaCopy import Copy
with Collection(sys.argv[1]) as fulla:
    print("open", flush=True)
    for n in range(int(sys.argv[3])):
        fulla.keep(Copy(f"https://{sys.argv[2]}.example.com/{n}", 1.0, "key"), b"shared by all" if n % 2 else f"{sys.argv[2]} {n}".encode() * 500)
"""


def writer(folder, name, many) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", WRITER, str(folder), name, str(many)], cwd=REPO_ROOT, stdout=subprocess.PIPE, text=True, env=environment())


def test_several_processes_and_one_that_is_killed(tmp_path):
    folder = tmp_path / "copies"        # they all want to make it at the same moment
    killed, *others = [writer(folder, "killed", 100_000)] + [writer(folder, f"w{n}", 60) for n in range(3)]
    assert killed.stdout.readline() == "open\n"
    time.sleep(0.1)
    killed.kill()
    assert [one.wait(timeout=60) for one in others] == [0, 0, 0] and killed.wait() == -9
    with Collection(folder) as fulla:
        assert fulla.index.ask("PRAGMA integrity_check")[0][0] == "ok"
        assert [row[0] for row in fulla.index.ask("SELECT count(*) FROM copies WHERE site != 'killed.example.com' GROUP BY site")] == [60, 60, 60]
        # every line has its body, those of the killed one too
        assert all(fulla.read(copy.body) is not None for copy in fulla.index.find("1"))
