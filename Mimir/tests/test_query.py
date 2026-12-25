import sqlite3
from datetime import datetime, timedelta
import pytest
from Mimir.MimirImport import import_file
from Mimir.MimirQuery import MimirQuery
from Mimir.MimirSchema import SCHEMA_VERSION, open_db
from Mimir.tests.helpers import a, change, changes_json, collected_json, entry, finding, found_by, make_target, resolved_json, site, takeover_json, web_json, write_json

NOW = datetime(2026, 12, 23, 10, 0, 0)


def day(n):
    return f"2026-12-{n:02}T00:00:00Z"


def dangles(name, target):
    return entry(name, "input", [{"owner": name, "rtype": "CNAME", "value": target}]) | {"target": target}


@pytest.fixture
def store(tmp_path):
    # imports files in the order given and opens the result for reading: store(resolved_json(...), takeover_json(...))
    opened = []

    def make(*files, target="acme"):
        conn = open_db(tmp_path / "y.db")
        for i, data in enumerate(files):
            import_file(conn, make_target(tmp_path, target), write_json(tmp_path / f"{target}{i}.json", data), now=NOW + timedelta(seconds=i))
        conn.close()
        opened.append(MimirQuery(tmp_path / "y.db"))
        return opened[-1]
    yield make
    for query in opened:
        query.close()


# --- latest: what is known about every name now ---

def test_each_name_has_its_newest_status_whatever_order_the_files_came_in(store):
    newer = resolved_json(generated_at=day(5), dangling=[dangles("a.example.com", "gone.provider.net")])
    older = resolved_json(generated_at=day(1), resolved=[entry("a.example.com")])
    state, = store(newer, older).latest("acme")
    assert (state.name, state.status, state.time, state.dangling_target) == ("a.example.com", "dangling", day(5), "gone.provider.net")
    assert (state.first_seen, state.last_seen) == (day(1), day(5))


def test_a_name_a_newer_run_doesnt_mention_keeps_what_was_known(store):
    # decision ST6: that run didn't check it, so it says nothing about it
    state, = store(resolved_json(generated_at=day(1), resolved=[entry("a.example.com")]), resolved_json(generated_at=day(5))).latest("acme")
    assert (state.status, state.time, state.last_seen) == ("resolved", day(1), day(1))


def test_first_and_last_seen_are_the_runs_in_which_the_name_existed(store):
    # gone, failed and unverified don't count as seen; without IP and dangling do
    failed = [{"name": "a.example.com", "source": "input", "rtype": "A", "fails": 3}]
    state, = store(resolved_json(generated_at=day(1), unverified=[entry("a.example.com")]),
                   resolved_json(generated_at=day(2), exist_without_ip=[entry("a.example.com", records=[])]),
                   resolved_json(generated_at=day(3), dangling=[dangles("a.example.com", "x.net")]),
                   resolved_json(generated_at=day(4), failed=failed),
                   resolved_json(generated_at=day(5), gone=["a.example.com"])).latest("acme")
    assert (state.status, state.time, state.first_seen, state.last_seen) == ("gone", day(5), day(2), day(3))


def test_a_name_that_never_existed_was_never_seen(store):
    state, = store(resolved_json(gone=["a.example.com"])).latest("acme")
    assert (state.status, state.first_seen, state.last_seen) == ("gone", None, None)


def test_a_status_selects_on_the_latest_one_only(store):
    query = store(resolved_json(generated_at=day(1), resolved=[entry("a.example.com"), entry("b.example.com")]),
                  resolved_json(generated_at=day(2), gone=["a.example.com"]))
    assert [s.name for s in query.latest("acme")] == ["a.example.com", "b.example.com"]
    assert [s.name for s in query.latest("acme", status="resolved")] == ["b.example.com"]      # a.example.com once was
    assert query.latest("acme", status="dangling") == []


def test_runs_of_the_same_second_go_by_their_import(store):
    state, = store(resolved_json(resolved=[entry("a.example.com")]), resolved_json(gone=["a.example.com"])).latest("acme")
    assert state.status == "gone"


