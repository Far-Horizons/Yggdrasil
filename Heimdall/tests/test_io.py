import datetime
import pathlib
import pytest
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import TEMPLATE, load_target, stale_rules_warning, target_file, write_template
from Heimdall.HeimdallTarget import DNS, HTTP, Target

TODAY = datetime.date(2026, 12, 22)

GOOD = '''
platform = "independent"
program_url = "https://example.com/security"
rules_checked = 2026-12-20
notes = """Example program."""

[scope]
include = ["*.example.com", "*.Example.NET."]
exclude = ["*.corp.example.com", "vpn.example.com"]
ip_ranges = ["192.0.2.0/24", "198.51.100.7", "2001:db8::/32"]

[rules]
allowed = ["passive", "dns", "http"]
headers = ["X-Bug-Bounty: me"]

[rules.rate_limits]
http = 5
'''


def write(tmp_path, text, name="acme"):
    path = tmp_path / name / "target.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def config(tmp_path):
    return HeimdallConfig(targets_path=tmp_path)


def load(tmp_path, text):
    write(tmp_path, text)
    return load_target("acme", config(tmp_path), today=TODAY)


def replace(old, new):
    assert GOOD.count(old) == 1
    return GOOD.replace(old, new)


# --- a good file ---

def test_a_good_file_is_read_into_a_target(tmp_path):
    target = load(tmp_path, GOOD)
    assert (target.name, target.path) == ("acme", str(tmp_path / "acme" / "target.toml"))
    assert (target.platform, target.program_url, target.rules_checked) == ("independent", "https://example.com/security", datetime.date(2026, 12, 20))
    # scope entries cleaned the same way as --scope: "*.Example.NET." -> "*.example.net"
    assert (target.scope, target.scope_exclude) == (["*.example.com", "*.example.net"], ["*.corp.example.com", "vpn.example.com"])
    assert target.ip_ranges == ["192.0.2.0/24", "198.51.100.7/32", "2001:db8::/32"]
    assert target.allowed == {"passive", "dns", "http"}
    assert (target.rate_limits, target.headers) == ({"http": 5.0}, ["X-Bug-Bounty: me"])
    assert target.notes == "Example program."


def test_a_kind_without_a_limit_has_none(tmp_path):
    target = load(tmp_path, GOOD)
    assert (target.rate_limit(HTTP), target.rate_limit(DNS)) == (5.0, None)     # Bifrost's decision BF11: no limit over everything


def test_a_file_with_the_old_overall_limit_says_what_to_write_instead(tmp_path):
    with pytest.raises(ValueError, match=r"target.toml: rules.max_rate isn't used any more.*http = 10 under \[rules.rate_limits\]"):
        load(tmp_path, replace('headers = ["X-Bug-Bounty: me"]', 'max_rate = 50'))


def test_the_optional_fields_can_be_left_out(tmp_path):
    target = load(tmp_path, 'rules_checked = 2026-12-20\n[scope]\ninclude = ["*.example.com"]\n[rules]\nallowed = []\n')
    assert (target.platform, target.program_url, target.notes, target.scope_exclude, target.ip_ranges) == (None, None, "", [], [])
    assert (target.allowed, target.rate_limits, target.headers) == (frozenset(), {}, [])


# --- finding the file ---

def test_a_name_means_the_folder_in_targets_path_and_a_path_is_used_as_it_is(tmp_path):
    assert target_file("acme", config(tmp_path)) == tmp_path / "acme" / "target.toml"
    assert target_file("other/place.toml", config(tmp_path)) == pathlib.Path("other/place.toml")
    path = write(tmp_path / "elsewhere", GOOD, name="beta")
    assert load_target(str(path), config(tmp_path), today=TODAY).name == "beta"     # the folder's name


