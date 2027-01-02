# Reading a script with a real parser (decision RD1). It gives the script as a tree, in which "/orders/" + id + "/lines" is one thing: here it
# becomes /orders/{}/lines. What the tree says around an address tells how it is used: handed to fetch, a route of an app, or only compared with.
#
# Scripts are mostly made smaller before they are published: fetch is still called fetch then, but what a programmer made is called "t" or "r".
# So an address that a function without a known name gets only counts as a call when something like {method: ..., data: ...} goes with it.
from Seshat.SeshatData import read_json
from Seshat.SeshatDecoding import without_escapes, without_percents
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, CALL, COMMENT, FILE, HOLE, LINK, NAME, ROUTE, TEXT
from Seshat.SeshatText import LONGEST, is_a_path, is_whole, names_in, search
from tree_sitter import Language, Node, Parser, Query, QueryCursor
import re
import tree_sitter_javascript

JAVASCRIPT = Language(tree_sitter_javascript.language())
LOOKED_FOR = Query(JAVASCRIPT, """
(string) @value
(template_string) @value
(binary_expression operator: "+") @value
(call_expression function: (member_expression property: (property_identifier) @name) (#eq? @name "concat")) @value
(comment) @comment
(variable_declarator name: (identifier)) @named
""")

METHODS = {"get": "GET", "post": "POST", "put": "PUT", "patch": "PATCH", "delete": "DELETE", "head": "HEAD", "getjson": "GET", "sendbeacon": "POST"}
ASKS = {*METHODS, "fetch", "request", "ajax", "axios", "open", "eventsource", "websocket", "load"}        # functions that ask for the address they get
GOES = {"push", "navigate", "assign", "pushstate", "replacestate", "redirect", "redirectto", "navigatetoroute", "navigatebyurl"}      # ... that show another part of an app
LOADS = {"import", "require", "importscripts"}
IMPORT = "import"           # a file that is looked for from where the script itself is. Every other address in it goes by the page
# what goes with a request. One of these next to an address says that it is asked for, whatever the function is called
OPTIONS = {"method", "headers", "body", "data", "params", "query", "credentials", "responsetype", "withcredentials", "returnpromise", "payload"}
SENT = ("data", "body", "params", "query", "payload", "json")      # the ones that hold what is sent
KEYS = {"url": CALL, "uri": CALL, "endpoint": CALL, "baseurl": CALL, "apiurl": CALL, "href": LINK, "action": LINK, "src": FILE, "path": ROUTE, "to": ROUTE, "route": ROUTE, "pathname": ROUTE, "location": LINK}
THROUGH = ("parenthesized_expression", "ternary_expression", "binary_expression", "sequence_expression", "await_expression")     # what can stand around a value without changing where it goes
# "ingredients/{}/sync" without a slash in front: only where it is surely asked for, since "text/plain" looks the same
PART = re.compile(r"[\w-]+(?:/[\w{}.:-]+)+/?(?:\?[\w{}=&.%\[\]-]*)?")
NOT_A_PART = ("application/", "text/", "image/", "audio/", "video/", "font/", "multipart/", "message/", "model/")
ROUTE_PART = re.compile(r"/:[A-Za-z_]")         # /orders/:id
SOURCE_MAP = re.compile(r"[#@]\s*sourceMappingURL=([^\s'\"*]{1,2000})")
NEAR_THE_END = 4_000
FEWEST_LETTERS = 3          # of a name that stands for one value: a shorter one is used again and again in a script that was made smaller
DEEPEST = 200               # pieces in each other, in one value


