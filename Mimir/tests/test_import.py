import dataclasses
from datetime import datetime
import json
import pytest
from Mimir import MimirImport
from Mimir import MimirIO
from Mimir.MimirImport import import_file
from Mimir.MimirRebuild import rebuild
from Mimir.MimirSchema import open_db
from Mimir.tests.helpers import a, change, changes_json, collected_json, entry, finding, found_by, look, looks_json, mention, mentions_json, make_target, product, resolved_json, site, software_site, takeover_json, technologies_json, text, web_json, write_json

NOW = datetime(2026, 12, 23, 10, 0, 0)


@pytest.fixture
def conn(tmp_path):
    return open_db(tmp_path / "y.db")


def full():
    # one of everything a resolved.json holds
    return resolved_json(
        resolved=[entry("www.example.com", "input", [{"owner": "www.example.com", "rtype": "CNAME", "value": "cdn.provider.net"},
                                                     a("cdn.provider.net", "198.51.100.7")]),
                  entry("api.example.com")],
        exist_without_ip=[entry("txt.example.com", "input", [])],
        dangling=[entry("old.example.com", "input", [{"owner": "old.example.com", "rtype": "CNAME", "value": "gone.provider.net"}])
                  | {"target": "gone.provider.net"}],
        unverified=[entry("app.slow.example.com")],
        gone=["legacy.example.com"],
        failed=[{"name": "slow.example.com", "source": "inferred", "rtype": "A", "fails": 3},
                {"name": "slow.example.com", "source": "inferred", "rtype": "AAAA", "fails": 1},
                {"name": "api.example.com", "source": "generated", "rtype": "AAAA", "fails": 3}],
        wildcards=[{"name": "dev.example.com", "ips": ["192.0.2.9"], "dangling_targets": ["nothing.example.net"], "rejected": 412}],
        unknown_parents=["slow.example.com"],
        complete=False, stop_reason="interrupted")


def do_import(conn, tmp_path, data, name="resolved.json", target=None):
    target = target or make_target(tmp_path)
    return import_file(conn, target, write_json(tmp_path / name, data), now=NOW)


def rows(conn, sql):
    return [tuple(row) for row in conn.execute(sql)]


def sightings(conn):
    return rows(conn, "SELECT n.name, s.status, s.source, s.dangling_target FROM sightings s JOIN names n ON n.id = s.name_id ORDER BY n.name")


# --- what ends up in the database ---

def test_every_name_gets_one_sighting_with_its_status_and_source(conn, tmp_path):
    do_import(conn, tmp_path, full())
    assert sightings(conn) == [
        ("api.example.com", "resolved", "generated", None),         # resolved, and failed on AAAA: keeps the stronger status
        ("app.slow.example.com", "unverified", "generated", None),
        ("legacy.example.com", "gone", None, None),                 # known or collected: the file doesn't say
        ("old.example.com", "dangling", "input", "gone.provider.net"),
        ("slow.example.com", "failed", "inferred", None),
        ("txt.example.com", "no_ip", "input", None),
        ("www.example.com", "resolved", "input", None),
    ]


def test_records_keep_their_owner_so_a_chain_stays_readable(conn, tmp_path):
    do_import(conn, tmp_path, full())
    assert rows(conn, "SELECT n.name, r.owner, r.rtype, r.value FROM records r JOIN names n ON n.id = r.name_id WHERE n.name = 'www.example.com'") == [
        ("www.example.com", "www.example.com", "CNAME", "cdn.provider.net"), ("www.example.com", "cdn.provider.net", "A", "198.51.100.7")]


def test_an_unverified_name_keeps_its_records(conn, tmp_path):
    # maybe a wildcard's answer, maybe real: what it answered is part of what was seen
    do_import(conn, tmp_path, full())
    assert rows(conn, "SELECT r.value FROM records r JOIN names n ON n.id = r.name_id WHERE n.name = 'app.slow.example.com'") == [("192.0.2.1",)]


def test_every_failed_record_type_is_kept_even_for_a_name_that_resolved(conn, tmp_path):
    do_import(conn, tmp_path, full())
    assert rows(conn, "SELECT n.name, f.rtype, f.fails FROM failures f JOIN names n ON n.id = f.name_id ORDER BY n.name, f.rtype") == [
        ("api.example.com", "AAAA", 3), ("slow.example.com", "A", 3), ("slow.example.com", "AAAA", 1)]


def test_wildcards_their_answers_and_unknown_parents_are_kept(conn, tmp_path):
    do_import(conn, tmp_path, full())
    assert rows(conn, "SELECT parent, rejected FROM wildcards") == [("dev.example.com", 412)]
    assert sorted(rows(conn, "SELECT parent, kind, value FROM wildcard_answers")) == [
        ("dev.example.com", "dangling_target", "nothing.example.net"), ("dev.example.com", "ip", "192.0.2.9")]
    assert rows(conn, "SELECT parent FROM unknown_parents") == [("slow.example.com",)]


