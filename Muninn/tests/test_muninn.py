import asyncio
from datetime import datetime
import gzip
import json
import os
import signal
import sys
from types import SimpleNamespace
import httpx
import pytest
from Bifrost import BifrostConnection, BifrostNetworkCheck, BifrostPage
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Fulla.FullaCollection import Collection
from Heimdall.HeimdallDecision import Rules
from Muninn import Muninn, MuninnReport
from Muninn import MuninnConfig as config_module
from Muninn.MuninnConfig import MuninnConfig
from Muninn.MuninnResults import Site
from Muninn.tests.test_certificate import made
from common.exit_codes import WrongInput
from tests.separate_process import run_module

ICON = b"\x00\x00\x01\x00icon"


class Web:
    # url -> an answer (httpx.Response, a status, or a function of the request); anything else gives no answer
    def __init__(self):
        self.asked, self.pages = [], {}

    async def __call__(self, request):
        self.asked.append(request)
        answer = self.pages.get(str(request.url))
        answer = answer(request) if callable(answer) else answer
        if asyncio.iscoroutine(answer):
            answer = await answer
        if answer is None:
            raise httpx.ConnectError("refused")
        return httpx.Response(answer) if isinstance(answer, int) else httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    @property
    def urls(self):
        return [str(request.url) for request in self.asked]


@pytest.fixture(autouse=True)
def web(monkeypatch, tmp_path):
    fake = Web()
    monkeypatch.setattr(Muninn, "HTTP_STAND_IN", httpx.MockTransport(fake))
    monkeypatch.setattr(config_module, "MUNINN_CONFIG", tmp_path / "no_default_config.json")
    return fake


def html(title, more="", **headers):
    return httpx.Response(200, headers={"Content-Type": "text/html"} | headers, text=f"<html><head><title>{title}</title>{more}</head></html>")


def names_file(tmp_path, *names, **more):
    path = tmp_path / "resolved.json"
    path.write_text(json.dumps({"format": "resolved", "format_version": 1, "generated_at": "2026-12-25T10:00:00Z", "complete": True,
                                "resolved": [{"name": name, "source": "input", "records": [{"owner": name, "rtype": "A", "value": f"192.0.2.{n}"}]} for n, name in enumerate(names)]} | more))
    return path


def config(tmp_path, **settings):
    return MuninnConfig(**({"scope": ["*.example.com"], "output_path": tmp_path / "out" / "web.json", "http_rate": 100_000, "output": "plain"} | settings))


def written(tmp_path):
    return json.loads((tmp_path / "out" / "web.json").read_text())


def sites(tmp_path):
    return {site["url"]: site for site in written(tmp_path)["sites"]}


# --- a whole run ---

def test_a_run_from_names_to_files(tmp_path, web, capsys):
    web.pages = {"http://www.example.com/": httpx.Response(301, headers={"Location": "https://www.example.com/"}), "https://www.example.com/": html("Home", "<link rel=icon href=/i.ico>", Server="nginx"),
                 "https://www.example.com/i.ico": httpx.Response(200, content=ICON)}
    result = Muninn.run(config(tmp_path), names_file(tmp_path, "www.example.com", "mail.example.com", "www.example.org"))
    data, found = written(tmp_path), sites(tmp_path)
    assert (data["complete"], data["unchecked"], data["input"]["names"], data["input"]["out_of_scope"], data["summary"]["answered"], data["summary"]["silent"]) == (True, 0, 2, 1, 2, 2)
    home = found["https://www.example.com/"]
    assert (home["status"], home["title"], home["favicon"]["url"], home["headers"]["server"], home["size"] > 50) == (200, "Home", "https://www.example.com/i.ico", "nginx", True)
    plain = found["http://www.example.com/"]
    assert (plain["final_url"], plain["title"], plain["page"], plain["favicon"]) == ("https://www.example.com/", "Home", home["page"], home["favicon"])
    assert (found["http://mail.example.com/"]["status"], found["http://mail.example.com/"]["page"]) == (None, None)
    # the page and the icon were each asked for once, though two addresses end there; nothing outside the scope
    assert sorted(web.urls) == sorted(["http://www.example.com/", "https://www.example.com/", "https://www.example.com/i.ico", "http://mail.example.com/", "https://mail.example.com/"])
    # every answer is with Fulla, and the list says which ones are this run's
    with Collection(tmp_path / "out" / "web.copies", create=False) as copies:
        assert b"<title>Home" in copies.read(home["page"])
        assert sorted((copy.url, copy.status, copy.asked_by) for copy in copies.index.find("1")) == sorted((url, status, "Muninn") for url, status in (("http://www.example.com/", 301), ("https://www.example.com/", 200), ("https://www.example.com/i.ico", 200), ("http://mail.example.com/", None), ("https://mail.example.com/", None)))
    used = [json.loads(line) for line in gzip.open(tmp_path / "out" / data["copies_file"], "rt")]
    assert {line["url"]: line["body"] for line in used[1:-1]}["https://www.example.com/"] == home["page"] and (used[0]["module"], used[-1]["used"], used[-1]["complete"]) == ("Muninn", 5, True)
    assert home["fetched_at"].endswith("Z") and home["fetched_at"][:10] == data["generated_at"][:10] and found["http://mail.example.com/"]["fetched_at"] is None
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == ["web.copies", "web.copies.jsonl.gz", "web.json", "web.traffic.jsonl.gz"]
    err = capsys.readouterr().err
    assert "2 names, 1 with a website" in err and "200 https://www.example.com/ Home" in err and "Skipped 1 names outside the scope" in err and f"the pages are in {tmp_path / 'out' / 'web.copies'}" in err
    assert result.complete


