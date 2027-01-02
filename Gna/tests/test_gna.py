import asyncio
import gzip
import json
import subprocess
import sys
import time
import httpx
import pytest
from Bifrost.BifrostChrome import CALL, SCRIPT
from Bifrost.BifrostCookies import Chain
from Fulla import FullaConfig
from Fulla.FullaBodies import name_of
from Fulla.FullaCollection import Collection, NotKept
from Fulla.FullaIndex import Unusable
from Fulla.FullaList import CopyList
from Fulla.tests.helpers import a_copy
from Gna.Gna import Gna
from Gna.GnaRequest import Request
from Gna.tests.helpers import URL, Web, client, gate
from tests.separate_process import REPO_ROOT, environment


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(FullaConfig, "FULLA_CONFIG", tmp_path / "no_default_config.json")


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


class Run:
    """One run of a module against a stand-in for the web."""

    def __init__(self, tmp_path, web, clock=None, one=None, output=True):
        self.web, self.clock, self.warnings, self.path = web, clock or Clock(), [], tmp_path
        self.client = client(web, one)
        self.gna = Gna(self.client, Collection(tmp_path / "copies"), CopyList(tmp_path / "web.copies.jsonl.gz" if output else None), "Muninn", self.warnings.append, self.clock)

    def __call__(self, work):
        async def go():
            async with self.client:
                return await work(self.gna)
        return asyncio.run(go())

    def get(self, *requests, **how):
        """These requests at the same moment."""
        async def work(gna):
            return await asyncio.gather(*(gna.get(request if isinstance(request, Request) else Request(request), **how) for request in requests))
        answers = self(work)
        return answers[0] if len(answers) == 1 else answers

    def list(self) -> list[dict]:
        self.gna.close()
        return [json.loads(line) for line in gzip.open(self.path / "web.copies.jsonl.gz", "rt")]


def page(body=b"<html>", status=200, **headers):
    return lambda request: httpx.Response(status, content=body, headers={name.replace("_", "-"): value for name, value in headers.items()})


@pytest.fixture
def run(tmp_path):
    def make(pages=None, **how):
        return Run(tmp_path, Web(pages if pages is not None else {URL: page()}), **how)
    return make


# --- one request after the other ---

def test_a_new_page_is_sent_for_and_kept(run):
    one = run({URL: page(x_a="1")})
    answer = one.get(URL)
    assert (answer.page.body, answer.page.status, answer.page.headers["x-a"], answer.fetched_at, answer.reused) == (b"<html>", 200, "1", 1000.0, False)
    kept = one.gna.copies.copy(1)
    assert kept == answer.copy and (kept.url, kept.body, kept.asked_by, kept.reason, kept.whole, kept.fetched_at) == (URL, name_of(b"<html>"), "Muninn", "in scope", True, 1000.0)
    assert kept.sent["user-agent"].startswith("Mozilla") and one.web.urls == [URL] and one.gna.reused == 0


@pytest.mark.parametrize("later, max_age, asked", [(0, 0, 1), (1, 0, 2), (599, 600, 1), (600, 600, 1), (601, 600, 2)])
def test_a_copy_that_is_recent_enough_is_handed_over_and_nothing_is_sent(run, later, max_age, asked):
    one = run()
    one.get(URL)
    one.clock.now += later
    answer = one.get(URL, max_age=max_age)
    assert (len(one.web.asked), answer.reused, answer.fetched_at, one.gna.reused) == (asked, asked == 1, 1000.0 if asked == 1 else 1000.0 + later, 2 - asked) and answer.page.body == b"<html>"


def test_fulla_hears_which_pages_use_a_file(run):
    # whether it was sent for, taken from the copies, or asked for by two pages at the same moment
    one = run()
    for page_of_it in ("https://a.example.com/", "https://b.example.com/"):
        one.get(Request(URL, page=page_of_it), max_age=600)
    one.get(Request(URL, page="https://c.example.com/"), Request(URL, page="https://d.example.com/"), URL, max_age=600)
    assert one.gna.copies.pages_of(1) == [f"https://{site}.example.com/" for site in "abcd"] and one.web.urls == [URL] and one.warnings == []


def test_not_being_able_to_write_that_down_costs_no_answer(run, monkeypatch):
    def full(*_):
        raise OSError("the disk is full")
    one = run()
    monkeypatch.setattr(one.gna.copies, "used_by", full)
    assert one.get(Request(URL, page="https://a.example.com/")).page.body == b"<html>" and ["which page uses" in text for text in one.warnings] == [True]


