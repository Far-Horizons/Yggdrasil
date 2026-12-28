import json
import os
import signal
import sys
from datetime import datetime, timedelta, timezone
import pytest
from Kuebiko import Kuebiko, KuebikoReport, KuebikoUpdate
from Kuebiko import KuebikoConfig as config_module
from Kuebiko.KuebikoConfig import KuebikoConfig
from Kuebiko.KuebikoMatching import Matcher
from Kuebiko.KuebikoResults import Product, Site
from Kuebiko.KuebikoUpdate import update
from Fulla.FullaCollection import Collection
from Fulla.tests.helpers import a_copy
from Kuebiko.tests.helpers import web_file, web_site
from common.exit_codes import WrongInput
from common.path_scope import PathScope
from tests.separate_process import run_module

HOME = b"<html><head><meta name=generator content='Pagemaker 6.1'><script src=/pm-content/a.js></script><script src=https://peeker.example/v2/p.js></script></head><body>Hi</body></html>"


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "KUEBIKO_CONFIG", tmp_path / "no_default_config.json")


@pytest.fixture
def config(tmp_path, lists_path):
    (tmp_path / "own.json").write_text("{}")

    def make(**settings):
        return KuebikoConfig(**({"lists_path": lists_path, "own_list": tmp_path / "own.json", "output_path": tmp_path / "out" / "technologies.json", "output": "plain"} | settings))
    return make


def written(tmp_path):
    return json.loads((tmp_path / "out" / "technologies.json").read_text())


def software(tmp_path):
    return {site["url"]: {product["name"]: product["versions"] for product in site["products"]} for site in written(tmp_path)["sites"]}


def test_a_run_from_web_json_to_technologies_json(tmp_path, config, capsys):
    shop = web_site("https://shop.example.com/", headers={"Server": "Swifty/1.4 (box)", "X-Powered-By": "Ruler/3"}, favicon={"url": "u", "sha256": "s", "mmh3": -12345})
    path = web_file(tmp_path, web_site(page="home"), web_site("http://www.example.com/", final_url="https://www.example.com/", page="home"), web_site("http://gone.example.com/", status=None), shop, pages={"home": HOME})
    result = Kuebiko.run(config(), path)
    assert result.complete and software(tmp_path) == {"https://shop.example.com/": {"BoxOS": [], "gatekeeper": [], "Ruler": ["3"], "Swifty": ["1.4"]}, "https://www.example.com/": {"Pagemaker": ["6.1"], "Ruler": [], "Peeker": ["2"]}}
    data = written(tmp_path)
    assert data["summary"] == {"sites": 2, "recognised": 2, "products": 5, "with_version": 3} and data["input"]["silent"] == 1 and data["input"]["pages"] is True
    home = data["sites"][1]
    assert (home["name"], home["status"], home["reached_from"], home["firewall"], home["notes"]) == ("www.example.com", 200, ["http://www.example.com/", "https://www.example.com/"], None, [])
    assert [(sign["where"], sign["found"], sign["source"]) for sign in home["products"][0]["signs"]] == [("script", "https://www.example.com/pm-content/a.js", "webappanalyzer"), ("meta", "Pagemaker 6.1", "webappanalyzer")]
    assert home["products"][-1]["shown"] is False and home["products"][1]["implied_by"] == ["Pagemaker"]
    assert [one["name"] for one in data["lists"]] == ["webappanalyzer", "recog", "nuclei icons", "own"] and len(data["signatures"]) == 16
    said = capsys.readouterr().err
    assert "2 sites, 2 with something recognised, 5 different products, 3 with a version" in said and "Pagemaker 6.1, Ruler" in said and "Peeker" not in said and f"Written to {tmp_path}" in said


def test_the_report_with_hidden_kinds_and_every_row(tmp_path, config, capsys, monkeypatch):
    monkeypatch.setattr(KuebikoReport, "SHOWN", 1)
    path = web_file(tmp_path, web_site(page="home"), web_site("https://b.example.com/", headers={"server": "swifty"}), web_site("https://c.example.com/", headers={"server": "swifty"}), pages={"home": HOME})
    Kuebiko.run(config(), path)
    said = capsys.readouterr().err
    assert "Swifty  2" in said and "and 2 more (-v shows them all)" in said and "Ruler  1" not in said
    Kuebiko.run(config(verbose=1), path)
    said = capsys.readouterr().err
    assert "Peeker  2  1" in said and "Ruler  1" in said and "more (-v" not in said and "https://c.example.com/  Swifty" in said