def test_the_icon_is_at_its_usual_place_when_the_page_doesnt_say_or_points_elsewhere(tmp_path, web):
    web.pages = {"https://a.example.com/": html("A"), "https://b.example.com/": html("B", "<link rel=icon href=https://cdn.example.org/i.ico>"), "https://c.example.com/": html("C", "<link rel=icon href=/big.png>"),
                 "https://a.example.com/favicon.ico": httpx.Response(200, content=ICON), "https://b.example.com/favicon.ico": 404, "https://c.example.com/big.png": html("Not found")}
    Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com", "b.example.com", "c.example.com"))
    found = sites(tmp_path)
    assert found["https://a.example.com/"]["favicon"]["url"] == "https://a.example.com/favicon.ico" and found["https://b.example.com/"]["favicon"] is None and found["https://c.example.com/"]["favicon"] is None
    assert "https://b.example.com/favicon.ico" in web.urls and not any("example.org" in url for url in web.urls)


@pytest.mark.parametrize("settings, page", [({"favicon": False}, html("A")), ({}, httpx.Response(302, headers={"Location": "https://login.example.org/"}, text="<title>Moved</title>")),
                                            ({}, httpx.Response(403, headers={"cf-mitigated": "challenge"}, text="x"))])
def test_when_there_is_no_icon_to_ask_for(tmp_path, web, settings, page):
    web.pages = {"https://a.example.com/": page}
    Muninn.run(config(tmp_path, ports=[443], **settings), names_file(tmp_path, "a.example.com"))
    assert web.urls == ["https://a.example.com/"]


def test_a_redirect_that_isnt_followed_has_no_page_of_its_own(tmp_path, web, capsys):
    web.pages = {"https://a.example.com/": httpx.Response(302, headers={"Location": "https://login.example.org/"}, text="<title>Moved</title>")}
    Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com"))
    site = sites(tmp_path)["https://a.example.com/"]
    assert (site["title"], site["page"], site["size"], site["redirect"]) == (None, None, 0, "https://login.example.org/")
    assert "302 https://a.example.com/  → https://login.example.org/" in capsys.readouterr().err


def test_a_firewalls_refusal_is_marked_and_who_was_asked_is_in_the_record(tmp_path, web, capsys):
    refusal = httpx.Response(403, headers={"cf-mitigated": "challenge"}, text="no")
    web.pages = {"https://a.example.com/": refusal, "https://b.example.com/": lambda request: html("B") if "Chrome" in request.headers["user-agent"] else refusal, "https://b.example.com/favicon.ico": 404}
    Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com", "b.example.com"))
    found = sites(tmp_path)
    assert (found["https://a.example.com/"]["firewall"], found["https://a.example.com/"]["as_browser"], found["https://a.example.com/"]["status"]) == ("Cloudflare", True, 403)
    assert (found["https://b.example.com/"]["firewall"], found["https://b.example.com/"]["as_browser"], found["https://b.example.com/"]["title"]) == (None, True, "B")
    icon = web.asked[-1]
    assert str(icon.url) == "https://b.example.com/favicon.ico" and (icon.headers["sec-fetch-dest"], icon.headers["referer"]) == ("image", "https://b.example.com/")
    err = capsys.readouterr().err
    assert "refused by Cloudflare" in err and "200 https://b.example.com/ B" in err
    lines = [json.loads(line) for line in gzip.decompress((tmp_path / "out" / "web.traffic.jsonl.gz").read_bytes()).splitlines()]
    assert sorted(line["url"] for line in lines if "Chrome" in line.get("user_agent", "")) == ["https://a.example.com/", "https://b.example.com/", "https://b.example.com/favicon.ico"]


