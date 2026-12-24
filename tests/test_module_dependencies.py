import ast
import pathlib
import pytest

# Which Yggdrasil file imports which. These tests read the import lines (no module is run), so they guard the
# boundaries: between the modules (Proteus -> Huginn -> common, never the other way round; Charon -> common, reading
# Huginn's output only as a file) and between the
# submodules inside a module. A change that adds an import in the wrong direction fails here.

REPO_ROOT = pathlib.Path(__file__).parent.parent
PACKAGES = ["common", "Huginn", "Proteus", "Charon", "Heimdall", "Mimir", "Skuld"]     # the Yggdrasil packages; every .py file in them is a module, e.g. "common.scope"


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
def test_charon_imports_only_common_and_heimdall(module):
    # Charon reads the resolved.json Huginn and Proteus write, so it never needs their code (Charon's decision T2); Heimdall holds
    # it to a target's rules, like every module
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Charon.", "common.", "Heimdall."))} == set()


@pytest.mark.parametrize("module", modules_in("Huginn") + modules_in("Proteus") + modules_in("Charon"))
def test_only_the_command_lines_import_heimdall(module):
    # a target is applied where the settings are built (each module's CLI); the rest of a module only sees its config,
    # so it works the same with or without a target
    if not module.endswith("CLI"):
        assert {name for name in yggdrasil_imports(module) if name.startswith("Heimdall.")} == set()


@pytest.mark.parametrize("module", modules_in("Huginn") + modules_in("Proteus"))
def test_nothing_imports_charon(module):
    # Proteus calling Charon is for later (Charon's decision T10); until then nothing depends on it
    assert {name for name in yggdrasil_imports(module) if name.startswith("Charon.")} == set()


@pytest.mark.parametrize("module", modules_in("Heimdall"))
def test_heimdall_imports_only_common(module):
    # every module will import Heimdall to be held to a target's rules, so Heimdall can't depend on any of them
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Heimdall.", "common."))} == set()


@pytest.mark.parametrize("module", modules_in("Mimir"))
def test_mimir_imports_only_heimdall_and_common(module):
    # Mimir reads the modules' output files, never their code (the project plan's decision S1); Heimdall gives it the target
    assert {name for name in yggdrasil_imports(module) if not name.startswith(("Mimir.", "Heimdall.", "common."))} == set()


@pytest.mark.parametrize("module", [m for m in MODULES if not m.startswith("Mimir.")])
def test_only_mimir_imports_it_or_touches_a_database(module):
    # the project plan's decision S1: only Mimir writes the database; readers will get its query API (Mimir's ST7), not sqlite3 of their own
    package, name = module.split(".")
    source = (REPO_ROOT / package / f"{name}.py").read_text()
    # Skuld reads the store through its query API, and leaves the writing to the `mimir` command
    allowed = {"Mimir.MimirQuery", "Mimir.MimirConfig"} if package == "Skuld" else set()
    assert {imported for imported in yggdrasil_imports(module) if imported.startswith("Mimir.")} <= allowed
    # Skuld has a database of its own, for its queue (Skuld's decision SK2)
    assert "import sqlite3" not in source or module == "Skuld.SkuldQueue"


@pytest.mark.parametrize("module", modules_in("Skuld"))
def test_skuld_runs_the_scanning_modules_and_never_imports_them(module):
    # Skuld's decision OR2: each step is a process, so a crash in a module can't take Skuld down
    assert not {name for name in yggdrasil_imports(module) if name.startswith(("Huginn.", "Proteus.", "Charon."))}


@pytest.mark.parametrize("module", [m for m in MODULES if not m.startswith("Skuld.")])
def test_nothing_imports_skuld(module):
    assert not {name for name in yggdrasil_imports(module) if name.startswith("Skuld.")}


@pytest.mark.parametrize("module", modules_in("common"))
def test_common_imports_nothing_from_the_modules(module):
    # common is shared by every module, so it can't depend on any of them
    assert {name for name in yggdrasil_imports(module) if not name.startswith("common.")} == set()


@pytest.mark.parametrize("module", ["common.console", "common.scope", "common.headers", "common.exit_codes", "common.events", "common.instructions", "common.stopping", "Charon.CharonResults", "Heimdall.HeimdallTarget"])
def test_building_blocks_import_no_other_yggdrasil_module(module):
    # these know nothing about the pipeline, so anything can use them
    assert yggdrasil_imports(module) == set()


def test_the_network_check_only_needs_the_address_lists():
    assert yggdrasil_imports("common.network_check") == {"common.networks"}


def test_huginns_results_only_add_what_an_exit_code_means():
    assert yggdrasil_imports("Huginn.HuginnResults") == {"common.exit_codes"}


def test_domain_helpers_stay_about_domain_names():
    assert yggdrasil_imports("common.domains") <= {"common.scope"}


def test_scope_settings_only_need_the_scope_and_domain_helpers():
    assert yggdrasil_imports("common.scope_settings") <= {"common.scope", "common.domains"}


def test_the_pacer_only_needs_the_console():
    assert yggdrasil_imports("Huginn.HuginnPacer") == {"common.console"}


def test_io_depends_on_the_result_shape_not_on_the_resolver():
    assert "Huginn.HuginnResults" in yggdrasil_imports("Huginn.HuginnIO")
    assert "Huginn.HuginnResolver" not in yggdrasil_imports("Huginn.HuginnIO")


def test_proteus_io_knows_nothing_about_resolving():
    # writing the results is Huginn's job now
    assert not {name for name in yggdrasil_imports("Proteus.ProteusIO") if name.startswith("Huginn.")}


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
