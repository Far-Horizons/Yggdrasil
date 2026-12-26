import asyncio
import json
import os
import pytest
from Viracocha.ViracochaPipe import BrowserGone, Pipe, Refused


def talk(script, chrome):
    """script(pipe): what our side does. chrome(message) -> the bytes the other side answers with, or None to end."""
    async def go():
        its_in, to_it = os.pipe()
        from_it, its_out = os.pipe()
        pipe = Pipe(to_it, from_it)
        await pipe.open()
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        reading, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(its_in, "rb"))

        async def other_side():
            while True:
                try:
                    message = json.loads((await reader.readuntil(b"\0"))[:-1])
                except asyncio.IncompleteReadError:
                    return
                answer = chrome(message)
                if answer is None:
                    os.close(its_out)
                    return
                os.write(its_out, answer)
        other = asyncio.create_task(other_side())
        try:
            return await asyncio.wait_for(script(pipe), 5)
        finally:
            await pipe.close()
            other.cancel()
            await asyncio.gather(other, return_exceptions=True)
            reading.close()
    return asyncio.run(go())


def said(**message):
    return json.dumps(message).encode() + b"\0"


def test_an_answer_goes_to_who_asked_also_when_they_come_the_other_way_round():
    held = []

    def chrome(message):
        held.append(message)
        return b"".join(said(id=one["id"], result={"method": one["method"], "with": one["params"], "in": one.get("sessionId")}) for one in reversed(held)) if len(held) == 2 else b""

    async def script(pipe):
        return await asyncio.gather(pipe.ask("A", x=1), pipe.ask("B", "s1"))
    assert talk(script, chrome) == [{"method": "A", "with": {"x": 1}, "in": None}, {"method": "B", "with": {}, "in": "s1"}]


def test_a_no_is_an_error_with_its_reason():
    async def script(pipe):
        with pytest.raises(Refused, match="Invalid header"):
            await pipe.ask("A")
    talk(script, lambda message: said(id=message["id"], error={"code": -1, "message": "Invalid header"}))


def test_events_go_to_their_own_session():
    async def script(pipe):
        heard = []
        pipe.listen("s1", lambda method, about: heard.append(("s1", method, about)))
        pipe.listen("s2", lambda method, about: heard.append(("s2", method, about)))
        await pipe.ask("A")
        pipe.forget("s2")
        await pipe.ask("A")
        return heard
    events = said(method="E", params={"n": 1}, sessionId="s1") + said(method="E", sessionId="s2") + said(method="E", sessionId="nobody") + said(method="E")
    assert talk(script, lambda message: events + said(id=message["id"], result={})) == [("s1", "E", {"n": 1}), ("s2", "E", {}), ("s1", "E", {"n": 1})]


def test_when_the_browser_ends_everybody_who_waits_hears_it():
    async def script(pipe):
        results = await asyncio.gather(pipe.ask("A"), pipe.ask("B"), return_exceptions=True)
        assert pipe.gone.is_set() and all(isinstance(result, BrowserGone) for result in results)
        with pytest.raises(BrowserGone, match="any more"):
            await pipe.ask("C")
    talk(script, lambda message: None)


def test_an_answer_nobody_waits_for_any_more_is_no_problem():
    late = []

    def chrome(message):
        late.append(message["id"])
        return b"" if len(late) == 1 else said(id=late[0], result={}) + said(id=message["id"], result={"fine": True})

    async def script(pipe):
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await pipe.ask("A")
        return await pipe.ask("B")
    assert talk(script, chrome) == {"fine": True}