@pytest.mark.parametrize("name", ["Acme", ".hidden", "..", "a b", "-x", ""])
def test_a_name_that_isnt_a_plain_folder_name_is_refused(tmp_path, name):
    with pytest.raises(ValueError, match="isn't a target name"):
        target_file(name, config(tmp_path))


def test_a_missing_target_says_how_to_create_it(tmp_path):
    with pytest.raises(ValueError, match=r"no target file at .*acme/target.toml; create one with `heimdall new acme`"):
        load_target("acme", config(tmp_path))


def test_a_file_that_isnt_toml_is_refused_with_its_path(tmp_path):
    with pytest.raises(ValueError, match=r"target.toml isn't valid TOML"):
        load(tmp_path, "this is = not [toml")


# --- every check names the file and the field ---

@pytest.mark.parametrize("text, message", [
    (replace('platform = "independent"', 'platfrom = "independent"'), r"unknown key \['platfrom'\]"),
    (replace("headers = [\"X", "haeders = [\"X"), r"unknown key \['rules.haeders'\]"),
    (replace('ip_ranges = [', 'ipranges = ['), r"unknown key \['scope.ipranges'\]"),
    (replace("rules_checked = 2026-12-20\n", ""), "rules_checked .* needs to be a date"),
    (replace("rules_checked = 2026-12-20", 'rules_checked = "2026-12-20"'), "rules_checked .* needs to be a date"),
    (replace("rules_checked = 2026-12-20", "rules_checked = 2026-12-20T10:00:00"), "rules_checked .* needs to be a date"),
    (replace("rules_checked = 2026-12-20", "rules_checked = 2026-12-23"), "is in the future"),
    (replace("[scope]", "[scoop]"), "unknown key"),
    (replace('include = ["*.example.com", "*.Example.NET."]', "include = []"), "scope.include needs at least one entry"),
    (replace('include = ["*.example.com", "*.Example.NET."]', 'include = "*.example.com"'), "scope.include .* needs to be a list of texts"),
    (replace('"*.Example.NET."', '"api-*.example.net"'), "not a domain with a registrable part"),
    (replace('"*.Example.NET."', '"*.com"'), "not a domain with a registrable part"),
    (replace('"vpn.example.com"', '"vpn.example.org"'), "not inside any scope entry"),
    (replace('"198.51.100.7"', '"198.51.100.300"'), "scope.ip_ranges entry '198.51.100.300'"),
    (replace('allowed = ["passive", "dns", "http"]\n', ""), "rules.allowed is missing"),
    (replace('"http"]', '"htp"]'), r"kinds Heimdall doesn't know: \['htp'\]"),
    (replace("http = 5", "http = 0"), "rules.rate_limits.http .* above 0"),
    (replace("http = 5", "http = true"), "rules.rate_limits.http .* above 0"),
    (replace("http = 5", 'http = "5"'), "rules.rate_limits.http .* above 0"),
    (replace("http = 5", "http = -1"), "rules.rate_limits.http .* above 0"),
    (replace("http = 5", "passive = 5"), "rules.rate_limits.passive"),
    (replace("http = 5", "ftp = 5"), "rules.rate_limits.ftp"),
    (replace('headers = ["X-Bug-Bounty: me"]', 'headers = ["no colon"]'), "rules.headers contains entries that aren't"),
    (replace('notes = """Example program."""', "notes = 5"), "notes .* needs to be a text"),
])
def test_a_mistake_is_refused_naming_the_file_and_the_field(tmp_path, text, message):
    with pytest.raises(ValueError, match=message) as error:
        load(tmp_path, text)
    assert str(error.value).startswith(str(tmp_path / "acme" / "target.toml") + ":") or "isn't valid TOML" in str(error.value)


def test_a_missing_section_is_named(tmp_path):
    with pytest.raises(ValueError, match=r"the \[rules\] section is missing"):
        load(tmp_path, 'rules_checked = 2026-12-20\n[scope]\ninclude = ["*.example.com"]\n')


# --- stale rules ---

