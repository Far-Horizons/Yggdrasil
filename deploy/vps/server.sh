#!/bin/bash
# Makes a Debian or Ubuntu server the far end of the tunnel (decisions TN1 to TN4, the vault's Tunnel note). tunnel.sh sends
# this over SSH and runs it there; it isn't meant to be started by hand. Running it again is fine: the server keeps its key.
#
# Usage, as root on the server: server.sh LAPTOP_PUBLIC_KEY [UDP_PORT]
# On stdout comes only the server's public key. Everything else it says goes to stderr.
set -euo pipefail

NAME=ygg0                       # of the tunnel's network interface, on both sides
FOLDER=/etc/wireguard

stop() { echo "server.sh: $*" >&2; exit 1; }

# Everything is in functions, and the last line starts them: the script comes in over stdin, and a program started halfway
# could otherwise eat the rest of it.
main() {
    local laptop_key=${1:-} port=${2:-443}
    exec 3>&1 1>&2

    [ "$(id -u)" = 0 ] || stop "this needs root"
    [[ $laptop_key =~ ^[A-Za-z0-9+/]{43}=$ ]] || stop "that isn't a WireGuard public key"
    [[ $port =~ ^[0-9]{1,5}$ ]] || stop "that isn't a port"
    # these have firewall rules of their own, which would drop our packets whatever our rules say
    if systemctl is-active --quiet ufw; then stop "ufw is active here, and its rules would get in the way. Turn it off (ufw disable), or rebuild the server"; fi
    if systemctl is-active --quiet docker; then stop "docker is running here, and its rules would get in the way. Use an empty server"; fi

    echo "Installing WireGuard and nftables..."
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq || stop "apt can't reach its packages. An old release that is no longer supported does this: rebuild the server with Debian 13"
    apt-get install -y -qq wireguard-tools nftables iproute2 > /dev/null
    modprobe wireguard || stop "this kernel has no WireGuard: rebuild the server with Debian 13"

    if ! ip link show "$NAME" > /dev/null 2>&1 && [ -n "$(ss -Hlun "sport = :$port")" ]; then
        stop "something else already uses UDP port $port here"
    fi
    local outside ssh_ports
    outside=$(ip -4 route show default | grep -oP 'dev \K\S+' | head -1) || stop "this server has no way to the internet"
    ssh_ports=$(sshd -T | awk '$1 == "port" {print $2}' | paste -sd,)
    [ -n "$ssh_ports" ] || stop "can't find the port SSH is on, and closing it would lock you out"

    umask 077
    mkdir -p "$FOLDER"
    [ -s "$FOLDER/$NAME.key" ] || wg genkey > "$FOLDER/$NAME.key"
    write_tunnel "$laptop_key" "$port" > "$FOLDER/$NAME.conf"
    write_firewall "$outside" "$port" "$ssh_ports" > "$FOLDER/$NAME.nft"
    umask 022
    write_kernel_settings
    write_ssh_settings

    systemctl enable --quiet "wg-quick@$NAME"
    systemctl restart "wg-quick@$NAME" || stop "the tunnel didn't start: journalctl -u wg-quick@$NAME says why"
    echo "The server is ready: UDP port $port for the tunnel, port $ssh_ports for SSH (keys only), everything else closed."
    wg pubkey < "$FOLDER/$NAME.key" >&3
}

write_tunnel() {
    # AllowedIPs: the only addresses the laptop may send from, so nothing else gets through this door
    cat << EOF
[Interface]
Address = 10.66.0.1/24, fd66:7967::1/64
ListenPort = $2
PrivateKey = $(cat "$FOLDER/$NAME.key")
PostUp = nft -f $FOLDER/$NAME.nft

[Peer]
PublicKey = $1
AllowedIPs = 10.66.0.2/32, fd66:7967::2/128
EOF
}

write_firewall() {
    # It stays when the tunnel is stopped: the server is never more open than it has to be. The first two lines empty the table when it is already there: the file replaces our rules, and only ours.
    cat << EOF
table inet yggdrasil
delete table inet yggdrasil
table inet yggdrasil {
    chain no_ipv6 {
        # The laptop sends its IPv6 here too, so that it can't slip past the tunnel. The server doesn't pass it on, and
        # says so right away: programs then go on with IPv4 instead of waiting.
        type filter hook prerouting priority filter; policy accept;
        iifname "$NAME" meta nfproto ipv6 reject with icmpv6 admin-prohibited
    }
    chain to_the_server {
        type filter hook input priority filter; policy drop;
        ct state established,related accept
        iif lo accept
        meta l4proto { 1, 58 } accept       # ICMP and ICMPv6: ping, and what networks report about lost packets
        tcp dport { $3 } accept
        udp dport $2 accept
    }
    chain through_the_server {
        type filter hook forward priority filter; policy drop;
        ct state established,related accept
        # A target's name can point at a private address. From here that would be the provider's own network, or its
        # metadata service, which tells about this server
        iifname "$NAME" ip daddr { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 } reject with icmp admin-prohibited
        iifname "$NAME" oifname "$1" accept
    }
    chain as_the_server {
        type nat hook postrouting priority srcnat; policy accept;
        oifname "$1" ip saddr 10.66.0.0/24 masquerade
    }
}
EOF
}

write_kernel_settings() {
    # nf_conntrack is the table of who asked what: every question to a resolver stays in it for 30 seconds or more. Huginn has
    # 4 sockets and up to about 12,000 resolvers, so about 48,000 lines at most. A small server starts with fewer, and drops
    # what doesn't fit, which would look like lost answers
    echo nf_conntrack > /etc/modules-load.d/yggdrasil.conf
    modprobe nf_conntrack
    cat > /etc/sysctl.d/90-yggdrasil.conf << EOF
net.ipv4.ip_forward = 1
net.netfilter.nf_conntrack_max = 131072
net.netfilter.nf_conntrack_buckets = 32768
EOF
    sysctl -q -p /etc/sysctl.d/90-yggdrasil.conf
}

write_ssh_settings() {
    # Only with a key. tunnel.sh logs in with one, and refuses anything else, so this can't lock out whoever runs it.
    # 00: the first file that sets something wins
    mkdir -p /etc/ssh/sshd_config.d
    printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' > /etc/ssh/sshd_config.d/00-yggdrasil.conf
    sshd -t || { rm /etc/ssh/sshd_config.d/00-yggdrasil.conf; stop "SSH doesn't accept its new settings, so they are gone again"; }
    systemctl reload ssh
}

main "$@"
