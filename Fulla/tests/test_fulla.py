import io
import re
import time
import pytest
from Fulla import Fulla as command
from Fulla.FullaCollection import Collection
from Fulla.FullaCopy import ANSWER, ELSEWHERE, FINISHED_PAGE, FROM_BEFORE, KINDS, NOT_SENT, SAID_BY_A_SERVER
from Fulla.tests.helpers import a_copy
from Heimdall import HeimdallConfig
from tests.separate_process import run_module

NOW = time.time()


@pytest.fixture
def folder(tmp_path):
    with Collection(tmp_path / "copies") as copies:
        copies.keep(a_copy("https://a.example.com/", at=1766900000), b"page")
        copies.keep(a_copy("https://a.example.com/gone\x1b[31m", at=NOW, status=404, whole=False), b"not found")
        copies.keep(a_copy("https://b.example.com/", at=NOW, status=None, error="timeout"))
    return tmp_path / "copies"


@pytest.fixture
def fulla(monkeypatch, capsys):
    def run(*arguments, answer=None):
        monkeypatch.setattr("sys.argv", ["fulla", *map(str, arguments)])
        stdin = io.StringIO(answer or "")
        stdin.isatty = lambda: answer is not None
        monkeypatch.setattr("sys.stdin", stdin)
        code = 0
        try:
            command.main()
        except SystemExit as ended:
            code = ended.code
        said = capsys.readouterr()
        return code, said.out, said.err
    return run


def many(folder) -> int:
    with Collection(folder, create=False) as copies:
        return len(copies.index.find("1"))


def test_show_says_per_site_what_there_is(fulla, folder):
    code, out, err = fulla("show", "--copies-path", folder)
    assert code == 0 and re.fullmatch(r"a\.example\.com  2 copies  2025-12-28T05:33 to 20\S+\nb\.example\.com  1 copy  \S+ to \S+\n", out)
    assert err == "3 copies and 1 different body, 0.0 MB\n"


def test_show_of_one_site_says_every_copy(fulla, folder):
    code, out, err = fulla("show", "--copies-path", folder, "--site", "a.example.com")
    assert out.splitlines()[0] == "1  2025-12-28T05:33:20  200  GET https://a.example.com/  4 bytes"
    assert out.splitlines()[1].endswith("  404  GET https://a.example.com/gone[31m  9 bytes (not kept)") and len(out.splitlines()) == 2
    assert err.startswith("2 copies and 1 different body")
    assert "  timeout  GET https://b.example.com/  0 bytes" in fulla("show", "--copies-path", folder, "--site", "b.example.com")[1]


def test_a_targets_collection_is_in_its_folder(fulla, folder, tmp_path, monkeypatch):
    (tmp_path / "targets" / "acme").mkdir(parents=True)
    (tmp_path / "targets" / "acme" / "target.toml").write_text('rules_checked = 2026-12-28\n[scope]\ninclude = ["*.example.com"]\n[rules]\nallowed = ["passive"]\n')
    folder.rename(tmp_path / "targets" / "acme" / "copies")
    monkeypatch.setattr(HeimdallConfig, "HEIMDALL_CONFIG", tmp_path / "heimdall.json")
    (tmp_path / "heimdall.json").write_text(f'{{"targets_path": "{tmp_path / "targets"}"}}')
    assert fulla("show", "acme")[1].startswith("a.example.com  2 copies")


def test_delete_says_what_goes_and_asks(fulla, folder):
    code, out, err = fulla("delete", "--copies-path", folder, "--everything", answer="no\n")
    assert (code, out) == (0, "") and f"This deletes 3 copies and 1 different body, 0.0 MB, from {folder}. It can't be undone." in err and err.endswith("nothing was deleted\n") and many(folder) == 3
    assert many(folder) == 3 and fulla("delete", "--copies-path", folder, "--everything", answer="")[1] == "" and many(folder) == 3      # no answer isn't a yes
    code, out, err = fulla("delete", "--copies-path", folder, "--everything", answer="Yes\n")
    assert (code, out) == (0, "deleted 3 copies and 1 different body, 0.0 MB\n") and many(folder) == 0
    assert "Only copies were deleted" in err and str(folder.parent / "runs") in err


def test_delete_without_somebody_to_ask_needs_yes(fulla, folder):
    code, _, err = fulla("delete", "--copies-path", folder, "--everything")
    assert code == 2 and "--yes deletes without asking" in err and many(folder) == 3
    code, out, err = fulla("delete", "--copies-path", folder, "--site", "a.example.com", "--yes")
    assert code == 0 and out.startswith("deleted 2 copies") and "can't be undone" not in err and many(folder) == 1


def test_delete_by_age_and_by_both(fulla, folder):
    assert fulla("delete", "--copies-path", folder, "--expire-days", 30, "--site", "b.example.com", "--yes")[2] == "there is nothing to delete\n"
    assert fulla("delete", "--copies-path", folder, "--expire-days", 30, "--yes")[1].startswith("deleted 1 copy and 1 different body") and many(folder) == 2


@pytest.mark.parametrize("arguments, message", [
    (["show", "--copies-path", "nowhere"], "there is no collection in nowhere"), (["show", "nobody"], "nobody"), (["delete", "--copies-path", "x", "--expire-days", "0"], "expire_days"),
])
def test_a_mistake_is_one_line_and_code_2(fulla, tmp_path, monkeypatch, arguments, message):
    monkeypatch.chdir(tmp_path)
    code, out, err = fulla(*arguments)
    assert (code, out) == (2, "") and err.startswith("fulla: error: ") and message in err and err.count("\n") == 1


def test_the_real_command(folder, tmp_path):
    done = run_module("Fulla", "show", "--copies-path", str(folder), cwd=tmp_path)
    assert done.returncode == 0 and "b.example.com  1 copy" in done.stdout


def test_what_a_server_once_said_are_the_answers_from_now_and_from_before(fulla, tmp_path):
    # for who reads pages: an old one is as good to read, though Gna never hands it out
    assert SAID_BY_A_SERVER == (ANSWER, FROM_BEFORE) and set(KINDS) - set(SAID_BY_A_SERVER) == {FINISHED_PAGE, NOT_SENT, ELSEWHERE}
    with Collection(tmp_path / "old") as copies:
        copies.keep(a_copy("https://a.example.com/", key=None, kind=FROM_BEFORE), b"page")
        copies.keep(a_copy("https://a.example.com/"), b"page")
        assert [copy.kind for copy in copies.index.find("kind IN (?, ?)", *SAID_BY_A_SERVER)] == [FROM_BEFORE, ANSWER]
    old, now = fulla("show", "--copies-path", tmp_path / "old", "--site", "a.example.com")[1].splitlines()
    assert old.endswith("https://a.example.com/  4 bytes (from before)") and now.endswith("https://a.example.com/  4 bytes")
