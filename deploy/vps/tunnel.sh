#!/bin/bash
# The laptop's side of the tunnel: everything this computer sends goes to a server of mine first, encrypted, and leaves from
# there. For networks that answer DNS themselves (the vault's Tunnel note).
#
#   deploy/vps/tunnel.sh setup root@ADDRESS [UDP_PORT]     once per server: sets up both ends
#   deploy/vps/tunnel.sh up                                all traffic through the tunnel
#   deploy/vps/tunnel.sh down                              back to normal
set -euo pipefail

NAME=ygg0                       # as in server.sh
HERE=$(cd "$(dirname "$0")" && pwd)
FOLDER=${XDG_CONFIG_HOME:-$HOME/.config}/yggdrasil
SERVER_INSIDE=10.66.0.1         # the server's address inside the tunnel, as in server.sh

stop() { echo "tunnel.sh: $*" >&2; exit 1; }

is_up() { nmcli -t -f NAME connection show --active | grep -qx "$NAME"; }

setup() {
    local login=${1:-} port=${2:-443} address laptop_key server_key work
    [ -n "$login" ] || stop "which server? For example: tunnel.sh setup root@192.0.2.10"
    [[ $port =~ ^[0-9]{1,5}$ ]] || stop "that isn't a port"
    # an address, because looking up a name would ask the very network that can't be trusted. ssh -G knows the names in ~/.ssh/config
    address=$(ssh -G "$login" 2> /dev/null | awk '$1 == "hostname" {print $2}')
    [[ $address =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || stop "'$address' is a name. Give the server's IPv4 address"
    if is_up; then down; fi

    # the private key stays on this computer; only the public one goes to the server
    umask 077
    mkdir -p "$FOLDER"
    [ -s "$FOLDER/tunnel.key" ] || wg genkey > "$FOLDER/tunnel.key"
    laptop_key=$(wg pubkey < "$FOLDER/tunnel.key")

    # only with an SSH key: server.sh turns passwords off, so logging in with one now would mean being locked out later
    echo "Setting up the server at $address..."
    server_key=$(ssh -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no "$login" \
        "if [ \$(id -u) = 0 ]; then bash -s -- $laptop_key $port; else sudo -n bash -s -- $laptop_key $port; fi" < "$HERE/server.sh") \
        || { [ $? = 255 ] && stop "can't log in there; what ssh says is above. 'Permission denied' means that the server doesn't have your SSH key yet"; stop "the server isn't set up; the reason is above"; }
    [[ $server_key =~ ^[A-Za-z0-9+/]{43}=$ ]] || stop "the server didn't answer with its key, but with: $server_key"

    # NetworkManager names the connection after the file, and keeps the key where only root can read it
    work=$(mktemp -d)
    trap "rm -rf '$work'" EXIT
    write_connection "$server_key" "$address" "$port" > "$work/$NAME.conf"
    nmcli connection delete "$NAME" > /dev/null 2>&1 || true
    nmcli connection import type wireguard file "$work/$NAME.conf" > /dev/null
    # only when I ask for it, and then with its own DNS servers and no others
    nmcli connection modify "$NAME" connection.autoconnect no ipv4.dns-priority -50 ipv4.dns-search "~"
    nmcli connection down "$NAME" > /dev/null 2>&1 || true      # importing also turns it on
    echo "Both ends are set up. Turn it on with: deploy/vps/tunnel.sh up"
}

write_connection() {
    # AllowedIPs: everything, also IPv6, or a network that has it would let that go around the tunnel.
    # PersistentKeepalive: a packet every 25 seconds, so that the wifi's router doesn't forget the way back
    cat << EOF
[Interface]
Address = 10.66.0.2/32, fd66:7967::2/128
PrivateKey = $(cat "$FOLDER/tunnel.key")
DNS = 1.1.1.1, 8.8.8.8

[Peer]
PublicKey = $1
Endpoint = $2:$3
AllowedIPs = 0.0.0.0/0, ::/0
PersistentKeepalive = 25
EOF
}

up() {
    nmcli connection up "$NAME" > /dev/null || stop "there is no tunnel to turn on yet: tunnel.sh setup makes it"
    # WireGuard says nothing when the other side is silent, so ask
    if ! ping -c 1 -W 5 "$SERVER_INSIDE" > /dev/null && ! ping -c 1 -W 5 "$SERVER_INSIDE" > /dev/null; then
        down
        stop "the server doesn't answer through the tunnel, so it is off again. A firewall at the provider may be closed (it has to let the UDP port in), or this network blocks it"
    fi
    echo "The tunnel is on, and the server answers. Leave it on until a run is finished."
}

down() {
    nmcli connection down "$NAME" > /dev/null || stop "the tunnel wasn't on"
    echo "The tunnel is off."
}

case ${1:-} in
    setup) setup "${@:2}" ;;
    up) up ;;
    down) down ;;
    *) stop "say setup, up or down (the top of this file explains them)" ;;
esac