def test_names_on_certificates_are_for_huginn(tmp_path, web, monkeypatch, capsys):
    der = made("www.example.com", ["www.example.com", "intranet.example.com", "*.lab.example.com", "www.example.org"])
    monkeypatch.setattr(BifrostConnection, "tls_of", lambda response: {"certificate": der, "tls_version": "TLSv1.3"} if "www" in str(response.request.url) else {"certificate": b"nonsense"})
    web.pages = {"https://www.example.com/": httpx.Response(302, headers={"Location": "https://a.example.com/"}), "https://a.example.com/": 404}
    Muninn.run(config(tmp_path, ports=[443], favicon=False), names_file(tmp_path, "www.example.com", "a.example.com"))
    assert [(one["name"], one["wildcard"], one["valid_until"]) for one in written(tmp_path)["certificate_names"]] == [
        ("intranet.example.com", False, "2027-01-01"), ("lab.example.com", True, "2027-01-01"), ("www.example.com", False, "2027-01-01")]
    found = sites(tmp_path)
    # the certificate is the one of the address that was asked, not of where it leads
    assert "www.example.org" in found["https://www.example.com/"]["certificate"]["names"] and found["https://www.example.com/"]["tls_version"] == "TLSv1.3"
    assert "can't be read" in found["https://a.example.com/"]["certificate"]["problem"]


def test_a_page_is_read_up_to_the_setting(tmp_path, web):
    web.pages = {"https://a.example.com/": httpx.Response(200, text="<title>A</title>" + "x" * 1000)}
    Muninn.run(config(tmp_path, ports=[443], favicon=False, max_body=100), names_file(tmp_path, "a.example.com"))
    assert (sites(tmp_path)["https://a.example.com/"]["size"], sites(tmp_path)["https://a.example.com/"]["cut"]) == (100, True)


def test_without_keeping_pages_there_is_only_a_note_of_each(tmp_path, web, capsys):
    web.pages = {"https://a.example.com/": html("A")}
    page = Muninn.run(config(tmp_path, ports=[443], favicon=False, keep_pages=False), names_file(tmp_path, "a.example.com")).sites[0].page
    with Collection(tmp_path / "out" / "web.copies", create=False) as copies:
        assert page is not None and copies.copy(1).body == page and not copies.copy(1).whole and copies.read(page) is None
    assert "the pages are in" not in capsys.readouterr().err


def test_a_run_without_files_leaves_none(tmp_path, web):
    web.pages = {"https://a.example.com/": html("A")}
    result = Muninn.run(config(tmp_path, ports=[443], favicon=False, output_path=None), names_file(tmp_path, "a.example.com"))
    assert result.sites[0].page is not None and result.copies_file is None and not (tmp_path / "out").exists()


def test_the_copies_are_with_the_target_or_where_i_say(tmp_path, web):
    web.pages = {"https://a.example.com/": html("A")}
    (tmp_path / "acme").mkdir()
    rules = Rules(["*.example.com"], target="acme", folder=tmp_path / "acme")
    Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com"), rules)
    Muninn.run(config(tmp_path, ports=[443], copies_path=tmp_path / "mine"), names_file(tmp_path, "a.example.com"), rules)
    assert (tmp_path / "acme" / "copies" / "index.db").is_file() and (tmp_path / "mine" / "index.db").is_file() and not (tmp_path / "out" / "web.copies").exists()


def test_copies_that_cant_be_opened_stop_the_run_before_anything_is_sent(tmp_path, web):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "index.db").write_text("something else, and longer than the header of a database would be. " * 3)
    with pytest.raises(WrongInput, match="can't be used"):
        Muninn.run(config(tmp_path, copies_path=tmp_path / "mine"), names_file(tmp_path, "a.example.com"))
    assert web.asked == [] and not (tmp_path / "out" / "web.json").exists()


def test_a_server_that_asked_another_module_for_rest_is_left_alone(tmp_path, web):
    web.pages = {"https://b.example.com/": html("B")}
    rules = Rules(["*.example.com"], target="acme", folder=tmp_path / "acme")
    Knowledge(tmp_path / "acme" / "limits", ModgudConfig()).refused(["192.0.2.0"], 0, 900)       # a's address, and longer than is waited for
    result = Muninn.run(config(tmp_path, ports=[443], favicon=False), names_file(tmp_path, "a.example.com", "b.example.com"), rules)
    assert web.urls == ["https://b.example.com/"] and (result.unchecked, result.complete) == (1, True)


def aged(tmp_path, seconds):
    # as if the copies were made so much earlier
    with Collection(tmp_path / "out" / "web.copies") as copies:
        copies.index.ask("UPDATE copies SET fetched_at = fetched_at - ?", seconds)


