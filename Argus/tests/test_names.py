import pytest
from Argus.ArgusNames import name_changes, service_of
from Argus.ArgusResults import (BACK, DANGLING, FIRST_SEEN, GONE, GOT_ADDRESS, LOST_ADDRESS, MOVED, NEW_ADDRESS, NOT_DANGLING, SERVICE, SERVICE_AGAIN)
from Argus.tests.helpers import SCOPE, seen, when

ONE, NEAR, FAR, ELSEWHERE = "192.0.2.1", "192.0.2.77", "198.51.100.7", "203.0.113.9"
CDN = ["shop.cdn.net"]


def changes(*sightings, name="www.example.com", confirm=2, v4=24, v6=48, scope=SCOPE):
    return name_changes(name, sightings, scope, confirm, v4, v6)


def kinds(*sightings, **settings):
    return [(change.kind, int(change.run[1:])) for change in changes(*sightings, **settings)]


# --- existing ---

def test_a_name_is_first_seen_once_and_then_nothing_happens():
    assert kinds(seen(1, "resolved", ONE), seen(2, "resolved", ONE), seen(3, "resolved", ONE)) == [(FIRST_SEEN, 1)]


def test_first_seen_says_how_it_was_found_and_where_it_is():
    (change,) = changes(seen(1, "resolved", ONE, cname=CDN, source="generated"))
    assert change.details == {"status": "resolved", "source": "generated", "addresses": [ONE], "service": "shop.cdn.net"} and change.time == when(1)


def test_a_known_name_that_never_existed_is_no_news_until_it_does():
    assert kinds(seen(1, "gone"), seen(2, "gone"), seen(3, "gone")) == []
    assert kinds(seen(1, "gone"), seen(2, "gone"), seen(3, "resolved", ONE)) == [(FIRST_SEEN, 3)]


# --- losing something takes two runs (decision AG4) ---

def test_gone_after_two_runs_in_a_row():
    history = [seen(1, "resolved", ONE), seen(2, "gone"), seen(3, "gone"), seen(4, "gone")]
    assert kinds(*history) == [(FIRST_SEEN, 1), (GONE, 3)]
    gone = changes(*history)[1]
    assert (gone.details["since"], gone.details["last_seen"], gone.details["had"]) == (when(2), when(1), [ONE])


def test_one_run_that_says_gone_is_forgotten_when_the_next_doesnt():
    assert kinds(seen(1, "resolved", ONE), seen(2, "gone"), seen(3, "resolved", ONE), seen(4, "gone"), seen(5, "resolved", ONE)) == [(FIRST_SEEN, 1)]


def test_how_many_runs_is_a_setting():
    history = [seen(1, "resolved", ONE), seen(2, "gone"), seen(3, "gone")]
    assert kinds(*history, confirm=1) == [(FIRST_SEEN, 1), (GONE, 2)] and kinds(*history, confirm=3) == [(FIRST_SEEN, 1)]


def test_a_name_that_flickers_between_an_address_and_none_stays_quiet():
    # csse-sp4.canterbury.ac.nz, seen on real runs
    flicker = [seen(run, *(("resolved", ONE) if run % 2 else ("no_ip",))) for run in range(1, 9)]
    assert kinds(*flicker) == [(FIRST_SEEN, 1)]


def test_an_address_lost_and_found_again():
    assert kinds(seen(1, "resolved", ONE), seen(2, "no_ip"), seen(3, "no_ip"), seen(4, "no_ip"), seen(5, "resolved", ONE)) == \
        [(FIRST_SEEN, 1), (LOST_ADDRESS, 3), (GOT_ADDRESS, 5)]


def test_no_address_and_then_not_existing_are_two_different_losses():
    assert kinds(seen(1, "resolved", ONE), seen(2, "no_ip"), seen(3, "gone")) == [(FIRST_SEEN, 1)]
    assert kinds(seen(1, "resolved", ONE), seen(2, "no_ip"), seen(3, "gone"), seen(4, "gone")) == [(FIRST_SEEN, 1), (GONE, 4)]
    assert kinds(seen(1, "no_ip"), seen(2, "gone"), seen(3, "gone")) == [(FIRST_SEEN, 1), (GONE, 3)]


def test_back_counts_at_once_and_can_happen_again():
    history = [seen(1, "resolved", ONE), seen(2, "gone"), seen(3, "gone"), seen(4, "resolved", ONE), seen(5, "gone"), seen(6, "gone"), seen(7, "no_ip")]
    assert kinds(*history) == [(FIRST_SEEN, 1), (GONE, 3), (BACK, 4), (GONE, 6), (BACK, 7)]
    assert changes(*history)[2].details["last_seen"] == when(1)


# --- dangling ---

def test_a_name_that_starts_dangling_is_told_at_once():
    history = [seen(1, "resolved", ONE, cname=["x.azurewebsites.net"]), seen(2, "dangling", cname=["x.azurewebsites.net"])]
    assert kinds(*history) == [(FIRST_SEEN, 1), (DANGLING, 2)] and changes(*history)[1].details["points_at"] == "x.azurewebsites.net"


