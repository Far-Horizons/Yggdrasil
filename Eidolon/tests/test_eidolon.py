import asyncio
import contextlib
import gzip
import json
import os
import pathlib
import shutil
import signal
import httpx
import pytest
from Bifrost import BifrostNetworkCheck, BifrostPage
from Bifrost.BifrostParts import Wanted
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Eidolon import Eidolon
from Eidolon import EidolonConfig as config_module
from Eidolon.EidolonConfig import EidolonConfig
from Eidolon.EidolonModel import NoModel
from Eidolon.tests.helpers import model, png
from Fulla.FullaCollection import Collection
from Heimdall.HeimdallDecision import Rules
from Viracocha import ViracochaConfig as browser_module
from Viracocha.ViracochaBox import NoBrowser
from Viracocha.ViracochaPage import Visit
from common.exit_codes import WrongInput
from tests.separate_process import run_module

A, B, C = (f"https://{name}.example.com/" for name in "abc")


class Web:
    # url -> a status, a Response, an exception, or a function of the request; anything else is 200
    def __init__(self):
        self.asked, self.pages = [], {}

    async def __call__(self, request):
        self.asked.append(request)
        answer = self.pages.get(str(request.url), 200)
        answer = answer(request) if callable(answer) else answer
        if asyncio.iscoroutine(answer):
            answer = await answer
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer) if isinstance(answer, int) else httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    @property
    def urls(self):
        return [str(request.url) for request in self.asked]


class Browser:
    """A stand-in for Viracocha's: every page is one file, and what `loads` says. colours: address -> what its picture shows."""
    colours, loads, made, broken = {}, {}, [], None

    def __init__(self, config, as_browser, own_agent):
        self.started = 0
        Browser.made.append((config, as_browser, own_agent))

    async def __aenter__(self):
        if Browser.broken is not None:
            raise Browser.broken
        self.started = 1
        return self

    async def __aexit__(self, *exc):
        pass

    @contextlib.asynccontextmanager
    async def page(self, files, width, height, account=None):
        yield Page(files)


class Page:
    def __init__(self, files):
        self.files, self.visit = files, Visit("")

    async def go(self, url, most, settle):
        self.visit = visit = Visit(url)
        answer = await self.files.answer(Wanted(url, "document", main=True))
        for wanted in Browser.loads.get(url, []):
            await self.files.answer(wanted)
        visit.status, visit.finished = (answer.status, True) if answer is not None else (None, False)
        visit.error = None if answer is not None else self.files.missing[-1].why
        return visit

    async def picture(self):
        return png(Browser.colours.get(self.visit.url, "white"))

    async def html(self):
        return self.visit.url, f"<p>{self.visit.url}"


@pytest.fixture(autouse=True)
def web(monkeypatch, tmp_path):
    fake = Web()
    Browser.colours, Browser.loads, Browser.made, Browser.broken = {}, {}, [], None
    monkeypatch.setattr(Eidolon, "HTTP_STAND_IN", httpx.MockTransport(fake))
    monkeypatch.setattr(Eidolon, "BROWSER_STAND_IN", Browser)
    monkeypatch.setattr(Eidolon.Fingerprints, "load", lambda path, threads: model())
    monkeypatch.setattr(config_module, "EIDOLON_CONFIG", tmp_path / "no_default_config.json")
    monkeypatch.setattr(browser_module, "VIRACOCHA_CONFIG", tmp_path / "no_browser_config.json")
    return fake


def site(url, status=200, **more):
    return {"name": url.split("/")[2], "url": url, "status": status, "final_url": url, "redirect": None, "title": None, "firewall": None, "address": None} | more


def web_file(tmp_path, *sites, **more):
    path = tmp_path / "web.json"
    path.write_text(json.dumps({"format": "web", "format_version": 1, "generated_at": "2026-12-26T10:00:00Z", "complete": True, "sites": [site(one) if isinstance(one, str) else one for one in sites]} | more))
    return path


