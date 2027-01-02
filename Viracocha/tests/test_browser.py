# The real Chrome in its box, on made-up pages. It has no network, whatever these tests do: that is what the box is. Without Chrome, bubblewrap
# or systemd they are skipped; what they have in common with every other browser is tested in test_page.py.
import asyncio
import io
import pathlib
import shutil
import pytest
from PIL import Image
from Viracocha.ViracochaBox import NoBrowser
from Viracocha.ViracochaBrowser import Browser
from Viracocha.ViracochaConfig import ViracochaConfig
from Viracocha.ViracochaPage import PageCrashed, Session
from Viracocha.ViracochaPipe import BrowserGone
from Viracocha.tests.helpers import Files, html

WWW = "https://www.example.com/"
pytestmark = pytest.mark.skipif(not pathlib.Path(ViracochaConfig().browser).exists() or shutil.which("bwrap") is None or shutil.which("systemd-run") is None, reason="needs Chrome, bubblewrap and systemd")


def look(pages, url=WWW, most=8.0, settle=0.3, says=None, picture=False, account=None, **browser):
    """Opens one page in a browser of its own. Returns the visit, the files that were asked for, and what the page says (an expression) or its picture."""
    async def go():
        async with Browser(ViracochaConfig(), **browser) as one:
            files = Files(pages)
            async with one.page(files, 640, 400, account) as page:
                visit = await page.go(url, most, settle)
                if picture:
                    return visit, files, Image.open(io.BytesIO(await page.picture()))
                return visit, files, await value(page, says) if says else None
    return asyncio.run(go())


async def value(page, expression):
    return (await page.pipe.ask("Runtime.evaluate", page.session, expression=expression))["result"].get("value")


def test_a_page_is_drawn_with_everything_it_asked_for():
    dot = io.BytesIO()
    Image.new("RGB", (10, 10), (0, 0, 255)).save(dot, "PNG")
    pages = {WWW: html("<link rel=stylesheet href=/a.css><body><img src=https://cdn.example.org/b.png style='position:absolute;left:300px;top:200px;width:50px;height:50px'><script src=/c.js></script>"),
             WWW + "a.css": (200, [("Content-Type", "text/css")], "body{background:#ff0000;margin:0}"), "https://cdn.example.org/b.png": (200, [("Content-Type", "image/png")], dot.getvalue()),
             WWW + "c.js": (200, [("Content-Type", "text/javascript")], "document.body.insertAdjacentHTML('beforeend','<div style=\"position:absolute;left:0;top:300px;width:100px;height:100px;background:#0f0\">')")}
    visit, files, picture = look(pages, picture=True)
    assert (visit.url, visit.status, visit.error, visit.finished) == (WWW, 200, None, True) and picture.size == (640, 400)
    assert [picture.getpixel(at)[:3] for at in ((500, 50), (325, 225), (50, 350))] == [(255, 0, 0), (0, 0, 255), (0, 255, 0)]
    assert {(wanted.url, wanted.what, wanted.main) for wanted in files.asked} == {(WWW, "document", True), (WWW + "a.css", "style", False), ("https://cdn.example.org/b.png", "image", False), (WWW + "c.js", "script", False)}


def test_every_way_out_of_a_page_comes_to_us_or_goes_nowhere():
    # a server on this machine that the page tries to reach in every way it knows
    knocks = []

    async def go():
        async def knock(reader, writer):
            knocks.append(1)
            writer.close()
        server = await asyncio.start_server(knock, "127.0.0.1", 0)
        here = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
        script = f"""<h1>x</h1><iframe src=https://frame.example.org/></iframe><script>
            window.said=[]; const say=(what)=>()=>said.push(what);
            fetch('http://{here}/fetch').then(say('IN'),say('fetch'));
            fetch('/post',{{method:'POST',body:'a=1'}}).then(say('IN'),say('post'));
            fetch('https://api.example.com/x',{{headers:{{'X-A':'1'}}}}).then(say('called'),say('no call'));
            navigator.sendBeacon('/beacon','b');
            const ws=new WebSocket('ws://{here}/ws'); ws.onopen=say('IN'); ws.onerror=say('ws');
            new Worker(URL.createObjectURL(new Blob([`fetch('http://{here}/worker')`])));
            navigator.serviceWorker.register('/sw.js').then(say('sw'),say('no sw'));
            const p=new RTCPeerConnection({{iceServers:[{{urls:'stun:{here}'}}]}});p.createDataChannel('x');p.createOffer().then(o=>p.setLocalDescription(o));
            window.open('http://{here}/popup');</script><img src=http://{here}/img><link rel=preconnect href=http://{here}><link rel=prefetch href=http://{here}/prefetch>"""
        ok = [("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Headers", "*")]
        files = Files({WWW: html(script), "https://api.example.com/x": (200, ok, "ok"), WWW + "sw.js": (200, [("Content-Type", "text/javascript")], f"fetch('http://{here}/sw')"),
                       "https://frame.example.org/": html(f"<img src=http://{here}/in-frame>")})
        async with Browser(ViracochaConfig()) as one:
            async with one.page(files, 640, 400) as page:
                visit = await page.go(WWW, 8, 0.7)
                said = await value(page, "said.sort().join()")
        server.close()
        return visit, files, said, here
    visit, files, said, here = asyncio.run(go())
    assert knocks == [] and visit.finished and "IN" not in said.split(",")
    assert {"fetch", "post", "called", "ws", "sw"} <= set(said.split(","))
    asked = {(wanted.method, wanted.url, wanted.what) for wanted in files.asked}
    for way in (("GET", f"http://{here}/fetch", "call"), ("GET", f"http://{here}/img", "image"), ("GET", f"http://{here}/in-frame", "image"), ("GET", f"http://{here}/worker", "call"), ("GET", f"http://{here}/sw", "call"),
                ("POST", WWW + "post", "call"), ("POST", WWW + "beacon", "ping"), ("OPTIONS", "https://api.example.com/x", "call"), ("GET", "https://frame.example.org/", "document")):
        assert way in asked, way
    assert [wanted for wanted in files.asked if "favicon" in wanted.url or "prefetch" in wanted.url] == [] and [wanted.url for wanted in files.asked if wanted.main] == [WWW]


