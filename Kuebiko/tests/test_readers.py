import json
import pytest
from Kuebiko import KuebikoIcons, KuebikoOwn, KuebikoRecog, KuebikoWebappanalyzer
from Kuebiko.KuebikoSignatures import Clue, Implied, product_cpe
from Kuebiko.KuebikoWebappanalyzer import is_plain, tagged

# The signatures here are made up; the shapes are those of the public lists


@pytest.mark.parametrize("text, product", [
    ("cpe:2.3:a:acme:pagemaker:*:*:*:*:*:*:*:*", "cpe:2.3:a:acme:pagemaker"), ("cpe:/a:Acme:Http_Server:{service.version}", "cpe:2.3:a:acme:http_server"), ("cpe:/h:acme:box:-", "cpe:2.3:h:acme:box"),
    ("cpe:2.3:o:acme:os", "cpe:2.3:o:acme:os"), ("cpe:/a:acme:a\\:b:1", "cpe:2.3:a:acme:a\\:b"),
    ("cpe:/a:acme", None), ("cpe:2.3:a:acme:*", None), ("cpe:/a:-:thing", None), ("cpe:2.3:x:acme:thing", None), ("cpe", None), ("", None), ("nonsense:a:b:c", None), (None, None), (5, None),
])
def test_a_products_cpe_in_one_way(text, product):
    assert product_cpe(text) == product


# --- webappanalyzer ---

@pytest.mark.parametrize("text, parts", [
    ("abc", ("abc", "", 100)), ("a;b", ("a;b", "", 100)), ("a\\;version:\\1", ("a", "\\1", 100)), ("a\\;confidence:50\\;version:\\1?x:y", ("a", "\\1?x:y", 50)),
    ("\\;confidence:0", ("", "", 0)), ("a\\;confidence:250", ("a", "", 100)), ("a\\;odd", ("a", "", 100)),
])
def test_what_a_pattern_carries(text, parts):
    assert tagged(text) == parts


def read_one(**entry):
    [found] = KuebikoWebappanalyzer.read({"X": {"cats": [1]} | entry}, {"1": {"name": "CMS"}, "2": {"name": "Blogs"}}).signatures
    return found


@pytest.mark.parametrize("entry, clues", [
    ({"headers": {"X-Made-By": ""}}, [Clue("header", "X-Made-By")]), ({"headers": {" x-odd:": "a\\;version:\\1"}}, [Clue("header", "x-odd", "a", "\\1")]),
    ({"cookies": {"sid": "^x"}}, [Clue("cookie", "sid", "^x")]), ({"meta": {"generator": ["a", "b"]}}, [Clue("meta", "generator", "a"), Clue("meta", "generator", "b")]),
    ({"scriptSrc": ["a\\;confidence:40", "b"]}, [Clue("script", None, "a", certainty=40), Clue("script", None, "b")]), ({"scriptSrc": "a"}, [Clue("script", None, "a")]),
    ({"scripts": ["a"]}, [Clue("inline script", None, "a")]), ({"html": ["a"]}, [Clue("html", None, "a")]), ({"text": ["a"]}, [Clue("text", None, "a")]), ({"css": ["a"]}, [Clue("style", None, "a")]),
    ({"url": ["a"]}, [Clue("address", None, "a")]), ({"certIssuer": "Acme"}, [Clue("certificate issuer", None, "Acme")]),
    ({"dom": "#a"}, [Clue("element", "#a")]), ({"dom": ["#a\\;confidence:30", ".b"]}, [Clue("element", "#a", certainty=30), Clue("element", ".b")]),
    ({"dom": {"#a": {"exists": "\\;confidence:60"}}}, [Clue("element", "#a", certainty=60)]),
    ({"dom": {"#a": {"text": "v([\\d.]+)\\;version:\\1"}}}, [Clue("element", "#a", "v([\\d.]+)", "\\1")]), ({"dom": {"#a": {"text": ""}}}, [Clue("element", "#a", "\\S")]),
    ({"dom": {"img": {"attributes": {"SRC": "x", "alt": ""}}}}, [Clue("element", "img", "x", attribute="src"), Clue("element", "img", None, attribute="alt")]),
    ({"dom": {"#a": {"properties": {"_x": ""}}}, "js": {"x.version": ""}, "xhr": ["a"], "dns": {"TXT": "x"}, "probe": {"/a": ""}, "robots": ["b"]}, []),      # needs a browser, or another request
])
def test_every_place_webappanalyzer_looks(entry, clues):
    assert list(read_one(**entry).clues) == clues


