# A stub DNS server on this machine, that behaves in every good and bad way a resolver can: for the tests and the benchmark
# (HuginnBench). Not part of a run, and nothing here leaves the machine: it listens on 127.0.0.1.
#
# The stub answers like a zone where (almost) nothing exists, which is what a real scan looks like. By the first label:
#   - "hit-...": an A record (192.0.2.1), no AAAA;
#   - "fail-...": SERVFAIL;
#   - "refused-...": REFUSED, with the reason "Blocked" (an Extended DNS Error, code 15);
#   - "noauth-...": SERVFAIL, with the reason "No Reachable Authority" (code 22);
#   - "dangle-...": a CNAME to gone.test, which doesn't exist (NXDOMAIN with the chain: a dangling CNAME);
#   - anything directly under a parent named "dwild" (x.dwild.bench.example.com): the same, like a dangling wildcard;
#   - "big-...": over UDP an empty answer with TC (truncated) set, over TCP the A record, like an answer too big for UDP;
#   - "forge-...": first a forged answer (the right ID, another question), then the real NXDOMAIN 50 ms later;
#   - "one.one.one.one": 1.1.1.1 and 1.0.0.1, so the resolver pool's canary checks pass;
#   - everything else: NXDOMAIN.
# It can also drop a share of the UDP queries (loss), answer at most rate_limit of them per second and drop the rest (like
# a resolver that limits how fast one client may ask), and wait before answering (delay), to imitate a real network,
# and behave like a bad public resolver: "hijack" answers 198.51.100.7 for names that don't exist (NXDOMAIN hijacking),
# "wrong_known" gives one.one.one.one a wrong address, and "liar" passes both canaries but lies about some names: an
# address for "lie-..." names (which don't exist) and NXDOMAIN for "hit-..." names (which do). "not_recursive" acts like a
# server that only answers for its own zones: RA off, and an empty NOERROR (a referral) for everything. "refuse_target"
# passes both canaries (one.one.one.one, and a made-up name right under example.com) but refuses everything else with the
# reason "Blocked", like a resolver that filters the target's domain. "strip_chains" answers a dangling CNAME with a plain
# NXDOMAIN, dropping the chain (so the name looks like it doesn't exist), and everything else honestly. "compact" answers
# like a resolver in front of Cloudflare's nameservers (compact denial of existence, RFC 9824): a name that doesn't exist
# gets NOERROR, and only when the query asks for DNSSEC records (DO) an NSEC for that name listing NXNAME; "txt-..." exists
# without an address (its NSEC lists TXT); "dangle-..." is a CNAME to gone.compact.test, denied the same way.
# It listens on UDP and TCP, on the same port number.
import asyncio
import multiprocessing
import random
import socket
import struct
import time
import dns.flags, dns.message, dns.name, dns.rdatatype, dns.rrset

HIT_PREFIX = "hit-"         # the wildcard probes use only letters and digits, so a probe never looks like any of these
HIT_IP = bytes([192, 0, 2, 1])
DANGLING_TARGET = "gone.test"

TYPE_A = 1
TYPE_CNAME = 5
FLAGS_ANSWER = 0x8180       # QR (this is a response), RD (copied from the query), RA; rcode 0 (NOERROR)
FLAG_TC = 0x0200
FLAG_RA = 0x0080
RCODE_SERVFAIL = 2
RCODE_NXDOMAIN = 3
RCODE_REFUSED = 5
EDE_BLOCKED = 15
EDE_NO_REACHABLE_AUTHORITY = 22
FORGE_GAP = 0.05            # how long after the forged answer the real one follows
KNOWN_NAME_IPS = [bytes([1, 1, 1, 1]), bytes([1, 0, 0, 1])]     # one.one.one.one
HIJACK_IP = bytes([198, 51, 100, 7])
WRONG_KNOWN_IP = bytes([203, 0, 113, 9])
LIAR_IP = bytes([198, 51, 100, 66])


def _name_bytes(name: str) -> bytes:
    return b"".join(bytes([len(label)]) + label.encode() for label in name.split(".")) + b"\x00"