def test_the_run_is_recorded_with_its_file_and_whether_it_was_complete(conn, tmp_path):
    imported = do_import(conn, tmp_path, full())
    run = conn.execute("SELECT * FROM runs").fetchone()
    assert (run["folder"], run["format"], run["format_version"], run["generated_at"], run["imported_at"]) == (
        "20261219-033513-resolved", "resolved", 1, "2026-12-19T03:35:13Z", "2026-12-23T10:00:00Z")
    assert (run["complete"], run["stop_reason"], run["source_path"]) == (0, "interrupted", str((tmp_path / "resolved.json").resolve()))
    assert imported.folder == tmp_path / "targets" / "acme" / "runs" / "20261219-033513-resolved"
    assert (imported.folder / "resolved.json").is_file() and (imported.folder / "run.json").is_file()
    assert imported.counts == {"resolved": 2, "no_ip": 1, "dangling": 1, "unverified": 1, "gone": 1, "failed": 1}


def test_liars_and_names_that_dont_exist_are_not_rows(conn, tmp_path):
    # decision ST4: diagnostics about our own tools stay in the kept file only
    do_import(conn, tmp_path, full() | {"liars": [{"server": "192.0.2.53", "name": "ghost.example.com", "claim": "exists"}]})
    assert "ghost.example.com" not in [name for name, *_ in sightings(conn)]


def test_a_file_from_before_format_versions_is_imported_as_version_0(conn, tmp_path):
    imported = do_import(conn, tmp_path, resolved_json(version=0, resolved=[entry("www.example.com")]))
    assert imported.format_version == 0 and conn.execute("SELECT format_version FROM runs").fetchone()[0] == 0


# --- history: things once, sightings per run ---

def test_a_second_run_adds_sightings_to_the_same_names(conn, tmp_path):
    target = make_target(tmp_path)
    do_import(conn, tmp_path, resolved_json(resolved=[entry("www.example.com")]), "one.json", target)
    later = resolved_json(resolved=[entry("www.example.com", records=[a("www.example.com", "192.0.2.2")])], generated_at="2026-12-20T03:00:00Z")
    do_import(conn, tmp_path, later, "two.json", target)
    assert rows(conn, "SELECT COUNT(*) FROM names") == [(1,)]
    assert rows(conn, "SELECT r.folder, rec.value FROM records rec JOIN runs r ON r.id = rec.run_id ORDER BY r.folder") == [
        ("20261219-033513-resolved", "192.0.2.1"), ("20261220-030000-resolved", "192.0.2.2")]


def test_the_same_name_in_two_targets_is_two_things(conn, tmp_path):
    do_import(conn, tmp_path, resolved_json(resolved=[entry("www.example.com")]), "one.json", make_target(tmp_path, "acme"))
    do_import(conn, tmp_path, resolved_json(resolved=[entry("www.example.com")], unchecked=1), "two.json", make_target(tmp_path, "beta"))
    assert rows(conn, "SELECT t.name, n.name FROM names n JOIN targets t ON t.id = n.target_id ORDER BY t.name") == [
        ("acme", "www.example.com"), ("beta", "www.example.com")]


def test_two_files_written_in_the_same_second_get_their_own_folders(conn, tmp_path):
    target = make_target(tmp_path)
    first = do_import(conn, tmp_path, resolved_json(resolved=[entry("a.example.com")]), "one.json", target)
    second = do_import(conn, tmp_path, resolved_json(resolved=[entry("b.example.com")]), "two.json", target)
    assert (first.folder.name, second.folder.name) == ("20261219-033513-resolved", "20261219-033513-resolved-2")


# --- what is refused, leaving nothing behind ---

def test_the_same_content_is_refused_the_second_time_under_any_name(conn, tmp_path):
    target = make_target(tmp_path)
    do_import(conn, tmp_path, full(), "one.json", target)
    with pytest.raises(ValueError, match="already imported for acme, as run 20261219-033513-resolved"):
        do_import(conn, tmp_path, full(), "copy.json", target)
    assert rows(conn, "SELECT COUNT(*) FROM runs") == [(1,)]
    assert len(list((tmp_path / "targets" / "acme" / "runs").iterdir())) == 1


def test_names_outside_the_targets_scope_are_refused_with_them_named(conn, tmp_path):
    data = resolved_json(resolved=[entry(f"n{i}.example.org") for i in range(7)])
    with pytest.raises(ValueError, match=r"outside acme's scope \(n0.example.org, n1.example.org, n2.example.org, n3.example.org, "
                                         r"n4.example.org and 2 more\); is it the right target\?"):
        do_import(conn, tmp_path, data)
    assert rows(conn, "SELECT COUNT(*) FROM runs") == [(0,)]


@pytest.mark.parametrize("lists", [
    {"gone": ["vpn.corp.example.com"]},
    {"failed": [{"name": "x.example.net", "source": "input", "rtype": "A", "fails": 3}]},
    {"wildcards": [{"name": "dev.example.net", "ips": [], "dangling_targets": [], "rejected": 0}]},
    {"unknown_parents": ["example.net"]},
    {"unverified": [entry("x.example.net")]},
])
def test_every_list_of_names_is_checked_against_the_scope_and_the_exclusions(conn, tmp_path, lists):
    with pytest.raises(ValueError, match="outside acme's scope"):
        do_import(conn, tmp_path, resolved_json(**lists), target=make_target(tmp_path, exclude=["*.corp.example.com"]))


