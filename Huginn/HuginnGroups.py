# How fast a target's own nameservers are asked, and whether that still goes well (decisions NG3 and NG5). Two domains with the same
# nameservers, or some of the same, are one group: it is the servers that can have too much, not the domains.
#
# A group starts slowly and goes up a step every few seconds. What the first questions show is what is usual there: how long an answer takes, and
# how many don't come anyway. From then on anything that is clearly worse halves the speed: no answer, "refused", an answer cut short (how a
# nameserver says that it is too much), or one that takes much longer. For a while after that it stays below the speed that was too much. A server that keeps failing is left alone, and when that goes for all of
# them the group goes back to the resolvers, no faster than it started.
#
# Every group also has a queue of its own (Lanes): with one queue for all, the workers would end up waiting for the slowest nameservers
# while there is plenty to ask elsewhere.
from Huginn.HuginnEngine import EngineResult, Outcome
from Huginn.HuginnPacer import Pacer
from Huginn.HuginnZones import Zone, Zones
from collections.abc import Callable, Iterable
import asyncio
import statistics
import time

FIRST_LOOK = 50             # answers (or none) that show what is usual
NO_LIMIT = 10**9            # decisions by time only


class Group:
    def __init__(self, max_rate: float, start_rate: float, loss_share: float = 0.05, slow_factor: float = 2.0, slow_seconds: float = 0.05,
                 silent_in_a_row: int = 20, silent_seconds: float = 30.0, forget_seconds: float = 300.0, speed_up_step: float = 0.10, window_seconds: float = 10.0,
                 timeout: float = 2.0, report: Callable[[str], None] = lambda message: None, context=None, clock=time.monotonic, sleep=asyncio.sleep):
        self.zones: dict[str, list[str]] = {}       # a zone -> the addresses that have it
        self.addresses: list[str] = []              # of all of them, the ones that still take part
        self.loss_share, self.slow_factor, self.slow_seconds, self.report, self.clock = loss_share, slow_factor, slow_seconds, report, clock
        self.silent_in_a_row, self.silent_seconds = silent_in_a_row, silent_seconds
        # stall_share 0: at one question per second there is nothing slower to try, so any trouble there is the end of it
        self.pacer = Pacer(max_rate, 1, report=lambda message: report(f"nameservers of {self.name}: {message}"), context=context, clock=clock, sleep=sleep,
                           on_stall=lambda message: self._give_up("too much goes wrong, however slowly they are asked"),
                           window_size=NO_LIMIT, window_seconds=window_seconds, speed_up_step=speed_up_step, stall_share=0.0, settle_seconds=timeout, start_rate=start_rate,
                           trouble="were unanswered, refused, cut short or slow")
        self.start_rate, self.max_rate, self.forget_seconds = self.pacer.rate, max_rate, forget_seconds
        self.trouble_at = 0.0                       # when it last had to slow down
        self.directly = True
        self.why = ""                               # why not any more
        self.asked = self.unanswered = 0
        self.next = 0
        self.failing: dict[str, tuple[int, float]] = {}     # an address -> how many in a row it failed, and since when
        self._look_again()

    def join(self, zone: str, addresses: Iterable[str]) -> None:
        self.zones[zone] = list(addresses)
        for address in addresses:
            if address not in self.failing:
                self.addresses.append(address)
                self.failing[address] = (0, 0.0)

    @property
    def name(self) -> str:
        zones = list(self.zones)
        return " and ".join(zones[:2]) + (f" and {len(zones) - 2} more" if len(zones) > 2 else "")

    async def turn(self) -> int:
        return await self.pacer.wait_turn()

    def servers(self, zone: str) -> list[str]:
        """Who can be asked about this zone directly. None: then the resolvers are."""
        return [address for address in self.zones[zone] if address in self.addresses] if self.directly else []

    def server(self, zone: str, attempt: int = 0) -> str:
        # by turns, and a retry goes to another one than the question before it
        self.next += 1
        servers = self.servers(zone)
        return servers[(self.next + attempt) % len(servers)]

    def record(self, result: EngineResult, turn: int, judge: bool = True) -> None:
        """What came of a direct question. judge False: it says something about the name, not about how fast is asked (a retry)."""
        if result.outcome == Outcome.REFUSED:       # never sent
            return
        answered = self._answered(result)
        self.asked += 1
        self.unanswered += not answered
        self._does_it_work(result.server, answered)
        judge = judge and result.server in self.addresses       # of one that is left alone, a last few can still come in
        if self.directly and judge and self.usual is None:
            self._look(result)
        if not self.directly or not judge:
            return
        before = self.pacer.rate
        self.pacer.record(answered and not (result.cut and not self.cut_is_usual) and not self._slow(result), turn)
        if not self.directly:       # that was the last straw
            return
        if self.pacer.rate < before:
            # this was too fast, so for a while it goes no faster than one step below it. Without this it would run into the same
            # limit every minute, and lose a window full of questions each time
            self.trouble_at = self.clock()
            self._at_most(max(self.start_rate, before - self.pacer.speed_up_step * self.max_rate))
        elif self.pacer.max_rate < self.max_rate and self.clock() - self.trouble_at >= self.forget_seconds:
            self._at_most(self.max_rate)

    def _at_most(self, rate: float) -> None:
        # below the speed it started at, anything short of trouble makes it go faster again
        self.pacer.max_rate, self.pacer.low_rate_share = rate, self.start_rate / rate

    @staticmethod
    def _answered(result: EngineResult) -> bool:
        return result.outcome in (Outcome.NOERROR, Outcome.NXDOMAIN, Outcome.REFERRAL)

    # --- what is usual ---

    def _look_again(self) -> None:
        # until is known what is usual nothing slows it down, and only a window without a single failure speeds it up
        self.first: list[EngineResult] = []         # the first answers, until they show it
        self.first_at = self.clock()
        self.usual: float | None = None             # seconds an answer takes
        self.cut_is_usual = False                   # every answer is long there (signed zones): then it says nothing about the speed
        self.pacer.slow_down_share, self.pacer.speed_up_share = 1.1, 0.0
        self.pacer.max_rate, self.pacer.low_rate_share = self.max_rate, 0.0

    def _look(self, result: EngineResult) -> None:
        self.first.append(result)
        if len(self.first) < FIRST_LOOK:
            return
        first, self.first = self.first, []
        cut_is_usual = sum(each.cut for each in first) >= FIRST_LOOK / 2
        # what goes wrong at this low speed doesn't come from going fast, so it is no reason to slow down
        floor = sum(not self._answered(each) or (each.cut and not cut_is_usual) for each in first) / FIRST_LOOK
        if floor >= 0.5:
            # nothing to compare with. A moment without wifi passes, so it looks once more
            if self.clock() - self.first_at >= self.silent_seconds:
                self._give_up("most questions go wrong, also slowly")
            return
        self.usual, self.cut_is_usual = statistics.median(each.seconds for each in first if each.seconds is not None), cut_is_usual
        self.pacer.slow_down_share, self.pacer.speed_up_share = floor + self.loss_share, floor + self.loss_share / 2
        self.pacer.window = []      # only from here on is known what is bad
        self._at_most(self.max_rate)

    def _slow(self, result: EngineResult) -> bool:
        return self.usual is not None and result.seconds is not None and result.seconds >= max(self.slow_factor * self.usual, self.usual + self.slow_seconds)

    # --- one that is gone, and all of them ---

    def _does_it_work(self, server: str, answered: bool) -> None:
        # one that keeps failing while the others do fine would keep the speed down for all of them
        if server not in self.addresses:
            return
        if answered:
            self.failing[server] = (0, 0.0)
            return
        count, since = self.failing[server]
        count, since = count + 1, since if count else self.clock()
        self.failing[server] = (count, since)
        if count < self.silent_in_a_row or self.clock() - since < self.silent_seconds:
            return
        if len(self.addresses) == 1:
            self._give_up("they don't give an answer any more")
            return
        self.addresses.remove(server)
        self.report(f"nameservers of {self.name}: {server} doesn't give an answer any more, and is left alone")
        self._look_again()      # its failures were part of what was usual, and of why it had to go slowly

    def _give_up(self, why: str) -> None:
        if not self.directly:
            return
        self.directly, self.why = False, why
        self.pacer.hold(self.start_rate)
        self.report(f"nameservers of {self.name}: {why}. From here on through the resolvers, at most {self.start_rate:g} per second")


