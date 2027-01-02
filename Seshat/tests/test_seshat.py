import json
import sys
import time
import pytest
from Fulla.FullaCollection import Collection
from Fulla.FullaCopy import FINISHED_PAGE, NOT_SENT
from Fulla.tests.helpers import a_copy
from Seshat import Seshat as seshat
from Seshat import SeshatConfig as config_module
from Seshat.SeshatAddresses import Scope
from Seshat.SeshatConfig import SeshatConfig
from Seshat.SeshatIO import READER_VERSION
from Seshat.SeshatReader import read
from Seshat.SeshatTexts import READER, sources
from common.exit_codes import WrongInput
from common.stopping import StopSwitch
from tests.separate_process import environment, run_module

WWW, CDN, OLD = "https://www.example.com/", "https://cdn.example.net/app.js", "https://www.example.org/"


class NoBox:
    """A box that reads here: a process for every test would take long."""
    def __init__(self, time, memory):
        self.limits = (time, memory)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, text, domains):
        return read(text, domains), ["a note"] if b"note" in text.body else []


@pytest.fixture(autouse=True)
def here(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "SESHAT_CONFIG", tmp_path / "no_default_config.json")
    monkeypatch.setattr(seshat.Run.__init__, "__defaults__", (NoBox, time.monotonic))
    for name, value in environment().items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def folder(tmp_path):
    with Collection(tmp_path / "copies") as copies:
        copies.keep(a_copy(WWW, 100, headers={"content-type": "text/html", "content-security-policy": "img-src img.example.com"}), b'<a href="/a">x</a><a href="https://x.example.org/b">x</a>')
        copies.keep(a_copy(CDN, 200, headers={"content-type": "text/javascript"}, began=WWW), b'fetch("/api", {method: "POST", body: {a: 1}})')
        copies.used_by(2, WWW + "start")
        copies.keep(a_copy(WWW, 300, headers={"content-type": "text/html", "x-by": "web2.example.com"}), b'<a href="/a">x</a><a href="https://x.example.org/b">x</a>')
        copies.keep(a_copy(OLD, 400, headers={"content-type": "text/html"}), b"note old.example.com")
    return tmp_path / "copies"


def go(folder, tmp_path, **settings):
    settings = {"scope": ["*.example.com"], "copies_path": folder, "output_path": tmp_path / "mentions.json", "silent": True} | settings
    result = seshat.run(SeshatConfig(**settings))
    return result, json.loads((tmp_path / "mentions.json").read_text()) if settings["output_path"] else None


def test_a_run_from_start_to_end(folder, tmp_path):
    result, data = go(folder, tmp_path)
    script, page = data["texts"]
    assert (page["url"], page["first_seen"], page["last_seen"], page["target_server"], page["pages"]) == (WWW, "1970-01-01T00:01:40Z", "1970-01-01T00:05:00Z", True, [])
    # the headers of both copies, and the page itself
    assert {(one["what"], one["value"], one["found_as"], one["in_scope"]) for one in page["mentions"]} == {
        ("address", WWW + "a", "link", True), ("address", "https://x.example.org/b", "link", False), ("name", "img.example.com", "header", True), ("name", "web2.example.com", "header", True)}
    assert (script["url"], script["target_server"], script["pages"]) == (CDN, False, [WWW + "start"])
    assert script["mentions"] == [{"what": "address", "value": WWW + "api", "found_as": "call", "in_scope": True, "method": "POST", "parameters": ["a"], "written": "/api"}]
    assert data["read"] == [[1, 1, 0], [2, 2, 1], [3, 3, 0]] and data["out_of_scope"] == 1 and data["complete"] and result.complete and data["copies"] == str(folder)