def test_rules_older_than_the_limit_give_a_warning_with_the_file_to_update(tmp_path):
    target = load(tmp_path, GOOD)       # checked 2026-12-20
    assert stale_rules_warning(target, 30, today=datetime.date(2027, 1, 19)) is None     # 30 days: still fine
    warning = stale_rules_warning(target, 30, today=datetime.date(2027, 1, 20))
    assert warning.startswith("warning: acme's rules were last checked 31 days ago (2026-12-20)")
    assert target.path in warning


# --- the template ---

def test_the_template_is_written_once_with_todays_date(tmp_path):
    path = write_template("acme", config(tmp_path), today=TODAY)
    assert path == tmp_path / "acme" / "target.toml"
    assert "rules_checked = 2026-12-22" in path.read_text()
    with pytest.raises(ValueError, match="already exists"):
        write_template("acme", config(tmp_path), today=TODAY)


def test_an_unfilled_template_is_refused_until_the_scope_is_filled_in(tmp_path):
    write_template("acme", config(tmp_path), today=TODAY)
    with pytest.raises(ValueError, match="scope.include needs at least one entry"):
        load_target("acme", config(tmp_path), today=TODAY)


def test_a_filled_in_template_loads_and_allows_nothing_until_rules_are_filled_in(tmp_path):
    # the template's comments and layout are valid TOML: only the scope needs filling in for it to load
    path = write_template("acme", config(tmp_path), today=TODAY)
    path.write_text(path.read_text().replace("include = []", 'include = ["*.example.com"]'))
    target = load_target("acme", config(tmp_path), today=TODAY)
    assert (target.scope, target.allowed, target.rate_limits) == (["*.example.com"], frozenset(), {})


def test_uncommenting_the_rate_limits_in_the_template_keeps_the_headers_in_rules(tmp_path):
    # TOML puts every key after a [section] line into that section: the template keeps headers above [rules.rate_limits]
    text = TEMPLATE.format(name="acme", today=TODAY).replace("include = []", 'include = ["*.example.com"]')
    text = text.replace("# [rules.rate_limits]\n# http = 10", "[rules.rate_limits]\nhttp = 5").replace("headers = []", 'headers = ["X-Bug-Bounty: me"]')
    target = load(tmp_path, text)
    assert (target.headers, target.rate_limits) == (["X-Bug-Bounty: me"], {"http": 5.0})


@pytest.mark.parametrize("name", ["Acme", "../x", "a/b"])
def test_new_refuses_a_name_that_isnt_a_folder_name(tmp_path, name):
    with pytest.raises(ValueError, match="isn't a target name"):
        write_template(name, config(tmp_path), today=TODAY)


def test_a_programs_scope_is_taken_as_written_exact_hosts_included(tmp_path):
    target = load(tmp_path, replace('include = ["*.example.com", "*.Example.NET."]', 'include = ["*.example.com", "example.com", "shop.example.net"]'))
    assert target.scope == ["*.example.com", "example.com", "shop.example.net"]


# --- the logic review of 2026-12-25 ---

def test_a_target_has_its_folders_name_however_the_path_is_written(tmp_path, monkeypatch):
    write(tmp_path, GOOD)
    monkeypatch.chdir(tmp_path / "acme")
    assert [load_target(path, config(tmp_path), today=TODAY).name for path in ("target.toml", "./target.toml", "../acme/target.toml")] == ["acme"] * 3


@pytest.mark.parametrize("rate", ["inf", "nan", "-inf"])
def test_a_rate_that_is_no_number_of_requests_is_refused(tmp_path, rate):
    with pytest.raises(ValueError, match="rules.rate_limits.http"):
        load(tmp_path, replace("http = 5", f"http = {rate}"))


def test_a_name_that_would_be_read_as_a_file_cant_be_made(tmp_path):
    with pytest.raises(ValueError, match="ends in .toml"):
        write_template("acme.toml", config(tmp_path))