def test_a_record_value_outside_the_scope_is_fine(conn, tmp_path):
    # a CNAME chain leaves the target's names all the time: only the names the file is about are checked
    do_import(conn, tmp_path, full())


def test_an_import_that_fails_halfway_leaves_no_rows_and_no_folder(conn, tmp_path, monkeypatch):
    def half_then_fail(conn, run_id, target_id, data):
        conn.execute("INSERT INTO names (target_id, name) VALUES (?, 'half.example.com')", (target_id,))
        raise RuntimeError("disk full")
    monkeypatch.setitem(MimirImport.FORMATS, "resolved", dataclasses.replace(MimirImport.FORMATS["resolved"], rows=half_then_fail))
    with pytest.raises(RuntimeError, match="disk full"):
        do_import(conn, tmp_path, full())
    assert rows(conn, "SELECT COUNT(*) FROM runs") == [(0,)] and rows(conn, "SELECT COUNT(*) FROM names") == [(0,)]
    assert list((tmp_path / "targets" / "acme" / "runs").iterdir()) == []


def test_a_file_missing_part_of_its_shape_is_refused_and_leaves_nothing(conn, tmp_path):
    with pytest.raises(ValueError, match=r"isn't shaped like a resolved file \(KeyError: 'rtype'\)"):
        do_import(conn, tmp_path, resolved_json(failed=[{"name": "x.example.com", "source": "input", "fails": 3}]))
    assert rows(conn, "SELECT COUNT(*) FROM sightings") == [(0,)]
    assert list((tmp_path / "targets" / "acme" / "runs").iterdir()) == []


@pytest.mark.parametrize("data", [
    resolved_json(resolved=[{"source": "input", "records": []}]),                   # an entry without a name
    resolved_json(gone=[{"name": "x.example.com"}, None]),
    resolved_json(failed=[{"name": "x.example.com", "source": "input", "rtype": "A", "fails": 3}] * 2),     # the same failure twice
    takeover_json(findings=[{"name": "x.example.com"}]),
    takeover_json() | {"input": None},
])
def test_a_wrong_shape_is_a_message_wherever_it_shows(conn, tmp_path, data):
    # the scope check, the rows, and the database's own rules can all run into it first
    with pytest.raises(ValueError, match="isn't shaped like a (resolved|takeover) file"):
        do_import(conn, tmp_path, data)
    assert rows(conn, "SELECT COUNT(*) FROM runs") == [(0,)]


# --- takeover.json (Charon) ---

def test_findings_get_their_main_fields_as_columns_and_the_rest_as_json(conn, tmp_path):
    one = finding()
    imported = do_import(conn, tmp_path, takeover_json(findings=[one, finding("shop.example.com", "resolves", "x.shops.net", "not_claimable", 0)]))
    assert (imported.format, imported.counts) == ("takeover", {"needs_review": 1, "not_claimable": 1})
    assert rows(conn, "SELECT name, kind, target, verdict, score, verdict_from FROM findings ORDER BY id") == [
        ("old.example.com", "dangling", "gone.provider.net", "needs_review", 30, "curated"),
        ("shop.example.com", "resolves", "x.shops.net", "not_claimable", 0, "curated")]
    details = json.loads(conn.execute("SELECT details FROM findings").fetchone()["details"])
    main = {"name", "kind", "target", "verdict", "score", "verdict_from"}
    assert details == {key: value for key, value in one.items() if key not in main}         # nothing lost, nothing double


def test_a_takeover_run_is_linked_to_the_resolved_run_it_read(conn, tmp_path):
    target = make_target(tmp_path)
    do_import(conn, tmp_path, resolved_json(generated_at="2026-12-18T00:00:00Z"), "older.json", target)
    read = do_import(conn, tmp_path, resolved_json(), "read.json", target)
    takeover = do_import(conn, tmp_path, takeover_json(), "takeover.json", target)
    assert rows(conn, "SELECT input_run_id FROM runs ORDER BY id") == [(None,), (None,), (read.run_id,)] and takeover.notes == []
    assert takeover.folder.name == "20261219-034000-takeover" and (takeover.folder / "takeover.json").is_file()


def test_a_takeover_run_whose_input_isnt_imported_says_so_and_stays_unlinked(conn, tmp_path):
    # the same time in another target is another file
    do_import(conn, tmp_path, resolved_json(), "other.json", make_target(tmp_path, "beta"))
    imported = do_import(conn, tmp_path, takeover_json(), "takeover.json")
    assert rows(conn, "SELECT input_run_id FROM runs WHERE format = 'takeover'") == [(None,)]
    assert "written 2026-12-19T03:35:13Z): that one isn't imported" in imported.notes[0]


def test_two_possible_inputs_give_no_link_rather_than_a_guess(conn, tmp_path):
    target = make_target(tmp_path)
    do_import(conn, tmp_path, resolved_json(unchecked=1), "one.json", target)
    do_import(conn, tmp_path, resolved_json(unchecked=2), "two.json", target)
    imported = do_import(conn, tmp_path, takeover_json(), "takeover.json", target)
    assert rows(conn, "SELECT input_run_id FROM runs WHERE format = 'takeover'") == [(None,)]
    assert "2 runs were written at" in imported.notes[0]