def test_what_only_the_browser_has(tmp_path):
    with Collection(tmp_path / "copies") as copies:
        copies.keep(a_copy(WWW, kind=FINISHED_PAGE, key=None, headers={"content-type": "text/html"}), b'<a href="/made">x</a>')
        copies.keep(a_copy(WWW + "api?v=1", kind=NOT_SENT, key=None, status=None, method="PUT", sent={"content-type": "application/json"}, began=WWW), b'{"token": "s3cret"}')
        copies.keep(a_copy(WWW + "empty", kind=NOT_SENT, key=None, status=None, method="DELETE", began=WWW))
    data = go(tmp_path / "copies", tmp_path)[1]
    found = {(text["kind"], text["content_type"], text["status"]): [(one["value"], one["found_as"], one.get("method"), one.get("parameters")) for one in text["mentions"]] for text in data["texts"]}
    assert found == {("finished page", "text/html", 200): [(WWW + "made", "link", None, None)], ("not sent", "application/json", None): [(WWW + "api?v=1", "wanted", "PUT", ["v", "token"])],
                     ("not sent", "", None): [(WWW + "empty", "wanted", "DELETE", None)]}
    assert "s3cret" not in json.dumps(data)


def test_by_hand_nothing_is_marked_and_with_mark_it_is_read_once(folder, tmp_path):
    assert len(go(folder, tmp_path)[0].read) == 3 == len(go(folder, tmp_path, mark=True)[0].read)
    result, data = go(folder, tmp_path)
    assert result.read == [] and data["texts"] == [] and result.out_of_scope == 1      # the one outside the scope isn't marked: the scope can change
    with Collection(folder) as copies:
        copies.used_by(2, WWW + "other")
    assert [one.copy for one in go(folder, tmp_path)[0].read] == [2]


def test_without_a_scope_everything_is_read_and_nothing_is_said_about_it(folder, tmp_path):
    result, data = go(folder, tmp_path, scope=None)
    assert [one["url"] for one in data["texts"]] == [CDN, WWW, OLD] and all("in_scope" not in one for text in data["texts"] for one in text["mentions"]) and data["texts"][0]["target_server"] is None
    # a name by itself counts below the website's own domain
    assert data["texts"][2]["mentions"] == [] and data["texts"][2]["notes"] == ["a note"] and data["summary"]["not_whole"] == 1


def test_a_path_that_is_out_of_scope(folder, tmp_path):
    _, data = go(folder, tmp_path, path_exclude=["*/api"])
    assert [one["in_scope"] for one in data["texts"][0]["mentions"]] == [False]
    assert go(folder, tmp_path, path_scope=["www.example.com/shop"])[0].out_of_scope == 4          # those visits began somewhere else


def test_no_file_is_wanted(folder, tmp_path):
    assert len(go(folder, tmp_path, output_path=None)[0].readings) == 2


def test_a_text_that_is_gone_still_has_headers(folder, tmp_path):
    with Collection(folder) as copies:
        copies.bodies.remove(copies.copy(1).body)
    page = go(folder, tmp_path)[1]["texts"][1]
    assert page["notes"] == ["the text isn't there any more, or it is damaged: only its headers were read"] and {one["value"] for one in page["mentions"]} == {"img.example.com", "web2.example.com"}


def work(folder, **settings):
    copies = Collection(folder)
    said, warned = [], []
    config = SeshatConfig(scope=["*.example.com"], **settings)
    run = seshat.Run(sources(copies, 1, lambda url: True)[0], copies, Scope(config.scope), config, lambda text, level: said.append((text, level)), warned.append)
    return run, said, warned


def test_a_mistake_of_ours_costs_one_text(folder, monkeypatch):
    def broken(headers, *_):
        if "x-by" in headers:
            raise KeyError("odd")
        return []
    monkeypatch.setattr(seshat, "read_headers", broken)
    run, said, warned = work(folder)
    run.go(StopSwitch(), lambda: None)
    assert run.done == 3 and warned == [f"{WWW}: couldn't be read, a mistake in Seshat (KeyError: 'odd')"] and run.not_whole == 2      # and the one with a note
    assert (f"{WWW}: 0 mentions (it couldn't be read (KeyError))", 1) in said and (f"{CDN}: 1 mentions", 2) in said
    assert (run.total, run.mentions, run.found_as["call"]) == (3, 2, 1)      # the name on the third one


def test_a_test_that_reaches_the_network_isnt_hidden(folder, monkeypatch):
    def reached(*_):
        raise AssertionError("the network")
    monkeypatch.setattr(seshat, "read_headers", reached)
    run, _, _ = work(folder)
    with pytest.raises(AssertionError, match="the network"):
        run.go(StopSwitch(), lambda: None)


