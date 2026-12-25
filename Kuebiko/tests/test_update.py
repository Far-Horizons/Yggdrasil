import dataclasses
import json
from datetime import datetime, timezone
import pytest
from Bifrost.BifrostDownload import DownloadFailed
from Bifrost.BifrostServices import SERVICES
from Kuebiko import KuebikoLists, KuebikoUpdate
from Kuebiko.KuebikoLists import PUBLIC_LISTS, load, read_notes
from Kuebiko.KuebikoUpdate import COMMIT_URL, FILE_URL, main, update
from Kuebiko.tests.lists import folders
from common.exit_codes import WrongInput
from urllib.parse import urlsplit

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
WA, RECOG = "enthec/webappanalyzer", "rapid7/recog"
OWN = '{"products": {"Mine": {"headers": {"X-Mine": ""}}}}'


@pytest.fixture
def own(tmp_path):
    (tmp_path / "own.json").write_text(OWN)
    return tmp_path / "own.json"


def again(lists_path, github, **more):
    said = []
    return update(lists_path, github, say=said.append, **{"now": NOW} | more), said


def set_technologies(github, technologies, letter="a"):
    github.files[WA, f"src/technologies/{letter}.json"] = json.dumps(technologies).encode()
    github.commits[WA] = "b" * 40


def test_the_first_update_and_reading_it(tmp_path, github, own):
    worked, said = again(tmp_path / "new" / "lists", github)
    assert worked and said == ["webappanalyzer: version of 2026-12-20: 4 signatures", "recog: version of 2026-12-20: 2 signatures", "nuclei icons: version of 2026-12-20: 1 signatures"]
    assert folders(tmp_path / "new" / "lists") == ["lists.json", "nuclei-icons-aaaaaaaaaaaa", "recog-aaaaaaaaaaaa", "webappanalyzer-aaaaaaaaaaaa"]
    loaded = load(tmp_path / "new" / "lists", own)
    assert [one.product for one in loaded.signatures] == ["Pagemaker", "Ruler", "Swifty", "Peeker", "Swifty HTTPD", "BoxOS", "gatekeeper"]
    assert [(one.name, one.version[:3], one.date, one.signatures) for one in loaded.used][:3] == [("webappanalyzer", "aaa", "2026-12-20", 4), ("recog", "aaa", "2026-12-20", 2), ("nuclei icons", "aaa", "2026-12-20", 1)]
    assert (loaded.used[3].name, loaded.used[3].date, loaded.used[3].signatures, loaded.fetched, loaded.refused) == ("own", None, 1, NOW, [])


def test_only_listed_services_are_asked_and_every_file_comes_from_one_commit(tmp_path, github):
    again(tmp_path / "lists", github)
    assert {urlsplit(url).hostname for url in github.asked} <= set(SERVICES) and all(url.startswith("https://") for url in github.asked)
    assert all("/" + "a" * 40 + "/" in url for url in github.asked if "raw" in url) and len(github.asked) == 3 + sum(len(one.files) for one in PUBLIC_LISTS)


def test_nothing_newer_downloads_nothing_and_counts_as_looked_at(lists_path, github):
    github.asked.clear()
    worked, said = again(lists_path, github)
    assert worked and len(github.asked) == 3 and said[0] == "webappanalyzer: no newer version than 2026-12-20 (4 signatures)"
    assert {kept.fetched_at for kept in read_notes(lists_path).values()} == {"2026-12-26T12:00:00Z"}


def test_a_newer_version_takes_its_place_and_the_one_before_stays_for_a_run_that_reads_it(lists_path, github, own):
    before = load(lists_path, own).identity
    set_technologies(github, {"Pagemaker": {"html": ["changed"]}, "Ruler": {"cats": [4]}, "New": {"html": ["a"]}})
    _, said = again(lists_path, github)
    assert said[0] == "webappanalyzer: version of 2026-12-20: 3 signatures (1 products new, 2 gone, 2 signatures changed)"
    assert "webappanalyzer-aaaaaaaaaaaa" in folders(lists_path) and [one.product for one in load(lists_path, own).signatures][:3] == ["Pagemaker", "Ruler", "New"]
    assert load(lists_path, own).identity != before
    github.commits[WA] = "c" * 40
    again(lists_path, github)
    assert [name for name in folders(lists_path) if name.startswith("webapp")] == ["webappanalyzer-bbbbbbbbbbbb", "webappanalyzer-cccccccccccc"]


