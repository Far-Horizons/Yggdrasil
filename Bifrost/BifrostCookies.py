# The cookies of one site while its redirects are followed, and a name as it goes over the wire: a cookie belongs to one name only.
import httpx


def host_of(url: httpx.URL) -> str:
    # the name as it goes over the wire and as a scope holds it: "xn--bcher-kva.example.com". httpx's own url.host makes
    # "bücher.example.com" of that, which no scope or exclusion matches, and raises for one it can't translate
    return url.raw_host.decode("ascii")


def host_header(url: httpx.URL) -> dict[str, str]:
    # httpx makes this header itself when there is none, and translates the name for it: one it can't translate would be an error
    return {"Host": url.netloc.decode("ascii")}


class Chain:
    """The cookies of one site while its redirects are followed (decision RV9): many sites set one first and then send us back to
    the same page. Per name, and never sent to another one; whoever follows the redirects makes a new one for every site."""

    def __init__(self):
        self._of_name: dict[str, httpx.Cookies] = {}

    def has(self, url: str) -> bool:
        """Whether a request to this address would take a cookie along."""
        return self.header(url) is not None

    def send(self, request: httpx.Request) -> None:
        cookies = self._of_name.get(host_of(request.url))
        if cookies is not None:
            try:
                cookies.set_cookie_header(request)
            except UnicodeError:        # "city=Orléans": a header can't hold it, and a browser's way of doing it anyway isn't worth a run
                pass

    def header(self, url: str) -> str | None:
        """The Cookie header for a request to this address, or None."""
        request = httpx.Request("GET", url, headers=host_header(httpx.URL(url)))
        self.send(request)
        return request.headers.get("cookie")

    def keep(self, url: str, set_cookies: list[str]) -> None:
        if set_cookies:
            request = httpx.Request("GET", url, headers=host_header(httpx.URL(url)))
            answer = httpx.Response(200, headers=[(b"set-cookie", one.encode("utf-8", errors="replace")) for one in set_cookies], request=request)
            self._of_name.setdefault(host_of(request.url), httpx.Cookies()).extract_cookies(answer)
