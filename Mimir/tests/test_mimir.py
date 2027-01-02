import json
import pathlib
import subprocess
import sys
import pytest
from Heimdall import HeimdallConfig as heimdall_config_module
from Mimir import Mimir
from Mimir import MimirConfig as config_module
from Mimir.tests.helpers import change, changes_json, collected_json, entry, finding, found_by, look, looks_json, mention, mentions_json, product, resolved_json, site, software_site, takeover_json, technologies_json, text, web_json, write_json
from tests.separate_process import environment

REPO_ROOT = pathlib.Path(__file__).parents[2]

TARGET = '''rules_checked = 2026-12-20
[scope]
include = ["*.example.com"]
[rules]
allowed = []
'''


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    # a database and a targets folder of the test's own, through the two modules' default config files
    (tmp_path / "mimir.json").write_text(f'{{"db_path": "{tmp_path / "y.db"}"}}')
    (tmp_path / "heimdall.json").write_text(f'{{"targets_path": "{tmp_path / "targets"}"}}')
    monkeypatch.setattr(config_module, "MIMIR_CONFIG", tmp_path / "mimir.json")
    monkeypatch.setattr(heimdall_config_module, "HEIMDALL_CONFIG", tmp_path / "heimdall.json")
    (tmp_path / "targets" / "acme").mkdir(parents=True)
    (tmp_path / "targets" / "acme" / "target.toml").write_text(TARGET)


def main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["mimir", *argv])
    with pytest.raises(SystemExit) as exit_info:
        Mimir.main()
    return exit_info.value.code


def test_import_says_what_each_file_became(tmp_path, monkeypatch, capsys):
    one = write_json(tmp_path / "one.json", resolved_json(resolved=[entry("a.example.com"), entry("b.example.com")], gone=["c.example.com"]))
    two = write_json(tmp_path / "two.json", resolved_json(version=0, generated_at="2026-12-20T00:00:00Z"))
    assert main(monkeypatch, "import", "--target", "acme", str(one), str(two)) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [f"imported {one} as run 20261219-033513-resolved (resolved, version 1): 2 resolved, 1 gone",
                   f"imported {two} as run 20261220-000000-resolved (resolved, version 0)"]
    assert (tmp_path / "targets" / "acme" / "runs" / "20261219-033513-resolved" / "resolved.json").is_file()


def test_a_refused_file_is_one_line_and_exit_code_2_and_the_ones_before_it_stay(tmp_path, monkeypatch, capsys):
    good = write_json(tmp_path / "good.json", resolved_json(resolved=[entry("a.example.com")]))
    bad = write_json(tmp_path / "bad.json", resolved_json(resolved=[entry("a.example.org")], unchecked=5))
    assert main(monkeypatch, "import", "--target", "acme", str(good), str(bad)) == 2
    captured = capsys.readouterr()
    assert captured.out.startswith(f"imported {good}") and captured.err.startswith("mimir: error: ") and "outside acme's scope" in captured.err
    assert "Traceback" not in captured.err


def test_an_unknown_target_or_missing_file_is_a_message_too(tmp_path, monkeypatch, capsys):
    assert main(monkeypatch, "import", "--target", "nobody", "x.json") == 2
    assert "no target file" in capsys.readouterr().err
    assert main(monkeypatch, "import", "--target", "acme", str(tmp_path / "missing.json")) == 2
    assert "missing.json" in capsys.readouterr().err


def test_a_note_about_a_missing_link_goes_to_stderr(tmp_path, monkeypatch, capsys):
    path = write_json(tmp_path / "t.json", takeover_json(findings=[finding()]))
    assert main(monkeypatch, "import", "--target", "acme", str(path)) == 0
    captured = capsys.readouterr()
    assert captured.out == f"imported {path} as run 20261219-034000-takeover (takeover, version 1): 1 needs review\n"
    assert captured.err.startswith("note: not linked to the resolved.json it read")


def test_rebuild_says_what_it_built_from(tmp_path, monkeypatch, capsys):
    path = write_json(tmp_path / "r.json", resolved_json(resolved=[entry("a.example.com")]))
    main(monkeypatch, "import", "--target", "acme", str(path))
    capsys.readouterr()
    assert main(monkeypatch, "rebuild") == 0
    assert capsys.readouterr().out.splitlines() == [
        "imported acme's resolved.json as run 20261219-033513-resolved (resolved, version 1): 1 resolved", f"rebuilt {tmp_path / 'y.db'} from 1 run"]


