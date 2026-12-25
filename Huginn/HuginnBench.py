# The benchmark tool: how fast Huginn can resolve, measured against a stub DNS server on this machine.
# Not part of a run; for development: `python -m Huginn.HuginnBench --help`.
#
# Nothing here leaves the machine: the stub listens on 127.0.0.1, every resolver in a benchmark is pointed at it,
# and point_at_stub() refuses port 53, where a forwarder to the internet may listen.
from dataclasses import dataclass
from Huginn.HuginnConfig import HuginnConfig
from Huginn.HuginnEngine import HuginnEngine
from Huginn.HuginnResolver import HuginnResolver
from Huginn.HuginnStub import HIT_PREFIX, StubServer
import argparse
import asyncio
import os
import platform
import random
import resource
import time
import dns.asyncresolver, dns.exception, dns.resolver

BENCH_PARENT = "bench.example.com"      # every benchmark name is directly under this; example.com is reserved for examples


# --- pointing resolvers at the stub ---

def point_at_stub(resolver: HuginnResolver, port: int) -> None:
    # gives the resolver an engine that only knows the stub, with the timeout from the resolver's config
    # the same rule as the test guard (conftest.py): this machine only, and not port 53, where a forwarder to the internet may listen
    if port == 53:
        raise RuntimeError("a benchmark resolver must only ask the stub on 127.0.0.1, on a port other than 53")
    resolver.engine = HuginnEngine(resolver.gate, ["127.0.0.1"], timeout=resolver.config.resolver_timeout, port=port)


# --- the benchmarks ---

@dataclass
class BenchResult:
    mode: str               # what was measured: "huginn" (the whole resolver) or "dnspython" (the library alone, as a ceiling)
    concurrency: int        # resolver_workers for huginn, tasks for dnspython: how many lookups can be in flight
    delay_ms: float
    loss: float
    names: int
    seconds: float
    queries: int            # what the stub received: the real number of lookups, probes and retries included
    found: int              # names that resolved
    expected: int           # names that should resolve
    failed: int             # names given up on

    @property
    def names_per_second(self) -> float:
        return self.names / self.seconds if self.seconds else 0.0

    @property
    def queries_per_second(self) -> float:
        return self.queries / self.seconds if self.seconds else 0.0


def bench_names(count: int, hit_share: float, seed: int = 0) -> tuple[list[str], set[str]]:
    # count names under BENCH_PARENT; hit_share of them are hits. Returns the names and the ones that should resolve
    rng = random.Random(seed)
    hits = round(count * hit_share)
    names = [f"{HIT_PREFIX}{i}.{BENCH_PARENT}" for i in range(hits)]
    names += [f"n{i}x{rng.getrandbits(32):08x}.{BENCH_PARENT}" for i in range(count - hits)]
    rng.shuffle(names)
    return names, {name for name in names if name.startswith(HIT_PREFIX)}


def bench_huginn(names: list[str], expected: set[str], workers: int, delay: float = 0.0, loss: float = 0.0,
                 retry_cooldown: float | None = None, **settings) -> BenchResult:
    # the whole resolver as a run uses it: probes, queue, workers, retries. The rate is set out of the way, so this
    # measures how fast the code can go; in a real run resolver_rate is the limit. settings are more HuginnConfig
    # settings, e.g. resolver_timeout=0.1
    settings = {"resolver_rate": 10_000_000, **settings}
    config = HuginnConfig(scope=["*.example.com"], silent=True, resolved_path=None, resolver_workers=workers, **settings)
    with StubServer(loss=loss, delay=delay) as stub:
        resolver = HuginnResolver(config)
        if retry_cooldown is not None:
            resolver.retry_cooldown = retry_cooldown    # the wait before a retry; None keeps the real one (RETRY_COOLDOWN)
        point_at_stub(resolver, stub.port)
        start = time.perf_counter()
        result = resolver.resolve_all(names)
        seconds = time.perf_counter() - start
    found = {domain.name for domain in result.resolved}
    failed = {failure.name for failure in result.failed}
    return BenchResult("huginn", workers, delay * 1000, loss, len(names), seconds, stub.counts["received"],
                       len(found & expected), len(expected), len(failed))


