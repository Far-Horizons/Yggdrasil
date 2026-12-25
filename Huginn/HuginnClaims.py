# What the trusted resolvers think of what the pool said. Anybody can run a public resolver, and some answer with names that don't
# exist or hide ones that do. So the trusted ones are asked about what the pool claims, and here is written down how that
# came out: who lied, whose claims nobody could confirm, and what is left of a claim when everybody behind it was dropped.
from Huginn.HuginnResolverPool import ResolverPool
from Huginn.HuginnResults import Lie, ResolverResult
from collections import Counter
from collections.abc import Callable


class Claims:
    """event(kind, message, level): told to whoever watches the run. pool: None when nobody of it is left to hear about it."""

    def __init__(self, event: Callable[..., None]):
        self.event = event
        self.start_over()

    def start_over(self) -> None:
        self.confirmations: Counter = Counter()             # the pool's claims the trusted resolvers judged: agreed, contradicted, unanswered
        self.wildcard_checks: Counter = Counter()           # the same for pool NXDOMAINs right under a known wildcard
        self.lies: list[Lie] = []                           # every contradicted claim of this run, for the result (decision P1)
        self.unconfirmed_claims: dict[str, set[str]] = {}   # unverified names nobody could confirm -> the pool resolvers behind them
        self.discarded = 0                                  # of those, the names every claimant of was dropped for what it claimed (decision D2)

    def judge(self, name: str, said_to_exist: bool, claimed_by: set[str], exists: bool, pool: ResolverPool | None, wildcard_check: bool = False) -> None:
        # the trusted resolvers' answer on a name the pool made a claim about. A contradiction on whether it exists means the
        # pool resolvers behind the claim lied; different records are no lie (CDNs answer differently per resolver)
        counts = self.wildcard_checks if wildcard_check else self.confirmations
        if exists == said_to_exist:
            counts["agreed"] += 1
            return
        counts["contradicted"] += 1
        claim = "exists" if said_to_exist else "doesn't exist"
        if pool is not None:
            for server in claimed_by:
                pool.lied(server)
                self.lies.append(Lie(server=server, name=name, claim=claim))
                self.event("lie", f"lie: {server} said {name} {claim}; the trusted resolvers say otherwise: dropped")
        if not claimed_by:
            self.event("lie", f"contradicted: the pool said {name} {claim}, the trusted resolvers say otherwise "
                              f"(the answer came from a trusted resolver: nobody to drop)", level=2)

    def nobody_answered(self, name: str, said_to_exist: bool, claimed_by: set[str], pool: ResolverPool | None, wildcard_check: bool = False) -> None:
        if said_to_exist and pool is not None:
            # the pool said it exists, nobody could confirm it: each resolver behind the claim counts one (decision P2 B)
            for server in claimed_by:
                pool.unconfirmed(server)
            self.unconfirmed_claims[name] = set(claimed_by)
        (self.wildcard_checks if wildcard_check else self.confirmations)["unanswered"] += 1

    def discard_discredited(self, results: ResolverResult, pool: ResolverPool | None) -> None:
        # decision D2: an unverified name whose every claimant was dropped for lying or as unconfirmable is discarded, like a
        # refuted lie; a name with even one claimant still trusted stays unverified. Counted for the report
        if pool is None:
            return
        kept = []
        for domain in results.unverified:
            claimants = self.unconfirmed_claims.get(domain.name)
            if claimants and all(pool.discredited(server) for server in claimants):
                self.discarded += 1
            else:
                kept.append(domain)
        results.unverified = kept
