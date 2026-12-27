# A zone's own nameserver for the tests, on this machine: it knows one zone, says so with AA, and sends on who asks about a part it gave away.
import socket
import threading
import time
import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdatatype
import dns.rrset


class Nameserver:
    """records: name -> {type: [values]}; a name above another one exists too. delegated: zone -> its nameservers' names. spoil(name, rate):
    what goes wrong with this question: "silent", "refused", "cut" (short), a number of seconds to be late, or None. rate: the questions of the last second."""

    def __init__(self, zone, records=None, delegated=None, host="127.0.0.1", port=0, spoil=lambda name, rate: None, authoritative=True):
        self.zone, self.records, self.delegated, self.spoil, self.authoritative = zone, records or {}, delegated or {}, spoil, authoritative
        self.existing = {".".join(name.split(".")[at:]) for name in [*self.records, zone] for at in range(name.count(".") + 1)}
        self.asked, self.recursive, self.times = [], [], []
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind((host, port))
        self.socket.settimeout(0.05)
        self.host, self.port = self.socket.getsockname()
        self.over = False
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.over = True
        self.thread.join(2)
        self.socket.close()

    def _serve(self):
        while not self.over:
            try:
                packet, peer = self.socket.recvfrom(4096)
            except TimeoutError:
                continue
            query = dns.message.from_wire(packet)
            name = query.question[0].name.to_text().rstrip(".").lower()
            now = time.monotonic()
            self.times.append(now)
            self.asked.append((name, dns.rdatatype.to_text(query.question[0].rdtype)))
            self.recursive.append(bool(query.flags & dns.flags.RD))
            wrong = self.spoil(name, sum(at > now - 1 for at in self.times[-500:]))
            if wrong == "silent":
                continue
            answer = self.answer(query, name, wrong).to_wire()
            if isinstance(wrong, float):
                threading.Timer(wrong, self.socket.sendto, (answer, peer)).start()
            else:
                self.socket.sendto(answer, peer)

    def answer(self, query, name, wrong=None):
        response, rtype = dns.message.make_response(query), query.question[0].rdtype
        if wrong == "refused":
            response.set_rcode(dns.rcode.REFUSED)
            return response
        away = next((zone for zone in self.delegated if name == zone or name.endswith("." + zone)), None)
        if away is not None:
            response.authority.append(dns.rrset.from_text(away + ".", 60, "IN", "NS", *[each + "." for each in self.delegated[away]]))
            return response
        if self.authoritative:
            response.flags |= dns.flags.AA
        if wrong == "cut":
            response.flags |= dns.flags.TC
            return response
        kind, seen = dns.rdatatype.to_text(rtype), set()
        while name not in seen and "CNAME" in self.records.get(name, {}) and kind != "CNAME":
            seen.add(name)
            target = self.records[name]["CNAME"][0]
            response.answer.append(dns.rrset.from_text(name + ".", 60, "IN", "CNAME", target + "."))
            name = target
        if name in self.existing:
            if values := self.records.get(name, {}).get(kind):
                response.answer.append(dns.rrset.from_text(name + ".", 60, "IN", kind, *values))
        elif name == self.zone or name.endswith("." + self.zone):
            response.set_rcode(dns.rcode.NXDOMAIN)
        if not any(rrset.rdtype == rtype for rrset in response.answer) and (name == self.zone or name.endswith("." + self.zone)):
            response.authority.append(dns.rrset.from_text(self.zone + ".", 60, "IN", "SOA", "ns.invalid. admin.invalid. 1 2 3 4 5"))     # "there is nothing more here"
        return response


class PublicResolver(Nameserver):
    """A resolver, trusted or from the pool, that finds everything in records. It passes the canaries: it knows one.one.one.one."""

    def __init__(self, records, **more):
        super().__init__("test", {"one.one.one.one": {"A": ["1.1.1.1", "1.0.0.1"]}} | records, **more)

    def answer(self, query, name, wrong=None):
        response = super().answer(query, name, wrong)
        response.flags = (response.flags | dns.flags.RA) & ~dns.flags.AA
        while "CNAME" in self.records.get(name, {}):
            name = self.records[name]["CNAME"][0]
        if name not in self.existing and response.rcode() == dns.rcode.NOERROR:         # it is about where the chain ends
            response.set_rcode(dns.rcode.NXDOMAIN)
        return response
