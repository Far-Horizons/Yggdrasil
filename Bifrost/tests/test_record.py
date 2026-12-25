import asyncio
import gzip
import json
import httpx
import pytest
from Bifrost import BifrostRecord
from Bifrost.BifrostGate import OWN_CHECK, SERVICE, Gate, ThirdParty
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostRecord import COUNTS_EVERY, MOST_REFUSALS, Record, record_path
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import DNS, HTTP


def lines(path):
    text = gzip.open(path, "rt").read() if path.suffix == ".gz" else path.read_text()
    return [json.loads(line) for line in text.splitlines()]


def record(tmp_path):
    return Record(tmp_path / "out" / "resolved.traffic.jsonl", {"module": "Tester", "target": "acme", "scope": ["*.example.com"]})


def done(tmp_path):
    return lines(tmp_path / "out" / "resolved.traffic.jsonl.gz")


def test_it_goes_next_to_the_results():
    assert str(record_path("runs/x/resolved.json")) == "runs/x/resolved.traffic.jsonl" and record_path(None) is None


def test_a_run_from_beginning_to_end(tmp_path):
    one = record(tmp_path)
    one.request("GET", "https://www.example.com/", "in scope", at="2026-12-25T10:00:00.000Z", status=200, address="192.0.2.1")
    one.lookup("www.example.com", "in scope")
    one.refusal("example.org isn't in scope", kind="http")
    one.close()
    first, request, refusal, counts, last = done(tmp_path)
    assert (first["format"], first["format_version"], first["module"], first["target"], first["scope"]) == ("traffic", 1, "Tester", "acme", ["*.example.com"])
    assert request == {"at": "2026-12-25T10:00:00.000Z", "request": "GET", "url": "https://www.example.com/", "reason": "in scope", "status": 200, "address": "192.0.2.1"}
    assert (refusal["refused"], refusal["kind"]) == ("example.org isn't in scope", "http")
    assert counts["dns"] == [{"zone": "example.com", "reason": "in scope", "lookups": 1}]
    assert (last["ended"], last["requests"], last["lookups"], last["refused"]) == (True, 1, 1, 1)
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["resolved.traffic.jsonl.gz"]


def test_what_a_crash_leaves_can_be_read(tmp_path):
    # decision BF12: only compressed at the end. Not closed here, as after a crash: every line is there already, and no "ended"
    one = record(tmp_path)
    one.request("GET", "https://www.example.com/", "in scope", at="x", status=200)
    left = lines(tmp_path / "out" / "resolved.traffic.jsonl")
    assert [line.get("request") for line in left] == [None, "GET"] and not any("ended" in line for line in left)


def test_the_dns_counts_are_written_now_and_then(tmp_path):
    one = record(tmp_path)
    for n in range(COUNTS_EVERY + 1):
        one.lookup(f"n{n}.example.com", "in scope")
    assert [line["dns"][0]["lookups"] for line in lines(tmp_path / "out" / "resolved.traffic.jsonl") if "dns" in line] == [COUNTS_EVERY]
    one.close()
    assert done(tmp_path)[-2]["dns"][0]["lookups"] == COUNTS_EVERY + 1


def test_a_module_with_a_mistake_cant_fill_the_disk(tmp_path):
    one = record(tmp_path)
    for n in range(MOST_REFUSALS + 5):
        one.refusal(f"n{n}.example.org isn't in scope")
    one.close()
    written = done(tmp_path)
    assert sum("url" not in line and isinstance(line.get("refused"), str) for line in written) == MOST_REFUSALS and written[-1]["refused"] == MOST_REFUSALS + 5


def test_a_check_of_the_network_alone_leaves_the_last_record_where_it_is(tmp_path):
    # the network can't be used: nothing was sent to the target, and the record is still about the results next to it
    one = record(tmp_path)
    one.lookup("www.example.com", "in scope")
    one.close()
    before = done(tmp_path)
    two = record(tmp_path)
    for _ in range(COUNTS_EVERY):
        two.lookup("o-o.myaddr.l.google.com", "own check", own_check=True)
    two.close()
    assert done(tmp_path) == before and [path.name for path in (tmp_path / "out").iterdir()] == ["resolved.traffic.jsonl.gz"]


