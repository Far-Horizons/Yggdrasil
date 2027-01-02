import json
import pytest
from Argus import Argus
from Argus import ArgusConfig as config_module
from Argus.ArgusCLI import NOT_SETTINGS, build_config, parse_args, parse_since
from Argus.ArgusConfig import ArgusConfig
from Heimdall import HeimdallConfig
from Mimir import MimirConfig
from Mimir.MimirImport import import_file
from Mimir.MimirSchema import open_db
from Mimir.tests.helpers import a, collected_json, entry, finding, found_by, make_target, mention, mentions_json, product, resolved_json, software_site, takeover_json, technologies_json, text, write_json
from tests.separate_process import run_module
from datetime import datetime, timezone
import dataclasses

TARGET = '''rules_checked = 2026-12-20
[scope]
include = ["*.example.com", "example.com"]
[rules]
allowed = []
'''


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    # a store and a targets folder of the test's own
    for module, name, settings in ((MimirConfig, "MIMIR_CONFIG", {"db_path": str(tmp_path / "y.db")}), (HeimdallConfig, "HEIMDALL_CONFIG", {"targets_path": str(tmp_path / "targets")}),
                                   (config_module, "ARGUS_CONFIG", {"output_path": str(tmp_path / "out" / "changes.json")})):
        (tmp_path / f"{name}.json").write_text(json.dumps(settings))
        monkeypatch.setattr(module, name, tmp_path / f"{name}.json")
    make_target(tmp_path)
    (tmp_path / "targets" / "acme" / "target.toml").write_text(TARGET)


@pytest.fixture
def keep(tmp_path):
    # brings files into the store, as Skuld does
    def keep(*files):
        conn = open_db(tmp_path / "y.db")
        for data in files:
            import_file(conn, make_target(tmp_path), write_json(tmp_path / "file.json", data))
        conn.close()
    return keep


def day(n):
    return f"2026-12-{n:02}T00:00:00Z"


def argus(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["argus", *argv])
    try:
        Argus.main()
    except SystemExit as error:
        return error.code
    return 0


def written(tmp_path):
    return json.loads((tmp_path / "out" / "changes.json").read_text())


def test_software_has_a_section_of_its_own(tmp_path, monkeypatch, keep, capsys):
    def looked(n, *products):
        return technologies_json(generated_at=day(n), sites=[software_site(name, products=products) for name in ("www.example.com", "a.example.com", "b.example.com", "c.example.com")])
    keep(resolved_json(generated_at=day(1), resolved=[entry("www.example.com")]), looked(1, product(versions=["1.2"])))
    argus(monkeypatch, "acme")
    keep(written(tmp_path) | {"generated_at": day(2)}, looked(3, product(versions=["1.3"]), product("Jenkins")))
    capsys.readouterr()
    assert argus(monkeypatch, "acme") == 0
    data, err = written(tmp_path), capsys.readouterr().err
    assert "software, other version: Swifty 1.2 → 1.3 at a.example.com, b.example.com, c.example.com and 1 more" in err and "software, new: Jenkins at a.example.com" in err
    assert "4 with new software, 4 with another version" in err and data["message"] is None
    one = data["changes"][0]
    assert (one["kind"], one["notable"], one["product"], one["versions"], one["url"]) == ("new_software", False, "Jenkins", [], "https://a.example.com/")
    argus(monkeypatch, "acme", "-v")
    assert "software, new: Jenkins at a.example.com, b.example.com, c.example.com, www.example.com" in capsys.readouterr().err


# --- the series of reports ---

