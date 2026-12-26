# Talking to Chrome over its control pipe: the DevTools protocol, one JSON message at a time with a zero byte after it. A command gets an
# answer with the same number; everything else that comes is an event. A session is a page, a frame or a worker of its own.
from collections.abc import Callable
import asyncio
import json
import os

LARGEST = 256 * 1024 * 1024         # of one message: a picture comes as one


class BrowserGone(Exception):
    """The browser ended: it crashed, or a page took all its memory."""


class Refused(Exception):
    """Chrome didn't do what it was asked, with its reason."""


class Pipe:
    def __init__(self, to_it: int, from_it: int):
        self._to_it, self._from_it = to_it, from_it
        self._number = 0
        self._waiting: dict[int, asyncio.Future] = {}
        self._listeners: dict[str | None, Callable[[str, dict], None]] = {}     # session -> who hears its events
        self.gone = asyncio.Event()

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        self._reader = asyncio.StreamReader(limit=LARGEST)
        self._reading, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(self._reader), os.fdopen(self._from_it, "rb"))
        self._writing, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, os.fdopen(self._to_it, "wb"))
        self._writer = asyncio.StreamWriter(self._writing, protocol, None, loop)
        self._listening = asyncio.create_task(self._listen())

    def listen(self, session: str | None, listener: Callable[[str, dict], None]) -> None:
        self._listeners[session] = listener

    def forget(self, session: str | None) -> None:
        self._listeners.pop(session, None)

    async def ask(self, method: str, session: str | None = None, **parameters) -> dict:
        """One command, and its answer."""
        if self.gone.is_set():
            raise BrowserGone("the browser isn't there any more")
        self._number += 1
        number = self._number
        self._waiting[number] = answer = asyncio.get_running_loop().create_future()
        self._writer.write(json.dumps({"id": number, "method": method, "params": parameters} | ({"sessionId": session} if session is not None else {})).encode() + b"\0")
        try:
            await self._writer.drain()      # a file of megabytes takes a moment
            return await answer
        except (ConnectionError, OSError):
            raise BrowserGone("the browser ended") from None
        finally:
            self._waiting.pop(number, None)

    async def _listen(self) -> None:
        try:
            while True:
                message = json.loads((await self._reader.readuntil(b"\0"))[:-1])
                if "id" in message:
                    answer = self._waiting.get(message["id"])
                    if answer is None or answer.done():
                        continue        # nobody waits for it any more
                    if "error" in message:
                        answer.set_exception(Refused(message["error"].get("message", "no reason")))
                    else:
                        answer.set_result(message.get("result", {}))
                elif (listener := self._listeners.get(message.get("sessionId"))) is not None:
                    listener(message["method"], message.get("params", {}))
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError, ValueError):
            pass
        finally:
            self.gone.set()
            for answer in self._waiting.values():
                if not answer.done():
                    answer.set_exception(BrowserGone("the browser ended"))

    async def close(self) -> None:
        self._listening.cancel()
        await asyncio.gather(self._listening, return_exceptions=True)
        for end in (self._reading, self._writing):
            if not end.is_closing():        # one that broke closed itself
                end.abort() if end is self._writing else end.close()
