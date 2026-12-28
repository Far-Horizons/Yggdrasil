import datetime
import pytest
from Heimdall import Heimdall
from Heimdall import HeimdallConfig as config_module
from Heimdall.HeimdallTarget import Target

TODAY = datetime.date.today()

FILE = f'''platform = "independent"
rules_checked = {TODAY}
[scope]
include = ["*.example.com", "shop.example.net"]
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
    assert "scope       *.example.com, shop.example.net\n" in out and "excluded    *.corp.example.com\n" in out
    assert "allowed     passive, dns" in out and "not allowed http, port_scan, active_testing" in out
    assert "limits      dns 20/s\n" in out


@pytest.mark.parametrize("host, code, answer", [
    ("www.example.com", 0, "www.example.com is in scope (*.example.com)"),
    ("Shop.example.net.", 0, "shop.example.net is in scope (shop.example.net)"),
    ("corp.example.com", 0, "corp.example.com is in scope"),            # the exclusion closes off the names below it
    ("vpn.corp.example.com", 1, "out of scope: excluded by *.corp.example.com"),
    ("example.com", 1, "example.com is out of scope: no scope entry covers it (*.example.com, shop.example.net)"),
    ("x.shop.example.net", 1, "no scope entry covers it"),
])
def test_check_answers_and_exits_0_in_scope_1_out(monkeypatch, capsys, host, code, answer):
    assert main(monkeypatch, "check", "acme", host) == code
    assert answer in capsys.readouterr().out


def test_show_points_out_what_the_scope_leaves_out(monkeypatch, capsys, targets):
    targets.write_text(FILE.replace('exclude = ["*.corp.example.com"]', 'exclude = ["corp.example.com"]'))
    assert main(monkeypatch, "show", "acme") == 0
    assert capsys.readouterr().err.splitlines() == [
        "note: Not in scope itself, only the names below it: example.com",
        "note: Excluded without the names below: corp.example.com (to close those off too, also exclude '*.corp.example.com')"]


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


@pytest.mark.parametrize("arguments", [("-c", "nowhere.json"), ("-c", "typo.json")])
def test_a_mistake_in_the_settings_isnt_out_of_scope(monkeypatch, capsys, tmp_path, arguments):
    # code 1 means "out of scope", and a script would believe it
    (tmp_path / "typo.json").write_text('{"targets_pth": "x"}')
    assert main(monkeypatch, "-c", str(tmp_path / arguments[1]), "check", "acme", "www.example.com") == 2 and "heimdall: error" in capsys.readouterr().err


# --- which parts of websites ---

@pytest.fixture
def paths(targets):
    targets.write_text(FILE.replace("[rules]\n", '[[scope.paths]]\nsites = ["shop.example.net"]\ninclude = ["/api", "/cart"]\n[[scope.paths]]\nsites = ["*"]\nexclude = ["/contact"]\n[rules]\n'))


def test_show_prints_the_path_rules(monkeypatch, capsys, paths):
    assert main(monkeypatch, "show", "acme") == 0
    assert "paths       only shop.example.net/api\npaths       only shop.example.net/cart\npaths       not  */contact\n" in capsys.readouterr().out


@pytest.mark.parametrize("address, code, answer", [
    ("https://www.example.com/about", 0, "www.example.com/about is in scope (*.example.com)"),
    ("www.example.com/", 0, "www.example.com/ is in scope"),
    ("https://Shop.example.net:8443/api/v1?x=1", 0, "shop.example.net/api/v1?x=1 is in scope (shop.example.net)"),
    ("https://www.example.com/a/../Contact/us", 1, "out of scope: excluded by */contact"),
    ("https://shop.example.net/admin", 1, "shop.example.net/admin is out of scope: of shop.example.net, only /api, /cart is in it"),
    ("https://vpn.corp.example.com/api", 1, "vpn.corp.example.com is out of scope: excluded by *.corp.example.com"),
    ("shop.example.net", 0, "shop.example.net is in scope"),
])
def test_check_takes_an_address_too(monkeypatch, capsys, paths, address, code, answer):
    assert main(monkeypatch, "check", "acme", address) == code
    assert answer in capsys.readouterr().out


def test_show_prints_the_limits_within_the_general_one(monkeypatch, capsys, targets):
    targets.write_text(FILE + 'http_per_website = 5\n[[rules.http_parts]]\nsites = ["shop.example.net", "www.example.com"]\npaths = ["/api"]\nrate = 1\n[[rules.http_parts]]\nsites = ["*"]\npaths = ["/x"]\nrate = 2\n')
    assert main(monkeypatch, "show", "acme") == 0
    assert "limits      dns 20/s, http 5/s for each website, http 1/s for shop.example.net/api and www.example.com/api together, http 2/s for */x\n" in capsys.readouterr().out
