import json
import zipfile
import pytest
from Kuebiko import KuebikoIO
from Kuebiko.KuebikoIO import Pages, read_web, write_result
from Kuebiko.KuebikoResults import INTERRUPTED, Input, KuebikoResult, ListUsed, Product, Sign, Site
from Kuebiko.tests.helpers import web_file, web_site
from common.exit_codes import WrongInput


def test_reading_a_site(tmp_path):
    site = web_site("http://example.com/", final_url="https://www.example.com/home", status=403, headers={"Server": "nginx"}, cookies=["a=1; Path=/"], title="Home", page="abc", firewall="Akamai",
                    favicon={"url": "https://www.example.com/favicon.ico", "sha256": "s", "mmh3": -5, "md5": "m"}, certificate={"subject": "CN=a", "issuer": "CN=b"})
    read = read_web(web_file(tmp_path, site, web_site("https://silent.example.com/", status=None, final_url=None, error="refused"), pages={"abc": b"<html>"}, complete=False))
    [one] = read.sites
    assert (one.name, one.asked, one.url, one.status, one.firewall) == ("example.com", "http://example.com/", "https://www.example.com/home", 403, "Akamai")
    assert (one.headers, one.cookies, one.title, one.page) == ((("server", "nginx"),), ("a=1; Path=/",), "Home", "abc")
    assert (one.icon_md5, one.icon_mmh3, one.subject, one.issuer) == ("m", -5, "CN=a", "CN=b")
    assert (read.silent, read.complete, read.generated_at, read.pages_path) == (1, False, "2026-12-25T10:00:00Z", str(tmp_path / "web.pages.zip"))


def test_a_site_with_little_on_it(tmp_path):
    # and an icon from before Muninn wrote its MD5 down
    old = web_site(favicon={"url": "u", "sha256": "s", "mmh3": 7}, certificate={"subject": "", "issuer": ""})
    first, second = read_web(web_file(tmp_path, old, web_site(final_url=None))).sites
    assert (first.icon_md5, first.icon_mmh3, first.subject, first.issuer) == (None, 7, None, None)
    assert (second.url, second.icon_mmh3) == ("https://www.example.com/", None)


@pytest.mark.parametrize("text, message", [
    ("{", "isn't valid JSON"), ("[]", "isn't a web.json"), ('{"format": "resolved", "format_version": 1, "sites": []}', "isn't a web.json"), ('{"format": "web", "format_version": 1}', "isn't a web.json"),
    ('{"format": "web", "format_version": 2, "sites": []}', "reads up to version 1"), ('{"format": "web", "format_version": 0, "sites": []}', "version 0"),
    ('{"format": "web", "format_version": true, "sites": []}', "version True"), ('{"format": "web", "format_version": 1, "sites": [{}]}', "isn't shaped like"),
    ('{"format": "web", "format_version": 1, "sites": [3]}', "isn't shaped like"),
])
def test_a_file_that_isnt_right_is_one_clear_line(tmp_path, text, message):
    (tmp_path / "web.json").write_text(text)
    with pytest.raises(WrongInput, match=message):
        read_web(tmp_path / "web.json")


def test_the_pages_are_only_looked_for_next_to_the_file(tmp_path):
    (tmp_path / "run").mkdir()
    with zipfile.ZipFile(tmp_path / "other.zip", "w") as other:
        other.writestr("abc", "secret")
    assert read_web(web_file(tmp_path / "run", pages_file="../other.zip")).pages_path is None
    assert read_web(web_file(tmp_path / "run", pages_file="gone.zip")).pages_path is None
    assert read_web(web_file(tmp_path / "run")).pages_path is None


def test_reading_a_page(tmp_path, monkeypatch):
    read = read_web(web_file(tmp_path, pages={"abc": b"<html>one</html>"}))
    pages = Pages(read.pages_path)
    assert (pages.read("abc"), pages.read("other")) == (b"<html>one</html>", None)
    monkeypatch.setattr(KuebikoIO, "MOST_OF_A_PAGE", 6)
    assert pages.read("abc") == b"<html>"
    pages.close()
    nothing = Pages(None)
    assert nothing.read("abc") is None
    nothing.close()


