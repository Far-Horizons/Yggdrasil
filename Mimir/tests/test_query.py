import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
import pytest
from Mimir.MimirExport import last_known
from Mimir.MimirImport import import_file
from Mimir.MimirQuery import MimirQuery, NeedsRebuild, unusable
from Mimir.MimirSchema import SCHEMA_VERSION, open_db
from tests.separate_process import environment
from Mimir.tests.helpers import a, change, changes_json, collected_json, entry, finding, found_by, look, looks_json, mention, mentions_json, make_target, product, resolved_json, site, software_site, takeover_json, technologies_json, text, web_json, write_json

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
    known = last_known(store(old, new), "acme")
    assert known["resolved"] == [entry("a.example.com", "input"), entry("c.example.com")]      # no answer since doesn't take that away
    assert known["exist_without_ip"] == [entry("d.example.com", records=[])] and known["gone"] == ["b.example.com"]
    assert [(d["name"], d["target"], d["records"][0]["value"]) for d in known["dangling"]] == [("e.example.com", "new.net", "new.net")]
    assert (known["format"], known["format_version"], known["from_store"], known["failed"], known["unverified"]) == ("resolved", 1, True, [], [])


def test_the_last_known_wildcards_are_those_last_seen_per_parent(store):
    def wild(parent, *targets, ips=()):
        return {"name": parent, "ips": list(ips), "dangling_targets": list(targets), "empty": not (targets or ips), "rejected": 3}
    known = last_known(store(resolved_json(generated_at=day(1), wildcards=[wild("example.com", "one.net", "two.net"), wild("odd.example.com"), wild("dev.example.com", ips=["192.0.2.9"])]),
                  resolved_json(generated_at=day(2), wildcards=[wild("example.com", "three.net")])), "acme")
    assert known["wildcards"] == [wild("dev.example.com", ips=["192.0.2.9"]), wild("example.com", "three.net"), wild("odd.example.com")]


def test_the_last_known_state_keeps_targets_apart(store):
    store(resolved_json(resolved=[entry("a.example.com")], wildcards=[{"name": "example.com", "ips": [], "dangling_targets": [], "rejected": 0}]), target="beta")
    known = last_known(store(resolved_json(resolved=[entry("b.example.com")])), "acme")
    assert [d["name"] for d in known["resolved"]] == ["b.example.com"] and known["wildcards"] == []


def test_the_last_known_state_can_never_come_back_as_a_new_run(store, tmp_path):
    known = last_known(store(resolved_json(resolved=[entry("a.example.com")])), "acme")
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
    assert (query.ever_existed("acme"), last_known(query, "acme")["resolved"], len(query.latest("acme"))) == ([], [], 1)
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


# --- what software runs where (Kuebiko) ---

def test_software_gives_every_place_as_it_was_last_found(store):
    store(technologies_json(), target="beta")
    old = technologies_json(generated_at=day(21), sites=[software_site(products=[product("Old")]), software_site("a.example.com", products=[product("zeta"), product("Alpha", versions=["1", "2"], cpe="c", certainty=60, shown=False)])])
    query = store(technologies_json(generated_at=day(22), sites=[software_site(products=[], firewall="Akamai", status=403)], signatures="bb22"), old, target="acme")
    first, second = query.software("acme")
    assert (first.url, first.time, first.name, [one.name for one in first.products]) == ("https://a.example.com/", day(21), "a.example.com", ["Alpha", "zeta"])
    alpha = first.products[0]
    assert (alpha.versions, alpha.cpe, alpha.certainty, alpha.shown, alpha.details["kinds"], alpha.details["signs"][0]["found"]) == (("1", "2"), "c", 60, False, ["Web servers"], "swifty")
    assert (second.url, second.time, second.products, second.firewall, second.status) == ("https://www.example.com/", day(22), (), "Akamai", 403)
    line = query.timeline("acme")
    assert [(run.format, run.signatures) for run in line.runs] == [("technologies", "aa11"), ("technologies", "bb22")]
    assert [(one.time, one.name) for one in line.software] == [(day(21), "a.example.com"), (day(21), "www.example.com"), (day(22), "www.example.com")]
    assert query.targets() == ["acme", "beta"]