@pytest.mark.parametrize("minutes, age, asked", [(10, 0, 1), (10, 590, 1), (10, 610, 2), (0.5, 20, 1), (0.5, 40, 2), (0, 0, 2)])
def test_an_answer_of_at_most_so_many_minutes_old_is_used(tmp_path, web, minutes, age, asked):
    web.pages = {"https://a.example.com/": html("A", Server="nginx")}
    Muninn.run(config(tmp_path, ports=[443], favicon=False), names_file(tmp_path, "a.example.com"))
    before = written(tmp_path)["sites"]
    aged(tmp_path, age)
    Muninn.run(config(tmp_path, ports=[443], favicon=False, copy_minutes=minutes), names_file(tmp_path, "a.example.com"))
    after = written(tmp_path)["sites"]
    assert len(web.asked) == asked and [{**site, "fetched_at": None} for site in after] == [{**site, "fetched_at": None} for site in before]
    # the site says when its answer really came in
    if asked == 1:
        was, now = (datetime.fromisoformat(one[0]["fetched_at"]) for one in (before, after))
        assert abs((was - now).total_seconds() - age) < 0.01
    used = [json.loads(line) for line in gzip.open(tmp_path / "out" / written(tmp_path)["copies_file"], "rt")]
    assert [line["reused"] for line in used[1:-1]] == [asked == 1]


def test_what_came_from_a_copy_is_shown(tmp_path, web, monkeypatch, capsys):
    web.pages = {"https://a.example.com/": html("A")}
    for _ in range(2):
        Muninn.run(config(tmp_path, ports=[443], favicon=False), names_file(tmp_path, "a.example.com"))
    monkeypatch.setattr(Muninn, "Instructions", lambda *a, **k: None)
    capsys.readouterr()
    Muninn.run(config(tmp_path, ports=[443], favicon=False, output="events"), names_file(tmp_path, "a.example.com"))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    sent = next(line for line in lines if line["event"] == "phase_end")["panels"]["sent"]
    assert (sent["requests"], sent["not sent, from a copy"]) == ("0", "1")
    run = next(section for line in lines if line["event"] == "report" for section in line["sections"] if section["title"] == "Run")
    assert ["answers from a copy", "1"] in [list(row) for row in run["rows"]]


def test_a_target_that_went_silent_after_the_copies_were_made_is_noticed(tmp_path, web, capsys):
    # Charon got two pages, and then the target stopped answering: without this it looked like a whole run in which every other website is gone
    web.pages = {f"https://{name}.example.com/": html(name) for name in "ab"}
    Muninn.run(config(tmp_path, ports=[443], favicon=False), names_file(tmp_path, "a.example.com", "b.example.com"))
    web.pages = {}
    result = Muninn.run(config(tmp_path, ports=[443], favicon=False, http_concurrency=1, stall_after=3), names_file(tmp_path, "a.example.com", *(f"n{n}.example.com" for n in range(9)), "b.example.com"))
    assert result.stop_reason == "stalled" and sorted(sites(tmp_path)) == ["https://a.example.com/", "https://b.example.com/"] and written(tmp_path)["unchecked"] == 9
    assert web.urls[-1] in ("https://a.example.com/", "https://b.example.com/")


def test_the_silent_end_is_left_out_wherever_a_site_from_a_copy_stands():
    # one that was finished among the silent ones says nothing about them
    visit = Muninn.Visit.__new__(Muninn.Visit)
    visit.sites = [Site("a", "https://a/", status=200), Site("b", "https://b/"), Site("c", "https://c/"), Site("d", "https://d/", status=302), Site("e", "https://e/")]
    visit.asker = SimpleNamespace(unheard={"https://c/", "https://e/", "https://a/"})
    visit.without_the_silent_end()
    assert [site.name for site in visit.sites] == ["a", "b", "d"]


def test_a_silent_site_before_the_last_answer_stays(tmp_path, web):
    web.pages = {"https://a.example.com/": html("A"), "https://b.example.com/": html("B")}
    gone = []
    real = dict(web.pages)
    web.pages = {url: (lambda request, url=url: None if len(gone) > 1 else gone.append(url) or real[url]) for url in real}
    result = Muninn.run(config(tmp_path, ports=[443], favicon=False, http_concurrency=1, stall_after=3), names_file(tmp_path, "a.example.com", "n0.example.com", "b.example.com", *(f"n{n}.example.com" for n in range(1, 9))))
    assert result.stop_reason == "stalled" and sorted(sites(tmp_path)) == ["https://a.example.com/", "https://b.example.com/", "https://n0.example.com/"]