def test_the_checks_before_it_are_in_the_record_of_a_run_that_went_on(tmp_path):
    one = record(tmp_path)
    one.lookup("o-o.myaddr.l.google.com", "own check", own_check=True)
    one.lookup("www.example.com", "in scope")
    one.close()
    assert done(tmp_path)[-2]["dns"] == [{"zone": "example.com", "reason": "in scope", "lookups": 1}, {"zone": "google.com", "reason": "own check", "lookups": 1}]


def test_a_new_run_replaces_the_record_of_the_last_one(tmp_path):
    for name in ("a.example.com", "b.example.org"):
        one = record(tmp_path)
        one.lookup(name, "in scope")
        one.close()
    assert done(tmp_path)[-2]["dns"][0]["zone"] == "example.org"


def test_what_a_crash_left_isnt_part_of_the_next_run(tmp_path):
    record(tmp_path).request("GET", "https://old.example.com/", "in scope", at="x", status=200)       # and never closed
    one = record(tmp_path)
    one.request("GET", "https://new.example.com/", "in scope", at="x", status=200)
    one.close()
    assert [line["url"] for line in done(tmp_path) if "request" in line] == ["https://new.example.com/"]


def test_a_check_of_the_network_through_the_gate_starts_no_record(tmp_path):
    gate = Gate(Rules(scope=["*.example.com"]), record=record(tmp_path))
    gate.sending("o-o.myaddr.l.google.com", OWN_CHECK)
    gate.close()
    assert gate.record.lookups == 1 and not (tmp_path / "out").exists()


def test_without_results_there_is_no_record():
    one = Record()
    one.lookup("www.example.com", "in scope")
    one.request("GET", "https://www.example.com/", "in scope", at="x", status=200)
    one.close()
    assert one._file is None and (one.lookups, one.requests) == (1, 1)


@pytest.mark.parametrize("name, zone", [
    ("www.example.com", "example.com"), ("a.b.c.example.co.uk", "example.co.uk"), ("example.com", "example.com"),
    ("*.dev.example.com", "example.com"), ("one.one.one.one", "one.one"), ("x.y.invalid", "y.invalid"), ("localhost", "localhost"),
])
def test_the_zone_of_a_name(name, zone):
    one = Record()
    assert one.zone_of(name) == zone and one.zone_of(name) == zone      # looked up, and remembered


def test_names_of_different_zones_stay_apart():
    one = Record()
    assert [one.zone_of(name) for name in ("a.example.com", "example.org", "a.example.org", "other.com", "a.notexample.com")] == \
        ["example.com", "example.org", "example.org", "other.com", "notexample.com"]


def test_a_name_that_only_ends_like_the_last_zone_has_its_own():
    one = Record()
    for name in ("a.example.com", "b.example.com", "notexample.com", "c.example.com", "example.com"):
        one.lookup(name, "in scope")
    assert one.counts == {("example.com", "in scope"): 4, ("notexample.com", "in scope"): 1}


# --- what the gate and the client write in it ---

def recorded(tmp_path, answer, urls, **how):
    async def go():
        gate = Gate(Rules(scope=["*.example.com"]), warn=[].append, record=record(tmp_path))
        try:
            async with HttpClient(gate, timeout=1, stand_in=httpx.MockTransport(answer)) as client:
                for url in urls:
                    await client.get(url, **how)
        finally:
            gate.close()
    asyncio.run(go())
    return done(tmp_path)


def test_every_request_and_every_hop_is_a_line(tmp_path):
    def answer(request):
        if request.url.path == "/slow":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(302, headers={"Location": "/next"}) if request.url.path == "/" else httpx.Response(200)
    written = recorded(tmp_path, answer, ["https://www.example.com/", "https://www.example.com/slow"], redirects=1)
    assert [(line["url"], line.get("status"), line.get("error")) for line in written if "request" in line] == [
        ("https://www.example.com/", 302, None), ("https://www.example.com/next", 200, None), ("https://www.example.com/slow", None, "timeout")]
    assert all(line["at"].endswith("Z") and line["reason"] == "in scope" for line in written if "request" in line) and written[-1]["requests"] == 3