# --- what websites look like (Eidolon) ---

def test_looks_give_every_place_as_it_was_last_known(store):
    old = looks_json(generated_at=day(21), sites=[look(picture="old.webp"), look("a.example.com", status=None, picture=None, finished=False)])
    query = store(looks_json(generated_at=day(22), sites=[look(picture="new.webp", visited=False)], model="newer", same_look=0.1), old, target="acme")
    first, second = query.looks("acme")
    assert (first.url, first.time, first.status, first.error, first.picture, first.fingerprint, first.finished, first.visited) == ("https://a.example.com/", day(21), None, "timeout", None, None, False, True)
    assert (second.url, second.time, second.name, second.picture, second.taken_at, second.fingerprint, second.visited, second.details["requests"]) == ("https://www.example.com/", day(22), "www.example.com", "new.webp", "2026-12-21T12:40:00Z", None, False, 3)
    line = query.timeline("acme")
    assert [(run.format, run.model, run.same_look) for run in line.runs] == [("looks", "a model", 0.055), ("looks", "newer", 0.1)]
    assert [(one.time, one.name, one.fingerprint) for one in line.looks] == [(day(21), "a.example.com", None), (day(21), "www.example.com", "AQID"), (day(22), "www.example.com", None)]


# --- the logic review of 2026-12-25: what is over ends ---

def judged(at, *names, read=None, **more):
    return takeover_json(generated_at=day(at), read_at=day(read) if read else "2020-01-01T00:00:00Z", findings=[finding(name, verdict="claimable") for name in names]) | more


OLD, STAR = "old.example.com", "*.w.example.com"


@pytest.mark.parametrize("looked, later, stands", [
    ({"resolved": [entry(OLD)]}, {}, False),                # it points at nothing any more
    ({"gone": [OLD]}, {}, False),
    ({"resolved": [entry("www.example.com")]}, {}, True),   # nobody looked at it
    ({"unverified": [entry(OLD)]}, {}, True),               # looked, and couldn't tell
    ({"resolved": [entry(OLD)]}, {"complete": False}, True)])
def test_a_finding_ends_when_a_later_run_looked_and_had_nothing_to_say(store, looked, later, stands):
    # "claimable" stayed in the list for ever after the record was fixed
    query = store(judged(1, OLD), resolved_json(generated_at=day(2), **looked), judged(3, read=2, **later))
    assert [f.name for f in query.findings("acme")] == ([OLD] if stands else [])


def test_only_the_file_a_takeover_run_read_counts(store):
    # Charon failed after run 2; the file it read in run 4 has nothing about this name
    query = store(judged(1, OLD), resolved_json(generated_at=day(2), dangling=[dangles(OLD, "gone.provider.net")]), resolved_json(generated_at=day(3), resolved=[entry("www.example.com")]), judged(4, read=3))
    assert [f.name for f in query.findings("acme")] == [OLD]


@pytest.mark.parametrize("before, after, stands", [(None, 3, False), (1, None, True), (None, 5, True)])
def test_a_takeover_run_that_read_what_the_store_knew(store, before, after, stands):
    from_store = judged(4)
    from_store["input"]["from_store"] = True
    looks = [resolved_json(generated_at=day(at), resolved=[entry(OLD)]) for at in (before, after) if at is not None]
    assert [f.name for f in store(judged(2, OLD), *looks, from_store).findings("acme")] == ([OLD] if stands else [])


@pytest.mark.parametrize("more, stands", [({}, False), ({"unknown_parents": ["w.example.com"]}, True), ({"wildcards_checked": False}, True), ({"wildcards_checked": True}, False)])
def test_a_wildcards_finding_ends_when_its_parent_was_probed_again(store, more, stands):
    star = takeover_json(generated_at=day(1), findings=[finding(STAR, "dangling_wildcard")])
    query = store(star, resolved_json(generated_at=day(2), resolved=[entry("www.w.example.com")], **more), judged(3, read=2))
    assert [f.name for f in query.findings("acme")] == ([STAR] if stands else [])


