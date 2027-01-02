# Reading a page: where its links lead, what it loads, its forms with their fields, and what is in comments. The scripts in it, its JSON and its
# styles are handed on (read_script, SeshatData). What a tag says is surer than what only looks like an address, so that comes first.
from Seshat.SeshatData import read_css, read_json
from Seshat.SeshatDecoding import without_entities
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, CALL, COMMENT, DATA, FILE, FORM, LINK, REDIRECT, SENDS
from Seshat.SeshatText import is_a_path, is_whole, search
from collections.abc import Callable
from selectolax.lexbor import LexborHTMLParser
from urllib.parse import urljoin
import re

Scripts = Callable[[str, tuple[str, ...], str | None], list[Found]]         # (the script, domains, base)

COMMENTS = re.compile(r"<!--(.*?)(?:-->|\Z)", re.DOTALL)
REFRESH = re.compile(r"^\s*[\d.]*\s*[;,]?\s*(?:url\s*=\s*)?[\"']?(.+?)[\"']?\s*$", re.IGNORECASE | re.DOTALL)
NOWHERE = ("#", "mailto:", "tel:", "sms:", "data:", "about:", "blob:", "javascript:")       # leads to no address
LOADS = (("script", "src"), ("img", "src"), ("iframe", "src"), ("frame", "src"), ("source", "src"), ("video", "src"), ("video", "poster"), ("audio", "src"), ("track", "src"), ("embed", "src"),
         ("object", "data"), ("input", "src"), ("body", "background"), ("use", "href"), ("image", "href"))
LEADS_ON = {"alternate", "author", "canonical", "help", "license", "next", "prev", "search", "shortlink"}       # a <link> with one of these isn't a file the page loads
SCRIPT_TYPES = ("", "module", "text/javascript", "application/javascript", "application/x-javascript", "text/ecmascript", "application/ecmascript", "text/babel", "text/jsx")
TEMPLATE_TYPES = ("text/html", "text/ng-template", "text/template", "text/x-template", "text/x-handlebars", "text/x-handlebars-template", "text/x-mustache", "text/x-tmpl", "text/x-jquery-tmpl", "text/x-underscore-template")
ASKS = {"hx-get": "GET", "hx-post": "POST", "hx-put": "PUT", "hx-patch": "PATCH", "hx-delete": "DELETE"}       # htmx: a tag that asks for an address by itself
FIELDS = "input[name], select[name], textarea[name], button[name]"
DEEPEST_TEMPLATE = 2        # a template in a template


def value_of(node, name: str) -> str:
    return (node.attributes.get(name) or "").strip()


def leads_somewhere(address: str) -> bool:
    return bool(address) and not address.lower().startswith(NOWHERE)


def read_page(html: str, url: str, domains: tuple[str, ...], read_script: Scripts, level: int = 0) -> list[Found]:
    tree = LexborHTMLParser(html)
    base = base_of(tree, url)
    found = links(tree, base) + files(tree, base) + forms(tree, base, url) + attributes(tree, base)
    for node in tree.css("script"):
        kind, text = value_of(node, "type").lower().partition(";")[0].strip(), node.text() or ""
        if not text.strip():
            continue
        if kind in SCRIPT_TYPES:
            found += read_script(text, domains, base)
        elif kind in TEMPLATE_TYPES and level < DEEPEST_TEMPLATE:
            found += read_page(text, base, domains, read_script, level + 1)
        else:
            found += read_json(text, domains, base) or search(text, domains, base=base)
    for code in handlers(tree):
        found += read_script(code, domains, base)
    for node in tree.css("style"):
        found += read_css(node.text() or "", domains, base)
    for comment in COMMENTS.findall(html):
        found += read_comment(comment, base, domains)
    # and whatever looks like one anywhere else. Its scripts were read already, comments too
    return found + search(without_entities(html), domains, base=base)


def base_of(tree: LexborHTMLParser, url: str) -> str:
    # <base href="/app/">: what the page's own addresses are read from
    node = tree.css_first("base[href]")
    return joined(url, value_of(node, "href")) if node is not None else url


