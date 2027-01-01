import time
import pytest
from Heimdall import HeimdallConfig
from Modgud import Modgud as command
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Modgud.ModgudLearning import Known
from tests.separate_process import run_module

DAY = 86_400
REFUSED = 1_798_545_600.0           # 2026-12-29 12:00 UTC
SHOP = Known(("192.0.2.1", "192.0.2.2"), 0.4, REFUSED, 30, "shop.example.com", 2, 6, 1)


@pytest.fixture
def limits(tmp_path, monkeypatch):
    monkeypatch.setattr(HeimdallConfig, "HEIMDALL_CONFIG", tmp_path / "heimdall.json")
    (tmp_path / "heimdall.json").write_text(f'{{"targets_path": "{tmp_path / "targets"}"}}')
    (tmp_path / "targets" / "acme").mkdir(parents=True)
    (tmp_path / "targets" / "acme" / "target.toml").write_text('rules_checked = 2026-12-01\n[scope]\ninclude = ["*.example.com"]\n[rules]\nallowed = ["dns", "http"]\n[rules.rate_limits]\ndns = 5\nhttp = 5\n')
    return tmp_path / "targets" / "acme" / "limits"


@pytest.fixture
def modgud(monkeypatch, capsys):
    def run(*arguments):
        monkeypatch.setattr("sys.argv", ["modgud", *arguments])
        code = 0
        try:
            command.main()
        except SystemExit as ended:
            code = ended.code
        said = capsys.readouterr()
        return code, said.out, said.err
    return run


def knows(limits, *servers):
    knowledge = Knowledge(limits, ModgudConfig())
    for known in servers:
        knowledge.memory.write(known)
    return knowledge


def test_show_says_what_each_server_can_take(modgud, limits):
    knows(limits, SHOP, Known(("www.example.com",), 1 / 60, REFUSED, 5, "www.example.com", 1, 3, 2), Known(("192.0.2.9",), None, REFUSED))
    code, out, err = modgud("show", "acme")
    assert code == 0 and out.splitlines() == [
        "shop.example.com (192.0.2.1, 192.0.2.2): at most 24.0 requests per minute. It refused us 2 times, the last time on 2026-12-29 12:00 UTC after 30 in a minute. 1.25 times as many after 5 more good days",
        "192.0.2.9: no limit: when it refused us last, on 2026-12-29 12:00 UTC, it had got fewer than 5 requests in a minute",
        "www.example.com: at most 1.0 requests per minute. It refused us 1 time, the last time on 2026-12-29 12:00 UTC after 5 in a minute. 1.25 times as many after 1 more good day"]
    assert err == "3 servers refused us before\n"


def test_show_counts_a_day_that_is_over_and_writes_nothing(modgud, limits):
    knows(limits, Known(("192.0.2.1",), 0.4, REFUSED, 30, "a", 1, 3, 2, "2026-12-30"))
    before = (limits / "servers" / "192.0.2.1.json").read_text()
    assert "at most 30.0 requests per minute" in modgud("show", "acme")[1] and (limits / "servers" / "192.0.2.1.json").read_text() == before


def test_show_says_who_is_left_alone(modgud, limits):
    knowledge = knows(limits, SHOP)
    knowledge.refused(["192.0.2.1"], time.time(), 1000, "shop.example.com")
    knowledge.refused(["192.0.2.7"], time.time(), 500, "b.example.com")
    knowledge._rest.rest(["192.0.2.6"], 50)
    (limits / "rest" / "192.0.2.8").write_text("1 2\n")
    (limits / "rest" / "192.0.2.8.1.new").write_text(f"{time.time()} {time.time() + 99}\n")
    out = modgud("show", "acme")[1].splitlines()
    assert len(out) == 3 and ". Left alone for " in out[0] and out[1].startswith("b.example.com (192.0.2.7): no limit") and ". Left alone for " in out[1]
    assert out[2].startswith("192.0.2.6: left alone for ")


def test_nothing_is_known_about_a_new_target(modgud, limits):
    assert modgud("show", "acme") == (0, "", "no server refused us because of our speed\n") and not limits.exists()


@pytest.mark.parametrize("which", ["192.0.2.2", "shop.example.com", "--everything"])
def test_forgetting_a_server_forgets_all_of_it_but_not_its_rest(modgud, limits, which):
    knowledge = knows(limits, SHOP, Known(("192.0.2.9",), 0.1, REFUSED))
    knowledge._rest.rest(["192.0.2.1"], 1000)
    code, out, _ = modgud("forget", "acme", which)
    assert code == 0 and out.splitlines()[0] == "forgot shop.example.com (192.0.2.1, 192.0.2.2)"
    assert knowledge.pace(["192.0.2.1"])[1] is None and knowledge.rest_left(["192.0.2.1"]) > 990
    assert (knowledge.pace(["192.0.2.9"])[1] is None) is (which == "--everything")


def test_what_isnt_known_cant_be_forgotten_and_then_nothing_is(modgud, limits):
    knowledge = knows(limits, SHOP)
    code, _, err = modgud("forget", "acme", "192.0.2.1", "192.0.2.77")
    assert code == 2 and "192.0.2.77" in err and knowledge.pace(["192.0.2.1"])[1] == 0.4


@pytest.mark.parametrize("arguments", [["forget", "acme"], ["forget", "acme", "a", "--everything"], ["show", "nobody"], ["--more", "1", "show", "acme"], []])
def test_a_mistake_is_code_2(modgud, limits, arguments):
    assert modgud(*arguments)[0] == 2


def test_a_name_from_outside_is_cleaned(modgud, limits):
    knows(limits, Known(("192.0.2.1",), 0.4, REFUSED, 30, "a\x1b[31m", 1, 3))
    assert "\x1b" not in modgud("show", "acme")[1]


def test_the_real_command(tmp_path):
    done = run_module("Modgud", "--help", cwd=tmp_path)
    assert done.returncode == 0 and "forget" in done.stdout
