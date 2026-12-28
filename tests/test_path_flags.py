# The path scope in every module that asks for web pages, or reads what was asked: the same two settings, checked the same way
# (commonPathScope in the vault). What each module does with them is in its own tests.
import datetime
import importlib
import json
import pytest
from Heimdall.HeimdallRules import rules_for
from common.path_scope import PathScope

MODULES = ("Muninn", "Eidolon", "Kuebiko", "Charon")
FILE = f'''rules_checked = {datetime.date.today()}
[scope]
include = ["*.example.com"]
[[scope.paths]]
sites = ["shop.example.com"]
include = ["/api"]
[[scope.paths]]
sites = ["*"]
exclude = ["/contact"]
[rules]
allowed = ["passive", "dns", "http"]
[rules.rate_limits]
http = 10
dns = 200
'''


@pytest.fixture
def target(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(FILE)
    return str(tmp_path / "acme" / "target.toml")


@pytest.fixture(params=MODULES)
def module(request, tmp_path):
    cli = importlib.import_module(f"{request.param}.{request.param}CLI")
    (tmp_path / "settings.json").write_text("{}")

    def built(*flags, settings=None):
        (tmp_path / "settings.json").write_text(json.dumps(settings or {}))
        args = cli.parse_args(["in.json", "-c", str(tmp_path / "settings.json"), *flags])
        config = cli.build_config(args)
        paths = cli.build_paths(args, config) if request.param == "Kuebiko" else cli.build_rules(args, config).paths
        return config, paths
    return built


def test_the_flags_are_cleaned_and_reach_the_rules(module):
    config, paths = module("--scope", "*.example.com", "--path-scope", "https://Shop.example.com/api/*", "*/start", "--path-exclude", "*/contact/")
    assert (config.path_scope, config.path_exclude) == (["shop.example.com/api", "*/start"], ["*/contact"])
    assert paths == (PathScope(("shop.example.com/api", "*/start"), ("*/contact",)),)
    assert module("--scope", "*.example.com")[1] == ()


@pytest.mark.parametrize("flags, message", [
    (("--path-scope", "shop.example.org/api"), "path_scope: shop.example.org/api is about a site that isn't in scope"),
    (("--path-exclude", "shop.example.org/api"), "path_exclude: shop.example.org/api is about a site that isn't in scope"),
    (("--scope-exclude", "shop.example.com", "--path-scope", "shop.example.com/api"), "is about a site that isn't in scope"),
    (("--path-scope", "shop.example.com"), "has no path"), (("--path-exclude", "*/"), "closes off everything"),
])
def test_a_mistake_in_them_is_refused(module, flags, message):
    with pytest.raises(ValueError, match=message):
        module("--scope", "*.example.com", *flags)


def test_with_a_target_an_address_needs_a_yes_from_both(module, target):
    targets = PathScope(("shop.example.com/api",), ("*/contact",))
    assert module("--target", target)[1] == (targets,)
    config, paths = module("--target", target, "--path-scope", "shop.example.com/api/v1")
    assert config.path_scope == ["shop.example.com/api/v1"] and paths == (PathScope(("shop.example.com/api/v1",)), targets)
    with pytest.raises(ValueError, match="--path-scope can only narrow it"):
        module("--target", target, "--path-scope", "shop.example.com/admin")


def test_the_config_file_counts_too(module, target):
    settings = {"path_exclude": ["*/old", "www.example.org/x"]}         # the second is about another target
    assert module("--target", target, settings=settings)[0].path_exclude == ["*/old"]


def test_path_rules_need_a_scope():
    from Kuebiko.KuebikoConfig import KuebikoConfig       # the only one of them that works without a scope
    for setting in ("path_scope", "path_exclude"):
        with pytest.raises(ValueError, match=f"{setting} needs a scope"):
            KuebikoConfig(**{setting: ["*/x"]})