def test_a_site_nothing_is_known_about(tmp_path, config, capsys):
    Kuebiko.run(config(), web_file(tmp_path, web_site(title="Home")))
    assert written(tmp_path)["sites"][0]["products"] == [] and "https://www.example.com/  -" in capsys.readouterr().err


def test_only_what_is_in_scope_by_where_the_answer_came_from(tmp_path, config, capsys):
    path = web_file(tmp_path, web_site("https://a.example.com/"), web_site("https://b.example.com/", final_url="https://b.example.net/"), web_site("https://c.example.org/", final_url="https://c.example.com/"))
    result = Kuebiko.run(config(scope=["*.example.com"]), path)
    assert [site.url for site in result.sites] == ["https://a.example.com/", "https://c.example.com/"] and result.out_of_scope == 1 and "Skipped 1 addresses" in capsys.readouterr().err
    assert len(Kuebiko.run(config(), path).sites) == 3


def test_a_firewall_and_a_real_answer_at_the_same_address(tmp_path, config):
    # decision TC8: the real answer counts, when there is one
    refused = {"status": 403, "firewall": "Akamai", "headers": {"server": "swifty"}, "page": "home"}
    path = web_file(tmp_path, web_site("https://a.example.com/", **refused), web_site("http://b.example.com/", final_url="https://b.example.com/", **refused), web_site("https://b.example.com/", headers={"x-powered-by": "Ruler"}), pages={"home": HOME})
    first, second = Kuebiko.run(config(), path).sites
    assert (first.status, first.firewall, [one.name for one in first.products], len(first.notes)) == (403, "Akamai", ["Swifty"], 1)
    assert (second.status, second.firewall, [one.name for one in second.products], second.notes, len(second.reached_from)) == (200, None, ["Ruler"], [], 2)


def test_missing_pages_are_said(tmp_path, config, capsys):
    path = web_file(tmp_path, web_site(page="home"), pages={"home": HOME})
    (tmp_path / "web.pages.zip").unlink()
    assert Kuebiko.run(config(), path).sites[0].notes == ["its page wasn't kept: only the rest was looked at"]
    assert "the pages Muninn kept aren't next to" in capsys.readouterr().err
    Kuebiko.run(config(), web_file(tmp_path, web_site()))
    assert "the pages Muninn kept" not in capsys.readouterr().err


def test_the_pages_that_fulla_keeps(tmp_path, config, capsys):
    # next to the web.json, or with the target
    def kept_in(folder):
        with Collection(folder) as copies:
            return copies.keep(a_copy(), HOME).body
    name = kept_in(tmp_path / "web.copies")
    path = web_file(tmp_path, web_site(page=name), format_version=2)
    result = Kuebiko.run(config(), path)
    assert result.pages and result.sites[0].notes == [] and "Pagemaker" in str(result.sites[0].products)
    result = Kuebiko.run(config(), path, target_folder=tmp_path / "acme")
    assert not result.pages and "there is no collection in" in capsys.readouterr().err and written(tmp_path)["input"]["pages"] is False
    kept_in(tmp_path / "acme" / "copies")
    assert Kuebiko.run(config(), path, target_folder=tmp_path / "acme").pages and written(tmp_path)["input"]["pages"] is True
    kept_in(tmp_path / "mine")
    assert Kuebiko.run(config(copies_path=tmp_path / "mine"), path, target_folder=tmp_path / "nowhere").pages


def test_the_command_finds_a_targets_pages(tmp_path, lists_path, monkeypatch):
    (tmp_path / "acme").mkdir()
    (tmp_path / "own.json").write_text("{}")
    (tmp_path / "acme" / "target.toml").write_text(f'rules_checked = {datetime.now().date()}\n[scope]\ninclude = ["*.example.com"]\n[rules]\nallowed = ["passive"]\n')
    with Collection(tmp_path / "acme" / "copies") as copies:
        name = copies.keep(a_copy(), HOME).body
    path = web_file(tmp_path, web_site(page=name), format_version=2)
    monkeypatch.setattr(sys, "argv", ["kuebiko", str(path), "--target", str(tmp_path / "acme" / "target.toml"), "--lists-path", str(lists_path), "--own-list", str(tmp_path / "own.json"), "--output-path", str(tmp_path / "out" / "technologies.json"), "--output", "plain"])
    with pytest.raises(SystemExit) as ended:
        Kuebiko.main()
    assert ended.value.code == 0 and written(tmp_path)["input"]["pages"] is True