def test_a_target_outside_the_targets_folder_is_refused(tmp_path, monkeypatch, capsys):
    # its run folders would lie where a rebuild never looks
    elsewhere = tmp_path / "elsewhere" / "acme" / "target.toml"
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_text(TARGET)
    path = write_json(tmp_path / "r.json", resolved_json())
    assert main(monkeypatch, "import", "--target", str(elsewhere), str(path)) == 2
    assert "lies outside" in capsys.readouterr().err and not (elsewhere.parent / "runs").exists()
    assert main(monkeypatch, "import", "--target", str(tmp_path / "targets" / "acme" / "target.toml"), str(path)) == 0     # by path, inside: fine


# --- reading ---

@pytest.fixture
def two_runs(tmp_path, monkeypatch, capsys):
    dangling = entry("old.example.com", "input", [{"owner": "old.example.com", "rtype": "CNAME", "value": "gone.provider.net"}]) | {"target": "gone.provider.net"}
    r = write_json(tmp_path / "r.json", resolved_json(resolved=[entry("a.example.com")], dangling=[dangling],
                                                      failed=[{"name": "a.example.com", "source": "input", "rtype": "AAAA", "fails": 3}]))
    t = write_json(tmp_path / "t.json", takeover_json(findings=[finding()]))
    assert main(monkeypatch, "import", "--target", "acme", str(r), str(t)) == 0
    capsys.readouterr()


@pytest.mark.parametrize("argv, out, err", [
    (["runs", "acme"], ["2026-12-19T03:35:13Z  20261219-033513-resolved  resolved v1",
                        "2026-12-19T03:40:00Z  20261219-034000-takeover  takeover v1  read 20261219-033513-resolved"], "2 runs"),
    (["names", "acme"], ["a.example.com    resolved  2026-12-19T03:35:13Z  2026-12-19T03:35:13Z  2026-12-19T03:35:13Z",
                         "old.example.com  dangling  2026-12-19T03:35:13Z  2026-12-19T03:35:13Z  2026-12-19T03:35:13Z  gone.provider.net"], "2 names"),
    (["names", "acme", "--status", "gone"], [], "0 names"),
    (["history", "acme", "a.example.com"], ["2026-12-19T03:35:13Z  resolved (no answer for AAAA)", "    a.example.com  A  192.0.2.1"], "checked by 1 run"),
    (["history", "acme", "new.example.com"], [], "no run of acme ever checked new.example.com; that doesn't mean it doesn't exist"),
    (["findings", "acme"], ["needs_review  30  old.example.com -> gone.provider.net  (dangling, 2026-12-19T03:40:00Z)", "    look at it — by hand"], "1 finding"),
    (["findings", "acme", "--verdict", "claimable"], [], "0 findings"),
])
def test_answers_go_to_stdout_and_counts_to_stderr(two_runs, monkeypatch, capsys, argv, out, err):
    assert main(monkeypatch, *argv) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == out and captured.err.splitlines()[-1] == err


def test_an_unknown_target_is_a_message_when_reading_too(two_runs, monkeypatch, capsys):
    assert main(monkeypatch, "names", "nobody") == 2
    assert capsys.readouterr().err == "mimir: error: nothing is imported for a target called 'nobody'; the store has: acme\n"


