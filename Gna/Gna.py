# Gna gets a page for a module: a kept copy that is recent enough, or a new one through Bifrost, which Fulla then keeps. She decides nothing about
# which page that is, and judges no rules: a copy needs no permission, since it sends nothing (WS3 in HTTPStructure), and everything else passes the gate.
#
#   async with client: gna = Gna.for_run(...); answer = await gna.get(Request(url), max_age=600)
#
# For one request, in this order:
#   1. is this process asking for the same page right now? Then its answer is ours too, whatever it is: it was given after we asked
#   2. is there a copy that is recent enough?
#   3. take the lock for this page, and look once more: another process may have asked while we waited
#   4. send it through Bifrost, and keep what came
# What goes around sending (a server that needs rest, a place among the requests of a run, noticing "too many requests") comes with the question
# (sending), so that a copy never waits for it.
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostPage import Page
from Fulla.FullaCollection import Collection, NotKept
from Fulla.FullaConfig import FullaConfig
from Fulla.FullaCopy import Copy
from Fulla.FullaDelete import Choice, delete, older_than
from Fulla.FullaIndex import TROUBLE, Unusable
from Fulla.FullaList import CopyList
from Fulla.FullaPlace import folder_for, list_path
from Gna.GnaLock import GnaLock
from Gna.GnaRequest import Request, headers_of, key_of
from Gna.GnaReuse import as_copy, as_finished, as_page, as_unsent, fits, of_its_own, still_true
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import asyncio
import dataclasses
import tempfile
import time


Asking = Callable[[], Awaitable[Page]]          # sends the request, once


@dataclass(frozen=True)
class Answer:
    page: Page
    fetched_at: float               # when it was in, in seconds since 1970
    reused: bool                    # it was there already, or somebody else in this run asked for it
    copy: Copy | None               # as it was kept; None: it wasn't