def bench_dnspython(names: list[str], expected: set[str], concurrency: int, delay: float = 0.0, loss: float = 0.0,
                    timeout: float = 2.0) -> BenchResult:
    # dnspython's resolver alone, one A lookup per name, no retries: the most the current way of asking can do
    async def run(port: int) -> tuple[set[str], set[str]]:
        resolver = dns.asyncresolver.Resolver(configure=False)
        resolver.nameservers = ["127.0.0.1"]
        resolver.port = port
        resolver.timeout = resolver.lifetime = timeout     # one try per lookup, like the engine
        queue = asyncio.Queue()
        for name in names:
            queue.put_nowait(name)
        found, failed = set(), set()

        async def worker():
            while not queue.empty():
                name = queue.get_nowait()
                try:
                    await resolver.resolve(name, "A")
                    found.add(name)
                except dns.resolver.NXDOMAIN:
                    pass
                except (dns.exception.Timeout, dns.resolver.NoNameservers):
                    failed.add(name)

        await asyncio.gather(*(worker() for _ in range(concurrency)))
        return found, failed

    with StubServer(loss=loss, delay=delay) as stub:
        start = time.perf_counter()
        found, failed = asyncio.run(run(stub.port))
        seconds = time.perf_counter() - start
    return BenchResult("dnspython", concurrency, delay * 1000, loss, len(names), seconds, stub.counts["received"],
                       len(found & expected), len(expected), len(failed))


# --- output ---

def peak_memory_mb() -> float:
    # the most memory this process has used so far (its peak resident size); Linux reports it in KB. Python can't reset it,
    # so it covers everything since the start, not one benchmark row
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def format_table(results: list[BenchResult]) -> str:
    header = f"{'mode':<10} {'in flight':>9} {'delay':>7} {'loss':>5} {'names':>7} {'seconds':>8} {'names/s':>9} {'queries/s':>10} {'found':>9} {'failed':>7}"
    lines = [header, "-" * len(header)]
    for r in results:
        lines.append(f"{r.mode:<10} {r.concurrency:>9} {r.delay_ms:>5.0f}ms {r.loss:>5.0%} {r.names:>7} {r.seconds:>8.2f} "
                     f"{r.names_per_second:>9.0f} {r.queries_per_second:>10.0f} {f'{r.found}/{r.expected}':>9} {r.failed:>7}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m Huginn.HuginnBench", description="Measure how fast Huginn resolves, against a stub DNS server on 127.0.0.1 (no traffic leaves this machine)")
    parser.add_argument("--names", type=int, default=10_000, help="names per benchmark (default 10000)")
    parser.add_argument("--hit-share", type=float, default=0.01, help="share of the names that exist (default 0.01)")
    parser.add_argument("--in-flight", type=int, nargs="+", default=[20, 200, 1000], help="lookups in flight to try: resolver_workers for huginn (default 20 200 1000)")
    parser.add_argument("--delay-ms", type=float, nargs="+", default=[0, 20], help="answer delays to try, in milliseconds (default 0 20)")
    parser.add_argument("--loss", type=float, default=0.0, help="share of the queries the stub drops (default 0)")
    parser.add_argument("--modes", nargs="+", choices=["huginn", "dnspython"], default=["huginn", "dnspython"])
    args = parser.parse_args(argv)

    names, expected = bench_names(args.names, args.hit_share)
    print(f"Python {platform.python_version()}, {os.cpu_count()} CPU cores; {args.names} names, {len(expected)} of them exist", flush=True)
    results = []
    for delay_ms in args.delay_ms:
        for in_flight in args.in_flight:
            for mode in args.modes:
                bench = bench_huginn if mode == "huginn" else bench_dnspython
                results.append(bench(names, expected, in_flight, delay=delay_ms / 1000, loss=args.loss))
                print(format_table(results[-1:]).splitlines()[-1], flush=True)
    print()
    print(format_table(results))
    print(f"peak memory of this benchmark: {peak_memory_mb():,.0f} MB (the whole process, every row; run one --names size at a "
          f"time for a clear number)")


if __name__ == "__main__":
    main()