def test_findings_outside_the_scope_are_refused_and_a_wildcard_goes_by_its_parent(conn, tmp_path):
    target = make_target(tmp_path)
    do_import(conn, tmp_path, takeover_json(findings=[finding("*.example.com", "dangling_wildcard")]), "in.json", target)
    with pytest.raises(ValueError, match=r"outside acme's scope \(\*.example.org\)"):
        do_import(conn, tmp_path, takeover_json(findings=[finding("*.example.org", "dangling_wildcard")]), "out.json", target)


def test_a_parent_counts_by_the_names_below_it(conn, tmp_path):
    # with only *.example.com in scope, Huginn probes names below example.com, so example.com can be a wildcard's parent or
    # an unknown one without being in scope itself; an exact host has nothing below it to probe
    target = make_target(tmp_path, scope=["*.example.com", "shop.example.net"])
    wild = {"name": "example.com", "ips": ["192.0.2.9"], "dangling_targets": [], "rejected": 1}
    do_import(conn, tmp_path, resolved_json(wildcards=[wild], unknown_parents=["example.com"], resolved=[entry("shop.example.net")]), "in.json", target)
    with pytest.raises(ValueError, match=r"outside acme's scope \(\*.shop.example.net\)"):
        do_import(conn, tmp_path, resolved_json(unknown_parents=["shop.example.net"]), "out.json", target)


def test_findings_based_on_the_stores_own_knowledge_have_no_run_to_link_to(conn, tmp_path):
    target = make_target(tmp_path)
    do_import(conn, tmp_path, resolved_json(), "r.json", target)
    data = takeover_json(findings=[finding()])      # even when a run of that very time exists
    data["input"]["from_store"] = True
    imported = do_import(conn, tmp_path, data, "t.json", target)
    assert rows(conn, "SELECT input_run_id FROM runs WHERE format = 'takeover'") == [(None,)]
    assert imported.notes == ["based on what the store last knew, not on a fresh resolved.json"]


# --- Argus's reports ---

def test_a_report_made_for_a_time_asked_for_by_hand_isnt_kept(tmp_path):
    # its runs would count as reported, while nobody but me saw it
    target, conn = make_target(tmp_path), open_db(tmp_path / "y.db")
    with pytest.raises(ValueError, match="made for a time asked for by hand"):
        import_file(conn, target, write_json(tmp_path / "changes.json", changes_json(changes=[change()], asked_since="2026-12-01T00:00:00Z")))
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0 and not list((tmp_path / "targets" / "acme" / "runs").iterdir())
    assert import_file(conn, target, write_json(tmp_path / "changes.json", changes_json(changes=[change(), change("back")]))).counts == {"changes": 2}


def test_a_report_with_names_outside_the_scope_is_refused(tmp_path):
    with pytest.raises(ValueError, match="names outside acme's scope"):
        import_file(open_db(tmp_path / "y.db"), make_target(tmp_path), write_json(tmp_path / "changes.json", changes_json(changes=[change(name="www.example.org")])))


# --- what outside sources know (Vor) ---

def test_collected_names_are_no_sightings(tmp_path):
    target, conn = make_target(tmp_path), open_db(tmp_path / "y.db")
    names = {"www.example.com": [found_by(until="2027-01-01", first="2026-01-01"), found_by(wildcard=True), found_by("thc", last="2026-12-24")], "old.example.com": [found_by("thc")]}
    assert do_import(conn, tmp_path, collected_json(names=names), "c.json", target).counts == {"collected": 2}
    assert rows(conn, "SELECT names.name, source, knows_from, wildcard, first_seen, last_seen, valid_until FROM collected JOIN names ON names.id = name_id ORDER BY name, source, wildcard") == [
        ("old.example.com", "thc", "dns", 0, None, None, None), ("www.example.com", "certspotter", "certificates", 0, "2026-01-01", None, "2027-01-01"),
        ("www.example.com", "certspotter", "certificates", 1, None, None, None), ("www.example.com", "thc", "dns", 0, None, "2026-12-24", None)]
    assert rows(conn, "SELECT COUNT(*) FROM sightings") == [(0,)]


def test_collected_names_outside_the_scope_are_refused(tmp_path):
    with pytest.raises(ValueError, match="names outside acme's scope"):
        do_import(open_db(tmp_path / "y.db"), tmp_path, collected_json(names={"www.example.org": [found_by()]}), "c.json", make_target(tmp_path))


@pytest.mark.parametrize("wrong", [{"names": [{"name": "www.example.com"}]}, {"sources": []}, {"names": None}, {"names": [{"name": "www.example.com", "found_by": [found_by() | {"wildcard": None}]}]}])
def test_a_collected_file_of_another_shape_is_refused_whole(tmp_path, wrong):
    conn = open_db(tmp_path / "y.db")
    with pytest.raises(ValueError, match="isn't shaped like a collected file"):
        do_import(conn, tmp_path, collected_json() | wrong, "c.json", make_target(tmp_path))
    assert rows(conn, "SELECT COUNT(*) FROM runs") == [(0,)] and rows(conn, "SELECT COUNT(*) FROM names") == [(0,)]


