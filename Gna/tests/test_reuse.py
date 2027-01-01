import pytest
from Bifrost.BifrostChrome import CALL, SCRIPT
from Bifrost.BifrostGate import Visit
from Bifrost.BifrostPage import Page
from Fulla.FullaCopy import ELSEWHERE, FINISHED_PAGE, FROM_BEFORE, Copy
from Gna.GnaRequest import Request
from Gna.GnaReuse import as_copy, as_page, fits, of_its_own, still_true
from Gna.tests.helpers import URL


def copy(**fields) -> Copy:
    return Copy(**{"url": URL, "fetched_at": 1.0, "status": 200, "size": 100} | fields)


@pytest.mark.parametrize("status, true", [(200, True), (204, True), (301, True), (302, True), (400, True), (404, True), (410, True), (499, True), (401, False), (403, False), (429, False), (500, False), (503, False), (103, False), (None, False)])
def test_what_an_answer_says_about_later(status, true):
    assert still_true(copy(status=status)) is true


@pytest.mark.parametrize("fields", [{"kind": FINISHED_PAGE}, {"kind": ELSEWHERE}, {"kind": FROM_BEFORE}, {"whole": False}, {"broken": "timeout"}, {"testing": True}])
def test_what_is_never_handed_out_again(fields):
    assert still_true(copy(**fields)) is False


@pytest.mark.parametrize("fields, wanted, fit", [
    ({"tls_error": "wrong name"}, {}, False), ({"tls_error": "wrong name"}, {"any_certificate": True}, True), ({}, {"any_certificate": True}, True),
    ({"cut": True}, {"most": 101}, False), ({"cut": True}, {"most": 100}, True), ({"cut": True}, {"most": 5}, True), ({}, {"most": 10_000}, True),
])
def test_it_has_to_be_as_good_as_what_is_wanted(fields, wanted, fit):
    assert fits(copy(**fields), Request(URL, **wanted), {}) is fit


@pytest.mark.parametrize("vary, before, now, fit", [
    ("", {"accept": "a"}, {"accept": "b"}, True), ("Accept", {"Accept": "a"}, {"accept": "b"}, False), ("Accept", {"Accept": "a"}, {"accept": "a"}, True),
    ("accept-encoding", {"accept-encoding": "gzip"}, {}, True), ("Accept-Encoding, Origin", {"origin": "a"}, {"origin": "b"}, False), ("Origin", {}, {}, True), ("Origin", {}, {"origin": "a"}, False),
    ("*", {}, {}, False), ("Accept-Encoding, *", {}, {}, False), ("Cookie", {"cookie": "a"}, {"cookie": "b"}, False), (" , ", {}, {"a": "b"}, True),
])
def test_what_the_server_says_it_looked_at(vary, before, now, fit):
    assert fits(copy(headers={"vary": vary}, sent=before), Request(URL), now) is fit


PAGE = Page(URL, 301, "/x", b"<html>", "latin-1", "wrong name", None, False, "192.0.2.1", {"vary": "x"}, ["a=1"], b"certificate", "TLSv1.3", True, "timeout")


def test_a_page_as_a_copy_and_back():
    request = Request(URL, Visit("www.example.com", "/app"), "https://www.example.com/app", what=CALL, most=6, testing=True)
    kept = as_copy(PAGE, request, {"cookie": "b=2", "accept": "*/*"}, "the key", 5.0, True, "Muninn")
    assert kept == Copy(URL, 5.0, "the key", status=301, redirect="/x", headers={"vary": "x"}, cookies=["a=1"], encoding="latin-1", address="192.0.2.1", tls_version="TLSv1.3", tls_error="wrong name", size=6, most=6, cut=True,
                        broken="timeout", sent={"cookie": "b=2", "accept": "*/*"}, reason="part of a visit", began="https://www.example.com/app", testing=True, asked_by="Muninn")
    assert as_page(kept, b"<html>", b"certificate", request) == PAGE       # also a broken one: who asked at the same moment gets it


def test_a_login_isnt_kept_only_whose_it_was():
    kept = as_copy(PAGE, Request(URL, account="one"), {"cookie": "b=2", "authorization": "hush", "accept": "*/*"}, "k", 5.0, True, "")
    assert (kept.sent, kept.account) == ({"accept": "*/*"}, "one")


def test_no_more_of_the_body_than_is_wanted():
    assert [(page.body, page.cut) for page in (as_page(copy(), b"12345", None, Request(URL, most=most)) for most in (4, 5, 6))] == [(b"1234", True), (b"12345", False), (b"12345", False)]


def test_a_file_doesnt_bring_the_cookies_of_another_visit():
    assert [as_page(copy(cookies=["a=1"]), b"", None, Request(URL, what=what)).cookies for what in (SCRIPT, CALL)] == [[], ["a=1"]]


def test_who_changes_its_page_doesnt_change_the_others():
    mine = of_its_own(PAGE)
    mine.body = b""
    mine.headers["x"] = "y"
    mine.cookies.append("z")
    assert (PAGE.body, PAGE.headers, PAGE.cookies) == (b"<html>", {"vary": "x"}, ["a=1"])
