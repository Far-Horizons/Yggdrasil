import datetime
import json
import dns.rdatatype
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusFindings import WORTH_TELLING
from Argus.ArgusIO import CHANGES_FORMAT, CHANGES_FORMAT_VERSION, write_report
from Argus.ArgusNames import S_DANGLING, S_GONE, S_NO_IP, S_RESOLVED
from Argus.ArgusCollected import CERTIFICATES as ARGUS_CERTIFICATES
from Argus.ArgusReport import KNOWS_FROM, VERDICT_WORDS
from Argus.ArgusResults import GONE, Change, Report
from Heimdall.HeimdallTarget import Target
from Charon.CharonIO import READS_RESOLVED_UP_TO, read_huginn_result
from Charon.CharonIO import RESOLVED_FORMAT as CHARON_READS_FORMAT
from Charon.CharonIO import TAKEOVER_FORMAT, TAKEOVER_FORMAT_VERSION
from Charon.CharonIO import write_result as write_takeover
from Charon.CharonResults import VERDICTS as CHARONS_VERDICTS
from Charon.CharonResults import CharonResult, Evidence, Finding
from Huginn.HuginnIO import RESOLVED_FORMAT, RESOLVED_FORMAT_VERSION, write_result
from Huginn.HuginnResults import DanglingDomain, DNSRecord, NameSource, ResolvedDomain, ResolverResult, WildcardParent
from Mimir.MimirExport import last_known
from Mimir.MimirIO import READS_UP_TO
from Mimir.MimirImport import import_file
from Mimir.MimirQuery import VERDICTS as MIMIRS_VERDICTS
from Mimir.MimirQuery import MimirQuery
from Mimir.MimirResults import CONCLUSIVE
from Mimir.MimirSchema import open_db
from Argus.ArgusLooks import look_changes
from Eidolon import EidolonIO, EidolonResults
from common.fingerprints import packed
from Fulla.FullaCollection import Collection
from Fulla.FullaCopy import Copy
from Fulla.FullaList import CopyList
from Fulla.FullaPlace import list_path
from Kuebiko.KuebikoIO import READS_WEB_UP_TO, TECHNOLOGIES_FORMAT, TECHNOLOGIES_FORMAT_VERSION, read_web
from Kuebiko.KuebikoIO import WEB_FORMAT as KUEBIKO_READS_FORMAT
from Kuebiko.KuebikoIO import write_result as write_technologies
from Kuebiko.KuebikoPages import open_pages
from Kuebiko.KuebikoResults import KuebikoResult, ListUsed, Product, Sign
from Kuebiko.KuebikoResults import Site as SoftwareSite
from Muninn.MuninnIO import READS_RESOLVED_UP_TO as MUNINN_READS_UP_TO
from Muninn.MuninnIO import RESOLVED_FORMAT as MUNINN_READS_FORMAT
from Muninn.MuninnIO import WEB_FORMAT, WEB_FORMAT_VERSION, read_hosts
from Muninn.MuninnIO import write_result as write_web
from Muninn.MuninnResults import Certificate, CertificateName, Favicon, Hop, Host, Input, MuninnResult, Site
from Skuld.SkuldNotify import message_about
from Skuld.SkuldPipeline import CHANGES, STEPS
from Skuld.SkuldRunner import PipelineResult, StepResult
from Vor.VorIO import COLLECTED_FORMAT, COLLECTED_FORMAT_VERSION
from Vor.VorIO import write_result as write_collected
from Vor.VorResults import CERTIFICATES, DNS_DATA, SourceReport, VorResult
from Vor.VorResults import Sighting as SourceSighting

# The modules agree on their files only through the files themselves (the project plan's decision S5; Charon and Mimir import nothing from Huginn).
# These tests keep writer and reader in step: a format version raised in Huginn without teaching Charon to read it
# fails here, instead of in a real run.


