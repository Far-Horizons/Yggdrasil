import os
import pytest
from Fulla.FullaBodies import name_of
from Fulla.FullaCollection import Collection
from Fulla.FullaDelete import ABANDONED, Amount, Choice, amount, delete, older_than
from Fulla.tests.helpers import a_copy


@pytest.fixture
def copies(tmp_path):
    with Collection(tmp_path / "copies") as made:
        made.keep(a_copy("https://a.example.com/", at=100), b"shared", b"certificate")
        made.keep(a_copy("https://a.example.com/old", at=50), b"only old")
        made.keep(a_copy("https://b.example.com/", at=200), b"shared", b"certificate")
        made.keep(a_copy("https://example.com/", at=300), b"top", b"another")
        yield made


def left(copies) -> list[int]:
    return [copy.number for copy in copies.index.find("1")]


@pytest.mark.parametrize("choice, stays, bodies", [
    (Choice(), [], {b"shared", b"only old", b"top", b"certificate", b"another"}),
    (Choice(before=100), [1, 3, 4], {b"only old"}),                     # exactly that moment stays
    (Choice(before=101), [3, 4], {b"only old"}),                        # b still has the shared one
    (Choice(before=201), [4], {b"only old", b"shared", b"certificate"}),
    (Choice(site="a.example.com"), [3, 4], {b"only old"}),
    (Choice(site=" *.Example.com"), [4], {b"only old", b"shared", b"certificate"}),
    (Choice(site="example.com"), [1, 2, 3], {b"top", b"another"}),
    (Choice(site="*.example.com", before=60), [1, 3, 4], {b"only old"}),
    (Choice(site="other.example.com"), [1, 2, 3, 4], set()),
])
def test_what_goes_and_what_stays(copies, choice, stays, bodies):
    everything = {b"shared", b"only old", b"top", b"certificate", b"another"}
    space = sum(copies.bodies.size(name_of(body)) for body in bodies)
    told = amount(copies, choice)
    assert told == Amount(4 - len(stays), len(bodies), space) and left(copies) == [1, 2, 3, 4]      # only looking takes nothing away
    assert delete(copies, choice) == told
    assert left(copies) == stays
    assert {body for body in everything if copies.read(name_of(body)) is None} == bodies


def test_a_note_doesnt_keep_a_body_and_isnt_counted_as_one(tmp_path):
    with Collection(tmp_path) as copies:
        copies.keep(a_copy(at=1), b"page")
        copies.keep(a_copy(at=2, whole=False), b"page")
        assert delete(copies, Choice(before=2)).bodies == 1 and copies.read(name_of(b"page")) is None
        assert amount(copies, Choice()) == Amount(1, 0, 0)


def test_what_is_deleted_isnt_in_the_files_any_more(copies):
    copies.keep(a_copy("https://a.example.com/very-secret-path", at=500), b"x")
    delete(copies, Choice())
    assert not any(b"very-secret-path" in path.read_bytes() for path in copies.folder.rglob("*") if path.is_file())


def test_half_files_of_killed_processes_go_too_when_they_are_old_enough(copies):
    folder = copies.bodies.path(name_of(b"top")).parent
    for name, age in (("old.gz.1.new", ABANDONED + 5), ("busy.gz.2.new", ABANDONED - 5)):
        (folder / name).write_bytes(b"half")
        os.utime(folder / name, (1_000_000 - age,) * 2)
    delete(copies, Choice(before=0), clock=lambda: 1_000_000)
    assert [path.name for path in copies.bodies.halves()] == ["busy.gz.2.new"]


def test_a_delete_that_goes_wrong_leaves_the_lines(copies, monkeypatch):
    monkeypatch.setattr(copies.bodies, "remove", lambda name: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        delete(copies, Choice())
    assert left(copies) == [1, 2, 3, 4]


def test_nobody_can_keep_something_while_a_delete_goes_on(copies, monkeypatch):
    real, seen = copies.bodies.remove, []
    monkeypatch.setattr(copies.bodies, "remove", lambda name: seen.append(copies.index._db.in_transaction) or real(name))
    delete(copies, Choice())
    assert set(seen) == {True}


def test_days_as_a_moment():
    assert older_than(2, now=1_000_000) == 1_000_000 - 172_800