def test_another_run_finds_it_too(run, tmp_path):
    one = run()
    one.get(URL)
    one.gna.close()
    other = Run(tmp_path, Web(), one.clock)
    answer = other.get(URL, max_age=5)
    assert (answer.page.body, answer.reused, answer.page.url, other.web.asked) == (b"<html>", True, URL, [])


@pytest.mark.parametrize("status", [403, 429, 500])
def test_what_says_little_about_later_is_kept_and_asked_for_again(run, status):
    one = run({URL: page(status=status)})
    one.get(URL)
    one.get(URL, max_age=600)
    assert len(one.web.asked) == 2 and one.gna.copies.read(one.gna.copies.copy(2).body) == b"<html>"


def test_an_older_answer_that_is_still_true_is_found_behind_a_newer_refusal(run):
    answers = [page(b"real"), page(b"no", 403)]
    one = run({URL: lambda request: answers.pop(0)(request)})
    one.get(URL)
    one.get(URL)        # the same moment: the first is found
    one.clock.now += 1
    one.get(URL)
    assert one.get(URL, max_age=60).page.body == b"real"


def test_no_answer_is_a_note(run):
    def silent(request):
        raise httpx.ConnectError("refused")
    one = run({URL: silent})
    answer = one.get(URL)
    assert answer.page.status is None and (answer.copy.status, answer.copy.whole, answer.copy.number) == (None, False, 1) and "refused" in answer.copy.error
    one.get(URL, max_age=600)
    assert len(one.web.asked) == 2


def test_a_module_can_want_only_a_note(run):
    one = run({URL: page(b"not found", 404)})
    answer = one.get(URL, keep=lambda page: page.status != 404)
    assert answer.page.body == b"not found" and one.gna.copies.read(answer.copy.body) is None and one.gna.copies.copy(1).size == 9
    one.get(URL, max_age=600)
    assert len(one.web.asked) == 2          # there is nothing to hand over


def test_what_the_gate_refuses_is_the_modules_to_know_and_isnt_kept(run):
    one = run()
    answer = one.get("https://elsewhere.org/")
    assert answer.page.refused and answer.copy is None and one.web.asked == [] and one.gna.copies.copy(1) is None


def test_a_copy_needs_no_permission(run, tmp_path):
    # WS3 in HTTPStructure: it sends nothing. Here the site left the scope after its page was fetched
    one = run()
    one.get(URL)
    one.gna.close()
    closed = gate(scope=["*.other.org"])
    other = Run(tmp_path, Web(), one.clock, closed)
    assert other.get(URL, max_age=5).page.body == b"<html>" and closed.refused == 0


def test_a_question_about_another_request_is_always_asked(run):
    one = run()
    for _ in range(2):
        one.get(Request(URL, method="OPTIONS", part=True), max_age=600)
    assert [request.method for request in one.web.asked] == ["OPTIONS", "OPTIONS"]


def test_a_test_for_bugs_is_always_a_request_of_its_own(run):
    one = run(one=None)
    one.get(URL)
    one.get(Request(URL, testing=True), Request(URL, testing=True), max_age=600)
    assert len(one.web.asked) == 3 and one.gna.copies.copy(2).testing
    one.get(URL, max_age=600)
    assert len(one.web.asked) == 3          # and a visit gets the visit's


def test_a_damaged_body_is_asked_for_again(run):
    one = run()
    name = one.get(URL).copy.body
    one.gna.copies.bodies.path(name).write_bytes(b"damaged")
    assert one.get(URL, max_age=600).page.body == b"<html>" and len(one.web.asked) == 2 and one.gna.copies.read(name) == b"<html>"


def test_a_page_without_a_body_can_be_handed_over(run):
    one = run({URL: page(b"", 302, location="/x")})
    one.get(URL)
    answer = one.get(URL, max_age=600)
    assert (answer.reused, answer.page.redirect, answer.page.body) == (True, "/x", b"")


def test_the_cookies_of_a_copy_go_into_the_chain(run):
    one = run({URL: page(set_cookie="a=1")})
    one.get(URL)
    chain = Chain()
    one.get(Request(URL, chain=chain), max_age=600)
    assert chain.header(URL) == "a=1" and len(one.web.asked) == 1