def test_a_new_name_that_dangles_is_both():
    assert kinds(seen(1, "dangling", cname=["x.azurewebsites.net"])) == [(FIRST_SEEN, 1), (DANGLING, 1)]


@pytest.mark.parametrize("status, addresses", [("resolved", [ONE]), ("no_ip", [])])
def test_what_it_pointed_at_exists_now(status, addresses):
    # fixed, or claimed by somebody: worth a look at once
    history = [seen(1, "dangling", cname=["x.azurewebsites.net"]), seen(2, status, *addresses, cname=["x.azurewebsites.net"])]
    assert kinds(*history)[2:] == [(NOT_DANGLING, 2)]


def test_a_dangling_name_can_go_too():
    assert kinds(seen(1, "dangling", cname=["x.net"]), seen(2, "gone"), seen(3, "gone"))[2:] == [(GONE, 3)]


# --- where it points ---

@pytest.mark.parametrize("chain, service", [
    ([], None),
    (["web.example.com"], None),                                    # the target's own
    (["web.example.com", "shop.cdn.net", "eu.lb.cdn.net"], "shop.cdn.net"),     # the first one outside; the rest is the service's
    (["www.example.com"], None),                                    # a circle ends
    (["shop.example-cdn.net"], None),                               # another domain, but in the scope
])
def test_the_service_a_name_points_at(chain, service):
    assert service_of("www.example.com", seen(1, "resolved", ONE, cname=chain), [*SCOPE, "*.example-cdn.net"]) == service


def test_another_service_is_told_a_different_load_balancer_isnt():
    history = [seen(1, "resolved", ONE, cname=["shop.cdn.net", "eu1.cdn.net"]), seen(2, "resolved", ONE, cname=["shop.cdn.net", "eu2.cdn.net"]),
               seen(3, "resolved", ONE, cname=["shop.other.net"]), seen(4, "resolved", ONE)]
    assert kinds(*history) == [(FIRST_SEEN, 1), (SERVICE, 3), (SERVICE, 4)]
    assert [(change.details["before"], change.details["after"]) for change in changes(*history)[1:]] == [("shop.cdn.net", "shop.other.net"), ("shop.other.net", None)]


def test_a_dangling_name_that_points_somewhere_else():
    assert kinds(seen(1, "dangling", cname=["x.net"]), seen(2, "dangling", cname=["y.net"]))[2:] == [(SERVICE, 2)]


# --- addresses (decision AG5: nothing left out, only ranked) ---

def test_a_name_whose_addresses_are_all_in_a_new_network_moved():
    history = [seen(1, "resolved", ONE), seen(2, "resolved", FAR)]
    assert kinds(*history) == [(FIRST_SEEN, 1), (MOVED, 2)]
    assert changes(*history)[1].details == {"before": [ONE], "after": [FAR]}


def test_what_the_first_rule_would_have_missed_is_told_quietly():
    # a neighbour in the same network can be another customer's machine; a server next to the old one; a service's new address
    assert kinds(seen(1, "resolved", ONE), seen(2, "resolved", NEAR)) == [(FIRST_SEEN, 1), (NEW_ADDRESS, 2)]
    assert kinds(seen(1, "resolved", ONE), seen(2, "resolved", ONE, FAR)) == [(FIRST_SEEN, 1), (NEW_ADDRESS, 2)]
    assert kinds(seen(1, "resolved", ONE, cname=CDN), seen(2, "resolved", FAR, cname=CDN)) == [(FIRST_SEEN, 1), (NEW_ADDRESS, 2)]


def test_every_new_address_is_a_change_of_its_own():
    history = [seen(1, "resolved", ONE, cname=CDN), seen(2, "resolved", FAR, ELSEWHERE, cname=CDN)]
    assert [change.details["address"] for change in changes(*history)[1:]] == [FAR, ELSEWHERE]


def test_a_service_that_rotates_falls_silent_once_its_addresses_are_known():
    rotating = [seen(run, "resolved", [ONE, FAR, ELSEWHERE][run % 3], cname=CDN) for run in range(1, 12)]
    assert kinds(*rotating) == [(FIRST_SEEN, 1), (NEW_ADDRESS, 2), (NEW_ADDRESS, 3)]


def test_going_back_to_an_earlier_address_isnt_told():
    assert kinds(seen(1, "resolved", ONE), seen(2, "resolved", FAR), seen(3, "resolved", ONE)) == [(FIRST_SEEN, 1), (MOVED, 2)]


def test_every_network_it_was_ever_in_is_known():
    # away and back to a neighbour of the first address: a new address, in a network it was in before
    assert kinds(seen(1, "resolved", ONE), seen(2, "resolved", FAR), seen(3, "resolved", NEAR)) == [(FIRST_SEEN, 1), (MOVED, 2), (NEW_ADDRESS, 3)]


def test_a_name_that_lost_its_records_only_lost_its_address():
    # without any record there is no service to point at either, which isn't a second change
    assert kinds(seen(1, "resolved", ONE, cname=CDN), seen(2, "no_ip"), seen(3, "no_ip"), seen(4, "no_ip")) == [(FIRST_SEEN, 1), (LOST_ADDRESS, 3)]