def test_charon_reads_the_format_huginn_writes_up_to_its_current_version():
    assert CHARON_READS_FORMAT == RESOLVED_FORMAT
    assert RESOLVED_FORMAT_VERSION <= READS_RESOLVED_UP_TO


def test_a_resolved_json_huginn_writes_is_read_by_charon(tmp_path):
    # the real writer and the real reader, with one dangling name in between
    path = tmp_path / "resolved.json"
    cname = DNSRecord(owner="old.example.com", rtype=dns.rdatatype.RdataType.CNAME, value="gone.example.net")
    write_result(ResolverResult(resolved=[], exist_without_ip=[], wildcards={}, failed=[],
                                dangling=[DanglingDomain(name="old.example.com", source=NameSource.INPUT, records=[cname],
                                                         target="gone.example.net")]), path)
    result = read_huginn_result(path)
    assert result.format_version == RESOLVED_FORMAT_VERSION
    assert [(c.name, c.target) for c in result.candidates] == [("old.example.com", "gone.example.net")]


def test_mimir_reads_the_resolved_json_huginn_writes(tmp_path):
    # Mimir imports files, never Huginn's code: its own READS_UP_TO has to cover what Huginn writes
    assert RESOLVED_FORMAT in READS_UP_TO and RESOLVED_FORMAT_VERSION <= READS_UP_TO[RESOLVED_FORMAT]
    path = tmp_path / "resolved.json"
    cname = DNSRecord(owner="old.example.com", rtype=dns.rdatatype.RdataType.CNAME, value="gone.example.net")
    write_result(ResolverResult(resolved=[], exist_without_ip=[], wildcards={}, failed=[],
                                dangling=[DanglingDomain(name="old.example.com", source=NameSource.INPUT, records=[cname],
                                                         target="gone.example.net")]), path)
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(),
                    scope=["example.com", "*.example.com"], scope_exclude=[], allowed=frozenset())
    imported = import_file(open_db(tmp_path / "y.db"), target, path)
    assert (imported.format_version, imported.counts) == (RESOLVED_FORMAT_VERSION, {"dangling": 1})


def test_mimir_reads_the_takeover_json_charon_writes_and_links_it_to_huginns(tmp_path):
    # the whole way: Huginn's file, read by Charon, whose file Mimir links back to Huginn's
    assert TAKEOVER_FORMAT in READS_UP_TO and TAKEOVER_FORMAT_VERSION <= READS_UP_TO[TAKEOVER_FORMAT]
    cname = DNSRecord(owner="old.example.com", rtype=dns.rdatatype.RdataType.CNAME, value="gone.example.net")
    write_result(ResolverResult(resolved=[], exist_without_ip=[], wildcards={}, failed=[],
                                dangling=[DanglingDomain(name="old.example.com", source=NameSource.INPUT, records=[cname],
                                                         target="gone.example.net")]), tmp_path / "resolved.json")
    read = read_huginn_result(tmp_path / "resolved.json")
    judged = [Finding(candidate=c, verdict="needs_review", score=30, evidence=[Evidence("still missing", 30)]) for c in read.candidates]
    (tmp_path / "takeover.copies.jsonl.gz").write_bytes(b"the list")
    write_takeover(CharonResult(input=read, findings=judged, copies_file="takeover.copies.jsonl.gz"), tmp_path / "takeover.json")
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(),
                    scope=["example.com", "*.example.com"], scope_exclude=[], allowed=frozenset())
    conn = open_db(tmp_path / "y.db")
    resolved = import_file(conn, target, tmp_path / "resolved.json")
    takeover = import_file(conn, target, tmp_path / "takeover.json")
    assert (takeover.format_version, takeover.counts, takeover.notes) == (TAKEOVER_FORMAT_VERSION, {"needs_review": 1}, [])
    assert conn.execute("SELECT input_run_id FROM runs WHERE id = ?", (takeover.run_id,)).fetchone()[0] == resolved.run_id