# --- what answered over HTTP (Muninn) ---

def test_websites_and_the_names_on_their_certificates(tmp_path):
    target, conn = make_target(tmp_path), open_db(tmp_path / "y.db")
    full = site(status=200, title="Home", final_url="https://www.example.com/home", page="ab12", as_browser=True, certificate={"names": ["www.example.com"], "valid_until": "2027-01-01"}, hops=[{"url": "x"}])
    refused = site("api.example.com", 403, firewall="Cloudflare", redirect=None)
    data = web_json(sites=[full, refused, site("mail.example.com", None)], certificate_names=[("intranet.example.com", False, "2026-01-01", "2027-01-01"), ("lab.example.com", True, None, None)])
    imported = do_import(conn, tmp_path, data, "web.json", target)
    assert (imported.counts, imported.notes) == ({"websites": 2, "silent": 1}, [])
    assert rows(conn, "SELECT names.name, url, status, error, final_url, title, as_browser, firewall, page, certificate_until FROM sites JOIN names ON names.id = name_id ORDER BY url") == [
        ("api.example.com", "https://api.example.com/", 403, None, "https://api.example.com/", None, 0, "Cloudflare", None, None),
        ("mail.example.com", "https://mail.example.com/", None, "timeout", None, None, 0, None, None, None),
        ("www.example.com", "https://www.example.com/", 200, None, "https://www.example.com/home", "Home", 1, None, "ab12", "2027-01-01")]
    details = json.loads(rows(conn, "SELECT details FROM sites WHERE status = 200")[0][0])
    assert details["headers"] == {"server": "nginx"} and details["hops"] == [{"url": "x"}] and not {"name", "url", "title", "as_browser"} & set(details)
    # names somebody uses, for Huginn; no sightings
    assert rows(conn, "SELECT names.name, source, knows_from, wildcard, first_seen, valid_until FROM collected JOIN names ON names.id = name_id ORDER BY name") == [
        ("intranet.example.com", "muninn", "certificates", 0, "2026-01-01", "2027-01-01"), ("lab.example.com", "muninn", "certificates", 1, None, None)]
    assert rows(conn, "SELECT COUNT(*) FROM sightings") == [(0,)]


@pytest.mark.parametrize("data", [web_json(sites=[site("www.example.org")]), web_json(sites=[], certificate_names=[("www.example.org", False, None, None)])])
def test_websites_outside_the_scope_are_refused(tmp_path, data):
    with pytest.raises(ValueError, match="names outside acme's scope"):
        do_import(open_db(tmp_path / "y.db"), tmp_path, data, "web.json", make_target(tmp_path))


def test_the_pages_go_along_with_their_file(tmp_path):
    (tmp_path / "web.pages.zip").write_bytes(b"zip")
    imported = do_import(open_db(tmp_path / "y.db"), tmp_path, web_json(pages_file="web.pages.zip"), "web.json", make_target(tmp_path))
    assert (imported.folder / "web.pages.zip").read_bytes() == b"zip" and imported.notes == []


def test_pages_that_arent_there_are_a_note(tmp_path):
    imported = do_import(open_db(tmp_path / "y.db"), tmp_path, web_json(pages_file="web.pages.zip"), "web.json", make_target(tmp_path))
    assert imported.notes == ["without the pages: web.pages.zip wasn't next to it"]


def test_the_list_of_copies_goes_along_with_its_file(tmp_path):
    # since version 2 the pages are with Fulla
    (tmp_path / "web.copies.jsonl.gz").write_bytes(b"list")
    data = web_json(format_version=2, copies_file="web.copies.jsonl.gz", sites=[site() | {"fetched_at": "2026-12-28T10:00:00.000Z"}])
    del data["pages_file"], data["pages"]
    conn = open_db(tmp_path / "y.db")
    imported = do_import(conn, tmp_path, data, "web.json", make_target(tmp_path))
    assert (imported.folder / "web.copies.jsonl.gz").read_bytes() == b"list" and (imported.notes, imported.format_version, imported.counts["websites"]) == ([], 2, 1)
    assert json.loads(rows(conn, "SELECT details FROM sites")[0][0])["fetched_at"] == "2026-12-28T10:00:00.000Z"


def test_a_list_of_copies_that_isnt_there_is_a_note(tmp_path):
    imported = do_import(open_db(tmp_path / "y.db"), tmp_path, web_json(format_version=2, copies_file="web.copies.jsonl.gz"), "web.json", make_target(tmp_path))
    assert imported.notes == ["without the list of copies: web.copies.jsonl.gz wasn't next to it"]


@pytest.mark.parametrize("name", ["../../secret", "/etc/passwd", "a/b.zip", 5])
@pytest.mark.parametrize("field", ["pages_file", "copies_file"])
def test_a_pages_file_is_only_ever_one_next_to_it(tmp_path, name, field):
    conn = open_db(tmp_path / "y.db")
    with pytest.raises(ValueError, match="needs to be the name of a file next to it"):
        do_import(conn, tmp_path, web_json(**{field: name}), "web.json", make_target(tmp_path))
    assert rows(conn, "SELECT COUNT(*) FROM runs") == [(0,)] and list((tmp_path / "targets" / "acme" / "runs").iterdir()) == []


