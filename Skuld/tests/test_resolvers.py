import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import pytest
from Bifrost.BifrostHTTP import DownloadFailed
from Skuld import SkuldResolvers
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldResolvers import ResolverList, addresses_in
from Skuld.tests.conftest import resolver_list

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def make(tmp_path):
    def make(gives, now=NOW, url="https://public-dns.info/list"):
        def fetch(asked):
            assert asked == url
            if isinstance(gives, Exception):
                raise gives
            return gives
        return ResolverList(SkuldConfig(db_path=tmp_path / "s.db", resolvers_path=tmp_path / "t" / "resolvers.txt", resolvers_url=url), fetch, lambda: now)
    return make


def refresh(resolvers):
    return asyncio.run(resolvers.refresh())


def test_the_first_list_and_the_next(make):
    first = make(resolver_list(600))
    assert first.due() and not first.there
    assert refresh(first) == (True, "new resolver list: 600 resolvers (600 new, 0 gone)") and first.there and not first.due()
    assert refresh(make(resolver_list(600, start=50))) == (True, "new resolver list: 600 resolvers (50 new, 50 gone)")
    assert first.path.read_text().splitlines()[0] == "198.18.0.50" and not first.path.with_name("resolvers.txt.new").exists()


def test_it_is_due_after_a_week_or_when_the_address_changes(make):
    refresh(make(resolver_list(600)))
    assert not make("", now=NOW + timedelta(days=6.9)).due() and make("", now=NOW + timedelta(days=7)).due()
    assert make("", url="https://raw.githubusercontent.com/other").due()


def test_the_same_list_keeps_its_date_so_an_old_one_still_looks_old(make):
    resolvers = make(resolver_list(600))
    refresh(resolvers)
    old = datetime(2026, 10, 16, 12).timestamp()
    os.utime(resolvers.path, (old, old))
    worked, said = refresh(make(resolver_list(600), now=NOW + timedelta(days=8)))
    assert worked and "still the same 600 resolvers as on 2026-10-16" in said and resolvers.path.stat().st_mtime == old
    assert not make("", now=NOW + timedelta(days=9)).due()      # it was looked at; not again tomorrow


@pytest.mark.parametrize("gives, message", [
    (OSError("404: Not Found"), "couldn't be fetched: 404"),
    ("<html>log in to the hotel's wifi</html>", "gave 0 resolvers, too few"),
    (resolver_list(499), "gave 499 resolvers, too few"),
])
def test_what_isnt_a_list_changes_nothing(make, gives, message):
    good = make(resolver_list(600))
    refresh(good)
    before = good.path.read_text(), good.notes.read_text()
    worked, said = refresh(make(gives, now=NOW + timedelta(days=8)))
    assert not worked and message in said and (good.path.read_text(), good.notes.read_text()) == before
    assert make("", now=NOW + timedelta(days=8)).due()          # so it's tried again


@pytest.mark.parametrize("notes", ["", "[]", "{}", '{"fetched_at": 5, "url": "x"}'])
def test_unreadable_notes_mean_fetching_again(make, notes):
    resolvers = make(resolver_list(600))
    refresh(resolvers)
    resolvers.notes.write_text(notes)
    assert resolvers.due()


def test_only_addresses_count_each_once():
    assert addresses_in("192.0.2.1\n # comment\n192.0.2.1 \nexample.com\n2001:db8::1\n") == ["192.0.2.1", "2001:db8::1"]


def test_a_list_in_the_modules_own_config_wins(make, world, monkeypatch):
    plan = world.target()
    assert make("").takers(plan.pipelines["full"]) == ["proteus"] and make("").takers(plan.pipelines["check"]) == ["huginn"]
    monkeypatch.setattr(SkuldResolvers, "own_settings", lambda step: {"resolvers_path": "mine.txt"} if step.module == "Huginn" else {})
    assert make("").takers(plan.pipelines["full"]) == ["proteus"] and make("").takers(plan.pipelines["check"]) == []
    assert make("").given_to(plan.pipelines["check"]).settings == {}


def test_the_list_is_downloaded_through_bifrost(tmp_path, monkeypatch):
    # and so only from a listed service (Bifrost's step F5). Skuld fetches it from its own event loop
    asked = []

    def download(url):
        asked.append(url)
        if len(asked) == 2:
            raise DownloadFailed("answered 500")
        return resolver_list(600).encode() + b"\xff"
    monkeypatch.setattr(SkuldResolvers, "download", download)
    resolvers = ResolverList(SkuldConfig(db_path=tmp_path / "s.db", resolvers_path=tmp_path / "resolvers.txt"))
    assert refresh(resolvers)[0] and resolvers.there and asked == ["https://public-dns.info/nameservers.txt"]
    worked, said = refresh(resolvers)
    assert not worked and "couldn't be fetched: answered 500" in said


def test_a_real_download_works_from_inside_skulds_loop(tmp_path):
    # nothing is sent: the test guard stops the name lookup, which shows that it really came that far
    resolvers = ResolverList(SkuldConfig(db_path=tmp_path / "s.db", resolvers_path=tmp_path / "resolvers.txt"))
    with pytest.raises(AssertionError, match="a test tried to look up a real name"):
        refresh(resolvers)