def test_a_reader_that_stops_reading_is_no_error(tmp_path, monkeypatch):
    # `mimir names acme | head -1`, for real: a closed pipe only shows with more output than a pipe holds
    many = write_json(tmp_path / "m.json", resolved_json(gone=[f"n{i}.example.com" for i in range(3000)]))
    assert main(monkeypatch, "import", "--target", "acme", str(many)) == 0
    mimir = subprocess.Popen([sys.executable, "-m", "Mimir", "--db-path", str(tmp_path / "y.db"), "names", "acme"], cwd=REPO_ROOT, env=environment(),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert mimir.stdout.readline().startswith("n0.example.com")
    mimir.stdout.close()
    err = mimir.stderr.read()
    assert mimir.wait() == 0 and "Traceback" not in err and "BrokenPipe" not in err


def test_import_in_place_and_export(tmp_path, monkeypatch, capsys):
    place = tmp_path / "targets" / "acme" / "runs" / ".working-1"
    place.mkdir(parents=True)
    path = write_json(place / "resolved.json", resolved_json(resolved=[entry("a.example.com")]))
    assert main(monkeypatch, "import", "--in-place", "--target", "acme", str(path)) == 0 and not place.exists()
    capsys.readouterr()
    assert main(monkeypatch, "export", "acme", "--output", str(tmp_path / "known.json")) == 0
    assert capsys.readouterr().err.endswith("1 existing name\n")
    assert json.loads((tmp_path / "known.json").read_text())["resolved"][0]["name"] == "a.example.com"
    assert main(monkeypatch, "import", "--target", "acme", str(tmp_path / "known.json")) == 2


def test_changes_shows_what_argus_reported(tmp_path, monkeypatch, capsys):
    path = write_json(tmp_path / "changes.json", changes_json(changes=[change("first_seen"), change("gone", "a.example.com")]))
    assert main(monkeypatch, "import", "--target", "acme", str(path)) == 0
    assert "(changes, version 1): 2 changes" in capsys.readouterr().out
    assert main(monkeypatch, "changes", "acme") == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == ["2026-12-20T00:10:00Z  first seen  www.example.com", "2026-12-20T00:10:00Z  gone        a.example.com"] and "2 changes" in captured.err


def test_changes_say_which_software_they_are_about(tmp_path, monkeypatch, capsys):
    changed = [change("version", product="PHP", versions=["8.1", "8.2"]), change("new_software", product="Jenkins", versions=[]), change("gone", "a.example.com")]
    main(monkeypatch, "import", "--target", "acme", str(write_json(tmp_path / "changes.json", changes_json(changes=changed))))
    capsys.readouterr()
    main(monkeypatch, "changes", "acme")
    assert [line.split()[2:] for line in capsys.readouterr().out.splitlines()] == [["www.example.com", "PHP", "8.1/8.2"], ["software", "www.example.com", "Jenkins"], ["a.example.com"]]


def test_collected_shows_who_knows_a_name_and_whether_it_exists(tmp_path, monkeypatch, capsys):
    names = {"www.example.com": [found_by(until="2027-01-01"), found_by("thc")], "internal.example.com": [found_by(until="2026-03-01"), found_by(until="2027-06-01", wildcard=True)],
             "dev.example.com": [found_by(wildcard=True, until="2027-06-01")]}
    files = [write_json(tmp_path / "c.json", collected_json(names=names)),
             write_json(tmp_path / "r.json", resolved_json(resolved=[entry("www.example.com")], gone=["internal.example.com"]))]
    assert main(monkeypatch, "import", "--target", "acme", *map(str, files)) == 0
    assert "(collected, version 1): 3 names from outside sources" in capsys.readouterr().out
    assert main(monkeypatch, "collected", "acme") == 0
    captured = capsys.readouterr()
    assert [line.split() for line in captured.out.splitlines()] == [["dev.example.com", "not", "checked", "certspotter", "only", "*.", "-"],
                                                                    ["internal.example.com", "gone", "certspotter", "2026-03-01"],
                                                                    ["www.example.com", "resolved", "certspotter,", "thc", "2027-01-01"]]
    assert "3 names" in captured.err
    assert main(monkeypatch, "collected", "acme", "--missing") == 0
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == ["internal.example.com"]


def test_sites_shows_what_answers_and_with_all_what_doesnt(tmp_path, monkeypatch, capsys):
    data = web_json(sites=[site(title="Home"), site("a.example.com", 301, redirect="https://login.example.org/"), site("b.example.com", 200, final_url="https://www.example.com/"), site("c.example.com", None)])
    assert main(monkeypatch, "import", "--target", "acme", str(write_json(tmp_path / "web.json", data))) == 0
    assert "(web, version 1): 3 answered, 1 silent" in capsys.readouterr().out
    assert main(monkeypatch, "sites", "acme") == 0
    captured = capsys.readouterr()
    assert [line.split()[:2] for line in captured.out.splitlines()] == [["301", "https://a.example.com/"], ["200", "https://b.example.com/"], ["200", "https://www.example.com/"]]
    assert "-> https://login.example.org/" in captured.out and "-> https://www.example.com/" in captured.out and "Home" in captured.out and "c.example.com" not in captured.out and "3 websites" in captured.err
    assert main(monkeypatch, "sites", "acme", "--all") == 0 and "c.example.com" in capsys.readouterr().out


def test_technologies_shows_what_runs_where_for_one_target_or_all(tmp_path, monkeypatch, capsys):
    data = technologies_json(sites=[software_site(products=[product(versions=["1.2", "1.3"]), product("Peeker", shown=False), product("jenkins")]), software_site("a.example.com", products=[product("Jenkins", certainty=60)])])
    assert main(monkeypatch, "import", "--target", "acme", str(write_json(tmp_path / "t.json", data))) == 0
    assert "(technologies, version 1): 2 sites looked at, 3 products" in capsys.readouterr().out

    def shown(*arguments):
        assert main(monkeypatch, "technologies", *arguments) == 0
        captured = capsys.readouterr()
        return [line.split()[:-1] for line in captured.out.splitlines()], captured.err
    lines, about = shown("acme")
    assert lines == [["Jenkins", "-", "https://a.example.com/", "60%"], ["jenkins", "-", "https://www.example.com/", "100%"], ["Swifty", "1.2,", "1.3", "https://www.example.com/", "100%"]]
    assert "3 finds" in about and "target" not in about
    assert len(shown("acme", "--all")[0]) == 4
    lines, about = shown("--product", "JENK")
    assert [line[-2] for line in lines] == ["acme", "acme"] and "target" in about
    assert main(monkeypatch, "technologies", "nobody") == 2


def test_looks_shows_where_the_pictures_are(tmp_path, monkeypatch, capsys):
    (tmp_path / "mine.pictures").mkdir()
    (tmp_path / "mine.pictures" / "ab.webp").write_bytes(b"x")
    data = looks_json(pictures_folder="mine.pictures", sites=[look(seen={"status": 200, "title": "Home", "firewall": None}), look("lost.example.com", picture="gone.webp"), look("a.example.com", status=None, picture=None)])
    assert main(monkeypatch, "import", "--target", "acme", str(write_json(tmp_path / "mine.json", data))) == 0
    assert "(looks, version 1): 3 places, 3 visited, 2 different pictures" in capsys.readouterr().out
    assert main(monkeypatch, "looks", "acme") == 0
    captured = capsys.readouterr()
    lost, www = captured.out.splitlines()
    assert "isn't in the run's folder any more" in lost and "Home" in www and www.split()[-1].endswith("-looks/mine.pictures/ab.webp") and __import__("pathlib").Path(www.split()[-1]).read_bytes() == b"x"
    assert "2 places" in captured.err and "open" not in captured.err
    folder = next(path for path in (tmp_path / "targets" / "acme" / "runs").iterdir() if path.name.endswith("-looks"))
    (folder / "looks.html").write_text("")
    assert main(monkeypatch, "looks", "acme", "--all") == 0
    captured = capsys.readouterr()
    assert "timeout" in captured.out and f"open {folder / 'looks.html'} in a browser" in captured.err


# --- the logic review of 2026-12-25 ---

def test_codes_in_a_title_dont_reach_the_terminal(capsys):
    Mimir.print_table(("title",), [("\x1b[2Jgone \u202eevil",), (None,)], "website")
    out = capsys.readouterr().out
    assert out == "[2Jgone evil\n-\n"
    Mimir.show("a record\x1b[2J")
    assert capsys.readouterr().out == "a record[2J\n"


def test_a_missing_name_stays_missing_when_a_later_run_got_no_answer(tmp_path, monkeypatch, capsys):
    failed = [{"name": "intranet.example.com", "source": "collected", "rtype": "A", "fails": 3}]
    files = [collected_json(names={"intranet.example.com": [found_by(until="2027-01-01")]}), resolved_json(generated_at="2026-12-22T00:00:00Z", gone=["intranet.example.com"]),
             resolved_json(generated_at="2026-12-23T00:00:00Z", failed=failed)]
    for n, data in enumerate(files):
        assert main(monkeypatch, "import", "--target", "acme", str(write_json(tmp_path / f"{n}.json", data))) == 0
    capsys.readouterr()
    assert main(monkeypatch, "collected", "acme", "--missing") == 0 and "intranet.example.com" in capsys.readouterr().out


def test_mentions_are_shown_and_can_be_chosen(tmp_path, monkeypatch, capsys):
    data = mentions_json(texts=[text(mentions=[mention(), mention("https://www.example.com/login", "form", "form", method="POST", parameters=["user", "password"]), mention("b.example.com", "name", "header"),
                                               mention("https://cdn.example.net/x", in_scope=False), mention("{}/x", found_as="call", in_scope=None)])])
    assert main(monkeypatch, "import", "--target", "acme", str(write_json(tmp_path / "m.json", data))) == 0
    assert "(mentions, version 1): 1 texts, 5 different mentions, 2 names in scope" in capsys.readouterr().out

    def shown(*arguments):
        assert main(monkeypatch, "mentions", "acme", *arguments) == 0
        captured = capsys.readouterr()
        return captured.out.splitlines(), captured.err
    lines, about = shown()
    assert len(lines) == 4 and "4 mentions" in about and not any("cdn.example.net" in line for line in lines)
    assert [line.split()[2] for line in lines] == ["b.example.com", "https://www.example.com/a", "https://www.example.com/login", "{}/x"]
    assert "POST" in lines[2] and "user, password" in lines[2] and "1 text" in lines[2] and "2026-12-21T09:00:00Z" in lines[2]
    assert len(shown("--all")[0]) == 5 and len(shown("--what", "form")[0]) == 1 and len(shown("--found-as", "call", "header")[0]) == 2