class Script:
    def __init__(self, text: str, domains: tuple[str, ...], base: str | None, own: str | None):
        self.domains, self.base, self.own = domains, base, own
        self.root = Parser(JAVASCRIPT).parse(text.encode("utf-8", "replace")).root_node
        caught = QueryCursor(LOOKED_FOR).captures(self.root)
        self.comments = caught.get("comment", [])
        self.known = constants(caught.get("named", []))
        self.values = sorted(caught.get("value", []), key=lambda node: (node.start_byte, -node.end_byte))

    def read(self) -> list[Found]:
        found, taken, joined_at = [], 0, -1
        for node in self.values:
            if node.start_byte < taken:         # a piece of one that was taken as a whole
                continue
            if node.type == "binary_expression":
                if node.start_byte == joined_at:        # the beginning of one that was no address as a whole: a + b of a + b + c
                    continue
                joined_at = node.start_byte
            more = self._one(node, self.value(node))
            if more or node.type in ("string", "template_string"):
                taken = node.end_byte
            found += more
        for comment in self.comments:
            found += search(comment.text.decode("utf-8", "replace"), self.domains, COMMENT, self.base)
        return found

    def _one(self, node: Node, value: str | None) -> list[Found]:
        if not value or len(value) < 2 or value.startswith("data:"):
            return []
        # "{}/users/{}": what stands in front is only known when it runs
        path = value.removeprefix(HOLE) if value.startswith(f"{HOLE}/") else value
        if len(value) <= LONGEST and (is_whole(value) or is_a_path(path)):
            found_as, method, parameters = self._use(node)
            if found_as is None:
                return []
            if found_as == TEXT and ROUTE_PART.search(path):
                found_as = ROUTE
            base = self.own or self.base if found_as == IMPORT else self.base
            return [Found(ADDRESS, value, FILE if found_as == IMPORT else found_as, base, method, parameters)] + self._packed(value)
        if len(value) <= LONGEST and PART.fullmatch(value) and not value.startswith(NOT_A_PART):
            found_as, method, parameters = self._use(node)
            return [Found(ADDRESS, value, CALL, self.base, method, parameters)] if found_as == CALL else []
        if value[0] in "./" and self._use(node)[0] == IMPORT:          # import "./orders.js"
            return [Found(ADDRESS, value, FILE, self.own or self.base)]
        if node.type not in ("string", "template_string"):
            return []
        if value[0] in "{[":
            return read_json(value, self.domains, self.base) or []
        return [one for one in search(value, (), base=self.base, paths="<" in value)] if "/" in value else []

    def _packed(self, value: str) -> list[Found]:
        # /login?next=https%3A%2F%2F...
        return [one for one in search(value, (), base=self.base) if one.written != value] if "%" in value else []

    # --- what a piece of script stands for ---

    def value(self, node: Node | None, level: int = 0) -> str | None:
        """The text it makes, with a hole for every part that isn't known. None: nothing of it is known."""
        if node is None or level > DEEPEST:
            return None
        if node.type == "string":
            return "".join(inside(child) for child in node.named_children)
        if node.type == "template_string":
            return "".join(self._or_hole(child.named_children[0] if child.named_children else None, level) if child.type == "template_substitution" else inside(child) for child in node.named_children)
        if node.type == "parenthesized_expression" and node.named_child_count == 1:
            return self.value(node.named_children[0], level + 1)
        if node.type == "identifier":
            return self.known.get(node.text.decode("utf-8", "replace"))
        if node.type == "binary_expression":
            return self._joined(node, level)
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            start = self.value(function.child_by_field_name("object"), level + 1) if function.type == "member_expression" and name_of(function) == "concat" else None
            arguments = node.child_by_field_name("arguments")
            return start + "".join(self._or_hole(one, level) for one in arguments.named_children) if start is not None and arguments is not None else None
        return None

    def _joined(self, node: Node, level: int) -> str | None:
        # a + b + c + ... is ((a + b) + c) + ...: gone down in a loop, since there can be thousands
        parts = []
        while node is not None and node.type == "binary_expression" and node.child_by_field_name("operator").type == "+":
            parts.append(node.child_by_field_name("right"))
            node = node.child_by_field_name("left")
        values = [self.value(part, level + 1) for part in [node, *parts[::-1]]]
        return re.sub(r"(?:\{\}){2,}", HOLE, "".join(HOLE if value is None else value for value in values)) if any(value is not None for value in values) else None

    def _or_hole(self, node: Node | None, level: int) -> str:
        value = self.value(node, level + 1)
        return HOLE if value is None else value

    # --- what it is used for ---

    def _use(self, node: Node) -> tuple[str | None, str | None, tuple[str, ...]]:
        """(how it counts, method, parameters). None: it isn't about a place at all."""
        inner, outer = node, node.parent
        while outer is not None and outer.type in THROUGH:
            if outer.type == "binary_expression" and outer.child_by_field_name("operator").type not in ("||", "??", "&&"):
                return TEXT, None, ()           # a == "/x", or a piece of something that is no address as a whole
            inner, outer = outer, outer.parent
        if outer is None:
            return TEXT, None, ()
        if outer.type == "arguments":
            return self._in_a_call(outer, inner)
        if outer.type == "pair":
            key = text_of(outer.child_by_field_name("key")).lower()
            around = outer.parent
            found_as = KEYS.get(key, CALL if key in METHODS and key != "delete" else TEXT)
            if found_as in (CALL, TEXT) and around is not None and around.type == "object" and (found_as == CALL or "url" in key):
                options = keys_of(around)
                return CALL, self._method(options), self._sent(options)
            return found_as, None, ()
        if outer.type == "assignment_expression":
            return KEYS.get(name_of(outer.child_by_field_name("left")).lower(), TEXT), None, ()
        if outer.type == "jsx_attribute":
            return KEYS.get(text_of(outer.named_children[0]).lower(), TEXT), None, ()
        if outer.type in ("import_statement", "export_statement"):
            return IMPORT, None, ()
        return TEXT, None, ()

    def _in_a_call(self, arguments: Node, inner: Node) -> tuple[str | None, str | None, tuple[str, ...]]:
        call, given = arguments.parent, arguments.named_children
        function = call.child_by_field_name("function") or call.child_by_field_name("constructor")
        name = name_of(function).lower()
        if name in ("createelementns", "setattributens", "getattributens"):     # "http://www.w3.org/2000/svg" is what a format is called
            return None, None, ()
        place = given.index(inner) if inner in given else 0
        if name in LOADS:
            return IMPORT, None, ()
        if name in ("worker", "sharedworker"):
            return FILE, None, ()
        if name in GOES:
            return ROUTE, None, ()
        if name == "open" and place == 1:       # XMLHttpRequest: open("POST", "/api/x")
            method = (self.value(given[0]) or "").upper()
            return CALL, method if method in METHODS.values() else None, ()
        options = next((keys_of(one) for one in given[place + 1:] if one.type == "object"), {})
        known = {key.lower() for key in options} & OPTIONS
        if name in ASKS and name != "open" or known:
            method = self._method(options) or METHODS.get(name)
            # post("/x", {user, password}): without any of the options it is what is sent
            return CALL, method, self._sent(options) if known else tuple(options)
        return TEXT, None, ()

    def _method(self, options: dict[str, Node | None]) -> str | None:
        for key in ("method", "type"):
            said = (self.value(options.get(key)) or "").upper()
            if said in METHODS.values():
                return said
        return None

    def _sent(self, options: dict[str, Node | None]) -> tuple[str, ...]:
        names = {}
        for key, value in options.items():
            if key.lower() not in SENT or value is None:
                continue
            if value.type in ("call_expression", "new_expression") and (given := value.child_by_field_name("arguments")) is not None and given.named_children:       # JSON.stringify({...}), new URLSearchParams({...})
                value = given.named_children[0]
            names |= dict.fromkeys(keys_of(value))
        return tuple(names)