def _split_query(query: bytes) -> tuple[int, int, bytes, bytes, int] | None:
    # (ID, flags, first label, the question as bytes, the type asked), or None for junk
    if len(query) < 12:
        return None
    query_id, flags = struct.unpack("!HH", query[:4])
    position = 12
    labels = []
    while position < len(query) and query[position] != 0:        # the name: length-prefixed labels, ended by a 0 byte
        length = query[position]
        labels.append(query[position + 1:position + 1 + length])
        position += 1 + length
    question_end = position + 5     # the 0 byte, then 2 bytes type and 2 bytes class
    if question_end > len(query) or not labels:
        return None
    query_type = struct.unpack("!H", query[position + 1:position + 3])[0]
    return query_id, flags, labels[0], query[12:question_end], query_type


def _second_label(question: bytes) -> bytes:
    # the label after the first one (b"" if there is none): the question starts with the name's length-prefixed labels
    first_length = question[0]
    position = 1 + first_length
    return question[position + 1:position + 1 + question[position]]


def build_response(query: bytes, over_tcp: bool = False, behaviour: str = "honest") -> bytes | None:
    # the answer to one query, built by hand: header + the question copied back (+ records). None for junk
    split = _split_query(query)
    if split is None:
        return None
    query_id, flags, first_label, question, query_type = split
    response_flags = FLAGS_ANSWER | (flags & 0x0100)

    def header(rcode=0, answers=0, extra_flags=0, additional=0):
        return struct.pack("!HHHHHH", query_id, response_flags | extra_flags | rcode, 1, answers, 0, additional)

    def error_with_reason(rcode, ede_code):
        # an OPT record (EDNS) holding one option: an Extended DNS Error (option 15) with its info code and no text
        option = struct.pack("!HHH", 15, 2, ede_code)
        opt = b"\x00" + struct.pack("!HHIH", 41, 1232, 0, len(option)) + option
        return header(rcode=rcode, additional=1) + question + opt

    if behaviour == "not_recursive":
        return struct.pack("!HHHHHH", query_id, (response_flags & ~FLAG_RA), 1, 0, 0, 0) + question

    def a_record(ip=HIT_IP):
        # 0xC00C: a pointer to the name at byte 12 (in the question), so the name isn't written twice
        return b"\xc0\x0c" + struct.pack("!HHIH", TYPE_A, 1, 60, len(ip)) + ip

    if question[:-4] == _name_bytes("one.one.one.one"):
        if query_type != TYPE_A:
            return header() + question
        ips = [WRONG_KNOWN_IP] if behaviour == "wrong_known" else KNOWN_NAME_IPS
        return header(answers=len(ips)) + question + b"".join(a_record(ip) for ip in ips)

    if behaviour == "refuse_target" and question[:-4] != bytes([len(first_label)]) + first_label + _name_bytes("example.com"):
        return error_with_reason(RCODE_REFUSED, EDE_BLOCKED)
    if behaviour == "liar" and first_label.startswith(b"lie-"):
        return header(answers=1) + question + a_record(LIAR_IP) if query_type == TYPE_A else header() + question
    if behaviour == "liar" and first_label.startswith(HIT_PREFIX.encode()):
        return header(rcode=RCODE_NXDOMAIN) + question
    if first_label.startswith(HIT_PREFIX.encode()):
        if query_type == TYPE_A:
            return header(answers=1) + question + a_record()
        return header() + question      # exists, but no such record
    if first_label.startswith(b"fail-"):
        return header(rcode=RCODE_SERVFAIL) + question
    if first_label.startswith(b"refused-"):
        return error_with_reason(RCODE_REFUSED, EDE_BLOCKED)
    if first_label.startswith(b"noauth-"):
        return error_with_reason(RCODE_SERVFAIL, EDE_NO_REACHABLE_AUTHORITY)
    if first_label.startswith(b"dangle-") or _second_label(question) == b"dwild":
        if behaviour == "strip_chains":
            return header(rcode=RCODE_NXDOMAIN) + question     # the chain left out: "doesn't exist"
        target = _name_bytes(DANGLING_TARGET)
        cname = b"\xc0\x0c" + struct.pack("!HHIH", TYPE_CNAME, 1, 60, len(target)) + target
        return header(rcode=RCODE_NXDOMAIN, answers=1) + question + cname
    if first_label.startswith(b"big-"):
        if not over_tcp:
            return header(extra_flags=FLAG_TC) + question       # "doesn't fit, ask again over TCP"
        return header(answers=1) + question + a_record()
    if behaviour == "hijack":
        # what an NXDOMAIN-hijacking resolver does: an address (often an ad or search page) instead of "doesn't exist"
        return header(answers=1) + question + a_record(HIJACK_IP) if query_type == TYPE_A else header() + question
    return header(rcode=RCODE_NXDOMAIN) + question


