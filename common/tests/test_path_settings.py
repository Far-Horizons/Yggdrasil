import pytest
from common.path_settings import check_path_sites, clean_path, clean_path_entries, clean_path_entry, reaches

SCOPE = ["*.example.com", "example.net"]


@pytest.mark.parametrize("entry, clean", [
    ("shop.example.com/api", "shop.example.com/api"),
    (" https://Shop.Example.com/API/* ", "shop.example.com/API"),       # a path keeps its capitals
    ("HTTP://shop.example.com/api/", "shop.example.com/api"),
    ("*.example.com/api", "*.example.com/api"),
    ("*/contact/", "*/contact"),
    ("*/", "*/"),
    ("shop.example.com/*", "shop.example.com/"),
])
def test_an_entry_is_cleaned(entry, clean):
    assert clean_path_entry("path_scope", entry) == clean


@pytest.mark.parametrize("entry", ["/contact", "shop.example.com:8443/api", "shop_.example.com/api", "api-*.example.com/x", "**/x", "ftp://shop.example.com/x", "https:///x"])
def test_an_entry_needs_a_site(entry):
    with pytest.raises(ValueError, match="path_scope: .*has to begin with a site"):
        clean_path_entry("path_scope", entry)


def test_a_name_alone_belongs_in_the_domain_scope():
    with pytest.raises(ValueError, match="has no path.*domain scope"):
        clean_path_entry("path_scope", "https://shop.example.com")
    with pytest.raises(ValueError, match="isn't a text"):
        clean_path_entry("path_scope", 7)


@pytest.mark.parametrize("path, clean", [
    ("/api", "/api"), ("/api/", "/api"), ("/api/*", "/api"), ("/api/*/*", "/api"), ("/api//", "/api"), ("//api", "/api"), ("/", "/"), ("/*", "/"),
    (" /contact us ", "/contact us"), ("/caf%C3%A9", "/café"), ("/a\\b", "/a/b"), ("/*contact*", "/*contact*"), ("/contact*", "/contact*"), ("/a/**/b", "/a/*/b"),
])
def test_a_path_is_cleaned(path, clean):
    assert clean_path("paths", path) == clean


@pytest.mark.parametrize("path, why", [("api", "begins with a slash"), ("", "begins with a slash"), (None, "begins with a slash"), ("/x?page=1", "has a \\?"), ("/x#top", "has a \\?"),
                                       ("/a/../b", "\\. or \\.\\."), ("/%2e%2e/b", "\\. or \\.\\."), ("/a/.", "\\. or \\.\\.")])
def test_a_path_that_cant_be_one_is_refused(path, why):
    with pytest.raises(ValueError, match=f"paths: .*{why}"):
        clean_path("paths", path)


def test_a_list_is_cleaned_and_has_everything_once():
    assert clean_path_entries("path_scope", ["*/a/", "*/a", "*/b"]) == ["*/a", "*/b"]
    assert clean_path_entries("path_scope", []) == [] and clean_path_entries("path_scope", ["*/"]) == ["*/"]
    with pytest.raises(ValueError, match="must be a list"):
        clean_path_entries("path_scope", "*/a")


def test_a_whole_site_isnt_closed_with_a_path():
    with pytest.raises(ValueError, match="shop.example.com/ closes off everything"):
        clean_path_entries("path_exclude", ["*/a", "shop.example.com/*"], excluding=True)


@pytest.mark.parametrize("site, expected", [
    ("*", True), ("shop.example.com", True), ("example.net", True), ("*.example.com", True), ("*.shop.example.com", True), ("*.net", True),
    ("example.com", False), ("www.example.net", False), ("*.example.net", False), ("other.org", False),
    ("vpn.example.com", False), ("a.corp.example.com", False), ("*.corp.example.com", False),
])
def test_whether_a_rule_is_about_anything(site, expected):
    assert reaches(site, SCOPE, ["vpn.example.com", "*.corp.example.com"]) is expected


def test_a_rule_that_does_nothing_is_a_typo():
    check_path_sites("path_exclude", ["*/a", "shop.example.com/a"], SCOPE, None)
    with pytest.raises(ValueError, match="path_exclude: shp.example.org/a is about a site that isn't in scope"):
        check_path_sites("path_exclude", ["*/a", "shp.example.org/a"], SCOPE, None)