def read_script(text: str, domains: tuple[str, ...], base: str | None, own: str | None = None) -> list[Found]:
    """base: the page an address in it is about; None: every page that uses the script. own: the address of the script itself, for what it loads."""
    found = [Found(ADDRESS, match[1], FILE, own or base) for match in SOURCE_MAP.finditer(text[-NEAR_THE_END:]) if not match[1].startswith("data:")]
    found += Script(text, domains, base, own).read()
    return found + [Found(NAME, name, TEXT) for name in names_in(without_percents(without_escapes(text)), domains)]


def inside(node: Node) -> str:
    text = node.text.decode("utf-8", "replace")
    return without_escapes(text) if node.type == "escape_sequence" else text


def text_of(node: Node | None) -> str:
    # of a name or a key, which can stand between quotes
    return node.text[:200].decode("utf-8", "replace").strip("\"'`") if node is not None else ""


def name_of(node: Node | None) -> str:
    """The last part of what is called or set: axios.post -> post."""
    if node is None:
        return ""
    if node.type == "member_expression":
        return text_of(node.child_by_field_name("property"))
    return text_of(node) if node.type in ("identifier", "import") else ""


def keys_of(node: Node) -> dict[str, Node | None]:
    """{a: 1, b, "c": 2} -> a, b and c, with what they stand for."""
    found = {}
    for one in node.named_children:
        if one.type == "pair" and one.child_by_field_name("key").type in ("property_identifier", "string"):
            found[text_of(one.child_by_field_name("key"))] = one.child_by_field_name("value")
        elif one.type == "shorthand_property_identifier":
            found[text_of(one)] = None
    return found


def constants(named: list[Node]) -> dict[str, str]:
    """Names that stand for one text in the whole script: const API = "/api/v1"."""
    texts, often = {}, {}
    for node in named:
        name, value = text_of(node.child_by_field_name("name")), node.child_by_field_name("value")
        often[name] = often.get(name, 0) + 1
        if value is not None and value.type == "string" and len(name) >= FEWEST_LETTERS:
            texts[name] = "".join(inside(child) for child in value.named_children)
    return {name: text for name, text in texts.items() if often[name] == 1}