# --- what software runs where (Kuebiko) ---

def test_software_becomes_rows_and_points_at_the_web_run_it_read(tmp_path):
    conn, target = open_db(tmp_path / "y.db"), make_target(tmp_path)
    web = do_import(conn, tmp_path, web_json(), "web.json", target)
    other = do_import(conn, tmp_path, resolved_json(generated_at="2026-12-21T12:00:00Z"), "resolved.json", target)      # written in the same second
    sites = [software_site(products=[product(versions=["1.2", "1.3"], cpe="cpe:2.3:a:swifty:swifty", certainty=80), product("Peeker", shown=False)], firewall="Akamai", notes=["n"]), software_site("a.example.com", products=[], status=404)]
    imported = do_import(conn, tmp_path, technologies_json(sites=sites), "technologies.json", target)
    assert (imported.format, imported.counts, imported.notes) == ("technologies", {"looked_at": 2, "products": 1}, [])
    assert rows(conn, "SELECT input_run_id, signatures FROM runs ORDER BY id") == [(None, None), (None, None), (web.run_id, "aa11")] and other.run_id != web.run_id
    assert rows(conn, "SELECT url, status, firewall FROM software_sites ORDER BY url") == [("https://a.example.com/", 404, None), ("https://www.example.com/", 200, "Akamai")]
    assert rows(conn, "SELECT product, versions, cpe, certainty, shown FROM software ORDER BY product") == [("Peeker", "[]", None, 100, 0), ("Swifty", '["1.2", "1.3"]', "cpe:2.3:a:swifty:swifty", 80, 1)]


def test_software_without_the_web_run_it_read_is_a_note(tmp_path):
    imported = do_import(open_db(tmp_path / "y.db"), tmp_path, technologies_json(), "technologies.json", make_target(tmp_path))
    assert imported.notes[0].startswith("not linked to the web.json it read (written 2026-12-21T12:00:00Z)")


# --- what websites look like (Eidolon) ---

def test_looks_become_rows_and_point_at_the_web_run_they_read(tmp_path):
    conn, target = open_db(tmp_path / "y.db"), make_target(tmp_path)
    web = do_import(conn, tmp_path, web_json(), "web.json", target)
    sites = [look(marks=["m"], pings=2), look("a.example.com", picture=None, status=None), look("b.example.com", visited=False, skipped="nothing changed", finished=False)]
    imported = do_import(conn, tmp_path, looks_json(sites=sites), "looks.json", target)
    assert (imported.format, imported.counts, imported.notes) == ("looks", {"places": 3, "visited": 2, "pictures": 1}, [])
    assert rows(conn, "SELECT input_run_id, model, same_look FROM runs ORDER BY id") == [(None, None, None), (web.run_id, "a model", 0.055)]
    # what wasn't visited has no fingerprint of its own: the file still has it
    assert rows(conn, "SELECT names.name, url, status, error, picture, taken_at, fingerprint, finished, visited FROM looks JOIN names ON names.id = looks.name_id ORDER BY url") == [
        ("a.example.com", "https://a.example.com/", None, "timeout", None, None, None, 1, 1), ("b.example.com", "https://b.example.com/", 200, None, "ab.webp", "2026-12-21T12:40:00Z", None, 0, 0),
        ("www.example.com", "https://www.example.com/", 200, None, "ab.webp", "2026-12-21T12:40:00Z", "AQID", 1, 1)]
    details = json.loads(rows(conn, "SELECT details FROM looks WHERE url = 'https://www.example.com/'")[0][0])
    assert (details["marks"], details["pings"], details["seen"]["status"]) == (["m"], 2, 200) and not {"name", "url", "picture", "fingerprint", "visited"} & set(details)


@pytest.mark.parametrize("linked", [True, False])
def test_the_pictures_go_along(tmp_path, monkeypatch, linked):
    if not linked:
        monkeypatch.setattr(MimirIO.os, "link", lambda *_, **__: (_ for _ in ()).throw(OSError("another disk")))
    (tmp_path / "looks.pictures").mkdir()
    (tmp_path / "looks.pictures" / "ab.webp").write_bytes(b"picture")
    imported = do_import(open_db(tmp_path / "y.db"), tmp_path, looks_json(pictures_folder="looks.pictures"), "looks.json", make_target(tmp_path))
    kept = imported.folder / "looks.pictures" / "ab.webp"
    assert kept.read_bytes() == b"picture" and (kept.stat().st_ino == (tmp_path / "looks.pictures" / "ab.webp").stat().st_ino) is linked and imported.notes == [imported.notes[0]] and "web.json" in imported.notes[0]