def test_mimir_orders_findings_by_charons_verdicts():
    assert MIMIRS_VERDICTS == CHARONS_VERDICTS


def test_charon_reads_the_last_known_state_mimir_hands_out(tmp_path):
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(),
                    scope=["*.example.com"], scope_exclude=[], allowed=frozenset())
    cname = DNSRecord(owner="old.example.com", rtype=dns.rdatatype.RdataType.CNAME, value="gone.example.net")
    write_result(ResolverResult(resolved=[], exist_without_ip=[], failed=[], dangling=[
        DanglingDomain(name="old.example.com", source=NameSource.INPUT, records=[cname], target="gone.example.net")],
        wildcards={"dev.example.com": WildcardParent(name="dev.example.com", ips=set(), rejected=2, dangling_targets={"none.example.net"})}), tmp_path / "resolved.json")
    conn = open_db(tmp_path / "y.db")
    import_file(conn, target, tmp_path / "resolved.json")
    conn.close()
    with MimirQuery(tmp_path / "y.db") as store:
        (tmp_path / "known.json").write_text(json.dumps(last_known(store, "acme")))
    fresh, known = read_huginn_result(tmp_path / "resolved.json"), read_huginn_result(tmp_path / "known.json")
    assert known.candidates == fresh.candidates and len(known.candidates) == 2
    assert (known.from_store, fresh.from_store) == (True, False)


def test_a_report_argus_writes_is_kept_by_mimir_and_shown_by_skuld(tmp_path):
    assert READS_UP_TO[CHANGES_FORMAT] >= CHANGES_FORMAT_VERSION and CHANGES == CHANGES_FORMAT
    gone = Change(GONE, "www.example.com", "2026-12-24T10:00:00Z", "r1", (), {"since": "2026-12-24T04:00:00Z", "service": None, "had": ["192.0.2.1"], "last_seen": "2026-12-23T22:00:00Z"})
    write_report(Report(target="acme", changes=[gone], runs=["r1"], names=3), tmp_path / "changes.json")
    assert message_about(PipelineResult("acme", "check", [StepResult("argus", "done", folder=tmp_path)])) == (
        "acme: 1 gone", "gone: www.example.com since 2026-12-24 04:00 UTC, was 192.0.2.1", False)
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(), scope=["*.example.com"], scope_exclude=[], allowed=frozenset())
    conn = open_db(tmp_path / "y.db")
    import_file(conn, target, tmp_path / "changes.json")
    conn.close()
    with MimirQuery(tmp_path / "y.db") as store:
        (kept,) = store.changes("acme")
        assert store.reported_runs("acme") == {"r1"} and (kept.kind, kept.name, kept.details["had"]) == (GONE, "www.example.com", ["192.0.2.1"])


def test_argus_knows_the_stores_words():
    # its own copies of the statuses and the verdicts
    assert {S_RESOLVED, S_NO_IP, S_DANGLING, S_GONE} == set(CONCLUSIVE)
    from Argus.ArgusReport import MENTIONED_AS
    from Mimir.MimirQuery import MEANT
    from Seshat.SeshatResults import FOUND_AS
    assert set(MENTIONED_AS) == set(MEANT) < set(FOUND_AS)
    assert set(KNOWS_FROM) == {CERTIFICATES, DNS_DATA, "texts"} and ARGUS_CERTIFICATES == CERTIFICATES       # and what Vor calls its kinds of sources
    assert set(VERDICT_WORDS) == set(MIMIRS_VERDICTS) and WORTH_TELLING == MIMIRS_VERDICTS[:3] and ArgusConfig(output_path=None)


