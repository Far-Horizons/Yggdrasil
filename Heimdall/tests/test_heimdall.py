import datetime
import pytest
from Heimdall import Heimdall
from Heimdall import HeimdallConfig as config_module
from Heimdall.HeimdallTarget import Target

TODAY = datetime.date.today()

FILE = f'''platform = "independent"
rules_checked = {TODAY}
[scope]
include = ["*.example.com"]
exclude = ["*.corp.example.com"]
[rules]
allowed = ["passive", "dns"]
[rules.rate_limits]
dns = 20
'''


@pytest.fixture(autouse=True)
def targets(tmp_path, monkeypatch):
    # every test works in its own targets folder, through a heimdall_config.json that points there
    config = tmp_path / "heimdall_config.json"
    config.write_text(f'{{"targets_path": "{tmp_path / "targets"}"}}')
    monkeypatch.setattr(config_module, "HEIMDALL_CONFIG", config)
    path = tmp_path / "targets" / "acme" / "target.toml"
    path.parent.mkdir(parents=True)
    path.write_text(FILE)
    return path


def main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["heimdall", *argv])
    with pytest.raises(SystemExit) as exit_info:
        Heimdall.main()
    return exit_info.value.code


def test_show_prints_the_scope_and_rules(monkeypatch, capsys):
    assert main(monkeypatch, "show", "acme") == 0
    out = capsys.readouterr().out
    assert "scope       *.example.com" in out and "excluded    corp.example.com" in out
    assert "allowed     passive, dns" in out and "not allowed http, port_scan, active_testing" in out
    assert "max rate    no limit stated" in out and "per kind    dns 20/s" in out


@pytest.mark.parametrize("host, code, answer", [
    ("www.example.com", 0, "www.example.com is in scope (under *.example.com)"),
    ("Example.com.", 0, "example.com is in scope"),
    ("vpn.corp.example.com", 1, "out of scope: excluded by corp.example.com"),
    ("example.org", 1, "out of scope: not under any scope entry (*.example.com)"),
])
def test_check_answers_and_exits_0_in_scope_1_out(monkeypatch, capsys, host, code, answer):
    assert main(monkeypatch, "check", "acme", host) == code
    assert answer in capsys.readouterr().out


def test_new_creates_the_template_and_says_what_to_do_next(monkeypatch, capsys, targets):
    assert main(monkeypatch, "new", "beta") == 0
    assert (targets.parent.parent / "beta" / "target.toml").is_file()
    assert "fill in the scope and rules" in capsys.readouterr().out


def test_a_mistake_is_one_line_on_stderr_and_exit_code_2(monkeypatch, capsys):
    assert main(monkeypatch, "show", "nobody") == 2
    err = capsys.readouterr().err
    assert err.startswith("heimdall: error: no target file at") and "Traceback" not in err


def test_an_invalid_host_is_refused(monkeypatch, capsys):
    assert main(monkeypatch, "check", "acme", "not a host") == 2
    assert "isn't a valid host name" in capsys.readouterr().err


def test_stale_rules_are_warned_about_on_stderr(monkeypatch, capsys, targets):
    targets.write_text(FILE.replace(f"rules_checked = {TODAY}", f"rules_checked = {TODAY - datetime.timedelta(days=40)}"))
    assert main(monkeypatch, "show", "acme") == 0
    assert "rules were last checked 40 days ago" in capsys.readouterr().err


def test_describe_says_nothing_is_allowed_when_nothing_is():
    target = Target(name="a", path="p", rules_checked=TODAY, scope=["a.com"], scope_exclude=[], allowed=frozenset())
    assert "allowed     nothing" in Heimdall.describe(target)