def test_a_new_service_explains_its_new_address():
    # leaving a service for a server of its own: that is what is told first, and it didn't "move" on top of it
    assert kinds(seen(1, "resolved", ONE, cname=CDN), seen(2, "resolved", FAR)) == [(FIRST_SEEN, 1), (SERVICE, 2), (NEW_ADDRESS, 2)]


def test_with_a_type_that_got_no_answer_nothing_can_be_said_to_have_moved():
    # the IPv4 address may well be the same; only the new IPv6 one is sure
    history = [seen(1, "resolved", ONE), seen(2, "resolved", "2001:db8::1", failed=["A"])]
    assert kinds(*history) == [(FIRST_SEEN, 1), (NEW_ADDRESS, 2)]
    assert kinds(seen(1, "resolved", ONE), seen(2, "resolved", FAR, failed=["MX"])) == [(FIRST_SEEN, 1), (MOVED, 2)]


def test_the_size_of_a_network_is_a_setting():
    assert kinds(seen(1, "resolved", ONE), seen(2, "resolved", NEAR), v4=28) == [(FIRST_SEEN, 1), (MOVED, 2)]
    v6 = [seen(1, "resolved", "2001:db8:1:1::1"), seen(2, "resolved", "2001:db8:1:2::1")]
    assert kinds(*v6) == [(FIRST_SEEN, 1), (NEW_ADDRESS, 2)] and kinds(*v6, v6=64) == [(FIRST_SEEN, 1), (MOVED, 2)]


def test_the_first_address_of_a_name_that_had_none_is_part_of_getting_one():
    assert kinds(seen(1, "no_ip"), seen(2, "resolved", ONE)) == [(FIRST_SEEN, 1), (GOT_ADDRESS, 2)]


def test_back_at_another_place_is_back_and_moved():
    assert kinds(seen(1, "resolved", ONE), seen(2, "gone"), seen(3, "gone"), seen(4, "resolved", FAR))[2:] == [(BACK, 4), (MOVED, 4)]


# --- the logic review of 2026-12-25 ---

def test_no_answer_to_the_question_for_an_address_isnt_no_address():
    # A got lost twice, AAAA said "nothing": the address wasn't lost
    lost = [seen(run, "no_ip", failed=["A"]) for run in (2, 3)]
    assert kinds(seen(1, "resolved", ONE), *lost, seen(4, "resolved", ONE)) == [(FIRST_SEEN, 1)]
    assert kinds(seen(1, "resolved", ONE), seen(2, "no_ip", failed=["MX"]), seen(3, "no_ip", failed=["MX"])) == [(FIRST_SEEN, 1), (LOST_ADDRESS, 3)]
    # it does say that the name still exists
    assert kinds(seen(1, "resolved", ONE), seen(2, "gone"), seen(3, "no_ip", failed=["A"]), seen(4, "gone")) == [(FIRST_SEEN, 1)]
    # and it doesn't take away what an earlier run said about the address
    assert kinds(seen(1, "resolved", ONE), seen(2, "no_ip"), seen(3, "no_ip", failed=["A"]), seen(4, "no_ip")) == [(FIRST_SEEN, 1), (LOST_ADDRESS, 4)]


def test_a_new_name_whose_address_is_unknown():
    history = [seen(1, "no_ip", failed=["AAAA"]), seen(2, "resolved", ONE)]
    assert kinds(*history) == [(FIRST_SEEN, 1)] and changes(*history)[0].details["status"] == "exists"      # and no "has an address now" later
    assert kinds(seen(1, "gone"), seen(2, "resolved", ONE), seen(3, "gone"), seen(4, "gone"), seen(5, "no_ip", failed=["A"]))[-1] == (BACK, 5)


def test_what_happened_to_a_name_that_dangled():
    # the same record: somebody made what it points at. It named the service the name had before
    same = changes(seen(1, "dangling", cname=["x.net"]), seen(2, "resolved", ONE, cname=["x.net"]))[-1]
    assert (same.kind, same.details["pointed_at"], same.details["same"], same.details["service"]) == (NOT_DANGLING, "x.net", True, "x.net")
    # another record: one change, not two
    history = [seen(1, "dangling", cname=["x.net"]), seen(2, "resolved", ONE, cname=["y.net"])]
    other = changes(*history)[-1]
    assert kinds(*history)[2:] == [(NOT_DANGLING, 2)] and (other.details["same"], other.details["service"]) == (False, "y.net")


def test_a_service_it_had_before_is_only_in_the_report():
    # between two CDNs, every week a message (RV8)
    there = [seen(1, "resolved", ONE, cname=["a.net"]), seen(2, "resolved", ONE, cname=["b.net"]), seen(3, "resolved", ONE, cname=["a.net"]), seen(4, "resolved", ONE), seen(5, "resolved", ONE, cname=["b.net"])]
    assert kinds(*there)[1:] == [(SERVICE, 2), (SERVICE_AGAIN, 3), (SERVICE, 4), (SERVICE_AGAIN, 5)]