def build_compact_response(query: bytes) -> bytes | None:
    # built with dnspython: this behaviour is for tests, not for speed
    try:
        message = dns.message.from_wire(query)
    except dns.exception.DNSException:
        return None
    question = message.question[0]
    name, rtype = question.name, question.rdtype
    response = dns.message.make_response(message, recursion_available=True)
    wants_proof = bool(message.ednsflags & dns.flags.DO)
    first = name.labels[0]

    def nsec(owner, *types):
        if wants_proof:
            response.authority.append(dns.rrset.from_text(owner, 60, "IN", "NSEC", f"\\000.{owner.to_text()} {' '.join(types)}"))

    if name.to_text() == "one.one.one.one.":
        if rtype == dns.rdatatype.A:
            response.answer.append(dns.rrset.from_text(name, 60, "IN", "A", "1.1.1.1", "1.0.0.1"))
    elif first.startswith(HIT_PREFIX.encode()):
        if rtype == dns.rdatatype.A:
            response.answer.append(dns.rrset.from_text(name, 60, "IN", "A", "192.0.2.1"))
        else:
            nsec(name, "A", "RRSIG", "NSEC")                    # exists, just not with this type
    elif first.startswith(b"txt-"):
        nsec(name, "TXT", "RRSIG", "NSEC")                      # exists without an address
    elif first.startswith(b"dangle-"):
        target = dns.name.from_text("gone.compact.test")
        response.answer.append(dns.rrset.from_text(name, 60, "IN", "CNAME", target.to_text()))
        nsec(target, "RRSIG", "NSEC", "NXNAME")                 # the end of the chain doesn't exist
    else:
        nsec(name, "RRSIG", "NSEC", "NXNAME")                   # doesn't exist, said the compact way
    return response.to_wire()


def build_forgery(query: bytes) -> bytes | None:
    # for a "forge-" name: a response with the query's ID but a different question, as an attacker guessing the ID would send.
    # It claims other.example.com has an IP: an engine that only checked the ID would accept it
    split = _split_query(query)
    if split is None or not split[2].startswith(b"forge-"):
        return None
    query_id, flags, _, question, query_type = split
    other = _name_bytes("other.example.com") + question[-4:]
    answer = b"\xc0\x0c" + struct.pack("!HHIH", TYPE_A, 1, 60, len(HIT_IP)) + HIT_IP
    return struct.pack("!HHHHHH", query_id, FLAGS_ANSWER | (flags & 0x0100), 1, 1, 0, 0) + other + answer