def test_where_a_visit_began_is_kept_with_what_it_led_to(tmp_path, web):
    web.pages = {"https://a.example.com/": httpx.Response(302, headers={"Location": "/home"}), "https://a.example.com/home": html("A", "<link rel=icon href=/i.ico>"), "https://a.example.com/i.ico": httpx.Response(200, content=ICON)}
    Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com"))
    with Collection(tmp_path / "out" / "web.copies", create=False) as copies:
        assert {copy.url: copy.began for copy in copies.index.find("1")} == {"https://a.example.com/": None, "https://a.example.com/home": "https://a.example.com/", "https://a.example.com/i.ico": "https://a.example.com/"}


def test_what_there_is_to_know_about_the_input_is_said(tmp_path, web, capsys):
    result = Muninn.run(config(tmp_path, scope=["example.com"]), names_file(tmp_path, "a.example.com", complete=False, from_store=True))
    err = capsys.readouterr().err
    assert "what the store last knew" in err and "was stopped" in err and "below example.com, which covers only itself" in err
    assert web.asked == [] and result.complete and written(tmp_path)["sites"] == []


def test_a_long_list_is_cut_in_the_report_and_not_in_the_file(tmp_path, web, capsys, monkeypatch):
    monkeypatch.setattr(MuninnReport, "SHOWN", 2)
    names = [f"n{n}.example.com" for n in range(5)]
    web.pages = {f"https://{name}/": 404 for name in names}
    for verbose, more in ((0, True), (1, False)):
        Muninn.run(config(tmp_path, ports=[443], favicon=False, verbose=verbose), names_file(tmp_path, *names))
        assert ("and 3 more" in capsys.readouterr().err) is more and len(written(tmp_path)["sites"]) == 5


# --- ends that aren't the end ---

def test_a_target_that_stops_answering(tmp_path, web, capsys):
    answers = [200]
    web.pages = {"https://a.example.com/": lambda request: answers.pop() if answers else None}
    result = Muninn.run(config(tmp_path, ports=[443], favicon=False, http_concurrency=1, stall_after=3), names_file(tmp_path, "a.example.com", *(f"n{n}.example.com" for n in range(20))))
    data = written(tmp_path)
    assert (result.stop_reason, data["complete"], data["unchecked"]) == ("stalled", False, 21 - len(data["sites"])) and data["unchecked"] >= 17
    assert "stalled: 3 requests in a row got no answer, and neither did https://a.example.com/" in capsys.readouterr().err


def test_a_server_that_keeps_saying_no_doesnt_end_the_run(tmp_path, web, capsys):
    path = names_file(tmp_path, "a.example.com", "b.example.com")
    path.write_text(path.read_text().replace("192.0.2.1", "192.0.2.0"))
    web.pages = {"https://a.example.com/": 429, "https://b.example.com/": 200}
    result = Muninn.run(config(tmp_path, ports=[443], favicon=False, max_pauses=0, per_address=1), path)
    assert (result.complete, result.unchecked, len(result.sites)) == (True, 1, 1) and "1 not asked: their server kept answering" in capsys.readouterr().err


def hang(then):
    async def answer(request):
        then()
        await asyncio.sleep(30)
    return answer


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_a_stop_keeps_what_was_found(tmp_path, web, capsys, sig):
    # a's page is there and its icon is still on its way; b's page never comes
    web.pages = {"https://a.example.com/": html("A"), "https://a.example.com/favicon.ico": hang(lambda: None), "https://b.example.com/": hang(lambda: asyncio.get_running_loop().call_later(0.2, os.kill, os.getpid(), sig))}
    before = signal.getsignal(sig)
    result = Muninn.run(config(tmp_path, ports=[443], silent=True), names_file(tmp_path, "a.example.com", "b.example.com"))
    assert signal.getsignal(sig) is before and (result.stop_reason, [site.title for site in result.sites], result.unchecked) == ("interrupted", ["A"], 1)
    assert [json.loads(line).get("url") for line in gzip.open(tmp_path / "out" / written(tmp_path)["copies_file"], "rt")][1:-1] == ["https://a.example.com/"] and capsys.readouterr().err == "interrupted: stopped with 1 not asked; saving what was found\n"


def test_what_is_on_its_way_is_let_go_before_the_connections_close(tmp_path, web, monkeypatch):
    web.pages = {"https://a.example.com/": hang(lambda: asyncio.get_running_loop().call_later(0.1, os.kill, os.getpid(), signal.SIGINT))}
    order, stop, close = [], Muninn.Gna.stop, Muninn.HttpClient.__aexit__

    async def stopped(self):
        await stop(self)
        order.append(("stopped", len(self._asking)))

    async def closed(self, *exc):
        order.append("closed")
        await close(self, *exc)
    monkeypatch.setattr(Muninn.Gna, "stop", stopped)
    monkeypatch.setattr(Muninn.HttpClient, "__aexit__", closed)
    Muninn.run(config(tmp_path, ports=[443], silent=True), names_file(tmp_path, "a.example.com"))
    assert order == [("stopped", 0), "closed"]