def test_a_stop_keeps_what_was_read(folder, tmp_path, monkeypatch):
    stop = StopSwitch()
    run, _, _ = work(folder, at_once=1)
    look = run.look
    monkeypatch.setattr(run, "look", lambda source, box: (stop.ask(), look(source, box))[1])
    run.go(stop, lambda: None)
    assert (run.done, [one.copy for one in run.read], len(run.waiting)) == (1, [1, 3], 2)


def test_a_stopped_run_says_so_and_marks_only_what_it_read(folder, tmp_path, monkeypatch):
    def one_only(self, stop, heartbeat):
        source = self.waiting.popleft()
        self._done(source, self.look(source, NoBox(1, 1)))
    monkeypatch.setattr(seshat.Run, "go", one_only)
    result, data = go(folder, tmp_path, mark=True)
    assert (result.complete, data["stop_reason"], data["unread"], data["read"]) == (False, "interrupted", 1, [[1, 1, 0], [3, 3, 0]])
    with Collection(folder) as copies:
        assert [copy.number for copy in copies.unread(READER, READER_VERSION, ["answer"])] == [2, 4]


def test_as_many_at_once_as_there_are_texts(folder):
    assert work(folder)[0].at_once == 3 and work(folder, at_once=2)[0].at_once == 2


def test_the_limits_reach_the_box(folder, monkeypatch):
    run, _, _ = work(folder, text_time=3, text_memory=300)
    boxes = []
    run.make_box = lambda *limits: boxes.append(limits) or NoBox(*limits)
    run.go(StopSwitch(), lambda: None)
    assert boxes == [(3, 300)] * 3


def test_marking_that_goes_wrong_costs_only_time(folder):
    with Collection(folder) as copies:
        copies.index._db.execute("DROP TABLE readings")
        warned = []
        assert seshat.mark(copies, [], 1, warned.append) is True
        assert seshat.mark(copies, [seshat.Read(1)], 1, warned.append) is False and "the next run reads it again" in warned[0]


@pytest.mark.parametrize("settings, message", [({"copies_path": None}, "whose copies"), ({"copies_path": "/nowhere/at/all"}, "no collection")])
def test_without_copies_it_is_one_clear_line(settings, message, tmp_path):
    with pytest.raises(WrongInput, match=message):
        go(tmp_path, tmp_path, **settings)


def test_the_report(folder, tmp_path, capsys):
    go(folder, tmp_path, silent=False, output="plain", scope=["*.example.com", "*.example.org"])
    said = capsys.readouterr().err
    assert "3 texts from 4 copies mention 3 addresses (3 in scope), 0 forms and 4 names" in said and f"{WWW}api  POST a  1" in said and "old.example.com  1" in said and f"{OLD}  a note" in said and "Written to" in said
    assert "Skipped" not in said


# --- as a command, with the real box ---

def test_as_a_command_and_marking_afterwards(folder, tmp_path):
    output = tmp_path / "out" / "mentions.json"
    flags = ("--copies-path", str(folder), "--output-path", str(output), "--scope", "*.example.com")
    done = run_module("Seshat", *flags, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert json.loads(output.read_text())["summary"] == {"copies": 3, "texts": 2, "mentions": 5, "addresses": 3, "in_scope": 2, "forms": 0, "names": 2, "not_whole": 0}
    # the file says where the copies are
    assert run_module("Seshat", "mark", str(output), cwd=tmp_path).returncode == 0
    with Collection(folder) as copies:
        assert [copy.number for copy in copies.unread(READER, READER_VERSION, ["answer"])] == [4]
    assert "nothing that wasn't read before" in run_module("Seshat", *flags, "--mark", cwd=tmp_path).stderr


@pytest.mark.parametrize("arguments, message", [(("--at-once", "0"), "seshat: error: at_once"), ((), "seshat: error: whose copies"), (("mark", "gone.json"), "seshat mark: error: gone.json doesn't exist"), (("mark", "bad.json"), "seshat mark: error: bad.json isn't valid JSON"),
                                                (("--copies-path", "nowhere"), "seshat: error: there is no collection")])
def test_a_mistake_is_one_line_and_code_2(arguments, message, tmp_path):
    (tmp_path / "bad.json").write_text("{")
    done = run_module("Seshat", *arguments, cwd=tmp_path)
    assert done.returncode == 2 and done.stderr.strip().splitlines()[-1].startswith(message), done.stderr
