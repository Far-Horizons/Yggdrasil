import ast
import pathlib
import pytest

# Which Yggdrasil file imports which. These tests read the import lines (no module is run), so they guard the
# boundaries: between the modules (Proteus -> Huginn -> common, never the other way round; Charon -> common, reading
# Huginn's output only as a file) and between the
# submodules inside a module. A change that adds an import in the wrong direction fails here.

REPO_ROOT = pathlib.Path(__file__).parent.parent
PACKAGES = ["common", "Huginn", "Proteus", "Charon", "Heimdall", "Modgud", "Bifrost", "Mimir", "Argus", "Vor", "Muninn", "Kuebiko", "Viracocha", "Eidolon", "Fulla", "Gna", "Seshat", "Skuld"]     # the Yggdrasil packages; every .py file in them is a module, e.g. "common.scope"


def modules_in(package):
    return sorted(f"{package}.{path.stem}" for path in (REPO_ROOT / package).glob("*.py") if not path.stem.startswith("__"))


MODULES = [module for package in PACKAGES for module in modules_in(package)]


def yggdrasil_imports(module):
    # every Yggdrasil module that module imports, with its package in front ("Proteus.ProteusConfig", "common.scope")
    package, name = module.split(".")
    tree = ast.parse((REPO_ROOT / package / f"{name}.py").read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            # `from Proteus import ProteusCLI` imports the module Proteus.ProteusCLI
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
    return {name for name in imported if name in MODULES}


def test_the_shared_code_lives_in_common():
    assert {"common.scope", "common.console", "common.domains"} <= set(MODULES)
    # and is gone from Proteus, so there's one copy of it
    assert not {"Proteus.ProteusScope", "Proteus.ProteusConsole", "Proteus.ProteusHelpers", "Proteus.ProteusConstants"} & set(MODULES)


def test_the_resolver_lives_in_huginn():
    assert {"Huginn.HuginnResolver", "Huginn.HuginnPacer", "Huginn.HuginnResults", "Huginn.HuginnIO", "Huginn.HuginnConfig"} <= set(MODULES)
    assert not {"Proteus.ProteusResolver", "Proteus.ProteusPacer", "Proteus.ProteusResults"} & set(MODULES)


@pytest.mark.parametrize("module", modules_in("Huginn"))
def test_huginn_imports_nothing_from_proteus(module):
    # Huginn works on its own and is used by Proteus, never the other way round
    assert {name for name in yggdrasil_imports(module) if name.startswith("Proteus.")} == set()


@pytest.mark.parametrize("module", modules_in("Charon"))
def test_charon_imports_only_common_heimdall_bifrost_and_who_gets_and_keeps_its_pages(module):
    # Charon reads the resolved.json Huginn and Proteus write, so it never needs their code (Charon's decision T2); Heimdall holds
    # it to a target's rules, Bifrost sends its requests, and Gna gets its pages
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Charon.", "common.", "Heimdall.", "Bifrost.", "Gna.", "Fulla."))} == set()


@pytest.mark.parametrize("module", modules_in("Huginn") + modules_in("Proteus") + modules_in("Charon") + modules_in("Vor") + modules_in("Muninn") + modules_in("Kuebiko") + modules_in("Viracocha") + modules_in("Eidolon") + modules_in("Seshat"))
def test_only_the_command_lines_import_heimdall(module):
    # a target is applied where the settings are built (each module's CLI); the rest of a module only sees its config, and hands the
    # rules from its CLI to Bifrost unopened, so it works the same with or without a target
    if not module.endswith("CLI"):
        assert {name for name in yggdrasil_imports(module) if name.startswith("Heimdall.")} == set()


@pytest.mark.parametrize("module", modules_in("Huginn") + modules_in("Proteus"))
def test_nothing_imports_charon_argus_vor_muninn_or_kuebiko(module):
    # Proteus calling Charon is for later (Charon's decision T10); until then nothing depends on it
    assert {name for name in yggdrasil_imports(module) if name.startswith(("Charon.", "Argus.", "Vor.", "Muninn.", "Kuebiko."))} == set()


@pytest.mark.parametrize("module", modules_in("Heimdall"))
def test_heimdall_imports_only_common(module):
    # every module will import Heimdall to be held to a target's rules, so Heimdall can't depend on any of them
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Heimdall.", "common."))} == set()


@pytest.mark.parametrize("module", modules_in("Bifrost"))
def test_bifrost_imports_only_heimdall_modgud_and_common(module):
    # every module that sends anything goes through Bifrost, which asks Heimdall what is allowed and Modgud what a server can take
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Bifrost.", "Heimdall.", "Modgud.", "common."))} == set()


@pytest.mark.parametrize("module", modules_in("Modgud"))
def test_modgud_imports_only_common(module):
    # she knows servers and nothing about who asks or what is allowed, so she can only slow down (her decision MO1). Her command takes a target
    allowed = ("Modgud.", "common.") + (("Heimdall.",) if module == "Modgud.ModgudCLI" else ())
    assert {name for name in yggdrasil_imports(module) if not name.startswith(allowed)} == set()


@pytest.mark.parametrize("module", modules_in("Argus"))
def test_argus_imports_only_the_stores_questions_heimdall_and_common(module):
    # it compares what the store knows (Argus's decision AG2) and sends nothing, so it needs no gate either
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Argus.", "Mimir.", "Heimdall.", "common."))} == set()


@pytest.mark.parametrize("module", modules_in("Vor"))
def test_vor_imports_only_common_heimdall_and_bifrost(module):
    # it hands its names over in a file; whether they exist is Huginn's question
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Vor.", "common.", "Heimdall.", "Bifrost."))} == set()


@pytest.mark.parametrize("module", modules_in("Muninn"))
def test_muninn_imports_only_common_heimdall_bifrost_and_who_gets_and_keeps_its_pages(module):
    # it reads Huginn's file, never its code
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Muninn.", "common.", "Heimdall.", "Bifrost.", "Gna.", "Fulla."))} == set()


@pytest.mark.parametrize("module", modules_in("Kuebiko"))
def test_kuebiko_sends_nothing_except_to_update_its_lists(module):
    # it reads Muninn's file, never its code; a run has no gate because it asks nobody anything (Muninn's decision HP16). The pages are with Fulla, who sends nothing either
    allowed = ("Kuebiko.", "Fulla.", "common.", "Heimdall.") + (("Bifrost.",) if module == "Kuebiko.KuebikoUpdate" else ())
    assert {name for name in yggdrasil_imports(module) if not name.startswith(allowed)} == set()


@pytest.mark.parametrize("module", modules_in("Seshat"))
def test_seshat_only_reads(module):
    # it works on the copies Fulla keeps, and asks nobody anything (WS6 in HTTPStructure)
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Seshat.", "Fulla.", "common.", "Heimdall."))} == set()


def test_reading_a_text_needs_no_collection_and_no_run():
    # Sleipnir will use this by itself: a page it just got, and where its links lead
    needed, looking = set(), ["Seshat.SeshatReader", "Seshat.SeshatAddresses"]
    while looking:
        module = looking.pop()
        needed.add(module)
        looking += yggdrasil_imports(module) - needed
    assert not {name for name in needed if name.startswith(("Fulla.", "Heimdall."))} and not {"Seshat.Seshat", "Seshat.SeshatBox", "Seshat.SeshatConfig", "Seshat.SeshatTexts"} & needed


@pytest.mark.parametrize("module", modules_in("Viracocha"))
def test_viracocha_imports_only_gna_bifrost_and_common(module):
    # the browser, for whoever needs one: it knows nothing about the modules that use it, or about targets. Its files come from Gna
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Viracocha.", "Gna.", "Bifrost.", "common."))} == set()


@pytest.mark.parametrize("module", modules_in("Eidolon"))
def test_eidolon_imports_only_the_browser_bifrost_heimdall_common_and_who_gets_and_keeps_its_files(module):
    # it reads Muninn's file, never its code; the browser is Viracocha's
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Eidolon.", "Viracocha.", "Gna.", "Fulla.", "Bifrost.", "Modgud.", "Heimdall.", "common."))} == set()
    # only what sends needs the gate, and only what opens a page the browser
    assert not {name for name in yggdrasil_imports(module) if name.startswith("Bifrost.")} or module in ("Eidolon.Eidolon", "Eidolon.EidolonVisits", "Eidolon.EidolonUpdate")


@pytest.mark.parametrize("module", [m for m in MODULES if not m.startswith(("Eidolon.", "Skuld."))])
def test_nothing_imports_eidolon(module):
    assert not {name for name in yggdrasil_imports(module) if name.startswith("Eidolon.")}


@pytest.mark.parametrize("module", modules_in("Fulla"))
def test_fulla_imports_only_common(module):
    # whoever only reads copies imports her, so she can't bring anything along that sends (Gna's decision RQ1). Her command takes a --target
    allowed = ("Fulla.", "common.") + (("Heimdall.",) if module == "Fulla.FullaCLI" else ())
    assert {name for name in yggdrasil_imports(module) if not name.startswith(allowed)} == set()


@pytest.mark.parametrize("module", modules_in("Gna"))
def test_gna_imports_only_fulla_bifrost_and_common(module):
    # she fetches for whoever asks: she knows nothing about the modules that do, and judges no rules (Gna's decision RQ6)
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Gna.", "Fulla.", "Bifrost.", "common."))} == set()


@pytest.mark.parametrize("module", modules_in("Mimir"))
def test_mimir_imports_only_heimdall_and_common(module):
    # Mimir reads the modules' output files, never their code (the project plan's decision S1); Heimdall gives it the target
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Mimir.", "Heimdall.", "common."))} == set()


@pytest.mark.parametrize("module", [m for m in MODULES if not m.startswith("Mimir.")])
def test_only_mimir_imports_it_or_touches_a_database(module):
    # the project plan's decision S1: only Mimir writes the database; readers will get its query API (Mimir's ST7), not sqlite3 of their own
    package, name = module.split(".")
    source = (REPO_ROOT / package / f"{name}.py").read_text()
    # Skuld and Argus read the store through its query API, and leave the writing to the `mimir` command
    allowed = {"Mimir.MimirQuery", "Mimir.MimirConfig", "Mimir.MimirResults", "Mimir.MimirTimeline"} if package in ("Skuld", "Argus") else set()
    assert {imported for imported in yggdrasil_imports(module) if imported.startswith("Mimir.")} <= allowed
    # Skuld has a database of its own, for its queue (Skuld's decision SK2), and Fulla one that says which copies there are (Gna's decision RQ2)
    assert "import sqlite3" not in source or module in ("Skuld.SkuldQueue", "Fulla.FullaIndex")


@pytest.mark.parametrize("module", modules_in("Skuld"))
def test_skuld_runs_the_scanning_modules_and_never_imports_them(module):
    # Skuld's decision OR2: each step is a process, so a crash in a module can't take Skuld down
    assert not {name for name in yggdrasil_imports(module) if name.startswith(("Huginn.", "Proteus.", "Charon.", "Argus.", "Vor.", "Muninn.", "Kuebiko.", "Viracocha.", "Eidolon.", "Seshat."))}


@pytest.mark.parametrize("module", [m for m in MODULES if not m.startswith("Skuld.")])
def test_nothing_imports_skuld(module):
    assert not {name for name in yggdrasil_imports(module) if name.startswith("Skuld.")}


@pytest.mark.parametrize("module", modules_in("common"))
def test_common_imports_nothing_from_the_modules(module):
    # common is shared by every module, so it can't depend on any of them
    assert {name for name in yggdrasil_imports(module) if not name.startswith("common.")} == set()


@pytest.mark.parametrize("module", ["common.text", "common.fingerprints", "common.scope", "common.headers", "common.events", "common.instructions", "common.stopping", "Charon.CharonResults", "Vor.VorResults", "Muninn.MuninnResults", "Kuebiko.KuebikoResults", "Eidolon.EidolonResults", "Seshat.SeshatResults", "Seshat.SeshatFound", "Seshat.SeshatDecoding", "Fulla.FullaCopy", "Fulla.FullaBodies", "Modgud.ModgudServers", "Modgud.ModgudRest", "Mimir.MimirResults", "Mimir.MimirFormats"])
def test_building_blocks_import_no_other_yggdrasil_module(module):
    # these know nothing about the pipeline, so anything can use them
    assert yggdrasil_imports(module) == set()


def test_the_path_scope_and_a_target_know_only_what_is_below_them():
    assert yggdrasil_imports("common.path_scope") == {"common.scope"}
    assert yggdrasil_imports("Heimdall.HeimdallTarget") == {"common.path_scope"}


@pytest.mark.parametrize("module", ["common.console", "common.exit_codes"])
def test_what_shows_text_only_needs_what_cleans_it(module):
    assert yggdrasil_imports(module) == {"common.text"}


# Where text goes to a terminal by itself, and so has to clean it (common.text). Everything else is shown through a display or one of these
PRINTS = {"common.console", "common.display", "common.exit_codes", "Mimir.Mimir", "Fulla.Fulla", "Modgud.Modgud", "Skuld.Skuld", "Skuld.SkuldDisplay", "Bifrost.BifrostGate"}
# and what only shows what I wrote myself, or measured
PRINTS_OF_OUR_OWN = {"Heimdall.Heimdall", "Huginn.HuginnBench", "Charon.update_community"}


@pytest.mark.parametrize("module", MODULES)
def test_nothing_from_outside_is_printed_as_it_came(module):
    package, name = module.split(".")
    source = (REPO_ROOT / package / f"{name}.py").read_text()
    prints = any(isinstance(node, ast.Call) and (isinstance(node.func, ast.Name) and node.func.id == "print" or isinstance(node.func, ast.Attribute) and node.func.attr == "print") for node in ast.walk(ast.parse(source)))
    assert prints is (module in PRINTS | PRINTS_OF_OUR_OWN and module != "common.console")      # that one writes to its stream itself
    if module in PRINTS:
        assert "common.text" in yggdrasil_imports(module)


def test_only_the_modules_that_send_import_bifrost():
    # Heimdall decides without knowing who asks; Mimir reads files and sends nothing
    for module in modules_in("Heimdall") + modules_in("Mimir") + modules_in("common"):
        assert not {name for name in yggdrasil_imports(module) if name.startswith("Bifrost.")}, module


def test_huginns_results_only_add_what_an_exit_code_means():
    assert yggdrasil_imports("Huginn.HuginnResults") == {"common.exit_codes"}


def test_domain_helpers_stay_about_domain_names():
    assert yggdrasil_imports("common.domains") <= {"common.scope"}


def test_scope_settings_only_need_the_scope_and_domain_helpers():
    assert yggdrasil_imports("common.scope_settings") <= {"common.scope", "common.domains"}


def test_the_pacer_only_needs_the_console():
    assert yggdrasil_imports("Huginn.HuginnPacer") == {"common.console"}


@pytest.mark.parametrize("module, needs", [
    ("Huginn.HuginnWildcards", {"Huginn.HuginnResults"}),       # rules: they ask nobody
    ("Huginn.HuginnClaims", {"Huginn.HuginnResults", "Huginn.HuginnResolverPool"}),
    ("Huginn.HuginnLookup", {"Huginn.HuginnEngine", "Huginn.HuginnPacer", "Huginn.HuginnResolverPool", "Huginn.HuginnResults", "Huginn.HuginnTrusted", "Huginn.HuginnGroups", "Huginn.HuginnZones",
                              "Bifrost.BifrostGate", "common.domains", "common.scope"}),
    ("Huginn.HuginnZones", {"Huginn.HuginnEngine", "common.domains", "common.scope"}),
    ("Huginn.HuginnGroups", {"Huginn.HuginnEngine", "Huginn.HuginnPacer", "Huginn.HuginnZones"}),
])
def test_the_parts_of_a_run_know_nothing_about_the_run(module, needs):
    # they were one file of 1,300 lines (the separation review's decision SC1)
    assert yggdrasil_imports(module) == needs


@pytest.mark.parametrize("report, run", [("Huginn.HuginnReport", "Huginn.HuginnResolver"), ("Charon.CharonReport", "Charon.Charon"), ("Vor.VorReport", "Vor.Vor"), ("Muninn.MuninnReport", "Muninn.Muninn"),
                                         ("Kuebiko.KuebikoReport", "Kuebiko.Kuebiko"), ("Eidolon.EidolonReport", "Eidolon.Eidolon"), ("Seshat.SeshatReport", "Seshat.Seshat")])
def test_only_the_run_needs_how_it_is_told(report, run):
    # words and numbers are apart from the work (the separation review's decision SC5), and send nothing
    assert {module for module in MODULES if report in yggdrasil_imports(module)} == {run}
    assert not {name for name in yggdrasil_imports(report) if name.startswith("Bifrost.") or name == run}


def test_io_depends_on_the_result_shape_not_on_the_resolver():
    assert "Huginn.HuginnResults" in yggdrasil_imports("Huginn.HuginnIO")
    assert "Huginn.HuginnResolver" not in yggdrasil_imports("Huginn.HuginnIO")


def test_proteus_io_knows_nothing_about_resolving():
    # writing the results is Huginn's job now
    assert not {name for name in yggdrasil_imports("Proteus.ProteusIO") if name.startswith("Huginn.")}


# Every way out of this machine, as it shows in the code: modules that can send, functions that open a connection or look a
# name up, and other programs (which could do either). Bifrost is where requests leave; the rest of this table is every
# exception, with why. A new line here is a decision, not a way to get a test to pass: a module sends through Bifrost
SENDING_MODULES = {"socket", "urllib.request", "http.client", "ftplib", "smtplib", "poplib", "imaplib", "xmlrpc.client", "requests", "urllib3", "httpx", "httpcore",
                   "h11", "anyio", "aiohttp", "websockets", "dns.query", "dns.asyncquery", "dns.resolver", "dns.asyncresolver", "tldextract", "subprocess", "curl_cffi", "curl_cffi.curl"}
SENDING_FUNCTIONS = {"open_connection", "create_connection", "create_datagram_endpoint", "getaddrinfo", "gethostbyname", "gethostbyaddr", "sock_connect", "sock_sendto",
                     "urlopen", "urlretrieve", "create_subprocess_exec", "create_subprocess_shell", "subprocess_exec", "subprocess_shell", "system", "popen"}
WAYS_OUT = {
    "Bifrost.BifrostHTTP": {"httpx"},
    "Bifrost.BifrostConnection": {"httpx", "socket", "getaddrinfo"},
    "Bifrost.BifrostCurl": {"curl_cffi", "curl_cffi.curl", "httpx", "socket"},     # connecting as Chrome does (Eidolon's decision SH3); httpx only reads the headers
    "Bifrost.BifrostCookies": {"httpx"},        # its cookie jar; it sends nothing
    "Bifrost.BifrostDNS": {"dns.asyncresolver", "dns.resolver"},
    "Bifrost.BifrostNetworkCheck": {"dns.asyncquery"},
    # its own sockets, for speed; asks the gate before every lookup (Bifrost's decision BF1). dns.resolver only reads /etc/resolv.conf
    "Huginn.HuginnEngine": {"socket", "create_datagram_endpoint", "open_connection", "getaddrinfo", "dns.resolver"},
    "Huginn.HuginnStub": {"socket", "create_datagram_endpoint"},        # a DNS server on this machine, for tests and the benchmark
    "Huginn.HuginnBench": {"dns.asyncresolver", "dns.resolver"},        # and what asks it
    "common.domains": {"tldextract"},               # the public suffix list it comes with (suffix_list_urls=())
    "Viracocha.ViracochaBox": {"create_subprocess_exec"},       # starts Chrome, in a box without a network. Nothing else may start a browser
    "Skuld.SkuldControl": {"socket"},               # a socket file on this machine
    "Skuld.SkuldModules": {"create_subprocess_exec"},    # starts the modules, which send through Bifrost
    "Skuld.SkuldNotify": {"subprocess"},            # busctl: messages on the desktop
}


def ways_out(source):
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names} & SENDING_MODULES
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = {node.module} | {f"{node.module}.{alias.name}" for alias in node.names}
            found |= (names & SENDING_MODULES) | ({alias.name for alias in node.names} & SENDING_FUNCTIONS)
        elif isinstance(node, ast.Attribute) and node.attr in SENDING_FUNCTIONS:
            found.add(node.attr)
    return found


