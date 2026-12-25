import pytest
from Argus.ArgusCompare import compare
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusResults import FIRST_SEEN, INTERNAL
from Argus.tests.helpers import SCOPE, said, seen, timeline, when

VPN, WWW = "vpn.corp.example.com", "www.example.com"
GONE_TWICE = [(VPN, seen(run, "gone", name=VPN)) for run in (1, 2)]


def news(history, covered=(), first=False, scope=SCOPE, exclude=(), **settings):
    return compare(history, set(covered), ArgusConfig(output_path=None, **settings), list(scope), list(exclude), first)


def internal(*args, **settings):
    return [change.name for change in news(*args, **settings) if change.kind == INTERNAL]


# --- probably internal (Vor's decision CO12) ---

def test_a_name_on_a_valid_certificate_that_doesnt_exist_twice_is_probably_internal():
    (change,) = news(timeline(GONE_TWICE, collected={VPN: [said(1), said(1, "hexawatch", "2027-06-01"), said(1, "thc", None, knows_from="dns")]}))
    assert (change.kind, change.name, change.run, change.time) == (INTERNAL, VPN, "r2", when(2))
    assert change.details == {"valid_until": "2027-06-01", "known_by": ["certspotter", "hexawatch"]}


def test_one_run_isnt_enough_and_how_many_is_a_setting():
    once = timeline(GONE_TWICE[:1], collected={VPN: [said(1)]})
    assert internal(once) == [] and internal(once, confirm_runs=1) == [VPN]
    assert internal(timeline(GONE_TWICE, collected={VPN: [said(1)]}), confirm_runs=3) == []


@pytest.mark.parametrize("one", [
    said(1, until="2026-11-30"),                                # expired: an old name, no sign of use
    said(1, until=None),                                        # revoked, or no certificate
    said(1, since="2026-12-20"),                                # not valid yet when Huginn looked
    said(1, wildcard=True),                                     # a certificate for *.vpn.corp says nothing about vpn.corp
    said(1, "thc", knows_from="dns"),                           # seen in DNS: no certificate
])
def test_what_is_no_sign_of_a_host_in_use(one):
    assert internal(timeline(GONE_TWICE, collected={VPN: [one]})) == []


@pytest.mark.parametrize("since, until, told", [("2026-12-01", "2026-12-01", True), ("2026-12-02", "2027-01-01", False), ("2026-01-01", "2026-11-30", False)])
def test_the_first_and_last_day_of_a_certificate_count(since, until, told):
    # run 2 was on 2026-12-01
    assert when(2).startswith("2026-12-01") and internal(timeline(GONE_TWICE, collected={VPN: [said(1, since=since, until=until)]})) == ([VPN] if told else [])


@pytest.mark.parametrize("other", [seen(0, "resolved", "192.0.2.1", name=VPN), seen(3, "no_ip", name=VPN), seen(3, "dangling", cname=["x.net"], name=VPN)])
def test_a_name_that_existed_isnt_one(other):
    # that it is gone is told as gone
    assert internal(timeline([*GONE_TWICE, (VPN, other)], collected={VPN: [said(1)]})) == []


def test_a_name_no_run_checked_isnt_one():
    assert internal(timeline(collected={VPN: [said(1)]})) == []


def test_it_is_told_once_also_after_the_certificate_was_renewed():
    more = [(VPN, seen(run, "gone", name=VPN)) for run in (3, 50, 51)]
    history = timeline(GONE_TWICE + more, collected={VPN: [said(1, until="2026-12-05"), said(50, until="2027-05-01")]})
    assert internal(history, covered=["r1", "c1"]) == [VPN]
    assert internal(history, covered=["r1", "r2", "c1"]) == [] and internal(history, covered=["r1", "r2", "r3", "r50", "c1"]) == []


def test_a_certificate_that_is_found_later_makes_it_news():
    history = timeline(GONE_TWICE, collected={VPN: [said(3)]})
    assert internal(history, covered=["r1", "r2"]) == [VPN] and internal(history, covered=["r1", "r2", "c3"]) == []


def test_the_first_report_tells_them_too():
    # what a first report leaves out never comes back
    history = timeline([*GONE_TWICE, (WWW, seen(1, "resolved", "192.0.2.1"))], collected={VPN: [said(1)]})
    assert [(change.kind, change.name) for change in news(history, first=True)] == [(INTERNAL, VPN)]


def test_they_come_last_and_not_from_outside_the_scope():
    history = timeline([*GONE_TWICE, (WWW, seen(1, "resolved", "192.0.2.1"))], collected={VPN: [said(1)]})
    assert [change.kind for change in news(history)] == [FIRST_SEEN, INTERNAL]
    assert internal(history, exclude=["*.corp.example.com"]) == []


# --- who knew a name that is first seen ---

def test_a_first_seen_name_says_which_sources_knew_it():
    history = timeline([(WWW, seen(2, "resolved", "192.0.2.1")), ("api.example.com", seen(2, "resolved", "192.0.2.1", name="api.example.com"))],
                       collected={WWW: [said(1), said(1, "thc", None, knows_from="dns"), said(3, "hexawatch")]})
    assert {change.name: change.details["known_by"] for change in news(history)} == {WWW: {"certspotter": "certificates", "thc": "dns"}, "api.example.com": {}}