class Groups:
    """The groups of a run. settings: what every Group gets."""

    def __init__(self, zones: Zones, **settings):
        self.zones, self.settings = zones, settings
        self.groups: list[Group] = []
        self.by_zone: dict[str, Group] = {}
        self.by_address: dict[str, Group] = {}

    def of(self, name: str) -> Group | None:
        """The group whose nameservers have this name; None: it goes through the resolvers, as fast as those allow."""
        zone = self.zones.zone_of(name)
        if zone is None or not zone.addresses:
            return None
        return self.by_zone.get(zone.name) or self._place(zone)

    def _place(self, zone: Zone) -> Group:
        # with a nameserver that is in a group already it joins that one, since every address has one speed. (Its other addresses can be in
        # yet another group; those are then not asked about this zone)
        group = next((self.by_address[address] for address in zone.addresses if address in self.by_address), None)
        if group is None:
            group = Group(**self.settings)
            self.groups.append(group)
        group.join(zone.name, [address for address in zone.addresses if self.by_address.setdefault(address, group) is group])
        self.by_zone[zone.name] = group
        return group

    def at(self, address: str) -> Group | None:
        return self.by_address.get(address)


class Lane:
    """One queue of a phase, as the workers see it: they take from their own, and what they put back goes where it belongs."""

    def __init__(self, lanes: "Lanes"):
        self.lanes, self.waiting = lanes, asyncio.Queue()
        self.get, self.qsize = self.waiting.get, self.waiting.qsize
        self.put_nowait, self.task_done = lanes.put_nowait, lanes.task_done


