# One name's history as changes: its sightings in order, each compared with what was known before it.
#
# The rules (decisions AG4, AG5):
#   - Good news counts at once: it exists, it has an address, it points somewhere. Losing something (gone, no address any
#     more) counts after `confirm_runs` runs in a row that say so: names flicker, and one run can be wrong.
#   - Only sightings that could tell are looked at (MimirQuery.timeline): a run that got no answer changes nothing.
#   - An address is a change when the name never had it before, so a service that rotates its addresses falls silent after
#     a while. It is MOVED when the name has no outside service and no address is left in a network seen before.
from Argus.ArgusResults import (BACK, DANGLING, FIRST_SEEN, GONE, GOT_ADDRESS, LOST_ADDRESS, MOVED, NEW_ADDRESS, NOT_DANGLING, SERVICE, SERVICE_AGAIN, Change)
from common.domains import is_own_name
import ipaddress

# the statuses of a sighting, as the store has them
S_RESOLVED, S_NO_IP, S_DANGLING, S_GONE = "resolved", "no_ip", "dangling", "gone"
# not a status in the store: it exists, and the question for its address got no answer. Not the same as "no address"
EXISTS = "exists"
ADDRESS_TYPES = ("A", "AAAA")


def service_of(name: str, sighting, scope: list[str]) -> str | None:
    # the outside service a name points at: the first name in its CNAME chain that isn't the target's own. What comes after
    # it is the service's business (its load balancers), and changes without meaning anything
    onward = {owner: value for owner, rtype, value in sighting.records if rtype == "CNAME"}
    at, seen = name, set()
    while at in onward and at not in seen:
        seen.add(at)
        at = onward[at]
        if not is_own_name(at, name, scope):
            return at
    return None


def leads_through(name: str, sighting, target: str | None) -> bool:
    # whether the name's chain still comes by this name
    onward = {owner: value for owner, rtype, value in sighting.records if rtype == "CNAME"}
    at, seen = name, set()
    while at in onward and at not in seen:
        seen.add(at)
        at = onward[at]
        if at == target:
            return True
    return False


def addresses_of(sighting) -> list[str]:
    return sorted({value for _, rtype, value in sighting.records if rtype in ADDRESS_TYPES})