def config(tmp_path, folder="out", **settings):
    return EidolonConfig(**({"scope": ["*.example.com"], "output_path": tmp_path / folder / "looks.json", "http_rate": 100_000, "output": "plain", "pages_at_once": 1} | settings))


def written(tmp_path, folder="out"):
    return json.loads((tmp_path / folder / "looks.json").read_text())


def looks(tmp_path, folder="out"):
    return {one["url"]: one for one in written(tmp_path, folder)["sites"]}


# --- a whole run ---

def test_a_run_from_places_to_pictures(tmp_path, web, capsys):
    Browser.colours = {B: "black"}
    Browser.loads = {A: [Wanted(A + "api", "call", "POST"), Wanted("https://cdn.provider.org/a.js", "script")]}
    result = Eidolon.run(config(tmp_path), web_file(tmp_path, site("http://a.example.com/", final_url=A, title="Home"), A, B, site(C, 404), site("https://other.example.org/"), site("https://d.example.com/", None)))
    data, found = written(tmp_path), looks(tmp_path)
    assert result.complete and (data["format"], data["complete"], data["unchecked"], data["model"], data["same_look"], data["pictures_folder"]) == ("looks", True, 0, "a-model c179f8f7f592", 0.055, "looks.pictures")
    assert data["input"]["out_of_scope"] == 1 and data["input"]["without_page"] == 1 and data["summary"] == {"places": 3, "visited": 3, "pictures": 3, "incomplete": 1, "without_page": 0}
    assert set(found) == {A, B, C} and found[A]["marks"] == ["wants to send data"] and found[A]["looked_at"] == found[A]["taken_at"] and found[A]["fingerprint"] != found[B]["fingerprint"]
    # what looks the same to the byte is one file
    folder = tmp_path / "out" / "looks.pictures"
    assert found[A]["picture"] == found[C]["picture"] != found[B]["picture"] and {path.name for path in folder.iterdir()} == {found[A]["picture"], found[B]["picture"]}
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == ["looks.copies", "looks.copies.jsonl.gz", "looks.html", "looks.json", "looks.pictures", "looks.traffic.jsonl.gz"]
    used = [json.loads(line) for line in gzip.open(tmp_path / "out" / data["copies_file"], "rt")]
    assert used[0]["module"] == "Eidolon" and sorted(line["url"] for line in used[1:-1] if line["kind"] == "answer") == [A, B, C, "https://cdn.provider.org/a.js"] and used[-1]["complete"]
    # and what only the browser had: each page as its scripts made it, and what one wanted to send
    assert sorted((line["kind"], line["url"]) for line in used[1:-1] if line["kind"] != "answer") == [*(("finished page", url) for url in (A, B, C)), ("not sent", A + "api")]
    assert "2 that look alike" in (tmp_path / "out" / "looks.html").read_text()
    err = capsys.readouterr().err
    assert "3 websites, 3 with a picture" in err and "200 https://a.example.com/ Home wants to send data" in err and "open" in err and "looks.html in a browser" in err and "Skipped 1 places outside the scope" in err
    # everything that was sent is in the record, and for which page
    lines = [json.loads(line) for line in gzip.decompress((tmp_path / "out" / "looks.traffic.jsonl.gz").read_bytes()).splitlines()]
    assert lines[0]["module"] == "Eidolon" and {(line["url"], line["reason"], line.get("because_of")) for line in lines if "url" in line} == {
        (A, "in scope", None), (B, "in scope", None), (C, "in scope", None), ("https://cdn.provider.org/a.js", "part of a page", "a.example.com")}
    assert not any("other.example.org" in url for url in web.urls)