def test_pictures_that_arent_there_are_a_note_and_a_folder_elsewhere_is_refused(tmp_path):
    conn, target = open_db(tmp_path / "y.db"), make_target(tmp_path)
    assert "without the pictures: looks.pictures wasn't next to it" in do_import(conn, tmp_path, looks_json(pictures_folder="looks.pictures"), "looks.json", target).notes
    for name in ("../secret", "/etc", 5):
        with pytest.raises(ValueError, match="needs to be the name of a folder next to it"):
            do_import(conn, tmp_path, looks_json(pictures_folder=name, unchecked=1), "looks.json", target)


# --- what kept texts mention (Seshat) ---

def test_mentions_are_things_and_texts_are_sightings(tmp_path):
    conn, target = open_db(tmp_path / "y.db"), make_target(tmp_path)
    call = mention("{}/api", found_as="call", in_scope=None, method="POST", parameters=["a", "b"])
    texts = [text(mentions=[mention(written="/a"), call, mention("https://cdn.example.net/x", in_scope=False)]), text("https://cdn.example.net/app.js", [mention(), call], target_server=False, pages=["https://www.example.com/", "https://www.example.com/b"], notes=["cut"], text=None)]
    imported = do_import(conn, tmp_path, mentions_json(texts=texts), "mentions.json", target)
    assert (imported.format, imported.counts, imported.notes) == ("mentions", {"texts": 2, "mentions": 3, "mentioned_names": 1}, [])
    assert rows(conn, "SELECT reader_version FROM runs") == [(1,)]
    everything = [("address", "https://www.example.com/a", "link", None, "[]", 1), ("address", "{}/api", "call", "POST", '["a", "b"]', None), ("address", "https://cdn.example.net/x", "link", None, "[]", 0)]
    assert rows(conn, "SELECT what, value, found_as, method, parameters, in_scope FROM mentions ORDER BY id") == everything
    assert rows(conn, "SELECT text_id, mention_id FROM mentioned ORDER BY text_id, mention_id") == [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2)]
    assert rows(conn, "SELECT url, kind, text, status, target_server, sites, first_seen, last_seen FROM texts ORDER BY id") == [
        ("https://www.example.com/", "answer", "ab", 200, 1, '["www.example.com"]', "2026-12-20T09:00:00Z", "2026-12-21T09:00:00Z"), ("https://cdn.example.net/app.js", "answer", None, 200, 0, '["www.example.com"]', "2026-12-20T09:00:00Z", "2026-12-21T09:00:00Z")]
    assert json.loads(rows(conn, "SELECT details FROM texts WHERE id = 2")[0][0]) == {"content_type": "text/html", "pages": ["https://www.example.com/", "https://www.example.com/b"], "cut": False, "notes": ["cut"]}
    # the next run that reads the same: no mention is there twice, also not the ones with nothing in some of their columns
    do_import(conn, tmp_path, mentions_json(generated_at="2026-12-22T13:00:00Z", texts=texts), "again.json", target)
    assert rows(conn, "SELECT what, value, found_as, method, parameters, in_scope FROM mentions ORDER BY id") == everything and rows(conn, "SELECT count(*) FROM mentioned") == [(10,)]


@pytest.mark.parametrize("order", [1, -1])
def test_every_part_of_a_mention_makes_it_another_one(tmp_path, order):
    conn = open_db(tmp_path / "y.db")
    different = [mention(), mention(what="form"), mention(found_as="text"), mention(method="GET"), mention(parameters=["a"]), mention(in_scope=False), mention(in_scope=None), mention("https://www.example.com/b")]
    do_import(conn, tmp_path, mentions_json(texts=[text(mentions=(different + different)[::order])]), "mentions.json", make_target(tmp_path))
    assert rows(conn, "SELECT count(*) FROM mentions") == rows(conn, "SELECT count(*) FROM mentioned") == [(8,)]


def test_the_names_in_scope_go_to_huginn_like_the_ones_on_certificates(tmp_path):
    conn = open_db(tmp_path / "y.db")
    early = text(mentions=[mention("db.example.com", "name", "header"), mention("*.dev.example.com", "name", "header"), mention("https://API.example.com:8443/x", "form", "form"), mention("https://{}.example.com/x"),
                           mention("cdn.example.net", "name", "header", False), mention("{}/x", in_scope=None)], first_seen="2026-12-19T09:00:00Z", last_seen="2026-12-19T10:00:00Z")
    do_import(conn, tmp_path, mentions_json(texts=[text(mentions=[mention("db.example.com", "name", "text")]), early]), "mentions.json", make_target(tmp_path))
    assert rows(conn, "SELECT names.name, source, knows_from, wildcard, first_seen, last_seen, valid_until FROM collected JOIN names ON names.id = name_id ORDER BY names.name") == [
        ("api.example.com", "seshat", "texts", 0, "2026-12-19", "2026-12-19", None), ("db.example.com", "seshat", "texts", 0, "2026-12-19", "2026-12-21", None), ("dev.example.com", "seshat", "texts", 1, "2026-12-19", "2026-12-19", None)]


def test_our_own_server_counts_as_a_name_in_the_file(tmp_path):
    # a website that only mentions others is still ours: not a file of another target
    imported = do_import(open_db(tmp_path / "y.db"), tmp_path, mentions_json(texts=[text(mentions=[mention("https://cdn.example.net/x", in_scope=False)])]), "mentions.json", make_target(tmp_path))
    assert imported.counts["texts"] == 1
    with pytest.raises(ValueError, match="only names outside"):
        do_import(open_db(tmp_path / "z.db"), tmp_path, mentions_json(texts=[text("https://www.example.org/")]), "other.json", make_target(tmp_path))