class Gna:
    """client: Bifrost's, open whenever get is used. used: which copies the run used. module: who asks. warn hears it when a copy couldn't be kept."""

    def __init__(self, client: HttpClient, copies: Collection, used: CopyList, module: str, warn: Callable[[str], None], clock=time.time):
        self.client, self.copies, self.used, self.module, self.warn, self.clock = client, copies, used, module, warn, clock
        self.reused = 0                                 # answers for which nothing was sent
        self._locks = GnaLock(copies.folder)
        self._asking: dict[str, asyncio.Task] = {}      # key -> the request that is on its way
        self._temporary: tempfile.TemporaryDirectory | None = None

    @classmethod
    def for_run(cls, module: str, client: HttpClient, gate: Gate, output_path, copies_path, warn: Callable[[str], None]) -> "Gna":
        """For a module's run. The collection is the one that was asked for (copies_path), the target's, or one next to the output; a run
        without any of those keeps its copies for as long as it lasts. Unusable (FullaIndex) when it can't be opened: nothing was sent yet then."""
        folder, temporary = folder_for(copies_path, gate.rules.folder, output_path), None
        if folder is None:
            temporary = tempfile.TemporaryDirectory(prefix="gna-")
            folder = temporary.name
        days = FullaConfig.from_json().expire_days
        copies = Collection(folder)
        try:
            if days is not None:
                delete(copies, Choice(before=older_than(days)))
            gna = cls(client, copies, CopyList(list_path(output_path), {"module": module, "target": gate.rules.target}), module, warn)
        except TROUBLE as error:
            copies.close()
            raise Unusable(f"the copies in {folder} can't be used: {error}") from None
        gna._temporary = temporary
        return gna

    async def get(self, request: Request, max_age: float = 0.0, keep: Callable[[Page], bool] = lambda page: True, sending: Callable[[Asking], Awaitable[Page]] = lambda ask: ask()) -> Answer:
        """max_age: how many seconds before this moment the answer may have come in; 0: only what comes from now on. keep: whether an answer
        is kept whole, or only a note that it was asked. sending: gets what sends the request, calls that when it may leave, and gives back the page. So it knows what came before anybody
        else does. An error in there is the asker's own."""
        since = self.clock() - max_age
        sent = headers_of(request, self.client)
        key = key_of(request, sent)
        if request.testing:         # a test for bugs is always a request of its own
            return await self._ask(request, sent, key, keep, sending)
        while key in self._asking:
            try:
                answer = await asyncio.shield(self._asking[key])        # who gives up doesn't take it away from the others
            except Exception:       # what kept the other one from asking is its own (sending): we ask ourselves
                continue
            if answer.copy is not None and answer.fetched_at >= since and fits(answer.copy, request, sent):
                self.reused += 1
                return self._handed_over(Answer(as_page(answer.copy, answer.page.body, answer.page.certificate, request), answer.fetched_at, True, answer.copy), request)
        # from here to the task nothing waits, so nobody can come in between
        asking = asyncio.create_task(self._look_or_ask(request, sent, key, since, keep, sending))
        self._asking[key] = asking
        asking.add_done_callback(lambda done: self._finished(key, done))
        answer = await asyncio.shield(asking)
        return self._handed_over(dataclasses.replace(answer, page=of_its_own(answer.page)), request)

    def _finished(self, key: str, done: asyncio.Task) -> None:
        self._asking.pop(key, None)
        if not done.cancelled():
            done.exception()        # everybody who asked may be gone

    def _handed_over(self, answer: Answer, request: Request) -> Answer:
        # the cookies of an answer that wasn't sent for: Bifrost only knows about the ones it saw itself
        if answer.reused and request.chain is not None:
            request.chain.keep(request.url, answer.page.cookies)
        if request.page is not None and answer.copy is not None:
            try:
                self.copies.used_by(answer.copy.number, request.page)
            except TROUBLE as error:
                self._trouble(f"which page uses {request.url} couldn't be written down: {error}")
        return answer

    async def _look_or_ask(self, request: Request, sent: dict[str, str], key: str, since: float, keep, sending) -> Answer:
        found = self._look(request, sent, key, since)
        if found is not None:
            return found
        async with self._locks.of(key):
            return self._look(request, sent, key, since) or await self._ask(request, sent, key, keep, sending)

    def _look(self, request: Request, sent: dict[str, str], key: str, since: float) -> Answer | None:
        if request.method != "GET":         # a question about another request (OPTIONS) isn't a page
            return None
        try:
            for copy in self.copies.with_key(key, since):
                if not still_true(copy) or not fits(copy, request, sent):
                    continue
                body = self.copies.read(copy.body) if copy.body is not None else b""
                if body is None:            # deleted meanwhile, or damaged
                    continue
                self.reused += 1
                self.used.add(copy, reused=True)
                return Answer(as_page(copy, body, self.copies.read(copy.certificate), request), copy.fetched_at, True, copy)
        except TROUBLE as error:
            self._trouble(f"the kept copies can't be read ({error}), so everything is asked for again")
        return None

    async def _ask(self, request: Request, sent: dict[str, str], key: str, keep, sending) -> Answer:
        page = await sending(lambda: self._send(request))
        now = self.clock()
        if page.refused:                    # it never left, so there is nothing to keep: Bifrost's record has it
            return Answer(page, now, False, None)
        copy = as_copy(page, request, sent, key, now, page.status is not None and keep(page), self.module)
        return Answer(page, now, False, self._keep(copy, page.body, page.certificate) or copy)

    def _keep(self, copy: Copy, body: bytes, certificate: bytes | None = None) -> Copy | None:
        try:
            kept = self.copies.keep(copy, body, certificate)
            self.used.add(kept, reused=False)
            return kept
        except (NotKept, *TROUBLE) as error:
            # it is used all the same; and the list says that it isn't complete (decision RQ11)
            self.used.without(copy.url)
            self._trouble(f"{error}; this run goes on, and not everything it sees is kept")
            return None

    # --- what a browser has, and no server ever said (Seshat's decision RD8). Kept for who reads, and never handed out ---

    def keep_finished(self, url: str, began: str | None, status: int, html: bytes, cut: bool = False) -> None:
        """A page as its scripts made it. cut: html isn't all of it."""
        self._keep(as_finished(url, began, status, self.clock(), cut, self.module), html)

    def keep_unsent(self, url: str, method: str, headers: dict[str, str], began: str | None, data: bytes, cut: bool = False) -> None:
        """What a page wanted to send to the target, and wasn't let."""
        self._keep(as_unsent(url, method, headers, began, self.clock(), cut, self.module), data)

    def _send(self, request: Request) -> Awaitable[Page]:
        if request.part:
            return self.client.part(request.url, request.method, request.reason, request.headers, request.most)
        return self.client.get(request.url, request.reason, any_certificate=request.any_certificate, headers=request.headers, most=request.most, testing=request.testing, chain=request.chain, icon_of=request.icon_of)

    def _trouble(self, what: str) -> None:
        # once: a full disk would say it for every page
        if self.warn is not None:
            self.warn(what)
            self.warn = None

    async def stop(self) -> None:
        """What is still on its way when a run ends isn't waited for."""
        for asking in list(self._asking.values()):
            asking.cancel()
        await asyncio.gather(*self._asking.values(), return_exceptions=True)

    def close(self, keep_list: bool = True) -> None:
        """keep_list: put the list of copies in place, next to the results. Right before those are written, since they name it."""
        self.used.close(keep_list)
        self._locks.close()
        self.copies.close()
        if self._temporary is not None:
            self._temporary.cleanup()