def test_an_icon_that_is_never_asked_for_costs_nothing(tmp_path, web):
    # b is on the same server, which has enough of us before it is the icon's turn
    web.pages = {"https://a.example.com/": html("A"), "https://b.example.com/": 429}
    same = [{"name": name, "source": "input", "records": [{"owner": name, "rtype": "A", "value": "192.0.2.1"}]} for name in ("a.example.com", "b.example.com")]
    result = Muninn.run(config(tmp_path, ports=[443], per_address=1, max_pauses=0), names_file(tmp_path, resolved=same))
    assert result.complete and web.urls == ["https://a.example.com/", "https://b.example.com/"] and sites(tmp_path)["https://a.example.com/"]["favicon"] is None


def tampered(monkeypatch):
    async def fetch(gate, url, resolvers):
        return BifrostPage.Page(url, status=200, body=b"log in")
    monkeypatch.setattr(BifrostNetworkCheck, "fetch", fetch)


def test_behind_a_login_page_nothing_is_asked(tmp_path, web, monkeypatch):
    tampered(monkeypatch)
    with pytest.raises(BifrostNetworkCheck.NetworkUnusable, match="log in to the network first"):
        Muninn.run(config(tmp_path), names_file(tmp_path, "a.example.com"))
    assert web.asked == [] and [path.name for path in (tmp_path / "out").iterdir()] == ["web.copies"]       # opened before anything is sent, and empty
    assert Muninn.run(config(tmp_path, network_check=False), names_file(tmp_path, "a.example.com")).complete


def test_a_wrong_file_stops_it_before_it_starts(tmp_path, web):
    (tmp_path / "x.json").write_text("[]")
    with pytest.raises(WrongInput):
        Muninn.run(config(tmp_path), tmp_path / "x.json")


# --- the command ---

def main(monkeypatch, tmp_path, *argv):
    monkeypatch.setattr(sys, "argv", ["muninn", *argv, "--output-path", str(tmp_path / "out" / "web.json"), "--http-rate", "100000", "--output", "plain", "--ports", "443", "--no-favicon", "--copy-minutes", "0"])
    with pytest.raises(SystemExit) as ended:
        Muninn.main()
    return ended.value.code


def test_what_the_exit_codes_say(tmp_path, monkeypatch, web, capsys):
    names, scope = str(names_file(tmp_path, "a.example.com", *(f"n{n}.example.com" for n in range(9)))), ("--scope", "*.example.com")
    web.pages = {"https://a.example.com/": 200}
    assert main(monkeypatch, tmp_path, names, *scope) == 0
    assert main(monkeypatch, tmp_path, names) == 2 and "scope is required" in capsys.readouterr().err
    assert main(monkeypatch, tmp_path, str(tmp_path / "nope.json"), *scope) == 2 and "nope.json doesn't exist" in capsys.readouterr().err
    (tmp_path / "x.json").write_text("[]")
    assert main(monkeypatch, tmp_path, str(tmp_path / "x.json"), *scope) == 2 and "muninn: error:" in capsys.readouterr().err
    answers = [200]
    web.pages = {"https://a.example.com/": lambda request: answers.pop() if answers else None}
    assert main(monkeypatch, tmp_path, names, *scope, "--stall-after", "2", "--http-concurrency", "1") == 3
    web.pages = {"https://a.example.com/": hang(lambda: os.kill(os.getpid(), signal.SIGINT))}
    assert main(monkeypatch, tmp_path, names, *scope) == 130
    tampered(monkeypatch)
    assert main(monkeypatch, tmp_path, names, *scope) == 4 and "muninn: error: this network can't be used" in capsys.readouterr().err


def test_the_programs_headers_go_along_and_the_target_is_in_the_record(tmp_path, monkeypatch, web):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text('rules_checked = 2026-12-22\n[scope]\ninclude = ["*.example.com"]\n[rules]\nallowed = ["dns", "http"]\nheaders = ["X-Bug-Bounty: me"]\n[rules.rate_limits]\nhttp = 100000\ndns = 1000\n')
    web.pages = {"https://a.example.com/": 200}
    assert main(monkeypatch, tmp_path, str(names_file(tmp_path, "a.example.com")), "--target", str(tmp_path / "acme" / "target.toml")) == 0
    assert web.asked[0].headers["x-bug-bounty"] == "me"
    assert json.loads(gzip.decompress((tmp_path / "out" / "web.traffic.jsonl.gz").read_bytes()).splitlines()[0])["target"] == "acme"


