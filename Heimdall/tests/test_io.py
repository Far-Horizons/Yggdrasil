import datetime
import pathlib
import pytest
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import TEMPLATE, load_target, stale_rules_warning, target_file, write_template
from Heimdall.HeimdallTarget import DNS, HTTP, PORT_SCAN, PartLimit, Target
from common.path_scope import PathScope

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
dns = 100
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
    assert (target.rate_limits, target.headers) == ({"dns": 100.0, "http": 5.0}, ["X-Bug-Bounty: me"])
    assert target.notes == "Example program."


def test_every_kind_has_its_own_limit(tmp_path):
    target = load(tmp_path, GOOD)
    assert (target.rate_limit(HTTP), target.rate_limit(DNS), target.rate_limit(PORT_SCAN)) == (5.0, 100.0, None)     # Bifrost's decision BF11: no limit over everything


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
    assert (target.scope, target.allowed, target.rate_limits) == (["*.example.com"], frozenset(), {"http": 10.0, "dns": 200.0})


def filled(more=()):
    text = TEMPLATE.format(name="acme", today=TODAY, http=10, dns=200)
    for old, new in (("include = []", 'include = ["*.example.com"]'), *more):
        assert text.count(old) == 1
        text = text.replace(old, new)
    return text


def test_the_rate_limits_in_the_template_leave_the_headers_in_rules(tmp_path):
    # TOML puts every key after a [section] line into that section: the template keeps headers above [rules.rate_limits]
    target = load(tmp_path, filled([("headers = []", 'headers = ["X-Bug-Bounty: me"]'), ("allowed = []", 'allowed = ["dns", "http"]')]))
    assert (target.headers, target.rate_limits) == (["X-Bug-Bounty: me"], {"http": 10.0, "dns": 200.0})


def test_the_template_has_the_rates_from_the_settings(tmp_path):
    path = write_template("acme", HeimdallConfig(targets_path=tmp_path, default_http_rate=2.5, default_dns_rate=1000), today=TODAY)
    assert "\nhttp = 2.5\ndns = 1000\n" in path.read_text()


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


# --- which parts of websites (decisions PA2, PA8) ---

def with_paths(*blocks):
    return replace("[rules]\n", "".join(f"[[scope.paths]]\n{block}\n\n" for block in blocks) + "[rules]\n")


def test_every_block_says_which_sites_it_is_for(tmp_path):
    target = load(tmp_path, with_paths('sites = ["Shop.example.com", "*.example.net"]\ninclude = ["/api/", "/cart/*"]\nexclude = ["/api/old"]', 'sites = ["*"]\nexclude = ["/Contact"]'))
    assert target.paths == PathScope(("shop.example.com/api", "shop.example.com/cart", "*.example.net/api", "*.example.net/cart"),
                                     ("shop.example.com/api/old", "*.example.net/api/old", "*/Contact"))
    assert load(tmp_path, GOOD).paths == PathScope()


@pytest.mark.parametrize("block, message", [
    ('include = ["/api"]', "scope.paths.sites is missing"),
    ('sites = []\ninclude = ["/api"]', "scope.paths.sites is missing"),
    ('sites = "*"\ninclude = ["/api"]', "scope.paths.sites .* needs to be a list of texts"),
    ('sites = ["*"]', r"the scope.paths of \* have no include and no exclude"),
    ('sites = ["*"]\ninclude = []', "no include and no exclude"),
    ('sites = ["*"]\ninclude = "/api"', "scope.paths.include .* needs to be a list of texts"),
    ('sites = ["*"]\nexlude = ["/api"]', r"unknown key \['scope.paths.exlude'\]"),
    ('sites = ["shop.example.com/x"]\ninclude = ["/api"]', "a path goes on a line of its own"),
    ('sites = ["shop.example.com"]\ninclude = ["api"]', "scope.paths.include has 'api': a path begins with a slash"),
    ('sites = ["shop.example.com"]\ninclude = [".evil.org/api"]', "a path begins with a slash"),
    ('sites = ["shop.example.com"]\nexclude = ["/"]', "closes off everything"),
    ('sites = ["shop.example.org"]\nexclude = ["/x"]', "shop.example.org/x is about a site that isn't in scope"),
    ('sites = ["shop.example.org"]\ninclude = ["/x"]', "shop.example.org/x is about a site that isn't in scope"),
    ('sites = ["vpn.example.com"]\ninclude = ["/x"]', "is about a site that isn't in scope"),        # excluded
    ('sites = ["*"]\nexclude = ["/x?page=2"]', "has a \\? or a # in it"),
])
def test_a_block_that_says_something_else_is_refused(tmp_path, block, message):
    with pytest.raises(ValueError, match=message):
        load(tmp_path, with_paths(block))


@pytest.mark.parametrize("written", ['paths = ["/api"]', 'paths = "/api"', "[scope.paths]\nsites = [\"*\"]"])
def test_paths_are_written_as_blocks(tmp_path, written):
    with pytest.raises(ValueError, match=r"each under a line \[\[scope.paths\]\]"):
        load(tmp_path, replace('ip_ranges = ["192.0.2.0/24", "198.51.100.7", "2001:db8::/32"]\n', written + "\n"))