def test_mimir_reads_the_collected_json_vor_writes(tmp_path):
    assert COLLECTED_FORMAT in READS_UP_TO and COLLECTED_FORMAT_VERSION <= READS_UP_TO[COLLECTED_FORMAT]
    names = {"www.example.com": [SourceSighting("certspotter", False, "2026-01-01", None, "2027-01-01"), SourceSighting("thc", True, None, "2026-12-24")]}
    write_collected(VorResult(["example.com"], [SourceReport("certspotter", CERTIFICATES), SourceReport("thc", DNS_DATA)], names), tmp_path / "collected.json", None)
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(), scope=["*.example.com"], scope_exclude=[], allowed=frozenset())
    conn = open_db(tmp_path / "y.db")
    import_file(conn, target, tmp_path / "collected.json")
    conn.close()
    with MimirQuery(tmp_path / "y.db") as store:
        assert [(one.source, one.knows_from, one.wildcard, one.first_seen, one.last_seen, one.valid_until) for one in store.collected("acme")["www.example.com"]] == [
            ("certspotter", CERTIFICATES, False, "2026-01-01", None, "2027-01-01"), ("thc", DNS_DATA, True, None, "2026-12-24", None)]


def test_muninn_reads_the_names_huginn_writes_and_the_ones_mimir_hands_out(tmp_path):
    assert MUNINN_READS_FORMAT == RESOLVED_FORMAT and RESOLVED_FORMAT_VERSION <= MUNINN_READS_UP_TO
    record = DNSRecord(owner="www.example.com", rtype=dns.rdatatype.RdataType.A, value="192.0.2.1")
    write_result(ResolverResult(resolved=[ResolvedDomain(name="www.example.com", source=NameSource.INPUT, records=[record])], exist_without_ip=[], wildcards={}, failed=[], dangling=[]), tmp_path / "resolved.json")
    fresh = read_hosts(tmp_path / "resolved.json")
    assert fresh.hosts == [Host("www.example.com", ("192.0.2.1",))]
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(), scope=["*.example.com"], scope_exclude=[], allowed=frozenset())
    conn = open_db(tmp_path / "y.db")
    import_file(conn, target, tmp_path / "resolved.json")
    conn.close()
    with MimirQuery(tmp_path / "y.db") as store:
        (tmp_path / "known.json").write_text(json.dumps(last_known(store, "acme")))
    known = read_hosts(tmp_path / "known.json")
    assert known.hosts == fresh.hosts and known.from_store


def test_eidolon_reads_the_web_json_muninn_writes(tmp_path):
    assert EidolonIO.WEB_FORMAT == WEB_FORMAT and WEB_FORMAT_VERSION <= EidolonIO.READS_WEB_UP_TO
    asked = Site("www.example.com", "http://www.example.com/", 403, None, [Hop("a", 301, "b")], "https://www.example.com/", None, "192.0.2.1", title="Home", firewall="Cloudflare")
    elsewhere = Site("sso.example.com", "https://sso.example.com/", 302, None, [], "https://sso.example.com/", "https://login.example.org/", "192.0.2.1")
    write_web(MuninnResult(Input("r.json", [Host("www.example.com")]), [asked, elsewhere, Site("a.example.com", "http://a.example.com/", error="timeout")], []), tmp_path / "web.json")
    read = EidolonIO.read_places(tmp_path / "web.json")
    [place] = read.places
    assert (place.url, place.name, place.status, place.title, place.firewall, place.address, place.reached_from, read.without_page) == (
        "https://www.example.com/", "www.example.com", 403, "Home", "Cloudflare", "192.0.2.1", ("http://www.example.com/",), 2)