def test_what_else_a_technology_says():
    found = read_one(cpe="cpe:2.3:a:acme:x:*", implies=["PHP", "Y\\;confidence:50\\;version:2"], requires=["Z"], requiresCategory=[2, 99], excludes="W", cats=[1, 99])
    assert (found.product, found.source, found.cpe, found.kinds) == ("X", "webappanalyzer", "cpe:2.3:a:acme:x", ("CMS",))
    assert found.implies == (Implied("PHP"), Implied("Y", 50, "2")) and (found.needs, found.needs_kinds, found.excludes) == (("Z",), ("Blogs",), ("W",))


def test_an_entry_that_cant_be_read_costs_only_itself():
    found = KuebikoWebappanalyzer.read({"Bad": {"headers": ["no names"]}, "Worse": {"scriptSrc": [5]}, "Odd": {"html": ["a\\;confidence:lots"]}, "None": None, "Good": {"cats": [1], "html": ["a"]}}, {"1": {"name": "CMS"}})
    assert [one.product for one in found.signatures] == ["Good"] and [one.split(":")[0] for one in found.refused] == ["Bad", "Worse", "Odd", "None"]


@pytest.mark.parametrize("name, plain", [("PHPSESSID", True), ("connect.sid", True), ("a-b:c", True), ("SESS[a-f0-9]{32}", False), ("a|b", False), ("_ga_*", False)])
def test_a_cookies_name_or_a_pattern_for_names(name, plain):
    assert is_plain(name) is plain
    [found] = read_one(cookies={name: ""}).clues
    assert found.name == name and (found.name_pattern is None) is plain
    assert read_one(headers={name: ""}).clues[0].name_pattern is None


def test_the_pattern_for_a_cookies_name():
    assert [read_one(cookies={name: ""}).clues[0].name_pattern for name in ("SESS[a-f0-9]{32}", "_ga_*")] == ["^(?:SESS[a-f0-9]{32})$", "^(?:_ga_.*)$"]


# --- Recog ---

def recog(file, params, pattern="^x/(.*)$"):
    entry = "".join(f'<param pos="{pos}" name="{name}"' + (f' value="{value}"' if value is not None else "") + "/>" for pos, name, value in params)
    return KuebikoRecog.read({file: f'<fingerprints><fingerprint pattern="{pattern}">{entry}</fingerprint></fingerprints>'.encode()})


def test_one_entry_about_software_its_system_and_its_device():
    found = recog("http_servers.xml", [(0, "service.vendor", "Acme"), (0, "service.product", "Server"), (1, "service.version", None), (0, "service.cpe23", "cpe:/a:acme:server:{service.version}"),
                                       (0, "os.vendor", "Acme"), (0, "os.product", "AcmeOS"), (0, "os.version", "7"), (0, "hw.vendor", "Acme"), (0, "hw.device", "Router"), (0, "hw.certainty", "0.5")]).signatures
    assert [(one.product, one.source, one.kinds, one.cpe) for one in found] == [("Acme Server", "recog", (), "cpe:2.3:a:acme:server"), ("AcmeOS", "recog", ("Operating systems",), None), ("Acme Router", "recog", ("Router",), None)]
    assert [one.clues for one in found] == [(Clue("header", "server", "^x/(.*)$", "\\1"),), (Clue("header", "server", "^x/(.*)$", "7"),), (Clue("header", "server", "^x/(.*)$", certainty=50),)]


@pytest.mark.parametrize("params", [
    [], [(0, "service.vendor", "Acme")], [(0, "os.vendor", "Acme"), (0, "os.device", "Router")], [(0, "hw.device", "Router")], [(1, "service.product", None)], [(0, "service.product", "A {b}")],
    [(0, "service.product", "A"), (0, "service.certainty", "0.0")],
])
def test_what_names_no_product(params):
    found = recog("html_title.xml", params)
    assert found.signatures == [] and found.refused == []


def test_a_device_whose_model_is_on_it_is_called_by_its_kind_and_a_name_isnt_said_twice():
    assert [one.product for one in recog("x509_subjects.xml", [(0, "hw.vendor", "Acme"), (1, "hw.product", None), (0, "hw.device", "Switch")]).signatures] == ["Acme Switch"]
    assert [one.product for one in recog("html_title.xml", [(0, "service.vendor", "Acme"), (0, "service.product", "ACME Portal")]).signatures] == ["ACME Portal"]


def test_a_version_that_is_made_of_others_is_left_out():
    [found] = recog("html_title.xml", [(0, "service.product", "A"), (0, "service.version", "{os.version}")]).signatures
    assert found.clues[0].version == ""