def test_a_file_is_asked_for_the_way_a_browser_does(run):
    one = run({URL: page(set_cookie="a=1")})
    one.get(Request(URL, what=SCRIPT, part=True, headers={"Referer": "https://www.example.com/1", "Cookie": "s=1"}))
    asked = one.web.asked[0].headers
    assert (asked["referer"], asked["cookie"], "upgrade-insecure-requests" in asked) == ("https://www.example.com/1", "s=1", False)
    again = one.get(Request(URL, what=SCRIPT, part=True, headers={"Referer": "https://www.example.com/2", "Cookie": "s=2"}), max_age=60)
    assert (again.reused, again.page.cookies, len(one.web.asked)) == (True, [], 1)


def test_what_is_asked_goes_to_bifrost_as_it_was_said(run):
    one = run({URL + "i.png": page(b"12345678")})
    answer = one.get(Request(URL + "i.png", icon_of=URL, most=4, headers={"X-Own": "1"}))
    asked = one.web.asked[0].headers
    assert (asked["sec-fetch-dest"], asked["x-own"], answer.page.body, answer.page.cut, answer.copy.most) == ("image", "1", b"1234", True, 4)
    assert one.get(Request(URL + "i.png", icon_of=URL, most=5, headers={"X-Own": "1"}), max_age=60).page.body == b"12345"       # that copy was too small


# --- at the same moment ---

def slowly(body=b"<html>", status=200, seconds=0.02, **headers):
    async def answer(request):
        await asyncio.sleep(seconds)
        return page(body, status, **headers)(request)
    return answer


def test_two_at_the_same_moment_are_one_request(run):
    one = run({URL: slowly()})
    first, second = one.get(URL, URL)
    assert len(one.web.asked) == 1 and (first.reused, second.reused, one.gna.reused) == (False, True, 1)
    first.page.body = b""
    assert second.page.body == b"<html>"
    assert [(line["copy"], line["reused"]) for line in one.list()[1:-1]] == [(1, False)]


def test_who_is_done_with_a_page_first_doesnt_empty_it_for_the_others(run):
    # Muninn lets go of a body as soon as it was read
    one = run({URL: slowly()})

    async def reads(gna):
        page = (await gna.get(Request(URL))).page
        body, page.body = page.body, b""
        return body

    async def work(gna):
        return await asyncio.gather(*(reads(gna) for _ in range(3)))
    assert one(work) == [b"<html>"] * 3


@pytest.mark.parametrize("answer", [slowly(status=403), slowly(status=503)])
def test_the_same_moment_is_the_same_answer_whatever_it_is(run, answer):
    one = run({URL: answer})
    assert len({one.page.status for one in one.get(URL, URL, URL)}) == 1 and len(one.web.asked) == 1


def test_no_answer_is_shared_too(run):
    async def silent(request):
        await asyncio.sleep(0.02)
        raise httpx.ReadError("gone")
    one = run({URL: silent})
    assert all("gone" in answer.page.error for answer in one.get(URL, URL)) and len(one.web.asked) == 1


def test_who_wants_more_of_the_page_asks_itself(run):
    one = run({URL: slowly(b"12345678")})
    small, large, small_too = one.get(Request(URL, most=4), Request(URL, most=8), Request(URL, most=3))
    assert (small.page.body, large.page.body, small_too.page.body, small_too.page.cut) == (b"1234", b"12345678", b"123", True) and len(one.web.asked) == 2


def test_who_would_get_another_answer_asks_itself(run):
    one = run({URL: slowly(vary="Referer")})
    one.get(*(Request(URL, what=SCRIPT, part=True, headers={"Referer": referer}) for referer in "aab"))
    assert [request.headers["referer"] for request in one.web.asked] == ["a", "b"]


def test_an_old_copy_isnt_new_for_who_asks_at_the_same_moment(run):
    one = run()
    one.get(URL)
    one.clock.now += 60

    async def work(gna):
        return await asyncio.gather(gna.get(Request(URL), max_age=600), gna.get(Request(URL)))
    old, new = one(work)
    assert (old.fetched_at, new.fetched_at, len(one.web.asked)) == (1000.0, 1060.0, 2)


@pytest.mark.parametrize("who", [0, 1])
def test_who_gives_up_doesnt_take_it_away_from_the_others(run, who):
    one = run({URL: slowly(seconds=0.05)})

    async def work(gna):
        both = [asyncio.create_task(gna.get(Request(URL))) for _ in range(2)]
        await asyncio.sleep(0.01)
        both[who].cancel()
        return await both[1 - who]
    assert one(work).page.body == b"<html>" and len(one.web.asked) == 1