def test_the_next_run_only_visits_what_changed_and_has_everything(tmp_path, web, capsys):
    Browser.colours = {A: "red", B: "green"}
    Eidolon.run(config(tmp_path, "one"), web_file(tmp_path, A, B, site("https://gone.example.com/")))
    first = looks(tmp_path, "one")
    web.asked.clear()
    Browser.made.clear()
    Browser.colours[B] = "blue"
    result = Eidolon.run(config(tmp_path, "two"), web_file(tmp_path, A, site(B, title="New"), C), previous_path=tmp_path / "one" / "looks.json")
    second = looks(tmp_path, "two")
    assert web.urls == [B, C] and set(second) == {A, B, C} and result.complete and len(Browser.made) == 1
    assert (second[A]["visited"], second[A]["picture"], second[A]["taken_at"], second[A]["fingerprint"]) == (False, first[A]["picture"], first[A]["taken_at"], first[A]["fingerprint"]) and second[A]["skipped"].startswith("nothing changed since")
    assert second[B]["picture"] != first[B]["picture"] and {path.name for path in (tmp_path / "two" / "looks.pictures").iterdir()} == {one["picture"] for one in second.values()}
    assert "nothing changed: 1" in capsys.readouterr().err
    # nothing at all is due: no browser is started and nothing is sent
    web.asked.clear()
    Browser.made.clear()
    Browser.broken = NoBrowser("isn't needed")
    assert Eidolon.run(config(tmp_path, "three"), web_file(tmp_path, A, site(B, title="New"), C), previous_path=tmp_path / "two" / "looks.json").complete
    assert web.urls == [] and Browser.made == [] and set(looks(tmp_path, "three")) == {A, B, C} and len(list((tmp_path / "three" / "looks.pictures").iterdir())) == 3


def test_a_run_over_its_own_results_leaves_only_what_is_still_named(tmp_path, web):
    Browser.colours = {A: "red", B: "green"}
    for sites in ((A, B), (A,)):
        Eidolon.run(config(tmp_path), web_file(tmp_path, *sites), previous_path=tmp_path / "out" / "looks.json" if (tmp_path / "out").exists() else None)
    assert [path.name for path in (tmp_path / "out" / "looks.pictures").iterdir()] == [looks(tmp_path)[A]["picture"]]


def test_a_place_that_gives_no_page_any_more(tmp_path, web):
    Eidolon.run(config(tmp_path, "one"), web_file(tmp_path, A))
    web.pages = {A: httpx.ConnectError("refused")}
    Eidolon.run(config(tmp_path, "two"), web_file(tmp_path, site(A, title="New")), previous_path=tmp_path / "one" / "looks.json")
    (look,) = looks(tmp_path, "two").values()
    assert (look["status"], look["picture"], look["error"], look["visited"]) == (None, None, "failed", True) and look["looked_at"] and written(tmp_path, "two")["pictures_folder"] is None


def test_without_the_model_there_are_pictures_and_a_warning(tmp_path, web, monkeypatch, capsys):
    def none(path, threads):
        raise NoModel("there is no model: `eidolon update` downloads it, once")
    monkeypatch.setattr(Eidolon.Fingerprints, "load", none)
    assert Eidolon.run(config(tmp_path), web_file(tmp_path, A)).complete
    err = capsys.readouterr().err
    assert written(tmp_path)["model"] is None and looks(tmp_path)[A]["picture"] and "pictures can't be compared: there is no model" in err and "groups that look alike: not compared" in err


