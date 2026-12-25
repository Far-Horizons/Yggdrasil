# Asking the sources: every source side by side, one request at a time each, page after page, through Bifrost. A source that
# doesn't answer is tried again and then left out (decision CO9): it never ends the run, and what it gave before that counts.
from Bifrost.BifrostGate import SERVICE, Gate
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostPage import Page
from Vor.VorConfig import VorConfig
from Vor.VorNames import Names
from Vor.VorResults import DONE, FAILED, PARTIAL, SKIPPED, Previous, SourceReport
from Vor.VorSource import REQUIRED_KEY, Source
from datetime import datetime, timezone
import asyncio
import json

SHOWN_DOMAINS = 5
LONGEST_PLACE = 2_000               # of what a source calls its next page: it goes into an address
MOST_ANSWER = 20 * 1024 * 1024      # the most of one answer that is read: it all has to fit in memory


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Problem(Exception):
    """Why a source didn't give (all of) an answer. for_all: the next domain would get the same."""

    def __init__(self, text: str, for_all: bool = False):
        super().__init__(text)
        self.for_all = for_all


class Asker:
    """names: where the finds go. previous: where the last run stopped per source and domain, and when each was last asked; kept up to
    date after every page, so a run that is cut off knows as well. on_event(text, level) hears what happens; on_answered(n) when a source is
    done with n more domains. stand_in and sleep replace the network and the waiting in tests."""

    def __init__(self, gate: Gate, config: VorConfig, keys: dict[str, str], names: Names, previous: Previous,
                 on_event=lambda text, level=1: None, on_answered=lambda n: None, stand_in=None, sleep=asyncio.sleep, now=utc_now):
        self.gate, self.config, self.keys, self.names, self.now = gate, config, keys, names, now
        self.continue_from, self.last_asked = previous.continue_from, previous.last_asked
        self.on_event, self.on_answered, self.stand_in, self.sleep = on_event, on_answered, stand_in, sleep

    async def ask_all(self, sources: list[Source], reports: list[SourceReport], domains: list[str]) -> None:
        await asyncio.gather(*(self.ask(source, report, domains) for source, report in zip(sources, reports, strict=True)))

    def rate_of(self, source: Source) -> float:
        return min(self.config.source_rate, source.most_per_second or self.config.source_rate)

    async def ask(self, source: Source, report: SourceReport, domains: list[str]) -> None:
        # one source about every domain. The report says "cut off" until the end is reached
        if source.key == REQUIRED_KEY and source.name not in self.keys:
            report.outcome, report.message = SKIPPED, f"it needs a key ({source.name} in {self.config.keys_path})"
            self.on_answered(len(domains))
            return
        # the domains that waited longest go first: with a limit per hour (Cert Spotter: ten), the last ones of a fixed order would never
        # get a turn
        last = self.last_asked.setdefault(source.name, {})
        domains = sorted(domains, key=lambda domain: last.get(domain, ""))
        problems, answers, waiting, left = [], 0, len(domains), []
        client = HttpClient(self.gate, self.config.http_timeout, 1, self.rate_of(source), self.config.resolvers, self.config.dns_timeout, self.stand_in)
        async with client:
            for turn, domain in enumerate(domains, 1):
                try:
                    async for missing in self._pages(client, source, report, domain):
                        answers += 1
                        last[domain] = self.now()
                        if missing:
                            problems.append((domain, missing))
                except Problem as problem:
                    problems.append((domain, str(problem)))
                    if problem.for_all:
                        left = domains[turn:]
                        break
                self.on_answered(1)
                waiting -= 1
        self.on_answered(waiting)       # the ones it won't be asked about any more
        about = len(domains) > 1
        said = [f"{domain}: {text}" if about else text for domain, text in problems]
        if left:
            said.append(f"not asked about {', '.join(left[:SHOWN_DOMAINS])}" + (f" and {len(left) - SHOWN_DOMAINS} more" if len(left) > SHOWN_DOMAINS else "") + ": they go first next time")
        report.message = "; ".join(dict.fromkeys(said))
        report.outcome = DONE if not problems else PARTIAL if answers else FAILED

    async def _pages(self, client: HttpClient, source: Source, report: SourceReport, domain: str):
        # every page about one domain; yields after each one why it isn't everything ("" when it is)
        places = self.continue_from.setdefault(source.name, {}) if source.continues else {}
        place, been = places.get(domain), set()
        for _ in range(self.config.max_pages):
            data, headers = await self._answer(client, source, report, domain, place)
            if data is None:
                yield ""
                return
            try:
                answer = source.read(domain, data, headers, place)
            except (KeyError, TypeError, AttributeError, ValueError) as error:
                raise Problem(f"its answer doesn't look the way it should ({type(error).__name__}: {error}); has it changed?") from None
            if not all(isinstance(where, str) and where.isprintable() and len(where) <= LONGEST_PLACE for where in (answer.onward, answer.place) if where is not None):
                raise Problem("what it says about its next page can't be used; has it changed?")
            new = sum([self.names.add(source.name, hit) for hit in answer.hits])
            self.on_event(f"{source.name}: {len(answer.hits):,} names about {domain}, {new:,} new", 1 if new else 2)
            if answer.place is not None:
                places[domain] = answer.place
            yield answer.missing
            if answer.onward is None:
                return
            been.add(place)
            place = answer.onward
            if place in been:
                raise Problem("it keeps sending the same pages")
        raise Problem(f"stopped after {self.config.max_pages:,} pages (max_pages)")

    async def _answer(self, client: HttpClient, source: Source, report: SourceReport, domain: str, place: str | None):
        # one page's JSON and headers; None instead of the JSON when the source doesn't know the domain. Tries again when that can help
        question = source.question(domain, place, self.keys.get(source.name))
        for attempt in range(1, self.config.tries + 1):
            try:
                if question.asked is None:
                    page = await client.get(question.url, SERVICE, headers=question.headers, most=MOST_ANSWER)
                else:
                    page = await client.post(question.url, question.asked, headers=question.headers, most=MOST_ANSWER)
            finally:
                report.requests = client.requests       # also when the run is stopped while this waits
            if page.status in source.knows_nothing:
                return None, page.headers
            if page.status == 200 and page.cut and page.broken is None:
                raise Problem(f"its answer is larger than {MOST_ANSWER // 1024 ** 2} MB")
            if page.status == 200 and page.broken is None:
                try:
                    return json.loads(page.body), page.headers
                except (ValueError, RecursionError):
                    why = Problem("its answer isn't JSON")
            else:
                why = self._what_is_wrong(page, source)
            wait = self._wait(page, source, attempt)
            if attempt == self.config.tries or wait is None:
                raise why
            self.on_event(f"{source.name}: {why}; trying again in {wait:.0f} s", 1)
            await self.sleep(wait)

    def _what_is_wrong(self, page: Page, source: Source) -> Problem:
        if page.status is None or page.broken is not None:
            return Problem(page.error or f"its answer broke off: {page.broken}")
        if page.status == 429:
            return Problem("its limit is reached", for_all=True)
        if page.status in (401, 403):
            return Problem(f"it refuses the request ({page.status}); is its key right?" if source.name in self.keys else f"it refuses the request ({page.status})", for_all=True)
        return Problem(f"it answers {page.status}")

    def _wait(self, page: Page, source: Source, attempt: int) -> float | None:
        # how long before trying again; None when that won't help. Longer each time, counted in the source's own pace, and
        # never longer than a request may take: a limit per hour is for the next run
        longest = self.config.http_timeout
        if page.refused or page.redirect is not None or (page.status is not None and 400 <= page.status < 500 and page.status not in (408, 429)):
            return None
        asked = page.headers.get("retry-after", "")
        if asked.isdecimal():
            return float(asked) if float(asked) <= longest else None
        return min(2 ** attempt / self.rate_of(source), longest)
