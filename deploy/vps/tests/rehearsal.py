# The tunnel, set up and used for real, in an internet that only exists on this computer. test_tunnel.py starts this file
# where there is no network at all (unshare), and checks what it prints: one JSON object with what happened.
#
#   laptop ---- hotel ---- internet ---- server
#
# Each of the four is a network namespace: a network stack of its own. The hotel answers every DNS question itself, as the
# real one did. The two scripts, WireGuard, the firewall and the routes are the real ones. What a namespace can't have is
# replaced by a stand-in (STAND_INS): ssh, NetworkManager, systemd and apt.
import contextlib
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
WORK = pathlib.Path(sys.argv[1])            # an empty folder, for the stand-ins and what they remember
SERVER = "203.0.113.10"
RESOLVER, RESOLVER_IPV6 = "192.0.2.53", "2001:db8::53"
OTHER_PORT = 5353                           # one the hotel leaves alone

STAND_INS = {
    "ssh": r'''
        if [ "$1" = -G ]; then echo "hostname ${2#*@}"; exit; fi
        [ -z "$LOGIN_FAILS" ] || exit 255
        case "$*" in *PasswordAuthentication=no*KbdInteractiveAuthentication=no*) ;; *) exit 255 ;; esac
        exec ip netns exec server bash -c "${@: -1}"''',
    # WireGuard's own wg-quick in NetworkManager's place: it does the same with the same file. DNS servers are left out,
    # since a namespace has no place for them
    "nmcli": r'''
        case "$*" in
            *"show --active") [ -e "$WORK/on" ] && echo ygg0; exit 0 ;;
            "connection import type wireguard file "*) [ ! -e "$WORK/ygg0.conf" ] || exit 8    # the real one would make a second connection of the same name
                cp "$6" "$WORK/imported.conf"; grep -v ^DNS "$6" > "$WORK/ygg0.conf"; "$0" connection up ygg0 ;;
            "connection up ygg0") [ -e "$WORK/ygg0.conf" ] && wg-quick up "$WORK/ygg0.conf" 2> /dev/null && touch "$WORK/on" ;;
            "connection down ygg0") [ -e "$WORK/on" ] && wg-quick down "$WORK/ygg0.conf" 2> /dev/null && rm "$WORK/on" ;;
            "connection delete ygg0") [ -e "$WORK/ygg0.conf" ] && rm "$WORK/ygg0.conf" ;;
            "connection modify "*) echo "$*" >> "$WORK/modified" ;;
            *) exit 9 ;;
        esac''',
    "systemctl": r'''
        echo "$*" >> "$WORK/systemctl"
        case "$*" in
            "is-active --quiet "*) [ -e "$WORK/active-$3" ] ;;
            "restart wg-quick@ygg0") wg-quick down ygg0 2> /dev/null; wg-quick up ygg0 ;;
        esac''',
    "sshd": r'''[ "$1" = -T ] && echo "port 22"; [ ! -e "$WORK/sshd-refuses" ] || [ "$1" = -T ]''',
    "apt-get": r'''cat > /dev/null; echo "$*" >> "$WORK/apt-get"''',       # reads its stdin, as the real one can
    "modprobe": "exit 0",
    # the size of the table of who asked what belongs to the whole computer, so it can't be set in here
    "sysctl": r'''grep -v nf_conntrack "${@: -1}" > "$WORK/sysctl.conf"; exec /usr/sbin/sysctl -q -p "$WORK/sysctl.conf"''',
}


def run(command: str) -> None:
    subprocess.run(command, shell=True, check=True, stdout=subprocess.DEVNULL)


@contextlib.contextmanager
def inside(namespace: str):
    # this thread is in that namespace for a while; a socket made there stays there
    with open("/proc/thread-self/ns/net") as home, open(f"/run/netns/{namespace}") as there:
        os.setns(there.fileno(), os.CLONE_NEWNET)
        try:
            yield
        finally:
            os.setns(home.fileno(), os.CLONE_NEWNET)


def answer_questions(namespace: str, address: str, port: int, name: str) -> None:
    # a "resolver" that says who it is, and from which address it was asked
    with inside(namespace):
        there = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM)
        there.bind((address, port))

    def serve():
        while True:
            _, asker = there.recvfrom(100)
            there.sendto(f"{name} asked by {asker[0]}".encode(), asker)
    threading.Thread(target=serve, daemon=True).start()


def listen(namespace: str, port: int) -> None:
    with inside(namespace):
        there = socket.create_server(("0.0.0.0", port))
    threading.Thread(target=lambda: [there.accept() for _ in iter(int, 1)], daemon=True).start()