def joined(base: str, address: str) -> str:
    try:
        return urljoin(base, address)
    except ValueError:              # "http://["
        return base


def links(tree: LexborHTMLParser, base: str) -> list[Found]:
    found = [Found(ADDRESS, value_of(node, "href"), LINK, base) for node in tree.css("a[href], area[href]")]
    found += [Found(ADDRESS, value_of(node, "href"), LINK if LEADS_ON & set(value_of(node, "rel").lower().split()) else FILE, base) for node in tree.css("link[href]")]
    for node in tree.css("meta[content]"):
        if value_of(node, "http-equiv").lower() == "refresh":
            to = REFRESH.match(value_of(node, "content"))
            if to is not None and not to[1].replace(".", "").isdigit():
                found.append(Found(ADDRESS, to[1].strip(), REDIRECT, base))
        elif is_whole(value_of(node, "content")):
            found.append(Found(ADDRESS, value_of(node, "content"), DATA, base))
    return [one for one in found if leads_somewhere(one.written)]


def files(tree: LexborHTMLParser, base: str) -> list[Found]:
    found = [value_of(node, attribute) for tag, attribute in LOADS for node in tree.css(f"{tag}[{attribute}]")]
    for node in tree.css("[srcset]"):           # "a.png 1x, b.png 2x"
        found += [part.split()[0] for part in re.split(r",\s+", value_of(node, "srcset")) if part.split()]
    return [Found(ADDRESS, file, FILE, base) for file in found if leads_somewhere(file)]


def forms(tree: LexborHTMLParser, base: str, url: str) -> list[Found]:
    found = []
    for form in tree.css("form"):
        own = value_of(form, "id")
        # a field can stand outside its form, and say which one it belongs to
        elsewhere = [node for node in tree.css("[form]") if own and value_of(node, "form") == own and node.attributes.get("name")]
        fields = tuple(dict.fromkeys(value_of(node, "name") for node in [*form.css(FIELDS), *elsewhere] if value_of(node, "name")))
        method = value_of(form, "method").upper() or "GET"
        # without an action a form goes to the page it is on
        found.append(Found(FORM, value_of(form, "action") or url, SENDS, base, method, fields))
        found += [Found(FORM, value_of(button, "formaction"), SENDS, base, value_of(button, "formmethod").upper() or method, fields) for button in form.css("[formaction]")]
    return [one for one in found if leads_somewhere(one.written)]


def attributes(tree: LexborHTMLParser, base: str) -> list[Found]:
    """What a page's own scripts read from its tags: data-url="/api/orders"."""
    found = []
    for node in tree.css("*"):
        for name, value in node.attributes.items():
            if value is None or not name.startswith(("data-", "hx-", "ng-", "v-", ":")):
                continue
            value = value.strip()
            if is_a_path(value) or is_whole(value):
                asks = ASKS.get(name.removeprefix("data-"))
                found.append(Found(ADDRESS, value, CALL if asks else DATA, base, asks))
    return found


def handlers(tree: LexborHTMLParser) -> list[str]:
    """The scripts that stand in tags: onclick="...", and links that begin with javascript:."""
    found = []
    for node in tree.css("*"):
        for name, value in node.attributes.items():
            if value and name.startswith("on"):
                found.append(value)
            elif value and name in ("href", "action", "src") and value.strip().lower().startswith("javascript:"):
                found.append(value.strip()[len("javascript:"):])
    return list(dict.fromkeys(found))


def read_comment(comment: str, base: str, domains: tuple[str, ...]) -> list[Found]:
    # a piece of page that was switched off is often in one: its links still say where something was
    found = []
    if "<" in comment:
        tree = LexborHTMLParser(comment)
        found = [Found(one.what, one.written, COMMENT, base, one.method, one.parameters) for one in links(tree, base) + files(tree, base) + forms(tree, base, base)]
    return found + search(without_entities(comment), domains, COMMENT, base)