def test_a_stopped_takeover_run_adds_to_what_was_known(store):
    both = [finding(STAR, "dangling_wildcard", target) for target in ("a.net", "b.net")]
    query = store(takeover_json(generated_at=day(1), findings=both), takeover_json(generated_at=day(2), findings=[finding(STAR, "dangling_wildcard", "a.net", score=90)]) | {"complete": False})
    assert sorted((f.target, f.score) for f in query.findings("acme")) == [("a.net", 90), ("b.net", 30)]


@pytest.mark.parametrize("later, there", [
    ({"resolved": [entry("www.w.example.com")]}, False), ({"resolved": [entry("www.example.com")]}, True), ({"resolved": [entry("www.w.example.com")], "complete": False}, True),
    ({"resolved": [entry("www.w.example.com")], "wildcards": [{"name": "example.com", "ips": ["192.0.2.9"], "dangling_targets": [], "rejected": 0}]}, True),
    ({"resolved": [entry("www.w.example.com")], "wildcards_checked": False}, True)])
def test_a_wildcard_a_later_run_didnt_find_isnt_the_last_known_state(store, later, there):
    wild = {"name": "w.example.com", "ips": [], "dangling_targets": ["x.net"], "rejected": 0}
    known = last_known(store(resolved_json(generated_at=day(1), wildcards=[wild]), resolved_json(generated_at=day(2), **later)), "acme")
    assert ("w.example.com" in [one["name"] for one in known["wildcards"]]) == there and known["wildcards_checked"]


def test_the_runs_say_whether_wildcards_were_looked_for(store):
    runs = store(resolved_json(generated_at=day(1)), resolved_json(generated_at=day(2), wildcards_checked=False), resolved_json(generated_at=day(3), wildcards_checked=True)).runs("acme")
    assert [run.wildcards_checked for run in runs] == [None, False, True]


# --- the logic review of 2026-12-25: a store that can't be used ---

def test_a_store_where_no_name_was_ever_looked_at_has_no_last_known_state(store):
    # an empty file that calls itself complete: Charon and Muninn ran on it, and "nothing there" became the starting point for messages
    query = store(collected_json())
    with pytest.raises(ValueError, match="no run could tell yet whether any name of acme exists"):
        last_known(query, "acme")


def test_what_an_interrupted_import_wrote_is_undone_by_whoever_reads_next(store, tmp_path):
    store(resolved_json(resolved=[entry("a.example.com")])).close()
    # what a kill in the middle of an import leaves: the new pages in the database, and the old ones in its journal
    script = ("import os, sqlite3; conn = sqlite3.connect(%r); conn.execute('PRAGMA cache_size = 1'); conn.execute('BEGIN'); conn.executemany('INSERT INTO targets (name) VALUES (?)', "
              "[(f'half{n}' * 50,) for n in range(2000)]); os._exit(9)") % str(tmp_path / "y.db")
    subprocess.run([sys.executable, "-c", script], env=environment())
    assert (tmp_path / "y.db-journal").exists()
    with MimirQuery(tmp_path / "y.db") as query:
        assert query.ever_existed("acme") == ["a.example.com"]


def test_why_a_store_cant_be_used(tmp_path, store):
    assert unusable(tmp_path / "nothing.db") is None
    store(resolved_json(resolved=[entry("a.example.com")]))
    assert unusable(tmp_path / "y.db") is None
    conn = open_db(tmp_path / "y.db")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION - 1}")
    conn.close()
    assert "mimir rebuild" in unusable(tmp_path / "y.db")
    with pytest.raises(NeedsRebuild):
        MimirQuery(tmp_path / "y.db")
    (tmp_path / "other.db").write_text("not a database")
    assert "isn't a SQLite database" in unusable(tmp_path / "other.db")


def test_a_timeline_is_of_one_moment(store, tmp_path, monkeypatch):
    query = store(resolved_json(generated_at=day(1), resolved=[entry("a.example.com")]))
    real, locked = MimirQuery.runs, []

    def runs(self, target):
        other = sqlite3.connect(tmp_path / "y.db", timeout=0)
        try:
            other.execute("INSERT INTO targets (name) VALUES ('meanwhile')")
            other.commit()
        except sqlite3.OperationalError as error:
            locked.append(str(error))
        other.close()
        return real(self, target)
    monkeypatch.setattr(MimirQuery, "runs", runs)
    query.timeline("acme")
    query.runs("acme")
    assert locked == ["database is locked"]     # during the timeline nobody could add a run; afterwards they can