def test_what_keeps_one_from_asking_is_its_own(run):
    one = run()

    async def refuses(ask):
        await asyncio.sleep(0.01)
        raise PermissionError("its server needs rest")

    async def work(gna):
        return await asyncio.gather(gna.get(Request(URL), sending=refuses), gna.get(Request(URL)), return_exceptions=True)
    first, second = one(work)
    assert isinstance(first, PermissionError) and second.page.body == b"<html>" and len(one.web.asked) == 1


def test_a_copy_doesnt_wait_for_what_comes_before_sending(run):
    one, went = run(), []

    async def turn(ask):
        went.append(len(one.web.asked))
        page = await ask()
        went.append((len(one.web.asked), page.status))
        return page
    one.get(URL, sending=turn)
    one.get(URL, max_age=600, sending=turn)
    assert went == [0, (1, 200)]


def test_a_run_that_ends_doesnt_wait_for_what_is_on_its_way(run):
    one = run({URL: slowly(seconds=30)})

    async def work(gna):
        asking = asyncio.create_task(gna.get(Request(URL)))
        await asyncio.sleep(0.01)
        asking.cancel()
        await asyncio.wait_for(gna.stop(), 0.5)
        return gna._asking
    assert one(work) == {}


# --- another process ---

ASKER = """
import asyncio, pathlib, sys, httpx
from Fulla.FullaCollection import Collection
from Fulla.FullaList import CopyList
from Gna.Gna import Gna
from Gna.GnaRequest import Request
from Gna.tests.helpers import Web, client
async def slow(request):
    print("asked", flush=True)
    await asyncio.to_thread(sys.stdin.readline)
    return httpx.Response(int(sys.argv[3]), content=b"theirs")
async def go():
    one = client(Web({sys.argv[2]: slow}))
    async with one:
        await Gna(one, Collection(pathlib.Path(sys.argv[1])), CopyList(None), "other", print).get(Request(sys.argv[2]))
asyncio.run(go())
"""


@pytest.mark.parametrize("status, asked", [(200, 0), (403, 1)])
def test_while_another_process_asks_we_wait_and_use_what_it_got(run, tmp_path, status, asked):
    one = run({URL: page(b"ours")})
    one.gna.clock = time.time
    other = subprocess.Popen([sys.executable, "-c", ASKER, str(tmp_path / "copies"), URL, str(status)], cwd=REPO_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment())
    try:
        assert other.stdout.readline() == "asked\n"

        async def work(gna):
            asking = asyncio.create_task(gna.get(Request(URL)))         # only what is new
            await asyncio.sleep(0.15)
            assert not asking.done() and one.web.asked == []
            other.stdin.write("\n")
            other.stdin.flush()
            return await asyncio.wait_for(asking, 10)
        answer = one(work)
        assert (answer.page.body, len(one.web.asked), answer.reused) == (b"ours" if asked else b"theirs", asked, not asked)
        assert other.wait(timeout=10) == 0
    finally:
        other.kill()


# --- when copies can't be kept ---

def test_an_answer_that_cant_be_kept_is_used_and_said_once(run, monkeypatch):
    one = run({URL: page(), URL + "2": page()})
    monkeypatch.setattr(one.gna.copies.bodies, "keep", lambda body: (_ for _ in ()).throw(OSError("No space left on device")))
    first, second = one.get(URL), one.get(URL + "2")
    assert first.page.body == second.page.body == b"<html>" and first.copy.number is None
    assert len(one.warnings) == 1 and "No space left on device" in one.warnings[0] and "this run goes on" in one.warnings[0]
    assert (one.gna.used.used, one.gna.used.not_kept) == (0, 2)


def test_copies_that_cant_be_read_are_asked_for_again(run, monkeypatch):
    one = run()
    one.get(URL)
    monkeypatch.setattr(one.gna.copies, "with_key", lambda *_: (_ for _ in ()).throw(OSError("broken")))
    assert one.get(URL, max_age=600).page.body == b"<html>" and len(one.web.asked) == 2 and "can't be read (broken)" in one.warnings[0]