def test_a_file_without_its_time_counts_from_its_import(store):
    state, = store(resolved_json(generated_at=None, gone=["a.example.com"]), resolved_json(generated_at=day(5), resolved=[entry("a.example.com")])).latest("acme")
    assert (state.status, state.time) == ("gone", "2026-12-23T10:00:00Z")


# --- history: one name, run by run ---

def test_a_names_history_has_each_run_that_checked_it_oldest_first(store):
    query = store(
        resolved_json(generated_at=day(3), failed=[{"name": "a.example.com", "source": "input", "rtype": t, "fails": 3} for t in ("AAAA", "A")]),
        resolved_json(generated_at=day(1), resolved=[entry("a.example.com", "input", [
            {"owner": "a.example.com", "rtype": "CNAME", "value": "x.net"}, a("x.net"), a("x.net", "192.0.2.2")]), entry("b.example.com")]),
        resolved_json(generated_at=day(2), resolved=[entry("b.example.com")]))
    first, second = query.history("acme", "A.Example.com.")       # as a person may type it
    assert (first.run, first.status, first.source, first.failed_types) == ("20261201-000000-resolved", "resolved", "input", ())
    assert first.records == (("a.example.com", "CNAME", "x.net"), ("x.net", "A", "192.0.2.1"), ("x.net", "A", "192.0.2.2"))
    assert (second.time, second.status, second.records, second.failed_types) == (day(3), "failed", (), ("A", "AAAA"))


def test_a_name_no_run_checked_has_no_history(store):
    assert store(resolved_json(resolved=[entry("a.example.com")])).history("acme", "b.example.com") == []


# --- findings ---

def test_a_names_findings_are_those_of_the_newest_run_that_judged_it(store):
    query = store(
        takeover_json(generated_at=day(5), findings=[finding("a.example.com", verdict="claimable", score=90)]),
        takeover_json(generated_at=day(1), findings=[finding("a.example.com"), finding("b.example.com", verdict="not_claimable", score=0)]))
    assert [(f.name, f.verdict, f.score, f.time) for f in query.findings("acme")] == [
        ("a.example.com", "claimable", 90, day(5)), ("b.example.com", "not_claimable", 0, day(1))]
    assert query.findings("acme", verdict="needs_review") == []       # a.example.com's old verdict


def test_a_dangling_wildcard_keeps_every_target_of_its_newest_run(store):
    query = store(takeover_json(generated_at=day(1), findings=[finding("*.example.com", "dangling_wildcard", "old.net")]),
                  takeover_json(generated_at=day(2), findings=[finding("*.example.com", "dangling_wildcard", t) for t in ("two.net", "one.net")]))
    assert [f.target for f in query.findings("acme")] == ["one.net", "two.net"]


def test_findings_come_most_serious_first_then_by_score(store):
    query = store(takeover_json(findings=[finding("a.example.com", verdict="not_claimable", score=95), finding("b.example.com", score=30),
                                          finding("c.example.com", score=60), finding("d.example.com", verdict=None, score=None),
                                          finding("e.example.com", verdict="claimable", score=70)]))
    assert [f.name[0] for f in query.findings("acme")] == ["e", "c", "b", "a", "d"]
    assert query.findings("acme", verdict="needs_review")[0].details["evidence"] == [{"text": "gone.provider.net still doesn't exist", "points": 60}]


# --- runs ---

def test_runs_come_oldest_first_with_the_run_they_read(store):
    query = store(resolved_json(generated_at=day(2), complete=False, stop_reason="stalled"), takeover_json(generated_at=day(3), read_at=day(2)),
                  resolved_json(version=0, generated_at=day(1)))
    assert [(r.folder, r.format_version, r.complete, r.stop_reason, r.input_folder) for r in query.runs("acme")] == [
        ("20261201-000000-resolved", 0, True, None, None), ("20261202-000000-resolved", 1, False, "stalled", None),
        ("20261203-000000-takeover", 1, None, None, "20261202-000000-resolved")]


# --- what isn't an answer ---

