import base64
import hashlib
import pytest
from Bifrost.BifrostHTTP import Page
from Muninn.MuninnFavicon import favicon_of, murmur3
from Muninn.MuninnResults import Favicon

ICON = b"\x89PNG" + bytes(range(100))


@pytest.mark.parametrize("data, value", [(b"", 0), (b"foo", -156908512), (b"hello", 613153351), (b"hello, world", 345750399), (b"The quick brown fox jumps over the lazy dog", 776992547)])
def test_murmurhash_gives_the_known_values(data, value):
    assert murmur3(data) == value


def test_an_icon_as_shodan_counts_it():
    # over the base64 text with a line break after every 76 characters, and one at the end
    text = base64.b64encode(ICON).decode()
    lines = "".join(text[at:at + 76] + "\n" for at in range(0, len(text), 76)).encode()
    assert favicon_of(Page("https://x/f.ico", status=200, body=ICON)) == Favicon("https://x/f.ico", hashlib.sha256(ICON).hexdigest(), murmur3(lines), hashlib.md5(ICON).hexdigest())


@pytest.mark.parametrize("page", [None, Page("x"), Page("x", status=404, body=ICON), Page("x", status=200), Page("x", status=200, body=ICON, cut=True),
                                  Page("x", status=200, body=ICON, headers={"content-type": "Text/HTML; charset=utf-8"}), Page("x", status=200, body=b"\n <!DOCTYPE html><html>")])
def test_what_isnt_an_icon(page):
    assert favicon_of(page) is None


def test_a_drawing_is_an_icon():
    assert favicon_of(Page("x", status=200, body=b"<?xml version='1.0'?><svg xmlns='x'/>", headers={"content-type": "image/svg+xml"})) is not None
