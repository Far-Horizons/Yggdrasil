from Seshat.SeshatFound import Found
from Seshat.SeshatHeaders import read_headers, read_policy
from Seshat.SeshatResults import ADDRESS, FILE, HEADER, NAME, REDIRECT

DOMAINS, URL = ("example.com",), "https://www.example.com/a"


def test_a_policy():
    policy = "default-src 'self' https: data:; script-src *.dev.example.com https://cdn.example.net:443 wss://live.example.com:* 'nonce-abc.def'; img-src *; connect-src https://api.example.com/v1/; report-uri /csp?x=1; ;"
    assert read_policy(policy, URL) == [Found(NAME, "*.dev.example.com", HEADER), Found(NAME, "cdn.example.net", HEADER), Found(NAME, "live.example.com", HEADER), Found(NAME, "api.example.com", HEADER),
                                        Found(ADDRESS, "https://api.example.com/v1/", HEADER, URL), Found(ADDRESS, "/csp?x=1", HEADER, URL)]


def test_where_it_sends_on_and_what_is_packed_in_that():
    found = read_headers({"location": "/other"}, [], "https://login.example.com/?to=https%3A%2F%2Fapp.example.com%2F", URL, DOMAINS)
    assert found[0] == Found(ADDRESS, "https://login.example.com/?to=https%3A%2F%2Fapp.example.com%2F", REDIRECT, URL)
    assert Found(ADDRESS, "https://app.example.com/", HEADER, URL) in found and not any(one.written == "/other" for one in found)
    assert read_headers({"location": "/other"}, [], None, URL, DOMAINS) == [Found(ADDRESS, "/other", REDIRECT, URL)]


def test_the_other_headers_and_cookies():
    found = read_headers({"link": "</style.css>; rel=preload, <https://cdn.example.net/x.js>; rel=preload", "x-backend": "web3.internal.example.com", "server": "nginx/1.24.0", "date": "Sat, 02 Jan 2027",
                          "access-control-allow-origin": "https://app.example.com", "content-security-policy-report-only": "img-src *.img.example.net"},
                         ["id=1; Path=/shop; Domain=.shop.example.com"], None, URL, DOMAINS)
    assert found == [Found(ADDRESS, "/style.css", FILE, URL), Found(ADDRESS, "https://cdn.example.net/x.js", FILE, URL), Found(NAME, "web3.internal.example.com", HEADER), Found(ADDRESS, "https://app.example.com", HEADER, URL),
                     Found(NAME, "*.img.example.net", HEADER), Found(NAME, "shop.example.com", HEADER)]