def test_targets_are_kept_apart(store):
    store(resolved_json(resolved=[entry("a.example.com")]), takeover_json(findings=[finding("a.example.com")]), target="beta")
    query = store(resolved_json(resolved=[entry("b.example.com")]))
    assert [s.name for s in query.latest("acme")] == ["b.example.com"]
    assert (query.findings("acme"), query.history("acme", "a.example.com"), len(query.runs("acme"))) == ([], [], 1)


@pytest.mark.parametrize("ask, message", [
    (lambda q: q.latest("acm"), "nothing is imported for a target called 'acm'; the store has: acme"),
    (lambda q: q.latest("acme", status="dangeling"), "'dangeling' isn't a status; it's one of resolved, no_ip, dangling"),
    (lambda q: q.findings("acme", verdict="yes"), "'yes' isn't a verdict"),
])
def test_a_typo_is_an_error_not_an_empty_answer(store, ask, message):
    with pytest.raises(ValueError, match=message):
        ask(store(resolved_json()))


def test_no_database_yet_says_what_makes_one_and_makes_none(tmp_path):
    with pytest.raises(ValueError, match="there is no database at .* yet; `mimir import` creates it"):
        MimirQuery(tmp_path / "y.db")
    assert not (tmp_path / "y.db").exists()


def test_a_database_with_another_schema_version_isnt_read(tmp_path):
    conn = open_db(tmp_path / "y.db")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(ValueError, match="run `mimir rebuild`"):
        MimirQuery(tmp_path / "y.db")


def test_the_read_side_cant_write(store):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        store(resolved_json()).conn.execute("DELETE FROM runs")


# --- the last known state, for a module without fresh input (Skuld, decision OR6) ---

def test_the_names_worth_checking_again(store):
    query = store(resolved_json(generated_at=day(1), resolved=[entry("a.example.com")], exist_without_ip=[entry("b.example.com", records=[])]),
                  resolved_json(generated_at=day(2), gone=["a.example.com", "never.example.com"], unverified=[entry("maybe.example.com")]))
    assert query.ever_existed("acme") == ["a.example.com", "b.example.com"]       # a is gone now, and may come back


def test_the_last_known_state_goes_by_the_last_run_that_could_tell(store):
    failed = [{"name": "a.example.com", "source": "input", "rtype": "A", "fails": 3}]
    old = resolved_json(generated_at=day(1), resolved=[entry("a.example.com", "input"), entry("b.example.com"), entry("c.example.com")],
                        exist_without_ip=[entry("d.example.com", records=[])], dangling=[dangles("e.example.com", "old.net")])
    new = resolved_json(generated_at=day(2), failed=failed, gone=["b.example.com"], unverified=[entry("c.example.com", records=[a("c.example.com", "192.0.2.66")])],
                        dangling=[dangles("e.example.com", "new.net")])
    known = store(old, new).last_known("acme")
    assert known["resolved"] == [entry("a.example.com", "input"), entry("c.example.com")]      # no answer since doesn't take that away
    assert known["exist_without_ip"] == [entry("d.example.com", records=[])] and known["gone"] == ["b.example.com"]
    assert [(d["name"], d["target"], d["records"][0]["value"]) for d in known["dangling"]] == [("e.example.com", "new.net", "new.net")]
    assert (known["format"], known["format_version"], known["from_store"], known["failed"], known["unverified"]) == ("resolved", 1, True, [], [])


def test_the_last_known_wildcards_are_those_last_seen_per_parent(store):
    def wild(parent, *targets, ips=()):
        return {"name": parent, "ips": list(ips), "dangling_targets": list(targets), "rejected": 3}
    known = store(resolved_json(generated_at=day(1), wildcards=[wild("example.com", "one.net", "two.net"), wild("dev.example.com", ips=["192.0.2.9"])]),
                  resolved_json(generated_at=day(2), wildcards=[wild("example.com", "three.net")])).last_known("acme")
    assert known["wildcards"] == [wild("dev.example.com", ips=["192.0.2.9"]), wild("example.com", "three.net")]