def test_only_what_an_update_made_is_cleaned_up(lists_path, github):
    for name in ("webappanalyzer-mine", "recog-notes", "recog-dddddddddddd", "recog-eeeeeeeeeeee.new"):
        (lists_path / name).mkdir()
    again(lists_path, github)
    assert {"webappanalyzer-mine", "recog-notes"} <= set(folders(lists_path)) and not {"recog-dddddddddddd", "recog-eeeeeeeeeeee.new"} & set(folders(lists_path))


@pytest.mark.parametrize("change, message", [
    (lambda github: set_technologies(github, {"Only": {"html": ["a"]}}), "only 1 signatures, and had 4"),
    (lambda github: github.files.update({(WA, "src/technologies/a.json"): b"<html>log in</html>"}) or github.commits.update({WA: "b" * 40}), "isn't its list"),
    (lambda github: github.files.update({(WA, "src/technologies/q.json"): DownloadFailed("no answer")}) or github.commits.update({WA: "b" * 40}), "no answer"),
    (lambda github: github.commits.update({WA: b"<html>"}), "didn't say which version"), (lambda github: github.commits.update({WA: b"[]"}), "didn't say"), (lambda github: github.commits.update({WA: "../../x"}), "didn't say"),
    (lambda github: github.commits.update({WA: b'{"sha": 5, "commit": {"committer": {"date": "2026"}}}'}), "didn't say"),
])
def test_what_goes_wrong_leaves_the_old_list_and_the_others_go_on(lists_path, github, own, change, message):
    change(github)
    github.commits[RECOG] = "d" * 40
    worked, said = again(lists_path, github)
    assert not worked and message in said[0] and said[0].startswith("webappanalyzer: not updated") and said[0].endswith("the one we have stays")
    loaded = load(lists_path, own)
    assert [one.product for one in loaded.signatures][:4] == ["Pagemaker", "Ruler", "Swifty", "Peeker"] and loaded.used[1].version == "d" * 40
    assert read_notes(lists_path)["webappanalyzer"].fetched_at != "2026-12-26T12:00:00Z" and not any(name.endswith(".new") for name in folders(lists_path))


def test_a_first_list_that_is_too_small_is_refused(tmp_path, github, monkeypatch):
    monkeypatch.setattr(KuebikoLists, "PUBLIC_LISTS", tuple(dataclasses.replace(one, fewest=5) for one in KuebikoLists.PUBLIC_LISTS))
    worked, said = again(tmp_path / "lists", github)
    assert not worked and said[0] == "webappanalyzer: not updated: it has only 4 signatures" and not (tmp_path / "lists").exists()


def test_a_list_may_get_somewhat_smaller(lists_path, github):
    set_technologies(github, {name: {"html": ["a"]} for name in "abc"})
    assert again(lists_path, github)[0]         # 3 of 4


def test_a_damaged_list_is_fetched_again_even_when_its_the_newest(lists_path, github, own):
    (lists_path / "webappanalyzer-aaaaaaaaaaaa" / "a.json").write_text("{")
    with pytest.raises(WrongInput, match="webappanalyzer's signatures.*kuebiko update"):
        load(lists_path, own)
    assert again(lists_path, github)[0] and len(load(lists_path, own).signatures) == 7


