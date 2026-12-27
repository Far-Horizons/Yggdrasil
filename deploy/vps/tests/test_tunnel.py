# The two scripts of the tunnel, tried in a made-up internet without a network (rehearsal.py, which is run once for all of these).
import json
import pathlib
import shutil
import pytest
from tests.separate_process import run_sealed

NEEDS = [name for name in ("unshare", "ip", "nft", "wg", "wg-quick", "nmcli") if shutil.which(name, path="/usr/sbin:/usr/bin:/sbin:/bin") is None]
pytestmark = pytest.mark.skipif(bool(NEEDS), reason=f"not on this computer: {', '.join(NEEDS)}")

HOTEL = "hotel asked by 10.2.0.2"
THROUGH_THE_SERVER = "resolver asked by 203.0.113.10"


@pytest.fixture(scope="module")
def facts(tmp_path_factory) -> dict:
    ended = run_sealed(pathlib.Path(__file__).parent / "rehearsal.py", str(tmp_path_factory.mktemp("rehearsal")), timeout=55)
    assert ended.returncode == 0, ended.stderr
    return json.loads(ended.stdout)


def test_the_hotel_answers_in_the_resolvers_place_without_the_tunnel(facts):
    # or the tests below would prove nothing
    assert facts["before"]["dns"] == HOTEL
    assert facts["before"]["ipv6"].startswith("outside")
    assert facts["before"]["private"].startswith("outside") and facts["before"]["metadata"].startswith("outside")


def test_setting_up_works_and_leaves_the_tunnel_off(facts):
    assert facts["setup"]["code"] == 0, facts["setup"]["said"]
    assert facts["after setup"] == {"on": False, "dns": HOTEL}


def test_through_the_tunnel_a_resolver_is_asked_by_the_server(facts):
    assert facts["up"]["code"] == 0, facts["up"]["said"]
    assert facts["during"]["dns"] == THROUGH_THE_SERVER


def test_ipv6_does_not_go_around_the_tunnel_and_hears_so_at_once(facts):
    assert facts["during"]["ipv6"] == "refused"
    assert facts["during"]["ipv6 took"] < 1


def test_a_private_address_is_not_the_providers_network(facts):
    assert facts["during"]["private"] == "refused"
    assert facts["during"]["metadata"] == "refused"


def test_the_server_can_be_reached_over_ssh_and_nothing_else(facts):
    assert facts["during"]["ssh through it"]
    assert facts["from outside"] == {"ssh": True, "something else": False, "udp": "silence", "tunnel port": "silence", "the laptop": "silence"}


def test_ssh_takes_only_keys_from_then_on(facts):
    assert facts["files"]["ssh"] == "PasswordAuthentication no\nKbdInteractiveAuthentication no\n"
    assert "reload ssh" in facts["files"]["systemctl"]


def test_the_server_starts_the_tunnel_by_itself_after_a_restart(facts):
    assert "enable --quiet wg-quick@ygg0" in facts["files"]["systemctl"]
    assert facts["files"]["modules"] == "nf_conntrack\n"


def test_the_server_can_remember_enough_questions(facts):
    # 4 sockets of Huginn's, times about 12,000 resolvers
    settings = dict(line.split(" = ") for line in facts["files"]["kernel"].splitlines())
    assert int(settings["net.netfilter.nf_conntrack_max"]) > 2 * 4 * 12_000


def test_each_side_has_only_its_own_private_key(facts):
    laptop, server = facts["files"]["connection"], facts["files"]["server"]
    private = [next(line for line in text.splitlines() if line.startswith("PrivateKey")).removeprefix("PrivateKey = ") for text in (laptop, server)]
    assert private[0] not in server and private[1] not in laptop
    assert facts["files"]["keys closed"]
    said = facts["setup"]["said"] + facts["again"]["said"]
    assert private[0] not in said and private[1] not in said


def test_the_connection_keeps_the_way_back_open_and_brings_its_own_dns(facts):
    assert "PersistentKeepalive = 25" in facts["files"]["connection"]
    assert "DNS = 1.1.1.1, 8.8.8.8" in facts["files"]["connection"]
    assert facts["files"]["modified"] == "connection modify ygg0 connection.autoconnect no ipv4.dns-priority -50 ipv4.dns-search ~\n"


def test_setting_up_again_keeps_the_keys_and_works(facts):
    assert facts["again"]["code"] == 0, facts["again"]["said"]
    assert facts["server after again"] == facts["files"]["server"]
    assert facts["firewall after again"] == facts["firewall"]       # replaced, not added to: an earlier port would stay open
    assert facts["up again"]["code"] == 0 and facts["up again"]["dns"] == THROUGH_THE_SERVER


def test_turning_it_off_puts_everything_back(facts):
    assert facts["down"]["code"] == 0
    assert facts["after"]["dns"] == HOTEL and facts["after"]["ipv6"].startswith("outside")
    assert facts["down again"]["code"] == 1 and "wasn't on" in facts["down again"]["said"]


def test_a_server_that_does_not_answer_leaves_the_tunnel_off(facts):
    # otherwise the laptop would have no internet at all, without a word why
    assert facts["blocked"]["code"] == 1 and not facts["blocked"]["on"]
    assert "doesn't answer through the tunnel" in facts["blocked"]["said"]


@pytest.mark.parametrize("what, why", [
    ("up without a setup", "there is no tunnel to turn on yet"),
    ("nothing to do", "say setup, up or down"),
    ("no server", "which server?"),
    ("a name", "'server.invalid' is a name"),
    ("a wrong port", "that isn't a port"),
    ("no key", "doesn't have your SSH key yet"),
    ("ufw", "ufw is active here"),
    ("docker", "docker is running here"),
    ("port in use", "already uses UDP port 9999"),
    ("ssh refuses", "SSH doesn't accept its new settings"),
])
def test_what_stops_it_is_said_in_one_line(facts, what, why):
    assert facts["refusals"][what]["code"] == 1
    assert why in facts["refusals"][what]["said"]


def test_a_wrong_port_never_gets_to_the_server(facts):
    # it becomes part of a command there
    assert "Setting up the server" not in facts["refusals"]["a wrong port"]["said"]


def test_settings_ssh_refuses_are_not_left_behind(facts):
    assert facts["refusals"]["ssh refuses"]["left behind"] is False