def test_a_request_the_run_was_stopped_in_is_there_too(tmp_path):
    async def forever(request):
        await asyncio.sleep(30)

    async def go():
        gate = Gate(Rules(scope=["*.example.com"]), record=record(tmp_path))
        async with HttpClient(gate, timeout=60, stand_in=httpx.MockTransport(forever)) as client:
            asking = asyncio.create_task(client.get("https://www.example.com/"))
            await asyncio.sleep(0.05)
            asking.cancel()
            await asyncio.gather(asking, return_exceptions=True)
        gate.close()
    asyncio.run(go())
    assert [line["error"] for line in done(tmp_path) if "request" in line] == ["cut off"]


def test_a_refused_request_is_a_refusal_and_no_request(tmp_path):
    written = recorded(tmp_path, None, ["https://www.example.org/"])
    assert [(line["refused"], line["kind"], line["name"], line["reason"]) for line in written[1:2]] == [("www.example.org isn't in scope", "http", "www.example.org", "in scope")]
    assert not any("request" in line for line in written)


def test_the_gate_counts_lookups_by_reason_and_writes_down_who_led_to_a_refused_one(tmp_path):
    gate = Gate(Rules(scope=["*.example.com"]), warn=[].append, record=record(tmp_path))
    for name, reason in (("www.example.com", "in scope"), ("x.provider.org", ThirdParty("cdn.example.com")), ("one.one.one.one", OWN_CHECK)):
        assert gate.stops(name, DNS, reason) is None
        gate.sending(name, reason)
    gate.stops("y.provider.org", DNS, ThirdParty("cdn.example.org"))
    gate.stops("data.iana.org", HTTP, SERVICE)       # the client writes this one down, once it knows what came of it
    gate.close()
    written = done(tmp_path)
    assert written[-2]["dns"] == [{"zone": "example.com", "reason": "in scope", "lookups": 1}, {"zone": "one.one", "reason": "own check", "lookups": 1},
                                  {"zone": "provider.org", "reason": "third party", "lookups": 1}]
    assert [line["because_of"] for line in written if "because_of" in line] == ["cdn.example.org"] and written[-1]["requests"] == 0


def test_the_gate_of_a_run_says_which_run_it_was(tmp_path):
    class Config:
        scope, scope_exclude = ["*.example.com"], None
    gate = Gate.for_run("Tester", Config(), tmp_path / "resolved.json")
    gate.sending("www.example.com")
    gate.close()
    first = lines(tmp_path / "resolved.traffic.jsonl.gz")[0]
    assert (first["module"], first["target"], first["scope"], first["scope_exclude"]) == ("Tester", None, ["*.example.com"], [])
    Gate.for_run("Tester", Config(), None).close()


def test_the_time_has_milliseconds():
    assert len(BifrostRecord.timestamp()) == len("2026-12-25T10:00:00.000Z")


def test_a_login_page_doesnt_take_the_place_of_an_earlier_record(tmp_path):
    # the network check is refused a private address, and the run stops: nothing was sent to the target
    out = tmp_path / "resolved.json"
    (tmp_path / "resolved.traffic.jsonl.gz").write_bytes(b"the run before")
    gate = Gate(Rules(scope=["*.example.com"]), warn=[].append, record=Record(record_path(out)))
    gate.refuse("it points into this network", "x", "connectivitycheck.gstatic.com", HTTP, OWN_CHECK)
    gate.close()
    assert (tmp_path / "resolved.traffic.jsonl.gz").read_bytes() == b"the run before" and gate.record.refusals == 1
    going_on = Gate(Rules(scope=["*.example.com"]), warn=[].append, record=Record(record_path(out)))
    going_on.refuse("it points into this network", "x", "connectivitycheck.gstatic.com", HTTP, OWN_CHECK)
    going_on.sending("www.example.com")
    going_on.close()
    assert "it points into this network" in gzip.decompress((tmp_path / "resolved.traffic.jsonl.gz").read_bytes()).decode()      # with a run behind it, it's in there