def test_from_the_first_report_to_the_next(tmp_path, monkeypatch, keep, capsys):
    keep(resolved_json(generated_at=day(1), resolved=[entry("www.example.com"), entry("api.example.com")]))
    assert argus(monkeypatch, "acme") == 0
    first = written(tmp_path)
    assert (first["format"], first["format_version"], first["target"], first["complete"]) == ("changes", 1, "acme", True)
    assert (first["first_report"], first["changes"], first["runs"], first["names"], first["message"]) == (True, [], ["20261201-000000-resolved"], 2, None)
    assert "acme: the first report, a starting point; 2 names exist" in capsys.readouterr().err
    keep(first | {"generated_at": day(2)}, resolved_json(generated_at=day(3), resolved=[entry("www.example.com", records=[a("www.example.com", "198.51.100.7")]), entry("new.example.com")]))
    assert argus(monkeypatch, "acme") == 0
    second, err = written(tmp_path), capsys.readouterr().err
    assert second["runs"] == ["20261203-000000-resolved"] and [(one["kind"], one["name"], one["notable"]) for one in second["changes"]] == [
        ("moved", "www.example.com", True), ("first_seen", "new.example.com", True)]
    assert second["changes"][0] | {"before": 0, "after": 0} == {"kind": "moved", "name": "www.example.com", "time": day(3), "run": "20261203-000000-resolved", "notable": True, "before": 0, "after": 0}
    assert "moved: www.example.com 192.0.2.1 → 198.51.100.7" in err and "first seen: new.example.com 192.0.2.1 (guessed)" in err
    keep(second | {"generated_at": day(4)})
    assert argus(monkeypatch, "acme") == 0 and written(tmp_path)["changes"] == [] and "acme: nothing changed since the last report; 3 names exist" in capsys.readouterr().err


def test_looking_doesnt_count_as_being_told(tmp_path, monkeypatch, keep, capsys):
    keep(resolved_json(generated_at=day(1), resolved=[entry("www.example.com")]), takeover_json(generated_at=day(2), findings=[finding()]))
    for _ in range(2):
        assert argus(monkeypatch, "acme") == 0
        assert [one["kind"] for one in written(tmp_path)["changes"]] == ["finding"] and "Looking doesn't count as being told" in capsys.readouterr().err


def test_since_a_moment_whatever_was_reported(tmp_path, monkeypatch, keep, capsys):
    keep(resolved_json(generated_at=day(1), resolved=[entry("www.example.com")]), resolved_json(generated_at=day(5), resolved=[entry("api.example.com")]))
    argus(monkeypatch, "acme", "--since", "2026-12-01")         # the run of that very moment was known then
    data = written(tmp_path)
    assert ([one["name"] for one in data["changes"]], data["asked_since"], data["first_report"]) == (["api.example.com"], day(1), False)
    assert "since 2026-12-01 00:00 UTC" in capsys.readouterr().err
    argus(monkeypatch, "acme", "--since", "2026-11-30")
    assert [one["name"] for one in written(tmp_path)["changes"]] == ["api.example.com", "www.example.com"]


# --- the command ---

def test_the_target_either_way_and_only_once(monkeypatch, keep, capsys):
    keep(resolved_json())
    assert argus(monkeypatch, "--target", "acme", "-s") == 0 and capsys.readouterr().err == ""
    assert argus(monkeypatch) == 2 and argus(monkeypatch, "acme", "--target", "acme") == 2 and "give one target" in capsys.readouterr().err


