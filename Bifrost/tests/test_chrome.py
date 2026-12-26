import pytest
from Bifrost.BifrostChrome import BRANDS, PAGE, USER_AGENT, VERSION, about_an_icon, as_chrome


def test_everything_tells_the_same_version():
    assert f"Chrome/{VERSION}.0.0.0" in USER_AGENT and BRANDS.count(f'v="{VERSION}"') == 2 and "Headless" not in USER_AGENT + BRANDS


def test_a_page_asked_for_over_https_in_chromes_order():
    assert list(as_chrome(PAGE, https=True)) == ["sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform", "Upgrade-Insecure-Requests", "User-Agent", "Accept", "Sec-Fetch-Site",
                                                  "Sec-Fetch-Mode", "Sec-Fetch-User", "Sec-Fetch-Dest", "Accept-Encoding", "Accept-Language", "Priority"]


def test_over_http_it_says_less():
    sent = as_chrome(PAGE, https=False)
    assert list(sent) == ["Connection", "Upgrade-Insecure-Requests", "User-Agent", "Accept", "Accept-Encoding", "Accept-Language"]
    assert sent["Accept-Encoding"] == "gzip, deflate" and as_chrome({}, https=True)["Accept-Encoding"] == "gzip, deflate, br, zstd"


def test_what_is_given_wins_however_it_is_written_and_the_rest_goes_in_the_middle():
    sent = as_chrome({"user-agent": "hunter", "X-Bug-Bounty": "me", "Cookie": "a=1", "ACCEPT": "x"}, https=True)
    assert (sent["user-agent"], sent["ACCEPT"]) == ("hunter", "x") and "User-Agent" not in sent and "Accept" not in sent
    order = [name.lower() for name in sent]
    assert order.index("user-agent") < order.index("x-bug-bounty") < order.index("accept") < order.index("cookie")


@pytest.mark.parametrize("url, site, referer", [
    ("https://www.example.com/favicon.ico", "same-origin", "https://www.example.com/home?a=1"), ("https://static.example.com/i.png", "same-site", "https://www.example.com/"),
    ("https://www.example.com:8443/i.png", "same-site", "https://www.example.com/"), ("https://www.example.org/i.png", "cross-site", "https://www.example.com/")])
def test_an_icon_is_asked_for_by_its_page(url, site, referer):
    sent = about_an_icon(url, "https://www.example.com/home?a=1")
    assert (sent["Sec-Fetch-Site"], sent["Referer"], sent["Sec-Fetch-Dest"], sent["Sec-Fetch-Mode"]) == (site, referer, "image", "no-cors") and sent["Accept"].startswith("image/")
