import gzip
import hashlib
import os
import pytest
from Fulla import FullaBodies
from Fulla.FullaBodies import Bodies, name_of


def test_a_body_is_kept_once_under_the_hash_of_what_is_in_it(tmp_path):
    bodies = Bodies(tmp_path / "bodies")
    name = bodies.keep(b"<html>")
    assert name == name_of(b"<html>") == hashlib.sha256(b"<html>").hexdigest()
    assert bodies.keep(b"<html>") == name and bodies.keep(b"other") != name
    assert [path.name for path in sorted((tmp_path / "bodies").rglob("*.gz"))] == sorted(f"{one}.gz" for one in (name, name_of(b"other")))
    assert bodies.path(name).parent.name == name[:2]
    assert (bodies.read(name), bodies.read(name_of(b"other"))) == (b"<html>", b"other")


def test_one_that_is_there_already_isnt_written_again(tmp_path):
    bodies = Bodies(tmp_path)
    name = bodies.keep(b"page")
    os.utime(bodies.path(name), (1, 1))
    bodies.keep(b"page")
    assert bodies.path(name).stat().st_mtime == 1


def test_it_takes_less_space_than_the_body(tmp_path):
    bodies = Bodies(tmp_path)
    assert bodies.path(bodies.keep(b"a" * 100_000)).stat().st_size < 1_000


@pytest.mark.parametrize("damage", [
    lambda whole: b"", lambda whole: whole[:-9], lambda whole: b"no gzip", lambda whole: gzip.compress(b"another page"),
    lambda whole: whole[:12] + bytes([whole[12] ^ 0xFF]) + whole[13:],
    lambda whole: whole[:10] + b"\x07" + whole[11:],      # a kind of block that doesn't exist
])
def test_a_damaged_one_isnt_there_and_is_written_again_when_it_comes_by(tmp_path, damage):
    bodies = Bodies(tmp_path)
    name = bodies.keep(b"the whole page")
    bodies.path(name).write_bytes(damage(bodies.path(name).read_bytes()))
    assert bodies.read(name) is None
    bodies.keep(b"the whole page")
    assert bodies.read(name) == b"the whole page"


def test_one_that_was_never_kept_isnt_there(tmp_path):
    assert Bodies(tmp_path).read(name_of(b"never")) is None


@pytest.mark.parametrize("name", ["../../../etc/passwd", "", "abc", "A" * 64, "a" * 64 + "\n", "a" * 63 + "/"])
def test_only_the_name_of_a_body_is_looked_for(tmp_path, name):
    with pytest.raises(ValueError, match="isn't the name of a body"):
        Bodies(tmp_path).read(name)


def test_a_write_that_fails_leaves_nothing_behind(tmp_path, monkeypatch):
    bodies = Bodies(tmp_path)
    monkeypatch.setattr(FullaBodies.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("the disk is full")))
    with pytest.raises(OSError):
        bodies.keep(b"page")
    assert bodies.read(name_of(b"page")) is None and bodies.halves() == []


def test_removing_one_says_what_it_gave_back(tmp_path):
    bodies = Bodies(tmp_path)
    name = bodies.keep(b"page")
    size = bodies.path(name).stat().st_size
    assert (bodies.remove(name), bodies.remove(name), bodies.read(name)) == (size, 0, None)


def test_what_a_killed_process_was_writing_is_found(tmp_path):
    bodies = Bodies(tmp_path)
    half = bodies.path(bodies.keep(b"page")).with_name("x.gz.123.new")
    half.write_bytes(b"half")
    assert bodies.halves() == [half]