def test_the_real_command_speaks_events_and_stops_when_left_alone(tmp_path):
    # a separate process whose stdin is closed at once: whatever ran it is gone. It can't send anything (run_module)
    completed = run_module("Muninn", str(names_file(tmp_path, "a.example.com")), "--scope", "*.example.com", "--output", "events", "--output-path", str(tmp_path / "w.json"), cwd=tmp_path)
    lines = [json.loads(line) for line in completed.stdout.splitlines()]
    assert lines[0]["format"] == "events" and completed.stderr == ""
    assert completed.returncode == 130 and json.loads((tmp_path / "w.json").read_text())["stop_reason"] == "interrupted"


def test_what_the_dashboard_gets(tmp_path, web, monkeypatch, capsys):
    monkeypatch.setattr(Muninn, "Instructions", lambda *a, **k: None)
    web.pages = {"https://a.example.com/": html("A"), "https://b.example.com/": 404}
    Muninn.run(config(tmp_path, ports=[443], favicon=False, output="events", verbose=2), names_file(tmp_path, "a.example.com", "b.example.com", "c.example.com"))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert next(line["text"] for line in lines if line["event"] == "title") == "Muninn · *.example.com · 3 names on 3 servers · ports 443"
    end = next(line for line in lines if line["event"] == "phase_end")
    assert (end["phase"], end["done"], end["total"]) == ("asking", 3, 3)
    assert end["panels"]["answers"] == {"2xx": "1", "3xx": "0", "4xx": "1", "5xx": "0", "silent": "1"} and (end["panels"]["sent"]["requests"], end["panels"]["sent"]["at most"]) == ("4", "100,000")        # one to see whether the target is still there
    assert end["panels"]["seen"] == {"different pages": "1", "a firewall's refusal": "0"}
    assert {line["text"] for line in lines if line["event"] == "happened"} >= {"https://a.example.com/: 200 (A)", "https://b.example.com/: 404"}


