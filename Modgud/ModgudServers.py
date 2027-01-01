# Which names are on the same server. Names that share an address count as one: on Canterbury up to 8 names do, and asking them all at once would be
# 8 times the load on one machine (Muninn's decision HP8). Also by way of a third name: a and b share nothing, and both share something with c.


def together(addresses: dict[str, tuple[str, ...]]) -> dict[str, frozenset[str]]:
    """name -> who its server is: all the addresses of the names that share it. A name without an address stands for itself."""
    group: dict[str, set[str]] = {}         # name or address -> everything on the same server
    for name, its in addresses.items():
        joined = {name}.union(its, *(group[one] for one in (name, *its) if one in group))
        for one in joined:
            group[one] = joined
    every = {address for its in addresses.values() for address in its}
    return {name: frozenset(group[name] & every) or frozenset({name}) for name in addresses}