def test_the_encoding_a_site_says(tmp_path, config, monkeypatch):
    asked = []
    look = Kuebiko.look_at_page
    monkeypatch.setattr(Kuebiko, "look_at_page", lambda *about: asked.append(about) or look(*about))
    Kuebiko.run(config(), web_file(tmp_path, web_site(page="home", headers={"Content-Type": "text/html; charset=latin-1"}), pages={"home": HOME}))
    assert asked == [(HOME, "https://www.example.com/", "text/html; charset=latin-1")]


def test_a_mistake_costs_one_site(tmp_path, config, capsys, monkeypatch):
    look = Matcher.on_site
    monkeypatch.setattr(Matcher, "on_site", lambda self, clues: 1 / 0 if ("server", "odd") in clues.found["header"] else look(self, clues))
    result = Kuebiko.run(config(), web_file(tmp_path, web_site("https://a.example.com/", headers={"server": "odd"}), web_site("https://b.example.com/", headers={"server": "swifty"})))
    assert result.sites[0].notes == ["it couldn't be looked at (ZeroDivisionError)"] and result.sites[1].products and result.complete
    assert "https://a.example.com/: couldn't be looked at, a mistake in Kuebiko" in capsys.readouterr().err


def test_a_stop_keeps_what_was_found(tmp_path, config, capsys, monkeypatch):
    look = Kuebiko.Looking.look

    def and_stop(self, url, answers):
        os.kill(os.getpid(), signal.SIGINT)
        return look(self, url, answers)
    monkeypatch.setattr(Kuebiko.Looking, "look", and_stop)
    result = Kuebiko.run(config(), web_file(tmp_path, *(web_site(f"https://{name}.example.com/", headers={"server": "swifty"}) for name in "abc")))
    assert (result.stop_reason, result.unchecked, len(result.sites)) == ("interrupted", 2, 1) and written(tmp_path)["complete"] is False
    assert "stopped with 2 sites not looked at" in capsys.readouterr().err


@pytest.mark.parametrize("days, warned", [(30, False), (31, True)])
def test_old_lists_are_said(tmp_path, config, github, capsys, days, warned):
    update(tmp_path / "lists", github, now=datetime.now(timezone.utc) - timedelta(days=days, hours=1), say=lambda text: None)
    Kuebiko.run(config(), web_file(tmp_path, web_site()))
    assert (f"are {days} days old: `kuebiko update`" in capsys.readouterr().err) is warned


def test_what_cant_be_used_is_said(tmp_path, config, github, capsys):
    github.files["enthec/webappanalyzer", "src/technologies/z.json"] = b'{"Odd": {"html": ["("]}, "Bad": {"headers": 5}, "More": {}}'
    github.commits["enthec/webappanalyzer"] = "b" * 40
    update(tmp_path / "lists", github, say=lambda text: None)
    Kuebiko.run(config(), web_file(tmp_path, web_site(), complete=False))
    said = capsys.readouterr().err
    assert "1 entries of the lists couldn't be read, like webappanalyzer: Bad" in said and "1 patterns can't be used, like webappanalyzer, Odd" in said and "was stopped: sites it didn't ask" in said


def test_nothing_to_look_at(tmp_path, config):
    assert Kuebiko.run(config(output_path=None), web_file(tmp_path)).sites == [] and not (tmp_path / "out").exists()


def test_a_mistake_in_our_own_list_or_no_lists_is_wrong_input(tmp_path, config):
    path = web_file(tmp_path)
    for change in ({"own_list": tmp_path / "nope.json"}, {"lists_path": tmp_path / "nope"}, {"own_list": path}):
        with pytest.raises(WrongInput):
            Kuebiko.run(config(**change), path)


def test_the_words_and_the_counts():
    sites = [Site("a", "u", 200, products=[Product("B", ["2", "1"]), Product("a"), Product("Hidden", shown=False)]), Site("b", "v", 200, products=[Product("a"), Product("B", ["3"])])]
    assert KuebikoReport.in_words(sites[0].products) == "B 2/1, a" and KuebikoReport.in_words(sites[0].products, True) == "B 2/1, a, Hidden"
    assert KuebikoReport.most_seen(sites) == [("a", 2), ("B", 2)] and KuebikoReport.versions_of(sites, "B") == "1, 2, 3"