def test_a_damaged_page_costs_only_that_page_and_a_damaged_file_is_said(tmp_path):
    read = read_web(web_file(tmp_path, pages={"abc": b"one" * 200, "def": b"two"}))
    whole = (tmp_path / "web.pages.zip").read_bytes()
    (tmp_path / "web.pages.zip").write_bytes(whole[:35] + b"\xff\xff\xff" + whole[38:])
    pages = Pages(read.pages_path)
    assert (pages.read("abc"), pages.read("def")) == (None, b"two")
    (tmp_path / "web.pages.zip").write_bytes(b"no zip")
    with pytest.raises(WrongInput, match="pages.*can't be read"):
        Pages(read.pages_path)


def result(**more):
    nginx = Product("Nginx", ["1.24.0"], "cpe:2.3:a:f5:nginx", ["Web servers"], signs=[Sign("header", "server", "nginx/1.24.0", "webappanalyzer")])
    sites = [Site("b.example.com", "https://b.example.com/", 200, ["https://b.example.com/"], products=[nginx, Product("Hidden", ["3"], shown=False)]),
             Site("a.example.com", "https://a.example.com/", 200, products=[Product("Nginx"), Product("PHP", implied_by=["WordPress"])]), Site("a.example.com", "http://a.example.com/", 404, products=[Product("Hidden", shown=False)])]
    return KuebikoResult(Input("web.json", [], "2026-12-25T10:00:00Z", silent=2, pages_path="web.pages.zip"), sites, [ListUsed("webappanalyzer", "abc", "2026-12-23", 10)], "f00", out_of_scope=1, **more)


def test_writing_the_result(tmp_path):
    path = tmp_path / "new" / "technologies.json"
    write_result(result(), path)
    data = json.loads(path.read_text())
    assert list(data)[:2] == ["format", "format_version"] and (data["format"], data["format_version"]) == ("technologies", 1)
    assert (data["complete"], data["stop_reason"], data["unchecked"], data["signatures"]) == (True, None, 0, "f00")
    assert data["input"] == {"path": "web.json", "format": "web", "generated_at": "2026-12-25T10:00:00Z", "complete": True, "silent": 2, "out_of_scope": 1, "pages": True}
    assert data["lists"] == [{"name": "webappanalyzer", "version": "abc", "date": "2026-12-23", "signatures": 10}]
    assert data["summary"] == {"sites": 3, "recognised": 2, "products": 2, "with_version": 1}       # the hidden one doesn't count
    assert [site["url"] for site in data["sites"]] == ["http://a.example.com/", "https://a.example.com/", "https://b.example.com/"]
    assert data["sites"][2]["products"][0] == {"name": "Nginx", "versions": ["1.24.0"], "cpe": "cpe:2.3:a:f5:nginx", "kinds": ["Web servers"], "certainty": 100, "shown": True, "implied_by": [],
                                              "signs": [{"where": "header", "name": "server", "found": "nginx/1.24.0", "source": "webappanalyzer", "certainty": 100}]}
    assert [one.name for one in path.parent.iterdir()] == ["technologies.json"]


def test_a_stopped_run_says_so_and_no_path_writes_nothing(tmp_path):
    write_result(result(stop_reason=INTERRUPTED, unchecked=4), tmp_path / "t.json")
    data = json.loads((tmp_path / "t.json").read_text())
    assert (data["complete"], data["stop_reason"], data["unchecked"]) == (False, "interrupted", 4)
    write_result(result(), None)


def test_text_that_isnt_valid_doesnt_end_a_run(tmp_path):
    odd = result()
    odd.sites[0].notes.append("half a \ud800 character")
    write_result(odd, tmp_path / "t.json")
    assert json.loads((tmp_path / "t.json").read_text())["sites"][2]["notes"] == ["half a ? character"]