def ask(namespace: str, address: str, port: int) -> str:
    with inside(namespace), socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_DGRAM) as here:
        here.settimeout(1.5)
        try:
            here.connect((address, port))
            here.send(b"who are you?")
            return here.recv(100).decode()
        except TimeoutError:
            return "silence"
        except OSError:
            return "refused"


def connects(namespace: str, address: str, port: int) -> bool:
    with inside(namespace):
        try:
            socket.create_connection((address, port), timeout=1.5).close()
            return True
        except OSError:
            return False


def tunnel(*arguments: str) -> dict:
    # tunnel.sh, started on the laptop
    ended = subprocess.run(["ip", "netns", "exec", "laptop", "bash", str(SCRIPTS / "tunnel.sh"), *arguments], capture_output=True, text=True, timeout=60)
    return {"code": ended.returncode, "said": ended.stdout + ended.stderr}


def build_internet() -> None:
    awk = pathlib.Path("/usr/bin/awk").resolve()    # Debian goes there by way of /etc
    for folder in ("/run", "/etc", "/root"):        # empty ones, so nothing of this computer is read or written
        run(f"mount -t tmpfs none {folder}")
    (WORK / "bin/awk").symlink_to(awk)
    for folder in ("modules-load.d", "sysctl.d"):   # every Debian has these
        os.mkdir(f"/etc/{folder}")
    for name in ("laptop", "hotel", "internet", "server"):
        run(f"ip netns add {name} && ip -n {name} link set lo up")
        run(f"ip netns exec {name} sh -c 'echo 0 > /proc/sys/net/ipv6/conf/default/accept_dad'")    # or IPv6 takes seconds to start
    for one, its_address, other, others_address in (("laptop", "10.2.0.2/24", "hotel", "10.2.0.1/24"),
                                                    ("hotel", "198.51.100.2/24", "internet", "198.51.100.1/24"),
                                                    ("server", "203.0.113.10/24", "internet", "203.0.113.1/24")):
        run(f"ip link add to-{other} netns {one} type veth peer name to-{one} netns {other}")
        for here, there, address in ((one, other, its_address), (other, one, others_address)):
            run(f"ip -n {here} address add {address} dev to-{there} && ip -n {here} link set to-{there} up")
    run("ip -n laptop route add default via 10.2.0.1 && ip -n hotel route add default via 198.51.100.1 && ip -n server route add default via 203.0.113.1")
    for name in ("hotel", "internet"):
        run(f"ip netns exec {name} sh -c 'echo 1 > /proc/sys/net/ipv4/ip_forward; echo 1 > /proc/sys/net/ipv6/conf/all/forwarding'")
    # IPv6 as well, which goes around a tunnel that forgets about it
    for name, its_address, link in (("laptop", "2001:db8:1::2/64", "to-hotel"), ("hotel", "2001:db8:1::1/64", "to-laptop"),
                                    ("hotel", "2001:db8:2::2/64", "to-internet"), ("internet", "2001:db8:2::1/64", "to-hotel")):
        run(f"ip -n {name} address add {its_address} dev {link} nodad")
    run("ip -n laptop -6 route add default via 2001:db8:1::1 && ip -n hotel -6 route add default via 2001:db8:2::1 && ip -n internet -6 route add 2001:db8:1::/64 via 2001:db8:2::2")
    # what the outside has: a resolver, and two addresses a target's name should never lead us to
    run(f"ip -n internet address add {RESOLVER}/32 dev lo && ip -n internet -6 address add {RESOLVER_IPV6}/128 dev lo nodad")
    run("ip -n internet address add 10.9.9.9/32 dev lo && ip -n internet address add 169.254.169.254/32 dev lo")
    # the hotel catches every DNS question, and hides its guests behind its own address
    run("""ip netns exec hotel nft 'table ip hotel {
        chain catch { type nat hook prerouting priority dstnat; iifname "to-laptop" udp dport 53 redirect; }
        chain hide { type nat hook postrouting priority srcnat; oifname "to-internet" masquerade; }
    }'""")
    answer_questions("hotel", "0.0.0.0", 53, "hotel")
    answer_questions("internet", RESOLVER, 53, "resolver")
    for address in (RESOLVER_IPV6, "10.9.9.9", "169.254.169.254"):
        answer_questions("internet", address, OTHER_PORT, "outside")
    answer_questions("server", "0.0.0.0", 9999, "server")
    # somebody outside who tries to get to the laptop through the server
    run("ip -n internet route add 10.66.0.0/24 via 203.0.113.10")
    answer_questions("laptop", "0.0.0.0", OTHER_PORT, "laptop")
    for port in (22, 8080):
        listen("server", port)