@pytest.mark.parametrize("module", MODULES)
def test_nothing_sends_in_another_way_than_through_bifrost(module):
    # Bifrost's step F5. The other way round too: an exception that isn't used any more has to go
    package, name = module.split(".")
    assert ways_out((REPO_ROOT / package / f"{name}.py").read_text()) == WAYS_OUT.get(module, set())


@pytest.mark.parametrize("source, found", [
    ("import socket", {"socket"}), ("import json, urllib.request", {"urllib.request"}), ("from urllib import request", {"urllib.request"}),
    ("from urllib.request import urlopen", {"urllib.request", "urlopen"}), ("import httpx as h", {"httpx"}), ("import curl_cffi", {"curl_cffi"}), ("from curl_cffi import requests", {"curl_cffi"}), ("def f():\n    import requests", {"requests"}),
    ("from asyncio import open_connection", {"open_connection"}), ("loop.getaddrinfo('x', 1)", {"getaddrinfo"}), ("os.system('curl x')", {"system"}),
    ("from dns import asyncquery", {"dns.asyncquery"}), ("import urllib.parse, dns.message", set()),
])
def test_the_search_for_ways_out_finds_them(source, found):
    assert ways_out(source) == found


def test_every_part_of_the_project_is_searched():
    # a package that isn't in PACKAGES, or a folder with code inside one, would be left out without a word
    # (folders that start with a dot aren't the project's: .venv, .ua)
    folders = {path.parent.relative_to(REPO_ROOT) for path in REPO_ROOT.glob("*/**/*.py")}
    code = {folder for folder in folders if not {"tests", "scratch", "build"} & set(folder.parts) and not folder.parts[0].startswith(".")}
    assert code == {pathlib.Path(package) for package in PACKAGES}


def test_there_are_no_circular_imports():
    graph = {module: yggdrasil_imports(module) for module in MODULES}
    visiting, done = set(), set()

    def visit(module, path):
        if module in done:
            return
        assert module not in visiting, "circular import: " + " -> ".join(path + [module])
        visiting.add(module)
        for imported in graph[module]:
            visit(imported, path + [module])
        visiting.discard(module)
        done.add(module)

    for module in MODULES:
        visit(module, [])