def test_the_list_says_what_was_used(run, tmp_path):
    one = run()
    one.get(URL)
    one.gna.close()
    other = Run(tmp_path, Web(), one.clock)
    other.get(URL, max_age=5)
    lines = other.list()
    assert [(line["copy"], line["url"], line["reused"]) for line in lines[1:-1]] == [(1, URL, True)] and lines[-1]["complete"]


# --- for a run ---

def for_run(tmp_path, output=None, copies_path=None, warn=print, **rules) -> Gna:
    one = gate(**rules)
    return Gna.for_run("Muninn", client(one=one), one, output, copies_path, warn)


def test_where_a_runs_copies_are(tmp_path):
    places = [({}, tmp_path / "out" / "web.copies"), ({"folder": tmp_path / "acme", "target": "acme"}, tmp_path / "acme" / "copies"), ({"copies_path": tmp_path / "mine", "folder": tmp_path / "acme"}, tmp_path / "mine")]
    for how, place in places:
        gna = for_run(tmp_path, tmp_path / "out" / "web.json", **how)
        assert gna.copies.folder == place and (place / "index.db").is_file()
        assert gna.used.path == tmp_path / "out" / "web.copies.jsonl.gz" and gna.used.about == {"module": "Muninn", "target": how.get("target")}
        gna.close()


def test_without_a_place_the_copies_last_as_long_as_the_run(tmp_path):
    gna = for_run(tmp_path)
    folder = gna.copies.folder
    assert folder.is_dir() and gna.used.path is None
    gna.close()
    assert not folder.exists()


def test_a_collection_that_cant_be_used_is_known_before_anything_is_sent(tmp_path, monkeypatch):
    (tmp_path / "file").write_text("")
    with pytest.raises(Unusable):
        for_run(tmp_path, copies_path=tmp_path / "file")
    monkeypatch.setattr("Gna.Gna.GnaLock", lambda folder: (_ for _ in ()).throw(PermissionError("read-only")))
    with pytest.raises(Unusable, match="can't be used: read-only"):
        for_run(tmp_path, copies_path=tmp_path / "copies")


def test_copies_expire_only_when_that_is_set(tmp_path):
    with Collection(tmp_path / "copies") as copies:
        copies.keep(a_copy(at=0), b"old")
    gna = for_run(tmp_path, copies_path=tmp_path / "copies")
    assert gna.copies.copy(1) is not None
    gna.close()
    (tmp_path / "no_default_config.json").write_text('{"expire_days": 30}')
    gna = for_run(tmp_path, copies_path=tmp_path / "copies")
    assert gna.copies.copy(1) is None
    gna.close()


# --- what a browser has, and no server ever said ---

def test_a_finished_page_and_unsent_data_are_kept_and_never_handed_out(run):
    one = run()
    one.gna.keep_finished(URL, "https://a.example.com/", 404, b"<p>made", cut=True)
    one.gna.keep_unsent(URL, "POST", {"Content-Type": "application/json", "Cookie": "a=1"}, None, b'{"a": 1}')
    page, unsent = one.gna.copies.copy(1), one.gna.copies.copy(2)
    assert (page.kind, page.url, page.status, page.began, page.headers, page.cut, page.key, page.asked_by, page.fetched_at, page.reason, one.gna.copies.read(page.body)) == (
        "finished page", URL, 404, "https://a.example.com/", {"content-type": "text/html"}, True, None, "Muninn", 1000.0, "finished page", b"<p>made")
    assert (unsent.kind, unsent.url, unsent.method, unsent.status, unsent.sent, unsent.began, unsent.cut, unsent.key, unsent.headers, one.gna.copies.read(unsent.body)) == (
        "not sent", URL, "POST", None, {"content-type": "application/json", "cookie": "a=1"}, None, False, None, {}, b'{"a": 1}')
    assert one.get(URL, max_age=600).page.body == b"<html>" and one.web.urls == [URL] and one.gna.reused == 0
    assert [(line["copy"], line["kind"], line["reused"]) for line in one.list()[1:-1]] == [(1, "finished page", False), (2, "not sent", False), (3, "answer", False)]


def test_what_cant_be_kept_of_those_is_said_too(run, monkeypatch):
    def full(*_):
        raise NotKept("the disk is full")
    one = run()
    monkeypatch.setattr(one.gna.copies, "keep", full)
    one.gna.keep_finished(URL, None, 200, b"x")
    one.gna.keep_unsent(URL, "POST", {}, None, b"x")
    assert len(one.warnings) == 1 and one.gna.used.not_kept == 2