def write_stand_ins() -> None:
    (WORK / "bin").mkdir()
    for name, script in STAND_INS.items():
        path = WORK / "bin" / name
        path.write_text(f"#!/bin/bash\n{script}\n")
        path.chmod(0o755)
    os.environ.update(PATH=f"{WORK / 'bin'}:/usr/sbin:/usr/bin:/sbin:/bin", WORK=str(WORK), HOME=str(WORK / "home"))
    os.environ.pop("XDG_CONFIG_HOME", None)


def read(path: str | pathlib.Path) -> str:
    return pathlib.Path(path).read_text() if pathlib.Path(path).exists() else ""


def firewall() -> str:
    return subprocess.run(["ip", "netns", "exec", "server", "nft", "list", "ruleset"], capture_output=True, text=True, check=True).stdout


def refusals() -> dict:
    # what has to stop a setup, before there is any
    happened = {"up without a setup": tunnel("up"), "no server": tunnel("setup"), "a name": tunnel("setup", "root@server.invalid"),
                "a wrong port": tunnel("setup", f"root@{SERVER}", "https"), "nothing to do": tunnel()}
    for service in ("ufw", "docker"):
        (WORK / f"active-{service}").touch()
        happened[service] = tunnel("setup", f"root@{SERVER}")
        (WORK / f"active-{service}").unlink()
    os.environ["LOGIN_FAILS"] = "yes"
    happened["no key"] = tunnel("setup", f"root@{SERVER}")
    del os.environ["LOGIN_FAILS"]
    happened["port in use"] = tunnel("setup", f"root@{SERVER}", "9999")
    (WORK / "sshd-refuses").touch()
    happened["ssh refuses"] = tunnel("setup", f"root@{SERVER}") | {"left behind": os.path.exists("/etc/ssh/sshd_config.d/00-yggdrasil.conf")}
    (WORK / "sshd-refuses").unlink()
    return happened


def what_works() -> dict:
    started = time.monotonic()
    ipv6 = ask("laptop", RESOLVER_IPV6, OTHER_PORT)
    return {"dns": ask("laptop", RESOLVER, 53), "ipv6": ipv6, "ipv6 took": time.monotonic() - started,
            "private": ask("laptop", "10.9.9.9", OTHER_PORT), "metadata": ask("laptop", "169.254.169.254", OTHER_PORT)}


def main() -> None:
    if [name for _, name in socket.if_nameindex()] != ["lo"]:
        sys.exit("rehearsal.py: there is a real network here. It only runs through run_sealed (tests/separate_process.py)")
    write_stand_ins()
    build_internet()
    facts = {"refusals": refusals(), "before": what_works()}
    facts["setup"] = tunnel("setup", f"root@{SERVER}")
    facts["after setup"] = {"on": (WORK / "on").exists(), "dns": ask("laptop", RESOLVER, 53)}
    facts["up"] = tunnel("up")
    facts["during"] = what_works() | {"ssh through it": connects("laptop", SERVER, 22)}
    facts["from outside"] = {"ssh": connects("internet", SERVER, 22), "something else": connects("internet", SERVER, 8080),
                             "udp": ask("internet", SERVER, 9999), "tunnel port": ask("internet", SERVER, 443), "the laptop": ask("internet", "10.66.0.2", OTHER_PORT)}
    facts["firewall"] = firewall()
    facts["files"] = {"connection": read(WORK / "imported.conf"), "server": read("/etc/wireguard/ygg0.conf"), "ssh": read("/etc/ssh/sshd_config.d/00-yggdrasil.conf"),
                      "kernel": read("/etc/sysctl.d/90-yggdrasil.conf"), "modules": read("/etc/modules-load.d/yggdrasil.conf"), "modified": read(WORK / "modified"),
                      "systemctl": read(WORK / "systemctl"),
                      "keys closed": all(os.path.exists(path) and os.stat(path).st_mode & 0o077 == 0 for path in (WORK / "home/.config/yggdrasil/tunnel.key", "/etc/wireguard/ygg0.key", "/etc/wireguard/ygg0.conf"))}
    facts["again"] = tunnel("setup", f"root@{SERVER}")          # while it is on
    facts["firewall after again"] = firewall()
    facts["server after again"] = read("/etc/wireguard/ygg0.conf")
    facts["up again"] = tunnel("up") | {"dns": ask("laptop", RESOLVER, 53)}
    facts["down"] = tunnel("down")
    facts["after"] = what_works()
    facts["down again"] = tunnel("down")
    run("ip netns exec hotel nft 'table ip closed { chain c { type filter hook forward priority filter; udp dport 443 drop; }; }'")
    facts["blocked"] = tunnel("up") | {"on": (WORK / "on").exists()}
    print(json.dumps(facts))


if __name__ == "__main__":
    main()