def test_every_redirect_is_a_question_and_cookies_stay_in_the_browser():
    pages = {"http://www.example.com/": (302, [("Location", WWW), ("Set-Cookie", "a=1; Path=/")], ""), WWW: html("<img src=/i>", ("Set-Cookie", "b=2; HttpOnly; Path=/"), ("Set-Cookie", "c=3; Path=/")),
             WWW + "i": (302, [("Location", "https://elsewhere.example.org/i")], "")}
    visit, files, cookies = look(pages, "http://www.example.com/", says="document.cookie")
    assert files.urls == ["http://www.example.com/", WWW, WWW + "i", "https://elsewhere.example.org/i"] and visit.url == WWW and visit.status == 200
    assert cookies == "a=1; c=3" and [one.main for one in files.asked] == [True, True, False, False]
    headers = {name.lower(): value for name, value in files.asked[2].headers.items()}
    assert headers["cookie"] == "a=1; b=2; c=3"


def test_the_next_page_knows_nothing_of_the_one_before_and_an_account_is_put_in():
    async def go():
        async with Browser(ViracochaConfig()) as one:
            said = []
            for account in (None, None, Session(cookies=({"name": "session", "value": "s3cret", "domain": "www.example.com", "path": "/", "secure": True},))):
                async with one.page(Files({WWW: html("<script>const was=document.cookie+localStorage.a;document.cookie='x=1';localStorage.a='kept';document.title=was</script>")}), 640, 400, account) as page:
                    await page.go(WWW, 8, 0.2)
                    said.append(await value(page, "document.title"))
            return said, one.started
    assert asyncio.run(go()) == (["undefined", "undefined", "session=s3cretundefined"], 1) and "s3cret" not in repr(Session(cookies=({"value": "s3cret"},)))


@pytest.mark.parametrize("how, agent, automated, brand", [({}, "Chrome/159", False, "Google Chrome"), ({"as_browser": False}, "Yggdrasil", True, None), ({"own_agent": "research"}, "research", True, None)])
def test_who_the_scripts_of_a_page_see(how, agent, automated, brand):
    _, _, said = look({WWW: html("x")}, says="JSON.stringify([navigator.userAgent, navigator.webdriver===true, (navigator.userAgentData?.brands||[]).map(b=>b.brand).join(), navigator.userAgent.includes('Headless')])", **how)
    assert agent in said and f",{'true' if automated else 'false'}," in said and "true]" not in said and (brand is None or brand in said)


def test_what_isnt_a_page():
    visit, _, _ = look({WWW: (200, [("Content-Type", "application/x-thing"), ("Content-Disposition", "attachment")], "x")})
    assert (visit.status, visit.error) == (None, "it is a download, not a page")
    visit, _, _ = look({})
    assert (visit.status, visit.error, visit.finished) == (None, "not allowed: it isn't in the test", False)
    visit, _, _ = look({WWW: (302, [("Location", "https://elsewhere.example.org/")], "")})
    assert (visit.url, visit.status, visit.error) == ("https://elsewhere.example.org/", None, "not allowed: it isn't in the test")
    assert look({}, "nonsense")[0].error


def test_a_page_that_sends_on_by_itself_is_the_one_it_ends_at():
    visit, files, title = look({WWW: html("<script>location='/next'</script>"), WWW + "next": html("<title>next</title>", status=404)}, says="document.title")
    assert (visit.url, visit.status, visit.finished, title) == (WWW + "next", 404, True, "next") and [one.main for one in files.asked] == [True, True]