@pytest.mark.parametrize("argv, message", [
    (["nobody"], "no target file"), (["acme", "--since", "yesterday"], "--since 'yesterday' needs to be"), (["acme", "--confirm-runs", "0"], "confirm_runs"),
    (["acme"], "there is no database"),
])
def test_a_mistake_is_one_line_and_code_2(monkeypatch, capsys, argv, message):
    assert argus(monkeypatch, *argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("argus: error: ") and message in err and "Traceback" not in err


def test_a_store_of_another_version_says_what_to_do(tmp_path, monkeypatch, keep, capsys):
    keep(resolved_json())
    conn = open_db(tmp_path / "y.db")
    conn.execute("PRAGMA user_version = 1")
    conn.close()
    assert argus(monkeypatch, "acme") == 2 and "run `mimir rebuild`" in capsys.readouterr().err


def test_ctrl_c_is_quiet(monkeypatch, keep):
    def interrupted(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr(Argus, "run", interrupted)
    assert argus(monkeypatch, "acme") == 130


def test_every_setting_has_a_flag_that_reaches_the_config(tmp_path):
    args = parse_args(["acme"])
    settings = {field.name for field in dataclasses.fields(ArgusConfig)}
    assert set(vars(args)) - set(NOT_SETTINGS) == settings and all(vars(args)[name] is None for name in settings)
    args = parse_args(["acme", "--confirm-runs", "3", "--network-v4", "16", "--network-v6", "56", "--output-path", str(tmp_path / "x.json"), "-s", "--output", "plain", "-vv"])
    assert dataclasses.asdict(build_config(args)) == {"confirm_runs": 3, "network_v4": 16, "network_v6": 56, "output_path": str(tmp_path / "x.json"), "silent": True, "output": "plain", "verbose": 2}


@pytest.mark.parametrize("text, expected", [(None, None), ("30m", "2026-12-25T11:30:00Z"), ("6h", "2026-12-25T06:00:00Z"), ("7d", "2026-12-18T12:00:00Z"), ("2026-12-20", "2026-12-20T00:00:00Z")])
def test_since(text, expected):
    assert parse_since(text, datetime(2026, 12, 25, 12, tzinfo=timezone.utc)) == expected


@pytest.mark.parametrize("text", ["0d", "7", "7w", "-3d", "2026-13-01", "", "999999d"])
def test_a_since_that_isnt_a_time(text):
    with pytest.raises(ValueError, match="needs to be a time ago"):
        parse_since(text)


def test_as_events_for_a_program(tmp_path, monkeypatch, keep, capsys):
    keep(resolved_json(generated_at=day(1), resolved=[entry("www.example.com")]))
    argus(monkeypatch, "acme", "--output", "events", "--since", "2026-11-30")
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["format"] == "events"
    (report,) = [line for line in lines if line["event"] == "report"]
    assert not any("Looking doesn't count" in line.get("text", "") for line in lines)      # a hint for a person
    assert report["sections"][0]["rows"] == [["first seen", "www.example.com", "192.0.2.1 (guessed)"]] and "acme: 1 first seen since" in report["headline"]


def test_the_real_command_sends_nothing(tmp_path):
    # in a process that can't use the network at all (run_module)
    done = run_module("Argus", "nobody", cwd=tmp_path)
    assert done.returncode == 2 and "argus: error: no target file" in done.stderr


def test_for_a_program_there_is_no_hint_about_looking(monkeypatch, keep, capsys):
    keep(resolved_json(generated_at=day(1)), takeover_json(generated_at=day(2), findings=[finding()]))
    argus(monkeypatch, "acme", "--output", "events")
    out = capsys.readouterr().out
    assert "to review" in out and "Looking doesn't count" not in out


def test_v_shows_every_new_address(monkeypatch, keep, capsys):
    keep(resolved_json(generated_at=day(1), resolved=[entry("www.example.com")]),
         resolved_json(generated_at=day(2), resolved=[entry("www.example.com", records=[a("www.example.com", f"192.0.2.{n}") for n in range(1, 8)])]))
    argus(monkeypatch, "acme", "--since", "2026-12-01", "--output", "plain")
    assert "192.0.2.4 and 3 more" in capsys.readouterr().err
    argus(monkeypatch, "acme", "--since", "2026-12-01", "--output", "plain", "-v")
    assert "192.0.2.6, 192.0.2.7" in capsys.readouterr().err


def test_what_the_program_excludes_is_left_out(tmp_path, monkeypatch, keep):
    keep(resolved_json(generated_at=day(1), resolved=[entry("www.example.com"), entry("vpn.example.com")]))
    (tmp_path / "targets" / "acme" / "target.toml").write_text(TARGET.replace("[rules]", 'exclude = ["vpn.example.com"]\n[rules]'))
    argus(monkeypatch, "acme", "--since", "2026-11-30")
    data = written(tmp_path)
    assert ([one["name"] for one in data["changes"]], data["names"]) == (["www.example.com"], 1)


def test_likely_internal_names_from_the_store_to_the_report(tmp_path, monkeypatch, keep, capsys):
    names = {f"h{n}.corp.example.com": [found_by(until="2027-01-01")] for n in range(1, 8)} | {"www.example.com": [found_by(until="2027-01-01")]}
    keep(collected_json(generated_at=day(1), names=names))
    keep(*(resolved_json(generated_at=day(n), resolved=[entry("www.example.com", "input")], gone=[f"h{n}.corp.example.com" for n in range(1, 8)]) for n in (2, 3)))
    argus(monkeypatch, "acme", "--output", "plain")
    data, err = written(tmp_path), capsys.readouterr().err
    assert [(one["kind"], one["notable"], one["valid_until"]) for one in data["changes"]] == [("internal", False, "2027-01-01")] * 7 and data["message"] is None
    assert "7 likely internal" in err and "likely internal below corp.example.com: h1, h2, h3, h4, h5 and 2 more" in err and "Looking doesn't count" in err
    argus(monkeypatch, "acme", "--output", "plain", "-v")
    assert "h1, h2, h3, h4, h5, h6, h7" in capsys.readouterr().err
    argus(monkeypatch, "acme", "--output", "events")
    report = next(event for event in map(json.loads, capsys.readouterr().out.splitlines()) if event["event"] == "report")
    assert [(section["title"].split(":")[0], section["rows"][0][:2]) for section in report["sections"]] == [("Likely internal", ["corp.example.com", 7])]
    keep(data | {"generated_at": day(4)})
    argus(monkeypatch, "acme")
    assert written(tmp_path)["changes"] == []


def test_what_websites_mention_from_the_store_to_the_report(tmp_path, monkeypatch, keep, capsys):
    page, form = mention("https://www.example.com/a"), mention("https://www.example.com/login", "form", "form", method="POST", parameters=["user"])
    keep(mentions_json(generated_at=day(1), texts=[text(mentions=[page])]))
    argus(monkeypatch, "acme", "--output", "plain")
    keep(written(tmp_path) | {"generated_at": day(2)}, mentions_json(generated_at=day(3), texts=[text(mentions=[page, form, mention("https://www.example.com/t", found_as="text")])]))
    capsys.readouterr()
    argus(monkeypatch, "acme", "--output", "plain")
    data, err = written(tmp_path), capsys.readouterr().err
    assert [(one["kind"], one["name"], one["what"], one["value"], one["method"], one["parameters"], one["notable"]) for one in data["changes"]] == [("new_mention", "www.example.com", "form", "https://www.example.com/login", "POST", ["user"], False)]
    assert data["message"] is None and "1 mentioning something new" in err and "www.example.com, new: form: POST /login (user)" in err
    argus(monkeypatch, "acme", "--output", "events")
    report = next(event for event in map(json.loads, capsys.readouterr().out.splitlines()) if event["event"] == "report")
    assert [(section["title"], section["rows"]) for section in report["sections"]] == [("Mentioned on websites", [["www.example.com", "new: form", "POST /login (user)"]])]


def test_a_new_name_says_that_a_page_mentioned_it(tmp_path, monkeypatch, keep, capsys):
    keep(resolved_json(generated_at=day(1), resolved=[entry("www.example.com", "input")]))
    argus(monkeypatch, "acme", "--output", "plain")
    keep(written(tmp_path) | {"generated_at": day(2)}, mentions_json(generated_at=day(2), texts=[text(mentions=[mention("https://new.example.com/")])]),
         resolved_json(generated_at=day(3), resolved=[entry("www.example.com", "input"), entry("new.example.com", "collected")]))
    capsys.readouterr()
    argus(monkeypatch, "acme", "--output", "plain")
    assert "first seen: new.example.com 192.0.2.1 (mentioned on a page or in a script: seshat)" in capsys.readouterr().err