def test_mentions_without_a_scope_are_refused_and_nothing_new_is_fine(tmp_path):
    conn, target = open_db(tmp_path / "y.db"), make_target(tmp_path)
    with pytest.raises(ValueError, match="made without a scope.*--target"):
        do_import(conn, tmp_path, mentions_json(texts=[text(target_server=None)]), "mentions.json", target)
    assert do_import(conn, tmp_path, mentions_json(), "mentions.json", target).counts == {"texts": 0, "mentions": 0, "mentioned_names": 0}


def test_mentions_of_another_target_are_refused(tmp_path):
    with pytest.raises(ValueError, match="only names outside acme's scope"):
        do_import(open_db(tmp_path / "y.db"), tmp_path, mentions_json(texts=[text("https://www.example.org/", [mention("https://www.example.org/a")])]), "mentions.json", make_target(tmp_path))


# --- the logic review of 2026-12-25: names that left the scope (decision RV6) ---

OUT = "vpn.corp.example.com"
MIXED = {
    "resolved": resolved_json(resolved=[entry("www.example.com"), entry(OUT)], exist_without_ip=[entry("a.corp.example.com")], dangling=[entry("b.corp.example.com") | {"target": "x.net"}],
                              unverified=[entry("c.corp.example.com")], gone=["d.corp.example.com", "old.example.com"], failed=[{"name": "e.corp.example.com", "source": "input", "rtype": "A", "fails": 3}],
                              wildcards=[{"name": "f.corp.example.com", "ips": [], "dangling_targets": [], "rejected": 0}, {"name": "w.example.com", "ips": [], "dangling_targets": [], "rejected": 0}],
                              unknown_parents=["g.corp.example.com", "u.example.com"]),
    "takeover": takeover_json(findings=[finding("www.example.com"), finding(OUT)]),
    "changes": changes_json(changes=[change(), change(name=OUT)]),
    "collected": collected_json(names={"www.example.com": [found_by()], OUT: [found_by()]}),
    "web": web_json(sites=[site("www.example.com"), site(OUT)], certificate_names=[("x.example.com", False, None, None), (OUT, False, None, None)]),
    "technologies": technologies_json(sites=[software_site("www.example.com"), software_site(OUT)]),
    "looks": looks_json(sites=[look("www.example.com"), look(OUT)]),
    "mentions": mentions_json(texts=[text(mentions=[mention(), mention(f"https://{OUT}/x"), mention(OUT, "name", "header")]), text(f"https://{OUT}/", [mention()])])}


@pytest.mark.parametrize("kind", MIXED)
def test_names_that_left_the_scope_are_left_out_and_the_rest_is_kept(tmp_path, kind):
    # an exclusion was added while the run went on: the whole run was refused, and lost
    conn, target = open_db(tmp_path / "y.db"), make_target(tmp_path, exclude=["corp.example.com", "*.corp.example.com"])
    imported = do_import(conn, tmp_path, MIXED[kind], f"{kind}.json", target)

    def everything(conn):
        return "\n".join(line for line in conn.iterdump() if line.startswith("INSERT"))
    assert "corp.example.com" not in everything(conn) and "www.example.com" in everything(conn)
    count = {"resolved": 8}.get(kind, 1)
    assert [note for note in imported.notes if "left out" in note] == [note for note in imported.notes if f"left out {count} names that aren't in acme's scope: " in note] != []
    assert OUT in (imported.folder / f"{kind}.json").read_text()         # the kept file is the record, unchanged
    before = everything(conn)
    conn.close()
    rebuild(tmp_path / "y.db", tmp_path / "targets")
    assert everything(open_db(tmp_path / "y.db")) == before              # a rebuild leaves out the same names


# --- the review of 2026-12-26: a format nobody told where its names are ---

def test_every_format_says_all_there_is_to_know_about_it():
    from Mimir.MimirFormats import FORMATS
    from Mimir.MimirIO import READS_UP_TO
    from Mimir.MimirQuery import ABOUT_TARGET
    assert set(READS_UP_TO) == set(FORMATS) == set(MIXED) and set(ABOUT_TARGET) == set(FORMATS) - {"changes"}
    assert all(known.version >= 1 and (known.names_in or known.names_of) and (known.made_from is None or known.made_from in FORMATS) for known in FORMATS.values())


def test_a_name_seen_later_in_the_file_moves_the_last_day(tmp_path):
    conn = open_db(tmp_path / "y.db")
    db = mention("db.example.com", "name", "text")
    do_import(conn, tmp_path, mentions_json(texts=[text(mentions=[db], first_seen="2026-12-18T09:00:00Z", last_seen="2026-12-18T09:00:00Z"), text("https://a.example.com/", [db])]), "mentions.json", make_target(tmp_path))
    assert rows(conn, "SELECT first_seen, last_seen FROM collected") == [("2026-12-18", "2026-12-21")]