# --- the command ---

def test_update_is_a_command_of_its_own(monkeypatch):
    called = []
    monkeypatch.setattr(KuebikoUpdate, "main", called.append)
    monkeypatch.setattr(sys, "argv", ["kuebiko", "update", "--check"])
    Kuebiko.main()
    assert called == [["--check"]]


def test_what_the_command_says_and_its_exit_codes(tmp_path, monkeypatch, config, capsys):
    def command(*argv):
        monkeypatch.setattr(sys, "argv", ["kuebiko", *argv])
        with pytest.raises(SystemExit) as ended:
            Kuebiko.main()
        return ended.value.code, capsys.readouterr().err
    settings = ["--lists-path", str(tmp_path / "lists"), "--own-list", str(tmp_path / "own.json"), "--output-path", str(tmp_path / "t.json")]
    config()
    path = str(web_file(tmp_path, web_site()))
    assert command(path, *settings)[0] == 0
    code, said = command(str(tmp_path / "nope.json"))
    assert code == 2 and said.startswith("kuebiko: error:") and "nope.json doesn't exist" in said
    code, said = command(path, "--min-certainty", "0")
    assert code == 2 and "min_certainty" in said
    (tmp_path / "web.json").write_text("{}")
    code, said = command(path, *settings)
    assert code == 2 and "isn't a web.json" in said
    monkeypatch.setattr(Kuebiko.StopSwitch, "asked", True)
    path = str(web_file(tmp_path, web_site()))
    assert command(path, *settings)[0] == 130


def test_what_a_program_that_runs_it_gets(tmp_path, config, monkeypatch, capsys):
    monkeypatch.setattr(Kuebiko, "Instructions", lambda *a, **k: None)
    Kuebiko.run(config(output="events", verbose=2), web_file(tmp_path, web_site(headers={"server": "swifty"}), web_site("https://b.example.com/")))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert next(line["text"] for line in lines if line["event"] == "title") == "Kuebiko · 2 sites · 7 signatures"
    end = next(line for line in lines if line["event"] == "phase_end")
    assert (end["phase"], end["done"], end["total"]) == ("looking", 2, 2) and end["panels"] == {"most seen": {"Swifty": "1"}, "signatures": {"products": "6", "signatures": "7"}}
    assert {line["text"] for line in lines if line["event"] == "happened"} == {"https://www.example.com/: Swifty", "https://b.example.com/: nothing recognised"}


def test_the_real_command_speaks_events_and_stops_when_left_alone(tmp_path, config):
    # a separate process whose stdin is closed at once: whatever ran it is gone. With so little to do it may be done before it notices
    config()
    ended = run_module("Kuebiko", str(web_file(tmp_path, web_site())), "--lists-path", str(tmp_path / "lists"), "--own-list", str(tmp_path / "own.json"), "--output", "events", "--output-path", str(tmp_path / "t.json"), cwd=tmp_path)
    assert json.loads(ended.stdout.splitlines()[0])["format"] == "events" and ended.stderr == ""
    assert json.loads((tmp_path / "t.json").read_text())["stop_reason"] == {0: None, 130: "interrupted"}[ended.returncode]


def test_the_real_command_cant_update_from_a_test(tmp_path):
    # and says which list stayed behind, with an exit code of its own
    ended = run_module("Kuebiko", "update", "--lists-path", str(tmp_path / "lists"), cwd=tmp_path)
    assert ended.returncode != 0 and not (tmp_path / "lists").exists()


# --- a part of a website ---

def test_a_site_is_judged_by_the_address_that_was_asked(tmp_path, config):
    shop = "https://shop.example.com/"
    path = web_file(tmp_path, web_site(shop + "app", final_url=shop + "login"), web_site(shop + "app/x", final_url=shop + "contact"), web_site(shop + "admin"), web_site("https://www.example.com/"))
    result = Kuebiko.run(config(scope=["*.example.com"], path_scope=["shop.example.com/app"], path_exclude=["*/contact"]), path)
    assert set(software(tmp_path)) == {shop + "login", "https://www.example.com/"} and result.out_of_scope == 2
    # the target's rules come from the command line
    assert Kuebiko.run(config(scope=["*.example.com"]), path, (PathScope(include=("*/admin",)),)).out_of_scope == 3
