# Is an address on the public internet? An in-scope name can point anywhere, also at 192.168.1.1: a request to it would go
# to whatever has that address on the network I'm on, not to the target (decision BF3).
import ipaddress

# IPv6 addresses that carry an IPv4 address in their last 32 bits, which is where the packet ends up: NAT64 (RFC 6052)
NAT64 = ipaddress.ip_network("64:ff9b::/96")


def behind(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    # the IPv4 address inside a NAT64 or 6to4 address, otherwise the address itself. (Python looks inside a mapped one, "::ffff:10.0.0.1", itself)
    if ip.version == 4:
        return ip
    if ip in NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.sixtofour if ip.sixtofour is not None else ip


def is_public(address: str) -> bool:
    # private, loopback, link-local, a provider's own (100.64.0.0/10), documentation and reserved ranges aren't "global";
    # multicast is, for Python, but no web server is there
    ip = behind(ipaddress.ip_address(address))
    return ip.is_global and not ip.is_multicast


def is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False