def test_the_blocks_in_the_template_can_be_used_as_they_are(tmp_path):
    text = filled()
    begin, end = text.index("# [[scope.paths]]"), text.index("[rules]\n")
    text = text[:begin] + text[begin:end].replace("# ", "").replace("#\n", "\n") + text[end:]
    assert load(tmp_path, text).paths == PathScope(("shop.example.com/api",), ("*/contact",))


# --- limits within the general one (decision PA6 in commonPathScope) ---

def with_parts(*blocks, limits="http = 5"):
    return GOOD.replace("http = 5", limits) + "".join(f"\n[[rules.http_parts]]\n{block}\n" for block in blocks)


def test_a_limit_per_website_and_for_parts(tmp_path):
    target = load(tmp_path, with_parts('sites = ["Shop.example.com", "www.example.com"]\npaths = ["/api/", "/search"]\nrate = 1', 'sites = ["*.example.net"]\nrate = 0.5', limits="http = 20\nhttp_per_website = 5"))
    assert (target.rate_limits, target.http_per_website) == ({"dns": 100.0, "http": 20.0}, 5.0)
    assert target.http_parts == (PartLimit(PathScope(exclude=("shop.example.com/api", "shop.example.com/search", "www.example.com/api", "www.example.com/search")), 1.0),
                                 PartLimit(PathScope(exclude=("*.example.net/",)), 0.5))
    plain = load(tmp_path, GOOD)
    assert (plain.http_per_website, plain.http_parts) == (None, ())


@pytest.mark.parametrize("block, message", [
    ('paths = ["/api"]\nrate = 1', "rules.http_parts.sites is missing"),
    ('sites = ["www.example.com"]', "rules.http_parts.rate .* above 0"), ('sites = ["www.example.com"]\nrate = 0', "rules.http_parts.rate .* above 0"),
    ('sites = ["www.example.com"]\npaths = []\nrate = 1', "have an empty list of paths"),
    ('sites = ["www.example.com"]\npaths = "/api"\nrate = 1', "rules.http_parts.paths .* needs to be a list of texts"),
    ('sites = ["www.example.com"]\npaths = ["api"]\nrate = 1', "rules.http_parts.paths has 'api': a path begins with a slash"),
    ('sites = ["www.example.com/api"]\nrate = 1', "a path goes on a line of its own"),
    ('sites = ["www.example.org"]\nrate = 1', "is about a site that isn't in scope"), ('sites = ["vpn.example.com"]\nrate = 1', "is about a site that isn't in scope"),
    ('sites = ["www.example.com"]\nrates = 1', r"unknown key \['rules.http_parts.rates'\]"),
])
def test_a_part_that_says_something_else_is_refused(tmp_path, block, message):
    with pytest.raises(ValueError, match=message):
        load(tmp_path, with_parts(block))


def test_mistakes_in_the_other_limits(tmp_path):
    with pytest.raises(ValueError, match="rules.rate_limits.http_per_website .* above 0"):
        load(tmp_path, with_parts(limits="http_per_website = 0"))
    with pytest.raises(ValueError, match="or http_per_website"):
        load(tmp_path, with_parts(limits="per_website = 3"))
    with pytest.raises(ValueError, match=r"each under a line \[\[rules.http_parts\]\]"):
        load(tmp_path, replace('headers = ["X-Bug-Bounty: me"]', "http_parts = 5"))


def test_every_limit_in_the_template_can_be_used_as_it_is(tmp_path):
    text = filled()
    begin = text.index("# http_per_website")
    target = load(tmp_path, text[:begin] + "\n".join(line.removeprefix("# ") if "[" in line or "=" in line else line for line in text[begin:].splitlines()))
    assert (target.rate_limits, target.http_per_website, target.http_parts) == ({"http": 10.0, "dns": 200.0}, 5.0, (PartLimit(PathScope(exclude=("shop.example.com/api",)), 1.0),))


# --- a rate has to be there (decision PA11 in commonPathScope) ---

@pytest.mark.parametrize("gone, message", [
    ("http = 5", r"acme/target.toml: rules.rate_limits.http is missing, .* requests per second to all of the target's websites together.*http = 10 is a careful start"),
    ("dns = 100", r"acme/target.toml: rules.rate_limits.dns is missing, .* not the number a program states for its websites.*dns = 200 is a careful start"),
])
def test_a_kind_that_is_allowed_needs_a_rate(tmp_path, gone, message):
    with pytest.raises(ValueError, match=message):
        load(tmp_path, replace(gone, ""))


def test_a_limit_per_website_isnt_enough(tmp_path):
    with pytest.raises(ValueError, match="for which http_per_website isn't enough"):
        load(tmp_path, replace("http = 5", "http_per_website = 5"))


def test_what_is_recommended_is_a_setting(tmp_path):
    write(tmp_path, replace("http = 5", ""))
    with pytest.raises(ValueError, match="http = 3 is a careful start"):
        load_target("acme", HeimdallConfig(targets_path=tmp_path, default_http_rate=3), today=TODAY)


def test_a_kind_that_isnt_allowed_needs_none(tmp_path):
    assert load(tmp_path, GOOD.replace('"dns", "http"]', '"dns"]').replace("http = 5", "")).rate_limits == {"dns": 100.0}
    assert load(tmp_path, GOOD.replace('"dns", "http"]', '"port_scan"]').replace("http = 5\n", "").replace("dns = 100\n", "")).rate_limits == {}      # the port scanner's plan says what it needs