def test_without_a_file_nothing_is_written(tmp_path, web, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = sorted(tmp_path.iterdir()) + [web_file(tmp_path, A)]
    assert Eidolon.run(config(tmp_path, output_path=None), web_file(tmp_path, A)).looks[0].picture and sorted(tmp_path.iterdir()) == before


# --- how a run ends ---

def test_a_target_that_stops_answering(tmp_path, web, capsys):
    names = [f"https://n{n}.example.com/" for n in range(6)]
    Eidolon.run(config(tmp_path, "one"), web_file(tmp_path, *names))
    web.pages = dict.fromkeys(names[1:], httpx.ConnectError("refused"))
    changed = [site(name, title="New") for name in names]
    result = Eidolon.run(config(tmp_path, "two", stall_after=3), web_file(tmp_path, *changed), previous_path=tmp_path / "one" / "looks.json")
    found = looks(tmp_path, "two")
    # the silent ones weren't really looked at: what was known about them goes along
    assert result.stop_reason == "stalled" and result.unchecked == 5 and set(found) == set(names) and [found[name]["visited"] for name in names] == [True] + [False] * 5
    assert found[names[3]]["picture"] and found[names[3]]["skipped"] == "the run ended before it was visited" and found[names[3]]["seen"]["title"] is None and "stalled: 3 websites in a row" in capsys.readouterr().err


def test_a_server_that_keeps_saying_no(tmp_path, web, capsys, monkeypatch):
    web.pages = {A: 429}
    result = Eidolon.run(config(tmp_path, max_pauses=0), web_file(tmp_path, A, B))
    assert result.complete and result.unchecked == 1 and list(looks(tmp_path)) == [B] and "1 not visited: their server kept answering" in capsys.readouterr().err


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_a_stop_keeps_what_was_found(tmp_path, web, capsys, sig):
    async def stop(request):
        os.kill(os.getpid(), sig)
        await asyncio.sleep(30)
    web.pages, before = {B: stop}, signal.getsignal(sig)
    result = Eidolon.run(config(tmp_path), web_file(tmp_path, A, B, C))
    assert result.stop_reason == "interrupted" and result.unchecked == 2 and list(looks(tmp_path)) == [A] and written(tmp_path)["complete"] is False and "interrupted: stopped with 2 websites" in capsys.readouterr().err
    assert signal.getsignal(sig) is before


def test_behind_a_login_page_nothing_is_opened(tmp_path, web, monkeypatch):
    async def fetch(gate, url, resolvers):
        return BifrostPage.Page(url, status=302, redirect="http://login.hotel.example/")
    monkeypatch.setattr(BifrostNetworkCheck, "fetch", fetch)
    with pytest.raises(Eidolon.NetworkUnusable):
        Eidolon.run(config(tmp_path), web_file(tmp_path, A))
    assert web.urls == [] and Browser.made == [] and not (tmp_path / "out" / "looks.json").exists()
    assert Eidolon.run(config(tmp_path, network_check=False), web_file(tmp_path, A)).complete


@pytest.mark.parametrize("ends, code", [(None, 0), ("stalled", 3), ("interrupted", 130), (NoBrowser("no Chrome"), 2), (WrongInput("no web.json"), 2), (Eidolon.NetworkUnusable("hotel"), 4)])
def test_what_the_exit_codes_say(tmp_path, monkeypatch, capsys, ends, code):
    def run(config, input_path, rules, previous):
        assert (str(previous), rules.scope) == (str(tmp_path / "web.json"), ["*.example.com"])
        if isinstance(ends, Exception):
            raise ends
        return type("Result", (), {"stop_reason": ends})
    monkeypatch.setattr(Eidolon, "run", run)
    path = str(web_file(tmp_path))
    monkeypatch.setattr("sys.argv", ["eidolon", path, "--scope", "*.example.com", "--previous", path])
    with pytest.raises(SystemExit) as end:
        Eidolon.main()
    assert end.value.code == code and (not isinstance(ends, Exception) or str(ends) in capsys.readouterr().err)


@pytest.mark.parametrize("arguments, said", [(["nothing.json", "--scope", "*.example.com"], "nothing.json doesn't exist"), (["{web}"], "scope is required"), (["{web}", "--scope", "*.example.com", "--previous", "no.json"], "no.json doesn't exist"),
                                             (["{web}", "--scope", "*.example.com", "--settle", "99"], "settle")])
def test_a_wrong_start_is_one_line(tmp_path, monkeypatch, capsys, arguments, said):
    path = str(web_file(tmp_path))
    monkeypatch.setattr("sys.argv", ["eidolon", *(one.replace("{web}", path) for one in arguments)])
    with pytest.raises(SystemExit) as end:
        Eidolon.main()
    err = capsys.readouterr().err
    assert end.value.code == 2 and said in err and len(err.splitlines()) == 1


def test_update_is_a_command_of_its_own(monkeypatch):
    given = []
    monkeypatch.setattr(Eidolon.EidolonUpdate, "main", given.append)
    monkeypatch.setattr("sys.argv", ["eidolon", "update", "--model-path", "x"])
    Eidolon.main()
    assert given == [["--model-path", "x"]]


def test_a_browser_that_doesnt_start_ends_it_before_anything_is_asked(tmp_path, web):
    Browser.broken = NoBrowser("bwrap isn't installed")
    with pytest.raises(NoBrowser):
        Eidolon.run(config(tmp_path), web_file(tmp_path, A))
    assert web.urls == [] and not (tmp_path / "out" / "looks.json").exists()


def test_files_are_shared_between_pages_and_runs_and_the_pages_are_always_new(tmp_path, web, capsys):
    script, api = Wanted("https://cdn.provider.org/a.js", "script"), Wanted(A + "api", "call")
    Browser.loads = {A: [script, Wanted(A + "a.css", "style"), api], B: [script, Wanted(A + "a.css", "style"), api]}
    copies = {"copies_path": tmp_path / "copies"}
    Eidolon.run(config(tmp_path, "1", **copies), web_file(tmp_path, A, B))
    assert sorted(web.urls) == sorted([A, B, script.url, A + "a.css", api.url, api.url])
    web.asked.clear()
    Eidolon.run(config(tmp_path, "2", **copies), web_file(tmp_path, A, B))
    assert sorted(web.urls) == sorted([A, B, api.url, api.url]) and [line["reused"] for line in map(json.loads, gzip.open(tmp_path / "2" / "looks.copies.jsonl.gz", "rt")) if line.get("url") == script.url] == [True]
    web.asked.clear()
    Eidolon.run(config(tmp_path, "3", file_copy_minutes=0, **copies), web_file(tmp_path, A, B))
    assert len(web.asked) == 8


def test_a_file_that_is_too_old_is_asked_for_again(tmp_path, web, monkeypatch):
    Browser.loads = {A: [Wanted(A + "a.css", "style")]}
    copies = {"copies_path": tmp_path / "copies"}
    Eidolon.run(config(tmp_path, "1", **copies), web_file(tmp_path, A))
    with Collection(tmp_path / "copies") as kept:
        kept.index.ask("UPDATE copies SET fetched_at = fetched_at - 3590")
    Eidolon.run(config(tmp_path, "2", file_copy_minutes=60, **copies), web_file(tmp_path, A))
    assert web.urls.count(A + "a.css") == 1
    Eidolon.run(config(tmp_path, "3", file_copy_minutes=59, **copies), web_file(tmp_path, A))
    assert web.urls.count(A + "a.css") == 2


def test_copies_that_cant_be_opened_stop_the_run_before_anything_is_sent(tmp_path, web):
    (tmp_path / "copies").mkdir()
    (tmp_path / "copies" / "index.db").write_text("something else, and longer than the header of a database would be. " * 3)
    with pytest.raises(WrongInput, match="can't be used"):
        Eidolon.run(config(tmp_path, copies_path=tmp_path / "copies"), web_file(tmp_path, A))
    assert web.asked == [] and not (tmp_path / "out" / "looks.json").exists()


def test_a_run_that_goes_wrong_leaves_no_list(tmp_path, web):
    Browser.broken = NoBrowser("there is none")
    with pytest.raises(NoBrowser):
        Eidolon.run(config(tmp_path), web_file(tmp_path, A))
    Browser.broken = None
    web.pages = {B: MemoryError()}          # after a's page was kept
    with pytest.raises(MemoryError):
        Eidolon.run(config(tmp_path), web_file(tmp_path, A, B))
    assert web.urls == [A, B]
    assert not list((tmp_path / "out").glob("*.gz.new")) and not (tmp_path / "out" / "looks.copies.jsonl.gz").exists()


def test_a_server_that_asked_muninn_for_rest_is_left_alone(tmp_path, web, capsys):
    rules = Rules(["*.example.com"], target="acme", folder=tmp_path / "acme")
    Knowledge(tmp_path / "acme" / "limits", ModgudConfig()).refused(["192.0.2.1"], 0, 900)
    result = Eidolon.run(config(tmp_path), web_file(tmp_path, site(A, address="192.0.2.1"), site(B, address="192.0.2.2")), rules)
    assert web.urls == [B] and (result.unchecked, result.complete) == (1, True) and "1 not visited" in capsys.readouterr().err


def test_the_browser_is_who_the_requests_are(tmp_path, web):
    Eidolon.run(config(tmp_path, headers=["User-Agent: research", "X-A: 1"], browser_settings={"browser_memory": 999}), web_file(tmp_path, A))
    ((settings, as_browser, own),) = Browser.made
    assert (settings.browser_memory, as_browser, own) == (999, True, "research") and web.asked[0].headers["user-agent"] == "research" and web.asked[0].headers["x-a"] == "1"
    Eidolon.run(config(tmp_path, as_browser=False), web_file(tmp_path, A))
    assert Browser.made[-1][1:] == (False, None) and "Yggdrasil" in web.asked[-1].headers["user-agent"]


# --- what is shown ---

def test_the_real_command_speaks_events_and_stops_when_left_alone(tmp_path):
    # a separate process whose stdin is closed at once: whatever ran it is gone. It can't send anything (run_module), and has nothing to open
    completed = run_module("Eidolon", str(web_file(tmp_path)), "--scope", "*.example.com", "--output", "events", "--output-path", str(tmp_path / "l.json"), cwd=tmp_path)
    events = [json.loads(line) for line in completed.stdout.splitlines()]
    assert completed.returncode == 0 and {"title", "report"} <= {event["event"] for event in events} and completed.stderr == "", completed.stderr
    assert json.loads((tmp_path / "l.json").read_text())["sites"] == []


def test_what_the_dashboard_gets(tmp_path, web, capsys, monkeypatch):
    monkeypatch.setattr(Eidolon, "Instructions", lambda *a, **k: None)
    web.pages = {B: httpx.ConnectError("refused")}
    Browser.loads = {A: [Wanted(A + "p", "ping", "POST"), Wanted(A + "x", "call", "POST"), Wanted("https://x.provider.org/", "call")]}
    Eidolon.run(config(tmp_path, output="events", verbose=2), web_file(tmp_path, A, B))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert next(line["text"] for line in lines if line["event"] == "title") == "Eidolon · *.example.com · 2 websites to visit, 0 where nothing changed"
    end = next(line for line in lines if line["event"] == "phase_end")
    assert (end["phase"], end["done"], end["total"]) == ("visiting", 2, 2)
    assert end["panels"]["websites"] == {"with a picture": "1", "without": "1", "may be incomplete": "1", "nothing changed": "0"} and end["panels"]["refused"] == {"wanted to send data": "1", "statistics": "1", "not allowed": "1"}
    assert {line["text"] for line in lines if line["event"] == "happened"} == {f"{A}: 200 (wants to send data, wants data from another company)", f"{B}: failed"}


def test_a_remark_about_a_server_is_an_event_of_its_own_kind(tmp_path, web, capsys, monkeypatch):
    # Skuld shows those with -v, and what is said about every site only with -vv
    monkeypatch.setattr(Eidolon, "Instructions", lambda *a, **k: None)
    web.pages = {A: 429}
    Eidolon.run(config(tmp_path, output="events", pause=0.3, max_pauses=1), web_file(tmp_path, A, B))
    happened = [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"happened"' in line]
    assert {(line["kind"], "too many requests" in line["text"]) for line in happened} == {("server", True), ("server", False), ("site", False)}         # the second: how long it waits


def test_a_long_list_is_cut_in_the_report_and_not_in_the_file(tmp_path, web, capsys, monkeypatch):
    monkeypatch.setattr(Eidolon.EidolonReport, "SHOWN", 2)
    for verbose, shown in ((0, False), (1, True)):
        Eidolon.run(config(tmp_path, verbose=verbose), web_file(tmp_path, A, B, C))
        err = capsys.readouterr().err
        report = err[err.index("done in"):]
        assert ("and 1 more (-v shows them all)" in report) is not shown and (C in report) is shown
    assert len(looks(tmp_path)) == 3


# --- with the real browser ---

@pytest.mark.skipif(not pathlib.Path(browser_module.ViracochaConfig().browser).exists() or shutil.which("bwrap") is None or shutil.which("systemd-run") is None, reason="needs Chrome, bubblewrap and systemd")
def test_the_real_chrome_from_web_json_to_picture(tmp_path, web, monkeypatch):
    monkeypatch.setattr(Eidolon, "BROWSER_STAND_IN", None)
    page = {"Content-Type": "text/html"}
    web.pages = {A: httpx.Response(200, headers=page, text="<link rel=stylesheet href=https://cdn.provider.org/a.css><h1>Hi</h1><script>fetch('/api',{method:'POST',body:'x'})</script>"),
                 "https://cdn.provider.org/a.css": httpx.Response(200, headers={"Content-Type": "text/css"}, text="body{background:#00f}"),
                 B: httpx.Response(302, headers={"Location": "https://www.example.org/"})}
    Eidolon.run(config(tmp_path, settle=0.3, pages_at_once=2), web_file(tmp_path, A, B))
    found = looks(tmp_path)
    assert (found[A]["status"], found[A]["finished"], found[A]["marks"], found[A]["requests"]) == (200, True, ["wants to send data"], 2)
    with Eidolon.Pictures(tmp_path, tmp_path / "out" / "looks.pictures", 80, 0).earlier_picture(found[A]["picture"]) as picture:
        assert picture.size == (1280, 800) and picture.getpixel((900, 600))[2] > 240 > 20 > picture.getpixel((900, 600))[0]
    assert (found[B]["status"], found[B]["picture"], found[B]["final_url"]) == (None, None, "https://www.example.org/") and found[B]["error"].startswith("not allowed") and not any("example.org" in url for url in web.urls)


# --- a part of a website (decision PA4 in commonPathScope) ---

def test_a_page_outside_the_path_scope_is_seen_on_a_visit_that_begins_in_it(tmp_path, web, capsys):
    app, login, closed = A + "app", A + "login", A + "contact"
    file = web_file(tmp_path, site(app, final_url=login), site("http://a.example.com/app", final_url=login), site(B + "x", final_url=closed), site(C), site("https://a.example.com/admin"),
                    site("https://old.example.org/", final_url=A + "welcome"))
    Browser.loads = {"http://a.example.com/app": [Wanted(A + "static.js", "script"), Wanted(A + "contact/x.js", "script")]}
    Eidolon.run(config(tmp_path, path_scope=["a.example.com/app"], path_exclude=["*/contact"]), file)
    found = looks(tmp_path)
    assert set(found) == {login, C} and found[login]["reached_from"] == ["http://a.example.com/app", app]
    assert "Skipped 3 places outside the scope" in capsys.readouterr().err and found[login]["error"] is None
    assert [one["url"] for one in found[login]["missing"]] == [A + "contact/x.js"] and A + "static.js" in web.urls
    assert "http://a.example.com/app" in web.urls and login not in web.urls       # the browser begins where Muninn began, and is sent on from there


def test_other_companies_get_their_own_rate(tmp_path, monkeypatch):
    clients, real = [], Eidolon.HttpClient

    def client(*arguments):
        clients.append(real(*arguments))
        return clients[-1]
    monkeypatch.setattr(Eidolon, "HttpClient", client)
    Eidolon.run(config(tmp_path, outside_rate=4), web_file(tmp_path, A))
    assert clients[0]._outside.interval == 0.25
