import pytest
from Muninn.MuninnFirewall import SIGNS, whose_refusal


@pytest.mark.parametrize("name, headers, page", [
    ("Cloudflare", {"cf-mitigated": "challenge"}, ""), ("Cloudflare", {}, "<title>Attention Required! | Cloudflare</title>"),
    ("Akamai", {}, "<H1>Access Denied</H1>\nYou don't have permission to access \"http&#58;&#47;&#47;x\" on this server.<P>\nReference&#32;&#35;18&#46;5d"),
    ("Imperva", {}, "Request unsuccessful. Incapsula incident ID: 123-456"), ("AWS", {"x-amzn-waf-action": "captcha"}, ""),
    ("AWS", {}, "<H1>403 ERROR</H1>\n<H2>The request could not be satisfied.</H2>\nRequest blocked."), ("Azure", {}, "<h2>The request is blocked.</h2>"),
    ("F5", {}, "The requested URL was rejected. Please consult with your administrator.<br>Your support ID is: 1"), ("Sucuri", {"x-sucuri-id": "15"}, ""), ("Fortinet", {}, "FortiGuard Intrusion Prevention - Access Blocked"),
])
def test_whose_refusal_it_looks_like(name, headers, page):
    assert name in SIGNS and whose_refusal(403, headers, page) == name and whose_refusal(200, headers, page) is None


def test_a_sites_own_403_isnt_one():
    assert whose_refusal(403, {"server": "cloudflare", "cf-ray": "1"}, "<h1>403 Forbidden</h1><hr>nginx") is None and whose_refusal(None, {}, "") is None


def test_only_the_top_of_a_page_is_looked_at():
    assert whose_refusal(403, {}, " " * 20_000 + "FortiWeb") is None