class NameHistory:
    """Follows one name through its sightings. changes: what happened, oldest first."""

    def __init__(self, name: str, scope: list[str], confirm_runs: int, network_v4: int, network_v6: int):
        self.name, self.scope, self.confirm_runs = name, scope, confirm_runs
        self.prefix = {4: network_v4, 6: network_v6}
        self.changes: list[Change] = []
        self.status: str | None = None          # what counts now
        self.existed = False
        self.losing: str | None = None          # a loss that isn't confirmed yet, how many runs said so, and since when
        self.losing_runs, self.losing_since = 0, ""
        self.last_existed = ""
        self.service: str | None = None
        self.service_known = False
        self.services: set[str | None] = set()  # every one it ever pointed at
        self.dangling_at: str | None = None     # the name that didn't exist, while it dangles
        self.addresses: list[str] = []          # the last ones, all there ever were, and the networks they were in
        self.ever: set[str] = set()
        self.networks: set = set()

    def follow(self, sighting) -> None:
        status = sighting.status
        if status == S_NO_IP and any(rtype in ADDRESS_TYPES for rtype in sighting.failed_types):
            status = EXISTS
            if self.status in (S_RESOLVED, S_NO_IP, EXISTS):        # it still exists, and that is all this says
                self.losing = None if self.losing == S_GONE else self.losing
                self.last_existed = sighting.time
                return
        if self._loses(sighting):
            return
        told = self._status(sighting, status)
        if self.status in (S_RESOLVED, S_DANGLING):
            changed = self._service(sighting, tell=not told)
            if self.status == S_RESOLVED:
                self._addresses(sighting, service_changed=changed)
        if self.status != S_GONE:
            self.existed, self.last_existed = True, sighting.time

    def _add(self, sighting, kind: str, what: tuple = (), **details) -> None:
        self.changes.append(Change(kind, self.name, sighting.time, sighting.run, what, details))

    # --- existing or not ---

    def _loses(self, sighting) -> bool:
        # whether this sighting says that something is lost: then that is all it says
        loses = (sighting.status == S_GONE and self.status not in (None, S_GONE)) or (sighting.status == S_NO_IP and self.status == S_RESOLVED)
        if not loses:
            self.losing = None
            return False
        if self.losing != sighting.status:
            self.losing, self.losing_runs, self.losing_since = sighting.status, 0, sighting.time
        self.losing_runs += 1
        if self.losing_runs >= self.confirm_runs:
            kind = GONE if sighting.status == S_GONE else LOST_ADDRESS
            self._add(sighting, kind, since=self.losing_since, last_seen=self.last_existed, had=self.addresses, service=self.service)
            self.status, self.losing = sighting.status, None
        return True

    def _status(self, sighting, now: str) -> bool:
        # returns whether where it points now was told already
        before = self.status
        self.status = now
        if now == before or now == S_GONE:      # a known name that never existed while we looked is nothing new
            return False
        if not self.existed:
            self._add(sighting, FIRST_SEEN, status=now, source=sighting.source, addresses=addresses_of(sighting), service=service_of(self.name, sighting, self.scope))
        elif before == S_GONE:
            self._add(sighting, BACK, status=now, last_seen=self.last_existed, addresses=addresses_of(sighting))
        elif before == S_NO_IP and now == S_RESOLVED:
            self._add(sighting, GOT_ADDRESS, addresses=addresses_of(sighting))
        if now == S_DANGLING:
            self._add(sighting, DANGLING, (sighting.dangling_target,), points_at=sighting.dangling_target)
            self.dangling_at = sighting.dangling_target
        elif before == S_DANGLING:
            # the same record, and somebody made what it points at; or another record, which is nothing to worry about
            self._add(sighting, NOT_DANGLING, status=now, addresses=addresses_of(sighting), service=service_of(self.name, sighting, self.scope),
                      pointed_at=self.dangling_at, same=leads_through(self.name, sighting, self.dangling_at))
            return True
        return False

    # --- where it points ---

    def _service(self, sighting, tell: bool) -> bool:
        before, known = self.service, self.service_known
        self.service, self.service_known = service_of(self.name, sighting, self.scope), True
        again = self.service in self.services
        self.services.add(self.service)
        if not known or self.service == before:
            return False
        if tell:
            self._add(sighting, SERVICE_AGAIN if again else SERVICE, (before, self.service), before=before, after=self.service, addresses=addresses_of(sighting))
        return True

    def _addresses(self, sighting, service_changed: bool) -> None:
        now = addresses_of(sighting)
        fresh = [address for address in now if address not in self.ever]
        networks = {self._network(address) for address in now}
        if fresh and self.ever:         # the first ones are part of FIRST_SEEN or GOT_ADDRESS
            # a type that got no answer may have been the one that stayed the same, so then nothing can be said to have moved
            unsure = any(rtype in ADDRESS_TYPES for rtype in sighting.failed_types)
            if self.service is None and not service_changed and not unsure and not networks & self.networks:
                self._add(sighting, MOVED, tuple(fresh), before=self.addresses, after=now)
            else:
                for address in fresh:
                    self._add(sighting, NEW_ADDRESS, (address,), address=address, service=self.service)
        self.addresses = now
        self.ever |= set(now)
        self.networks |= networks

    def _network(self, address: str):
        ip = ipaddress.ip_address(address)
        return ipaddress.ip_network((ip, self.prefix[ip.version]), strict=False)


def name_changes(name: str, sightings, scope: list[str], confirm_runs: int, network_v4: int, network_v6: int) -> list[Change]:
    history = NameHistory(name, scope, confirm_runs, network_v4, network_v6)
    for sighting in sightings:
        history.follow(sighting)
    return history.changes