def test_the_last_known_state_keeps_targets_apart(store):
    store(resolved_json(resolved=[entry("a.example.com")], wildcards=[{"name": "example.com", "ips": [], "dangling_targets": [], "rejected": 0}]), target="beta")
    known = store(resolved_json(resolved=[entry("b.example.com")])).last_known("acme")
    assert [d["name"] for d in known["resolved"]] == ["b.example.com"] and known["wildcards"] == []


def test_the_last_known_state_can_never_come_back_as_a_new_run(store, tmp_path):
    known = store(resolved_json(resolved=[entry("a.example.com")])).last_known("acme")
    conn = open_db(tmp_path / "y.db")
    with pytest.raises(ValueError, match="made from this store itself"):
        import_file(conn, make_target(tmp_path), write_json(tmp_path / "known.json", known), now=NOW)


# --- timeline: everything the runs said, for comparing them ---

def test_the_timeline_has_every_names_history_in_order_whatever_order_the_files_came_in(store):
    failed = [{"name": "a.example.com", "source": "input", "rtype": "AAAA", "fails": 3}, {"name": "slow.example.com", "source": "input", "rtype": "A", "fails": 3}]
    chain = [{"owner": "a.example.com", "rtype": "CNAME", "value": "x.net"}, a("x.net")]
    line = store(resolved_json(generated_at=day(5), resolved=[entry("a.example.com", "input", chain)], failed=failed),
                 resolved_json(generated_at=day(1), dangling=[dangles("a.example.com", "x.net")], exist_without_ip=[entry("b.example.com", records=[])]),
                 resolved_json(generated_at=day(9), gone=["a.example.com"], unverified=[entry("b.example.com")])).timeline("acme")
    assert [run.time for run in line.runs] == [day(1), day(5), day(9)]
    assert [(one.time, one.status) for one in line.sightings["a.example.com"]] == [(day(1), "dangling"), (day(5), "resolved"), (day(9), "gone")]
    first, second, last = line.sightings["a.example.com"]
    assert (first.dangling_target, first.failed_types, second.source, second.failed_types) == ("x.net", (), "input", ("AAAA",))
    assert second.records == (("a.example.com", "CNAME", "x.net"), ("x.net", "A", "192.0.2.1")) and last.records == ()
    assert second.run == line.runs[1].folder
    # only what a run could tell: no answer, or maybe a wildcard's, says nothing about whether a name exists
    assert [one.status for one in line.sightings["b.example.com"]] == ["no_ip"] and "slow.example.com" not in line.sightings


def test_the_timeline_has_the_wildcards_and_findings_per_run(store):
    wild = {"name": "w.example.com", "ips": ["192.0.2.9"], "dangling_targets": [], "rejected": 4}
    line = store(resolved_json(generated_at=day(1), wildcards=[wild], unknown_parents=["dev.example.com"]), resolved_json(generated_at=day(2)),
                 takeover_json(generated_at=day(4), findings=[finding(verdict="claimable")]), takeover_json(generated_at=day(3), findings=[finding()])).timeline("acme")
    one, two, *_ = (run.folder for run in line.runs)
    assert line.wildcards == {one: {"w.example.com"}} and line.unknown_parents == {one: {"dev.example.com"}}
    assert [found.verdict for found in line.findings] == ["needs_review", "claimable"] and line.findings[0].details["next_step"]
    assert [run.format for run in line.runs] == ["resolved", "resolved", "takeover", "takeover"]


def test_the_timeline_is_about_one_target(store):
    store(resolved_json(resolved=[entry("a.example.com")], wildcards=[{"name": "w.example.com", "ips": [], "dangling_targets": [], "rejected": 0}]), target="beta")
    line = store(resolved_json(), target="acme").timeline("acme")
    assert (len(line.runs), line.sightings, line.wildcards, line.findings) == (1, {}, {}, [])


# --- Argus's reports ---

