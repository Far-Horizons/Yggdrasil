# Building resolved.json files the way Huginn writes them (see Huginn's HuginnIO), for Charon's tests.
# Names are under example.com and addresses are documentation addresses (192.0.2.0/24): nothing here is real.
from Charon.CharonNames import chain_hops
from Charon.CharonResults import Kind
import json


def cname(owner, value):
    return {"owner": owner, "rtype": "CNAME", "value": value}


def a(owner, ip):
    return {"owner": owner, "rtype": "A", "value": ip}


def entry(name, *records, source="input"):
    return {"name": name, "source": source, "records": list(records)}


def dangling(name, target, source="input"):
    return entry(name, cname(name, target), source=source) | {"target": target}


def wildcard(name, ips=(), dangling_targets=(), rejected=0):
    return {"name": name, "ips": list(ips), "dangling_targets": list(dangling_targets), "rejected": rejected}


def huginn_json(**lists):
    # every list Huginn writes, empty unless given
    data = {"generated_at": "2026-12-18T10:00:00Z", "complete": True, "stop_reason": None, "unchecked": 0,
            "resolved": [], "exist_without_ip": [], "dangling": [], "gone": [], "failed": [], "wildcards": [],
            "unknown_parents": [], "unverified": []}
    data.update(lists)
    return data


def write_huginn_json(path, **lists):
    path.write_text(json.dumps(huginn_json(**lists)))
    return path


class FakeDns:
    """Stands in for CharonDNS.chain: no test sends a real DNS query. chains: name -> where its CNAMEs lead ("*.parent" for every name
    below a wildcard). answers: (name, type) or (name, type, resolver) -> "exists" / "failed", for the name itself or for the end of
    its chain; anything else is NXDOMAIN. asked: what was asked, a wildcard's made-up name written as "*.parent"."""

    def __init__(self):
        self.answers, self.chains, self.asked, self.reasons = {}, {}, [], []

    def as_in(self, candidate) -> None:
        # every name still leads where the file says
        self.chains.setdefault(candidate.name, chain_hops(candidate.name, candidate.records) or [candidate.target])
        if candidate.kind == Kind.RESOLVES:
            self.answers.setdefault((candidate.target, "A"), "exists")

    async def chain(self, gate, name, rtype, resolver_ip, timeout, reason):
        star = f"*.{name.partition('.')[2]}"
        name = star if name not in self.chains and star in self.chains else name
        self.asked.append((name, rtype, resolver_ip))
        self.reasons.append(reason)
        hops = self.chains.get(name, [])
        said = [self.answers[key] for one in (name, *hops[-1:]) for key in ((one, rtype, resolver_ip), (one, rtype)) if key in self.answers]
        answer = said[0] if said else "nxdomain"
        return answer, [] if answer == "failed" else hops