@pytest.mark.parametrize("file, clue", [
    ("http_cookies.xml", Clue("cookie", None, "^x")), ("html_title.xml", Clue("title", None, "^x")), ("http_wwwauth.xml", Clue("header", "www-authenticate", "^x")),
    ("http_xpoweredby.xml", Clue("header", "x-powered-by", "^x")), ("apache_modules.xml", Clue("header", "server", "^x", pieces=True)), ("x509_subjects.xml", Clue("certificate subject", None, "^x")),
    ("x509_issuers.xml", Clue("certificate issuer", None, "^x")),
])
def test_where_each_file_of_recog_looks(file, clue):
    [found] = recog(file, [(0, "service.product", "A")], "^x").signatures
    assert found.clues == (clue,)


def test_an_icon_is_looked_up_by_its_whole_hash():
    one, two = "0" * 32, "ab" * 16
    [found] = recog("favicons.xml", [(0, "service.product", "A")], f"^(?:{one}|{two})$").signatures
    assert found.clues == (Clue("icon", None, f"md5:{one}"), Clue("icon", None, f"md5:{two}"))


def test_an_apache_module_is_a_kind_of_its_own_and_an_odd_entry_costs_only_itself():
    [found] = recog("apache_modules.xml", [(0, "service.component.product", "mod_x"), (1, "service.component.version", None)]).signatures
    assert (found.product, found.kinds, found.clues[0].version) == ("mod_x", ("Web server extensions",), "\\1")
    read = KuebikoRecog.read({"html_title.xml": b'<f><fingerprint/><fingerprint pattern="a"><param pos="x" name="n"/></fingerprint><fingerprint pattern="b"><param pos="0" name="service.product" value="B"/></fingerprint></f>'})
    assert [one.product for one in read.signatures] == ["B"] and len(read.refused) == 2


# --- icons ---

def test_reading_the_icons():
    text = '''info:
  name: favicon-detection
matchers:
      - type: dsl
        name: "one-thing"
        dsl:
          - "status_code==200 && (\\"123456789\\" == mmh3(base64_py(body)))"
      - type: dsl
        name: other
        dsl:
          - 'status_code==200 && ("-987654321" == mmh3(base64_py(body)))'
          - "status_code==200 && (\\"5\\" == mmh3(base64_py(body)) || \\"6\\" == mmh3(base64_py(body)))"
      - type: dsl
        name: "one-thing"
        dsl:
          - "status_code==200 && (\\"7\\" == mmh3(base64_py(body)))"
          - "status_code==200 && (\\"7\\" == mmh3(base64_py(body)))"
'''
    assert [(one.product, one.source, [clue.pattern for clue in one.clues]) for one in KuebikoIcons.read(text).signatures] == [
        ("one-thing", "nuclei icons", ["mmh3:123456789", "mmh3:7"]), ("other", "nuclei icons", ["mmh3:-987654321", "mmh3:5", "mmh3:6"])]
    assert KuebikoIcons.read("<html>404</html>").signatures == []


# --- our own ---

def own(tmp_path, data):
    path = tmp_path / "own.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return KuebikoOwn.read(path)


def test_reading_our_own_list(tmp_path):
    found = own(tmp_path, {"products": {"Mine": {"kinds": ["CMS"], "needs_kinds": ["Blogs"], "headers": {"X-Mine": ""}}}, "same": {"mine cms": "Mine"},
                           "leave_out": [{"product": "Bad", "where": "html", "because": "it fits everything"}, {"product": "Worse", "because": "gone"}]})
    [mine] = found.signatures
    assert (mine.product, mine.source, mine.kinds, mine.needs_kinds, mine.clues) == ("Mine", "own", ("CMS",), ("Blogs",), (Clue("header", "X-Mine"),))
    assert (found.same, found.leave_out) == ({"mine cms": "Mine"}, [("Bad", "html"), ("Worse", None)])
    assert len(found.version) == 12 and found.version != own(tmp_path, {}).version


@pytest.mark.parametrize("data, message", [
    ("{", "own.json, our own list"), ("[]", "needs to be an object"), ({"product": {}}, "needs to be an object"), ({"products": {"A": {"header": {}}}}, "A has fields that don't exist: header"),
    ({"products": {"A": {"scriptSrc": [1]}}}, "A: "), ({"products": []}, "own list"), ({"same": {"a": 1}}, "same needs"), ({"leave_out": [{"product": "A"}]}, "because"), ({"leave_out": [{"because": "A"}]}, "product"),
    ({"leave_out": [{"product": "A", "because": "b", "where": "somewhere"}]}, "where needs to be one of"), ({"leave_out": [{"product": "A", "because": "b", "place": "html"}]}, "leave_out needs"),
])
def test_a_mistake_in_our_own_list_is_said(tmp_path, data, message):
    with pytest.raises(ValueError, match=message):
        own(tmp_path, data)


def test_the_list_that_comes_with_kuebiko_can_be_read():
    from Kuebiko.KuebikoConfig import KuebikoConfig
    KuebikoOwn.read(KuebikoConfig().own_list)
