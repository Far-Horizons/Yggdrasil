import re
import pytest
from Fulla.FullaCollection import Collection
from Fulla.tests.helpers import a_copy
from Kuebiko import KuebikoPages
from Kuebiko.KuebikoIO import read_web
from Kuebiko.KuebikoPages import open_pages
from Kuebiko.tests.helpers import web_file, web_site
from common.exit_codes import WrongInput


def opened(tmp_path, *sites, copies="copies", **more):
    return open_pages(read_web(web_file(tmp_path, *(sites or [web_site(page="abc")]), **more)), tmp_path / copies)


def test_a_page_from_the_file_of_an_older_run(tmp_path, monkeypatch):
    pages = opened(tmp_path, pages={"abc": b"<html>one</html>"})
    assert (pages.read("abc"), pages.read("other"), pages.any, pages.problem) == (b"<html>one</html>", None, True, None)
    monkeypatch.setattr(KuebikoPages, "MOST_OF_A_PAGE", 6)
    assert pages.read("abc") == b"<html>"
    pages.close()


def test_a_damaged_page_costs_only_that_page_and_a_damaged_file_is_said(tmp_path):
    read = read_web(web_file(tmp_path, web_site(page="abc"), pages={"abc": b"one" * 200, "def": b"two"}))
    whole = (tmp_path / "web.pages.zip").read_bytes()
    (tmp_path / "web.pages.zip").write_bytes(whole[:35] + b"\xff\xff\xff" + whole[38:])
    pages = open_pages(read, tmp_path)
    assert (pages.read("abc"), pages.read("def")) == (None, b"two")
    (tmp_path / "web.pages.zip").write_bytes(b"no zip")
    with pytest.raises(WrongInput, match="pages.*can't be read"):
        open_pages(read, tmp_path)


def test_a_page_from_fulla(tmp_path, monkeypatch):
    with Collection(tmp_path / "copies") as copies:
        name = copies.keep(a_copy(), b"<html>one</html>").body
        damaged = copies.keep(a_copy(), b"two").body
        copies.bodies.path(damaged).write_bytes(b"no")
    pages = opened(tmp_path, format_version=2)
    assert (pages.read(name), pages.read("f" * 64), pages.read(damaged), pages.read("../../x"), pages.any, pages.problem) == (b"<html>one</html>", None, None, None, True, None)
    monkeypatch.setattr(KuebikoPages, "MOST_OF_A_PAGE", 6)
    assert pages.read(name) == b"<html>"
    pages.close()


@pytest.mark.parametrize("more, said", [({}, "the pages Muninn kept aren't next to"), ({"format_version": 2}, "there is no collection in .*--target.*--copies-path")])
def test_pages_that_arent_there_are_a_problem_to_tell(tmp_path, more, said):
    pages = opened(tmp_path, **more)
    assert (pages.any, pages.read("abc")) == (False, None) and re.search(said, pages.problem)
    pages.close()
    assert not (tmp_path / "copies").exists()


@pytest.mark.parametrize("version", [1, 2])
def test_a_run_that_kept_none_has_no_problem(tmp_path, version):
    pages = opened(tmp_path, web_site(), format_version=version)
    assert (pages.any, pages.problem) == (False, None)
