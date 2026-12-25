import json
import os
import time
from datetime import datetime, timedelta, timezone
import pytest
from Bifrost.BifrostDownload import DownloadFailed
from Huginn import Huginn, HuginnResolverList
from Huginn import HuginnConfig as config_module
from Huginn.HuginnConfig import DEFAULT_LIST
from Huginn.HuginnResolverList import file_age_days, load_resolver_list, main, update
from tests.separate_process import run_module

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
URL = "https://public-dns.info/nameservers.txt"


def resolver_list(count, start=0):
    return "".join(f"198.18.{n // 256}.{n % 256}\n" for n in range(start, start + count)).encode()


@pytest.fixture
def get(tmp_path):
    # get(what the address gives, ...): (worked, what was said, how often it was asked)
    def get(gives, now=NOW, url=URL, **more):
        said, asked = [], []

        def fetch(address):
            asked.append(address)
            if isinstance(gives, Exception):
                raise gives
            return gives
        worked = update(tmp_path / "t" / "resolvers.txt", url, fetch, now=now, say=said.append, **more)
        assert set(asked) <= {url}
        return worked, " ".join(said), len(asked)
    get.path = tmp_path / "t" / "resolvers.txt"
    get.notes = tmp_path / "t" / "resolvers.txt.json"
    return get


def test_the_first_list_and_the_next(get):
    assert get(resolver_list(600)) == (True, "new resolver list: 600 resolvers (600 new, 0 gone)", 1)
    assert get(resolver_list(600, start=50)) == (True, "new resolver list: 600 resolvers (50 new, 50 gone)", 1)
    assert get.path.read_text().splitlines()[0] == "198.18.0.50" and {one.name for one in get.path.parent.iterdir()} == {"resolvers.txt", "resolvers.txt.json"}
    assert json.loads(get.notes.read_text()) == {"fetched_at": "2026-12-24T12:00:00Z", "url": URL}


def test_only_when_it_is_long_enough_ago_or_from_somewhere_else(get):
    assert get(resolver_list(600), older_than=7)[2] == 1
    assert get(b"", older_than=7, now=NOW + timedelta(days=6.9)) == (True, "the resolver list is less than 7 days old: nothing to do", 0)
    assert get(resolver_list(600), older_than=7, now=NOW + timedelta(days=7))[2] == 1
    assert get(resolver_list(600), older_than=7, now=NOW + timedelta(days=7), url="https://raw.githubusercontent.com/other")[2] == 1
    get.path.unlink()
    assert get(resolver_list(600), older_than=7, now=NOW + timedelta(days=7), url="https://raw.githubusercontent.com/other")[2] == 1
    assert get(resolver_list(600))[2] == 1          # asked for by hand


def test_the_same_list_keeps_its_date_so_an_old_one_still_looks_old(get):
    get(resolver_list(600))
    old = datetime(2026, 10, 16, 12).timestamp()
    os.utime(get.path, (old, old))
    worked, said, _ = get(resolver_list(600), now=NOW + timedelta(days=8))
    assert worked and "still the same 600 resolvers as on 2026-10-16" in said and get.path.stat().st_mtime == old
    assert get(b"", older_than=7, now=NOW + timedelta(days=9))[2] == 0      # it was looked at; not again tomorrow


@pytest.mark.parametrize("gives, message", [
    (OSError("404: Not Found"), "couldn't be fetched: 404"), (DownloadFailed("answered 500"), "couldn't be fetched: answered 500"),
    (b"<html>log in to the hotel's wifi</html>", "gave 0 resolvers, too few"), (resolver_list(499), "gave 499 resolvers, too few"), (b"\xff\xfe", "too few"),
])
def test_what_isnt_a_list_changes_nothing(get, gives, message):
    get(resolver_list(600))
    before = get.path.read_text(), get.notes.read_text()
    worked, said, _ = get(gives, now=NOW + timedelta(days=8))
    assert not worked and said.startswith("not updated: ") and message in said and (get.path.read_text(), get.notes.read_text()) == before
    assert get(gives, older_than=7, now=NOW + timedelta(days=8))[2] == 1          # so it's tried again


@pytest.mark.parametrize("notes", ["", "[]", "{}", '{"fetched_at": 5, "url": "' + URL + '"}', '{"fetched_at": "yesterday", "url": "' + URL + '"}'])
def test_unreadable_notes_mean_fetching_again(get, notes):
    get(resolver_list(600))
    get.notes.write_text(notes)
    assert get(resolver_list(600), older_than=7)[2] == 1


def write_lines(path, lines):
    path.write_text("\n".join(lines) + "\n")
    return path


def test_load_resolver_list_reads_addresses_and_counts_the_rest(tmp_path):
    path = write_lines(tmp_path / "resolvers.txt", [
        "# public resolvers", "8.8.8.8", "  1.1.1.1  ", "", "2606:4700:4700::1111", "9.9.9.9 # Quad9",
        "not-an-ip", "dns.example.com", "8.8.8.8", "300.1.1.1",
    ])
    assert load_resolver_list(path) == (["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "9.9.9.9"], 3)


def test_load_resolver_list_writes_ipv6_the_standard_way(tmp_path):
    path = write_lines(tmp_path / "resolvers.txt", ["2001:DB8:0:0::53"])
    assert load_resolver_list(path) == (["2001:db8::53"], 0)


def test_file_age_days(tmp_path):
    path = write_lines(tmp_path / "resolvers.txt", ["8.8.8.8"])
    three_days_ago = time.time() - 3 * 86400
    os.utime(path, (three_days_ago, three_days_ago))
    assert round(file_age_days(path), 2) == 3.0


# --- the command ---

@pytest.fixture
def called(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(config_module, "HUGINN_CONFIG", tmp_path / "huginn_config.json")
    monkeypatch.setattr(HuginnResolverList, "update", lambda path, url, **more: calls.append((str(path), url, more)) or len(calls) != 3)
    return calls


def test_where_the_list_goes_and_comes_from(tmp_path, called, monkeypatch):
    monkeypatch.setattr("sys.argv", ["huginn", "update"])
    Huginn.main()
    (tmp_path / "huginn_config.json").write_text('{"resolvers_path": "mine.txt", "resolvers_url": "https://raw.githubusercontent.com/r"}')      # a list that isn't there yet
    main(["--older-than", "7"])
    with pytest.raises(SystemExit) as ended:
        main(["--resolvers-path", "other.txt", "--resolvers-url", URL])
    assert called == [(str(DEFAULT_LIST), URL, {"older_than": None}), ("mine.txt", "https://raw.githubusercontent.com/r", {"older_than": 7}), ("other.txt", URL, {"older_than": None})] and ended.value.code == 3


@pytest.mark.parametrize("argv", [["--older-than", "0"], ["--resolvers-url", "http://public-dns.info/x"], ["--resolvers-url", "https://example.com/list"], ["-c", "nope.json"], ["more"]])
def test_a_mistake_is_said_before_anything_is_asked(called, argv, capsys):
    with pytest.raises(SystemExit) as ended:
        main(argv)
    assert ended.value.code == 2 and called == [] and "huginn update: error:" in capsys.readouterr().err


def test_the_default_place_is_where_skuld_looks():
    from Skuld.SkuldConfig import SkuldConfig
    assert DEFAULT_LIST == SkuldConfig.resolvers_path


def test_a_real_update_goes_through_bifrost_and_cant_leave_a_test(tmp_path):
    ended = run_module("Huginn", "update", "--resolvers-path", str(tmp_path / "r.txt"), cwd=tmp_path)
    assert "tried to use the network" in ended.stderr and not (tmp_path / "r.txt").exists()        # it really came that far