# --- what kept texts mention (Seshat) ---

def test_a_mention_over_all_runs(store):
    first = mentions_json(generated_at=day(20), texts=[text(mentions=[mention(), mention("b.example.com", "name", "header")], first_seen=day(18), last_seen=day(19)), text("https://a.example.com/", [mention()], first_seen=day(19), last_seen=day(20))])
    second = mentions_json(generated_at=day(22), texts=[text(mentions=[mention(), mention("{}/x", found_as="call", in_scope=None, method="POST", parameters=["a"])], text="cd", first_seen=day(21), last_seen=day(22))])
    query = store(second, first)
    name, address, call = query.mentions("acme")
    assert (name.what, name.value, name.found_as, name.in_scope, name.first_seen, name.last_seen) == ("name", "b.example.com", "header", True, day(18), day(19))
    assert (address.value, address.first_seen, address.last_seen, address.places, address.method, address.parameters) == ("https://www.example.com/a", day(18), day(22), ("https://a.example.com/", "https://www.example.com/"), None, ())
    assert address.runs == ("20261220-000000-mentions", "20261222-000000-mentions")
    assert (call.value, call.in_scope, call.method, call.parameters, call.places) == ("{}/x", None, "POST", ("a",), ("https://www.example.com/",))
    assert [run.reader_version for run in query.runs("acme")] == [1, 1]


def test_what_a_better_reader_no_longer_finds_in_a_text_is_gone(store):
    old = mentions_json(generated_at=day(20), texts=[text(mentions=[mention("https://www.example.com/wrong"), mention()]), text("https://a.example.com/", [mention("https://www.example.com/wrong2")]), text(mentions=[mention("https://www.example.com/h")], text=None)])
    new = mentions_json(generated_at=day(22), reader_version=2, texts=[text(mentions=[mention()]), text(mentions=[mention("https://www.example.com/h")], text=None)])
    found = {one.value: one.runs for one in store(old, new).mentions("acme")}
    # the text that wasn't read again keeps what was found in it
    assert found == {"https://www.example.com/a": ("20261222-000000-mentions",), "https://www.example.com/wrong2": ("20261220-000000-mentions",), "https://www.example.com/h": ("20261222-000000-mentions",)}


def test_another_targets_mentions_stay_apart(store):
    query = store(mentions_json(texts=[text(mentions=[mention()])]))
    query.close()
    query = store(mentions_json(texts=[text(mentions=[mention()])], reader_version=5), target="other")
    assert [len(query.mentions(target)) for target in ("acme", "other")] == [1, 1]


def test_which_website_mentioned_what_in_which_runs(store):
    shared = text("https://cdn.example.net/app.js", [mention("{}/api", found_as="call", in_scope=None, method="POST", parameters=["a"])], target_server=False, pages=["https://b.example.com/", "https://www.example.com/x", "https://www.example.com/y"])
    first = mentions_json(generated_at=day(20), texts=[text(mentions=[mention(), mention("https://www.example.com/t", found_as="text"), mention("https://x.example.net/", in_scope=False)]), shared])
    second = mentions_json(generated_at=day(21), reader_version=2, texts=[text("https://cdn.example.net/b.js", [mention()], target_server=False, pages=["https://b.example.com/", "https://www.example.com/"])])
    line = store(first, second).timeline("acme")
    one, two = "20261220-000000-mentions", "20261221-000000-mentions"
    assert line.sites_read == {"www.example.com": {one, two}, "b.example.com": {one, two}}
    assert [(one.value, one.found_as, one.method, one.parameters, one.seen) for one in line.mentions] == [
        ("https://www.example.com/a", "link", None, (), {"www.example.com": (one, two), "b.example.com": (two,)}), ("{}/api", "call", "POST", ("a",), {"b.example.com": (one,), "www.example.com": (one,)})]
    assert [run.reader_version for run in line.runs] == [1, 2]