def test_mimir_reads_the_looks_json_eidolon_writes_and_argus_compares_them(tmp_path):
    assert EidolonIO.LOOKS_FORMAT_VERSION <= READS_UP_TO[EidolonIO.LOOKS_FORMAT] and (STEPS["eidolon"].makes, STEPS["eidolon"].needs) == (EidolonIO.LOOKS_FORMAT, EidolonIO.WEB_FORMAT)
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(), scope=["*.example.com"], scope_exclude=[], allowed=frozenset())
    conn = open_db(tmp_path / "y.db")
    for n, numbers in enumerate(([1.0, 0.0], [0.0, 1.0])):
        look = EidolonResults.Look("www.example.com", "https://www.example.com/", status=200, finished=True, picture=f"{n}.webp", fingerprint=packed(numbers), seen={"status": 200, "title": "Home", "firewall": None})
        EidolonIO.write_result(EidolonResults.EidolonResult(EidolonResults.Input("w", []), [look], None, "m", 0.055, unchecked=n), tmp_path / f"{n}.json")
        import_file(conn, target, tmp_path / f"{n}.json", now=datetime.datetime(2026, 12, 20 + n))
    conn.close()
    with MimirQuery(tmp_path / "y.db") as store:
        line = store.timeline("acme")
    assert [change.details["picture"] for change in look_changes(line.runs, line.looks)] == ["1.webp"]


def test_mimir_reads_the_mentions_json_seshat_writes(tmp_path):
    from Mimir import MimirCLI
    from Mimir.MimirFormats import HOLE
    from Seshat import SeshatIO, SeshatResults
    from Seshat.SeshatTexts import KINDS
    assert SeshatIO.MENTIONS_FORMAT_VERSION <= READS_UP_TO[SeshatIO.MENTIONS_FORMAT] and STEPS["seshat"].makes == SeshatIO.MENTIONS_FORMAT
    assert (set(MimirCLI.MENTIONED), MimirCLI.FOUND_AS, HOLE) == (set(SeshatResults.WHATS), SeshatResults.FOUND_AS, SeshatResults.HOLE)
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(), scope=["*.example.com"], scope_exclude=[], allowed=frozenset())
    mentions = [SeshatResults.Mention(SeshatResults.ADDRESS, "https://new.example.com/x", SeshatResults.CALL, True, "POST", ("a",), "/x"), SeshatResults.Mention(SeshatResults.ADDRESS, "{}/y", SeshatResults.TEXT)]
    reading = SeshatResults.Reading("https://www.example.com/", KINDS[0], "ab", "text/html", 200, True, [], "2027-01-01T10:00:00Z", "2027-01-02T10:00:00Z", mentions=mentions)
    SeshatIO.write_result(SeshatResults.SeshatResult("/copies", [reading], [SeshatResults.Read(1)]), tmp_path / "mentions.json")
    conn = open_db(tmp_path / "y.db")
    assert import_file(conn, target, tmp_path / "mentions.json").counts == {"texts": 1, "mentions": 2, "mentioned_names": 1}
    conn.close()
    with MimirQuery(tmp_path / "y.db") as store:
        call, part = store.mentions("acme")
        assert (call.value, call.found_as, call.method, call.parameters, call.in_scope, part.value, part.in_scope) == ("https://new.example.com/x", "call", "POST", ("a",), True, "{}/y", None)
        assert list(store.collected("acme")) == ["new.example.com"] and store.runs("acme")[0].reader_version == SeshatIO.READER_VERSION