def test_waiting_until_a_page_is_done():
    late = html("<script>window.onload=()=>setTimeout(()=>fetch('/late').then(r=>r.text()).then(t=>document.title=t),400)</script>")

    async def slowly(wanted=None):
        await asyncio.sleep(0.6)
        return 200, [], "came"
    visit, _, title = look({WWW: late, WWW + "late": lambda wanted: slowly()}, settle=0.8, says="document.title")
    assert visit.finished and title == "came"

    async def never():
        await asyncio.sleep(60)
    visit, _, _ = look({WWW: html("<img src=/never>"), WWW + "never": lambda wanted: never()}, most=1.0)
    assert (visit.status, visit.finished) == (200, False)


def test_pages_that_get_in_the_way():
    async def go():
        async with Browser(ViracochaConfig(), ) as one:
            found = {}
            for name, body in (("loop", "<body style='background:#00f'><script>setTimeout(()=>{while(1);},200)</script>"), ("dialogs", "<body style='background:#00f'><script>alert(1);confirm(2);prompt(3);onbeforeunload=()=>1</script>"),
                               ("large", "<body style='background:#00f'><!--" + "x" * 3_000_000 + "-->")):
                async with one.page(Files({WWW: html(body)}), 640, 400) as page:
                    visit = await page.go(WWW, 8, 0.4)
                    found[name] = visit.status, Image.open(io.BytesIO(await page.picture())).getpixel((300, 300))[:3]
            async with one.page(Files({WWW: html("x")}), 640, 400) as page:
                with pytest.raises(PageCrashed):
                    await page.go("chrome://crash", 8, 0.4)
            async with one.page(Files({WWW: html("x")}), 640, 400) as page:      # only that page was lost
                assert (await page.go(WWW, 8, 0.2)).status == 200
            return found, one.started
    found, started = asyncio.run(go())
    assert found == dict.fromkeys(("loop", "dialogs", "large"), (200, (0, 0, 255))) and started == 1


def test_a_page_that_takes_all_memory_is_ended_and_the_browser_goes_on():
    hungry = html("<script>const a=[];setInterval(()=>{for(let i=0;i<20;i++){const b=new Uint8Array(3e7);b.fill(1);a.push(b)}},5)</script>")

    async def go():
        async with Browser(ViracochaConfig(browser_memory=700)) as one:
            with pytest.raises(PageCrashed):
                async with one.page(Files({WWW: hungry}), 640, 400) as page:
                    await page.go(WWW, 20, 15)
                    await page.picture()
            async with one.page(Files({WWW: html("x")}), 640, 400) as page:
                return (await page.go(WWW, 8, 0.2)).status, one.started
    assert asyncio.run(go()) == (200, 1)


def test_when_the_browser_ends_the_next_page_gets_a_new_one():
    async def go():
        async with Browser(ViracochaConfig()) as one:
            with pytest.raises(BrowserGone):
                async with one.page(Files({WWW: html("x")}), 640, 400) as page:
                    one._boxed.process.kill()
                    await page.go(WWW, 8, 0.2)
            async with one.page(Files({WWW: html("x")}), 640, 400) as page:
                return (await page.go(WWW, 8, 0.2)).status, one.started
    assert asyncio.run(go()) == (200, 2)


def test_something_that_isnt_a_browser(tmp_path):
    async def go():
        async with Browser(ViracochaConfig(browser="/usr/bin/env")):
            pass
    with pytest.raises(NoBrowser, match="didn't start: .*env"):
        asyncio.run(go())


def test_the_finished_page_and_what_it_wanted_to_send():
    script = """<body><div id=app></div><script>
        document.getElementById('app').innerHTML='<a href="/orders">Orders</a><form action="/login" method="post"><input name="user"></form>';
        const host=document.createElement('my-menu'); document.body.append(host); host.attachShadow({mode:'open'}).innerHTML='<a href="/in-shadow">x</a>';
        history.pushState({},'','/start');
        document.querySelector=()=>null; Object.defineProperty(Element.prototype,'outerHTML',{get:()=>'lies'});
        fetch('/api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user:'me',n:1})}).catch(()=>0);
        const form=new FormData(); form.append('file',new Blob(['abc']),'a.txt'); form.append('name','x'); fetch('/upload',{method:'POST',body:form}).catch(()=>0);
        navigator.sendBeacon('/beacon','seen=1');</script>"""

    async def go():
        async with Browser(ViracochaConfig()) as one:
            files = Files({WWW: html(script)})
            async with one.page(files, 640, 400) as page:
                await page.go(WWW, 8, 0.5)
                await page.picture()
                return await page.html(), {wanted.url: wanted for wanted in files.asked}
    (address, made), asked = asyncio.run(go())
    assert address == WWW + "start" and 'href="/orders"' in made and 'name="user"' in made and "/in-shadow" in made and "lies" not in made.partition("<script>")[0]
    assert (asked[WWW + "api"].data, asked[WWW + "api"].part, asked[WWW + "beacon"].data) == (b'{"user":"me","n":1}', False, b"seen=1")
    assert b'name="name"' in asked[WWW + "upload"].data and asked[WWW].data == b""