def test_a_remark_about_a_server_is_an_event_of_its_own_kind(tmp_path, web, monkeypatch, capsys):
    # Skuld shows those with -v, and what is said about every site only with -vv
    monkeypatch.setattr(Muninn, "Instructions", lambda *a, **k: None)
    web.pages = {"https://a.example.com/": 429}
    Muninn.run(config(tmp_path, ports=[443], favicon=False, output="events", pause=0.01, max_pauses=1), names_file(tmp_path, "a.example.com"))
    happened = [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"happened"' in line]
    assert {(line["kind"], "too many requests" in line["text"]) for line in happened} == {("server", True), ("server", False), ("site", False)}         # the second: how long it waits


def test_one_odd_site_never_costs_the_others(tmp_path, web):
    # each of these ended the run with nothing written (the logic review of 2026-12-25)
    ordinary = httpx.Response(200, text="<title>Fine</title>")
    web.pages = {"https://a.example.com/": httpx.Response(200, headers=[(b"Set-Cookie", "city=Orl\u00e9ans".encode())], text="x"), "https://a.example.com/favicon.ico": 404,
                 "https://b.example.com/": httpx.Response(200, headers={"Content-Type": "text/html; charset=hex"}, text="x"),
                 "https://c.example.com/": httpx.Response(302, headers={"Location": "https://xn--a.example.com/"}), "https://xn--ls8h.example.com/": 200,
                 "https://d.example.com/": httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-7"}, content=b"<link rel=icon href='/+2AA-'>"), "https://z.example.com/": ordinary}
    names = ["a.example.com", "b.example.com", "c.example.com", "d.example.com", "xn--ls8h.example.com", "z.example.com"]
    result = Muninn.run(config(tmp_path, ports=[443], silent=True), names_file(tmp_path, *names))
    assert result.complete and len(written(tmp_path)["sites"]) == 6 and sites(tmp_path)["https://z.example.com/"]["title"] == "Fine"


def test_a_page_that_muninn_itself_cant_read_costs_only_that(tmp_path, web, monkeypatch, capsys):
    # a mistake nobody knows yet: loud, and the other sites go on
    real = Muninn.MuninnPage.read
    monkeypatch.setattr(Muninn.MuninnPage, "read", lambda body, *more: (_ for _ in ()).throw(RecursionError("odd")) if b"Odd" in body else real(body, *more))
    web.pages = {"https://a.example.com/": html("Odd"), "https://b.example.com/": html("Fine")}
    Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com", "b.example.com"))
    found = sites(tmp_path)
    assert (found["https://a.example.com/"]["status"], found["https://a.example.com/"]["title"], found["https://b.example.com/"]["title"]) == (200, None, "Fine")
    assert "https://a.example.com/: what it sent couldn't be read, a mistake in Muninn (RecursionError: odd)" in capsys.readouterr().err


def test_a_test_that_reaches_for_the_network_stays_loud(tmp_path, web, monkeypatch):
    monkeypatch.setattr(Muninn.MuninnPage, "read", lambda *all: (_ for _ in ()).throw(AssertionError("the network")))
    web.pages = {"https://a.example.com/": html("A")}
    with pytest.raises(AssertionError, match="the network"):
        Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com"))


def test_the_silent_end_of_a_stalled_run_isnt_in_the_results(tmp_path, web):
    # those sites weren't really asked: "no answer" made them gone
    answers = [html("Home"), None]
    web.pages = {"https://a.example.com/": lambda request: answers.pop(0) if len(answers) > 1 else answers[0]}
    result = Muninn.run(config(tmp_path, ports=[443], stall_after=3, http_concurrency=1, favicon=False), names_file(tmp_path, "a.example.com", *(f"n{n}.example.com" for n in range(9))))
    assert result.stop_reason == "stalled" and list(sites(tmp_path)) == ["https://a.example.com/"] and written(tmp_path)["unchecked"] == 9


def test_pages_dont_stay_in_memory_and_every_site_that_ends_there_has_what_was_on_it(tmp_path, web, monkeypatch):
    kept = []
    real = Muninn.Visit._read

    def reading(self, page):
        facts = real(self, page)
        kept.append((page, len(page.body)))
        return facts
    monkeypatch.setattr(Muninn.Visit, "_read", reading)
    web.pages = {"http://www.example.com/": httpx.Response(301, headers={"Location": "https://www.example.com/"}), "https://www.example.com/": html("Home")}
    Muninn.run(config(tmp_path, favicon=False), names_file(tmp_path, "www.example.com"))
    found = sites(tmp_path)
    assert [size for _, size in kept] == [0, 0] and kept[0][0] is kept[1][0]
    assert [(found[url]["title"], found[url]["size"] > 0, found[url]["page"]) for url in web.pages] == [("Home", True, found["https://www.example.com/"]["page"])] * 2


def test_the_old_results_and_pages_stay_together_when_a_run_crashes(tmp_path, web, monkeypatch):
    web.pages = {"https://a.example.com/": html("Old")}
    Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com"))
    old = (tmp_path / "out" / "web.copies.jsonl.gz").read_bytes()
    web.pages = {"https://a.example.com/": html("New")}
    monkeypatch.setattr(Muninn.Asker, "ask_all", lambda self, real=Muninn.Asker.ask_all: crash_after(real(self)))

    async def crash_after(work):
        await work
        raise MemoryError
    with pytest.raises(MemoryError):
        Muninn.run(config(tmp_path, ports=[443]), names_file(tmp_path, "a.example.com"))
    assert (tmp_path / "out" / "web.copies.jsonl.gz").read_bytes() == old and not (tmp_path / "out" / "web.copies.jsonl.gz.new").exists()


# --- a part of a website ---

def test_a_run_over_a_part_of_a_website(tmp_path, web, capsys):
    start = "https://shop.example.com/app"
    web.pages = {start: httpx.Response(302, headers={"Location": "/login"}), "https://shop.example.com/login": html("Log in", "<link rel=icon href=/static/i.ico>"),
                 "https://shop.example.com/static/i.ico": httpx.Response(200, content=ICON), "https://www.example.com/": html("Home")}
    Muninn.run(config(tmp_path, ports=[443], path_scope=["shop.example.com/app", "star.example.com/*/x"], path_exclude=["www.example.com/favicon.ico"]),
               names_file(tmp_path, "shop.example.com", "www.example.com", "star.example.com"))
    data, found = written(tmp_path), sites(tmp_path)
    assert set(found) == {start, "https://www.example.com/"} and found[start]["title"] == "Log in" and found[start]["final_url"] == "https://shop.example.com/login"
    assert found[start]["favicon"]["url"] == "https://shop.example.com/static/i.ico"        # an icon is part of the visit
    assert (data["input"]["names"], data["input"]["out_of_scope"], data["complete"]) == (2, 1, True)
    assert "https://www.example.com/favicon.ico" not in web.urls and "https://shop.example.com/" not in web.urls
    # and so is the usual one, when the page says nothing about it
    web.pages["https://shop.example.com/login"] = html("Log in")
    Muninn.run(config(tmp_path, ports=[443], copy_minutes=0, path_scope=["shop.example.com/app"]), names_file(tmp_path, "shop.example.com"))
    assert "https://shop.example.com/favicon.ico" in web.urls
    data = written(tmp_path)
    said = capsys.readouterr().err
    assert "Skipped 1 names without an address to begin at in the path scope: star.example.com" in said and "warning" not in said
    assert (data["input"]["names"], data["input"]["out_of_scope"], data["complete"]) == (1, 0, True)