def test_kuebiko_reads_the_web_json_muninn_writes_and_mimir_what_kuebiko_does(tmp_path):
    # the whole way: Muninn's file and page, read by Kuebiko, whose file Mimir links back to Muninn's
    assert (KUEBIKO_READS_FORMAT, STEPS["kuebiko"].needs) == (WEB_FORMAT, WEB_FORMAT) and WEB_FORMAT_VERSION <= READS_WEB_UP_TO
    assert TECHNOLOGIES_FORMAT_VERSION <= READS_UP_TO[TECHNOLOGIES_FORMAT] and STEPS["kuebiko"].makes == TECHNOLOGIES_FORMAT
    with Collection(tmp_path / "web.copies") as copies:
        kept = copies.keep(Copy("https://www.example.com/", 1.0, status=200), b"<html>")
        used = CopyList(list_path(tmp_path / "web.json"))
        used.add(kept, reused=False)
        page, name = kept.body, used.file
        used.close()
    full = Site("www.example.com", "http://www.example.com/", 200, None, [Hop("a", 301, "b")], "https://www.example.com/", None, "192.0.2.1", {"server": "x"}, ["a=1"], "Home", page, 3, False,
                Favicon("u", "cd", -5, "ab"), Certificate("ef", ("www.example.com",), "CN=s", "CN=i", "2026-01-01", "2027-01-01"), "TLSv1.3")
    write_web(MuninnResult(Input("r.json", [Host("www.example.com")]), [full, Site("a.example.com", "http://a.example.com/", error="timeout")], [], name), tmp_path / "web.json")
    read = read_web(tmp_path / "web.json")
    [site] = read.sites
    assert (site.url, site.headers, site.cookies, site.title, site.icon_md5, site.icon_mmh3, site.subject, read.silent) == ("https://www.example.com/", (("server", "x"),), ("a=1",), "Home", "ab", -5, "CN=s", 1)
    assert open_pages(read, tmp_path / "web.copies").read(site.page) == b"<html>"
    software = SoftwareSite("www.example.com", site.url, 200, [site.asked], products=[Product("Nginx", ["1.2"], "cpe:2.3:a:f5:nginx", ["Web servers"], signs=[Sign("header", "server", "x", "own")])])
    write_technologies(KuebikoResult(read, [software], [ListUsed("own", "1", None, 1)], "abc"), tmp_path / "technologies.json")
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(), scope=["*.example.com"], scope_exclude=[], allowed=frozenset())
    conn = open_db(tmp_path / "y.db")
    web = import_file(conn, target, tmp_path / "web.json")
    assert web.notes == [] and (web.folder / name).is_file()        # the list of the copies goes along
    imported = import_file(conn, target, tmp_path / "technologies.json")
    assert (imported.counts, imported.notes) == ({"looked_at": 1, "products": 1}, [])
    conn.close()
    with MimirQuery(tmp_path / "y.db") as store:
        assert [(run.input_folder, run.signatures) for run in store.runs("acme") if run.format == "technologies"] == [(web.folder.name, "abc")]
        assert store.software("acme")[0].products[0].versions == ("1.2",)


def test_mimir_reads_the_web_json_muninn_writes(tmp_path):
    assert WEB_FORMAT in READS_UP_TO and WEB_FORMAT_VERSION <= READS_UP_TO[WEB_FORMAT] and STEPS["muninn"].makes == WEB_FORMAT
    full = Site("www.example.com", "https://www.example.com/", 200, None, [Hop("a", 301, "b")], "https://www.example.com/", None, "192.0.2.1", {"server": "x"}, ["a=1"], "Home", "ab", 3, False,
                Favicon("u", "cd", -5), Certificate("ef", ("www.example.com",), "s", "i", "2026-01-01", "2027-01-01"), "TLSv1.3")
    write_web(MuninnResult(Input("r.json", [Host("www.example.com")]), [full, Site("a.example.com", "http://a.example.com/", error="timeout")], [CertificateName("lab.example.com", True, None, "2027-01-01")]), tmp_path / "web.json")
    (tmp_path / "acme").mkdir()
    target = Target(name="acme", path=str(tmp_path / "acme" / "target.toml"), rules_checked=datetime.date.today(), scope=["*.example.com"], scope_exclude=[], allowed=frozenset())
    conn = open_db(tmp_path / "y.db")
    assert import_file(conn, target, tmp_path / "web.json").counts == {"websites": 1, "silent": 1}
    conn.close()
    with MimirQuery(tmp_path / "y.db") as store:
        site = store.sites("acme")[1]
        assert (site.title, site.certificate_until, site.details["favicon"]["mmh3"], site.details["cookies"]) == ("Home", "2027-01-01", -5, ["a=1"])
        assert [(one.source, one.wildcard) for one in store.collected("acme")["lab.example.com"]] == [("muninn", True)]