class _StubProtocol(asyncio.DatagramProtocol):
    def __init__(self, loss: float, delay: float, seed: int, behaviour: str = "honest", rate_limit: float | None = None):
        self.behaviour = behaviour
        self.loss = loss
        self.rate_limit = rate_limit
        self.window_start, self.in_window = 0.0, 0      # the current one-second window and how many queries came in it
        self.delay = delay
        self.random = random.Random(seed)
        self.counts = {"received": 0, "answered": 0, "dropped": 0, "tcp": 0}
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.counts["received"] += 1
        response = build_compact_response(data) if self.behaviour == "compact" else build_response(data, behaviour=self.behaviour)
        if response is None or self.random.random() < self.loss or self._over_the_limit():
            self.counts["dropped"] += 1
            return
        self.counts["answered"] += 1
        forgery = build_forgery(data)
        delay = self.delay
        if forgery is not None:
            self.transport.sendto(forgery, addr)
            delay += FORGE_GAP
        if delay > 0:
            asyncio.get_running_loop().call_later(delay, self.transport.sendto, response, addr)
        else:
            self.transport.sendto(response, addr)

    def _over_the_limit(self) -> bool:
        # with a rate_limit: more queries than that in the current one-second window are dropped
        if self.rate_limit is None:
            return False
        now = time.monotonic()
        if now - self.window_start >= 1.0:
            self.window_start, self.in_window = now, 0
        self.in_window += 1
        return self.in_window > self.rate_limit

    async def handle_tcp(self, reader, writer):
        # over TCP every message is preceded by its length in 2 bytes
        try:
            length = struct.unpack("!H", await reader.readexactly(2))[0]
            query = await reader.readexactly(length)
            self.counts["tcp"] += 1
            response = build_compact_response(query) if self.behaviour == "compact" else build_response(query, over_tcp=True, behaviour=self.behaviour)
            if response is not None:
                writer.write(struct.pack("!H", len(response)) + response)
                await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()


def _serve(ready, stop, counts_out, loss: float, delay: float, seed: int, host: str, wanted_port: int, behaviour: str,
           rate_limit: float | None = None) -> None:
    # runs in its own process, so the stub never competes with the code being measured for the same CPU core
    async def main():
        loop = asyncio.get_running_loop()
        # a free port for UDP (or the one asked for), then TCP on the same port number (UDP and TCP ports are separate)
        for _ in range(20):
            transport, protocol = await loop.create_datagram_endpoint(lambda: _StubProtocol(loss, delay, seed, behaviour, rate_limit), local_addr=(host, wanted_port))
            port = transport.get_extra_info("sockname")[1]
            try:
                tcp_server = await asyncio.start_server(protocol.handle_tcp, host, port)
                break
            except OSError:
                transport.close()
        # a bigger receive buffer (8 MB), so a burst of queries isn't dropped by the operating system before the stub reads it
        transport.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
        ready.put(port)
        while not stop.is_set():
            await asyncio.sleep(0.05)
        await asyncio.sleep(delay + FORGE_GAP)      # let delayed answers go out
        counts_out.put(protocol.counts)
        transport.close()
        tcp_server.close()
    asyncio.run(main())


class StubServer:
    """A DNS server on 127.0.0.1 in its own process. Use it with `with StubServer() as stub:`; stub.port is where it listens,
    and after the with-block stub.counts says how many UDP queries it received, answered and dropped, and how many came over TCP."""

    def __init__(self, loss: float = 0.0, delay: float = 0.0, seed: int = 0, host: str = "127.0.0.1", port: int = 0,
                 behaviour: str = "honest", rate_limit: float | None = None):
        # host: any 127.x.x.x address (all of them are this machine); port 0 means a free one, chosen by the system.
        # behaviour: "honest", or a bad public resolver: "hijack" or "wrong_known" (see the top of this file)
        self.loss, self.delay, self.seed, self.behaviour = loss, delay, seed, behaviour
        self.rate_limit = rate_limit    # answer at most this many UDP queries per second, drop the rest (None: no limit)
        self.host, self.port = host, port
        self.counts = None

    def __enter__(self) -> "StubServer":
        context = multiprocessing.get_context("spawn")     # a fresh Python process, no state copied from this one
        self._ready, self._counts, self._stop = context.Queue(), context.Queue(), context.Event()
        self._process = context.Process(target=_serve, args=(self._ready, self._stop, self._counts, self.loss, self.delay, self.seed, self.host, self.port, self.behaviour,
                                                                    self.rate_limit), daemon=True)
        self._process.start()
        self.port = self._ready.get(timeout=30)
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self.counts = self._counts.get(timeout=30)
        self._process.join(timeout=30)
        # close the queues here, instead of leaving them to the garbage collector (which made multiprocessing warn now and then)
        for queue in (self._ready, self._counts):
            queue.close()
            queue.join_thread()