def test_looking_without_replacing(tmp_path, lists_path, github):
    set_technologies(github, {name: {"html": ["a"]} for name in "abcd"})
    before = (lists_path / "lists.json").read_text(), folders(lists_path)
    worked, said = again(lists_path, github, write=False)
    assert worked and said[0].startswith("webappanalyzer: there is a version of 2026-12-20: 4 signatures (4 products new, 4 gone")
    assert ((lists_path / "lists.json").read_text(), folders(lists_path)) == before
    again(tmp_path / "none", github, write=False)
    assert not (tmp_path / "none").exists()


def test_only_when_it_is_long_enough_ago(lists_path, github):
    again(lists_path, github)
    github.asked.clear()
    assert again(lists_path, github, older_than=7, now=NOW.replace(day=30)) == (True, ["the lists are less than 7 days old: nothing to do"]) and github.asked == []
    again(lists_path, github, older_than=4, now=NOW.replace(day=30))
    assert len(github.asked) == 3
    # one list that is missing is reason enough
    notes = json.loads((lists_path / "lists.json").read_text())
    del notes["lists"]["recog"]
    (lists_path / "lists.json").write_text(json.dumps(notes))
    github.asked.clear()
    again(lists_path, github, older_than=100)
    assert github.asked and set(read_notes(lists_path)) == {"webappanalyzer", "recog", "nuclei icons"}


def test_without_lists_it_says_what_to_do(tmp_path, own):
    with pytest.raises(WrongInput, match="webappanalyzer, recog, nuclei icons.*run `kuebiko update` first"):
        load(tmp_path / "nothing", own)


@pytest.mark.parametrize("text", ["{", "[]", '{"format": "signature_lists", "format_version": 2, "lists": {}}', '{"format": "signature_lists", "format_version": 1, "lists": {"recog": {"folder": "a"}}}',
                                  '{"format": "signature_lists", "format_version": 1, "lists": {"recog": {"folder": "a", "version": "b", "date": "c", "fetched_at": "yesterday"}}}'])
def test_notes_that_cant_be_read_are_no_notes(tmp_path, text):
    (tmp_path / "lists.json").write_text(text)
    assert read_notes(tmp_path) == {}


def test_the_oldest_list_says_how_old_they_are_and_identity_is_about_every_list(lists_path, github, own):
    github.commits[WA] = b"nothing"
    again(lists_path, github, now=NOW.replace(year=2030))
    loaded = load(lists_path, own)
    assert loaded.fetched.year != 2030 and loaded.identity == load(lists_path, own).identity
    own.write_text(OWN.replace("Mine", "Ours"))
    assert load(lists_path, own).identity != loaded.identity


def test_an_entry_nobody_can_read_is_counted(tmp_path, github, own):
    set_technologies(github, {"Bad": {"headers": 5}}, "z")
    _, said = again(tmp_path / "lists", github)
    assert "1 entries couldn't be read" in said[0] and load(tmp_path / "lists", own).refused[0].startswith("webappanalyzer: Bad")


def test_the_command(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(KuebikoUpdate, "update", lambda path, **more: calls.append((str(path), more)) or len(calls) != 2)
    main(["--lists-path", str(tmp_path), "--older-than", "7"])
    with pytest.raises(SystemExit) as stopped:
        main(["--check"])
    assert stopped.value.code == 3 and calls[0] == (str(tmp_path), {"older_than": 7, "write": True}) and calls[1][0].endswith("Kuebiko/lists") and calls[1][1] == {"older_than": None, "write": False}
    for wrong in (["--older-than", "0"], ["--older-than", "x"], ["more"]):
        with pytest.raises(SystemExit) as stopped:
            main(wrong)
        assert stopped.value.code == 2


def test_the_addresses_are_what_github_has():
    assert COMMIT_URL.format(repo="a/b", branch="main") == "https://api.github.com/repos/a/b/commits/main"
    assert FILE_URL.format(repo="a/b", commit="c", file="d/e.json") == "https://raw.githubusercontent.com/a/b/c/d/e.json"
    assert [(one.repo, len(one.files)) for one in PUBLIC_LISTS] == [(WA, 28), (RECOG, 9), ("projectdiscovery/nuclei-templates", 1)]