def test_the_reports_say_which_runs_they_covered_and_what_changed(store):
    later = changes_json(generated_at=day(9), changes=[change("back"), change("gone", "a.example.com")], runs=["c"])
    query = store(later, changes_json(generated_at=day(8), changes=[change("moved", before=["192.0.2.1"])], runs=["a", "b"]), resolved_json())
    assert query.reported_runs("acme") == {"a", "b", "c"}
    assert [(one.reported, one.kind, one.name) for one in query.changes("acme")] == [
        (day(8), "moved", "www.example.com"), (day(9), "back", "www.example.com"), (day(9), "gone", "a.example.com")]
    assert query.changes("acme")[0].details == {"notable": True, "before": ["192.0.2.1"]} and query.changes("acme")[0].time == "2026-12-20T00:00:00Z"


def test_a_report_isnt_a_look_at_the_target(store):
    query = store(resolved_json(resolved=[entry("www.example.com")]), changes_json(changes=[change()]))
    assert [run.format for run in query.timeline("acme").runs] == ["resolved"] and [state.status for state in query.latest("acme")] == ["resolved"]


def test_reports_belong_to_their_target(store):
    store(changes_json(changes=[change()], runs=["a"]), target="beta")
    query = store(resolved_json(), target="acme")
    assert (query.reported_runs("acme"), query.changes("acme")) == (set(), [])


# --- what outside sources know (Vor) ---

def test_collected_gives_every_name_with_who_said_what_when(store):
    query = store(collected_json(generated_at=day(22), names={"www.example.com": [found_by("thc", last="2026-12-20"), found_by(wildcard=True)]}),
                  collected_json(generated_at=day(21), names={"www.example.com": [found_by(first="2026-01-01", until="2027-01-01")], "a.example.com": [found_by()]}))
    found = query.collected("acme")
    assert list(found) == ["a.example.com", "www.example.com"]
    assert [(one.time, one.source, one.knows_from, one.wildcard, one.first_seen, one.last_seen, one.valid_until) for one in found["www.example.com"]] == [
        (day(21), "certspotter", "certificates", False, "2026-01-01", None, "2027-01-01"), (day(22), "certspotter", "certificates", True, None, None, None),
        (day(22), "thc", "dns", False, None, "2026-12-20", None)]
    assert found["a.example.com"][0].run == "20261221-000000-collected"


def test_a_name_that_was_only_collected_says_nothing_about_existing(store):
    query = store(collected_json(), resolved_json(gone=["www.example.com"]))
    assert (query.ever_existed("acme"), query.last_known("acme")["resolved"], len(query.latest("acme"))) == ([], [], 1)
    alone = store(collected_json(), target="beta")
    assert (alone.latest("beta"), alone.history("beta", "www.example.com"), alone.timeline("beta").sightings) == ([], [], {})


def test_the_timeline_has_what_was_collected_and_the_runs_it_came_from(store):
    store(collected_json(), target="beta")
    line = store(resolved_json(), collected_json(names={"b.example.com": [found_by()]}), target="acme").timeline("acme")
    assert [run.format for run in line.runs] == ["resolved", "collected"] and list(line.collected) == ["b.example.com"]


# --- what answered over HTTP (Muninn) ---

def test_sites_gives_every_address_as_it_was_last_found(store):
    store(web_json(), target="beta")
    query = store(web_json(generated_at=day(22), sites=[site(status=None), site("b.example.com", 404)]), web_json(generated_at=day(21), sites=[site(title="Home", as_browser=True), site("a.example.com", 200)]), target="acme")
    assert [(one.url, one.status, one.time) for one in query.sites("acme")] == [("https://a.example.com/", 200, day(21)), ("https://b.example.com/", 404, day(22)), ("https://www.example.com/", None, day(22))]
    line = query.timeline("acme")
    assert [(one.time, one.name, one.title, one.as_browser) for one in line.sites] == [(day(21), "a.example.com", None, False), (day(21), "www.example.com", "Home", True), (day(22), "b.example.com", None, False), (day(22), "www.example.com", None, False)]
    assert [run.format for run in line.runs] == ["web", "web"] and line.sites[0].details["headers"] == {"server": "nginx"}