class Lanes:
    """The queues of one phase: one per group, and one (None) for everything that goes through the resolvers."""

    def __init__(self, groups: Groups | None = None):
        self.groups = groups
        self.lanes: dict[Group | None, Lane] = {}
        self.on_new: Callable[[Lane, Group | None], None] | None = None     # starts the workers of a lane; a group can show itself halfway
        self.unfinished = 0
        self.all_done = asyncio.Event()
        self.all_done.set()

    def group_of(self, name: str) -> Group | None:
        return self.groups.of(name) if self.groups is not None else None

    def lane(self, group: Group | None) -> Lane:
        if (lane := self.lanes.get(group)) is None:
            lane = self.lanes[group] = Lane(self)
            if self.on_new is not None:
                self.on_new(lane, group)
        return lane

    def start(self, on_new: Callable[[Lane, Group | None], None]) -> None:
        self.on_new = on_new
        for group, lane in self.lanes.items():
            on_new(lane, group)

    def put_nowait(self, item) -> None:
        # item: anything with a name
        self.unfinished += 1
        self.all_done.clear()
        self.lane(self.group_of(item.name)).waiting.put_nowait(item)

    def task_done(self) -> None:
        self.unfinished -= 1
        if not self.unfinished:
            self.all_done.set()

    async def join(self) -> None:
        await self.all_done.wait()

    async def split(self, names: Iterable[str]) -> dict[Group | None, Iterable[str]]:
        """The names per group, each in the order they came in."""
        if self.groups is None:
            return {None: names}
        split: dict[Group | None, list[str]] = {}
        for at, name in enumerate(names):
            split.setdefault(self.group_of(name), []).append(name)
            if at % 10_000 == 9_999:
                await asyncio.sleep(0)      # a million names take a second: the answers that come in meanwhile are handled too
        return split
