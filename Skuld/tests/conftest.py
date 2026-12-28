# A world for Skuld's tests: a targets folder, a store, and fake modules, all in a temporary folder. The processes are
# real, and so are Mimir and Argus, which only work with that store; none of them can reach the network (tests/separate_process.py).
import json
import sys
import tempfile
import pytest
from Heimdall import HeimdallConfig
from Mimir import MimirConfig
from Mimir.tests.helpers import entry, resolved_json, takeover_json
from Skuld import SkuldConfig, SkuldModules
from Skuld.SkuldPipeline import load_plan
from Skuld.SkuldQueue import to_text, utc_now
from tests.separate_process import REPO_ROOT, environment

TARGET = '''rules_checked = 2026-12-22
[scope]
include = ["*.example.com", "example.com"]
[rules]
allowed = ["dns", "http"]
[rules.rate_limits]
http = 10
dns = 200
'''


# only the two that look at the target; the tests about Argus ask for it themselves
PIPELINES = '''[pipelines.check]
every = "6h"
steps = ["huginn", "charon"]
[pipelines.full]
every = "7d"
steps = ["proteus", "charon"]
'''


class World:
    def __init__(self, tmp_path):
        self.targets, self.db, self.control = tmp_path / "targets", tmp_path / "y.db", tmp_path / "fakes.json"
        self.control.write_text("{}")
        # a resolver list that was fetched just now, so nothing fetches one
        self.resolvers = tmp_path / "resolvers.txt"
        self.resolvers.write_text(resolver_list(600))
        self.resolvers.with_name("resolvers.txt.json").write_text(json.dumps({"fetched_at": to_text(utc_now()), "url": "https://public-dns.info/nameservers.txt"}))

    def target(self, name="acme", pipelines=None, known=("www.example.com",)):
        folder = self.targets / name
        folder.mkdir(parents=True)
        (folder / "target.toml").write_text(TARGET)
        (folder / "pipeline.toml").write_text(PIPELINES if pipelines is None else pipelines)
        (folder / "known.txt").write_text("\n".join(known))
        return load_plan(folder)

    def modules(self, **behaviour):
        self.control.write_text(json.dumps(behaviour))

    def calls(self):
        path = self.control.with_name("fakes.json.calls")
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def resolver_list(count, start=0):
    return "".join(f"198.18.{n // 256}.{n % 256}\n" for n in range(start, start + count))


def found(*names, at="2026-12-24T10:00:00Z", **lists):
    # what a resolving module writes when these names exist
    return resolved_json(generated_at=at, resolved=[entry(name) for name in names], **lists)


def checked(at="2026-12-24T10:05:00Z", read_at="2026-12-24T10:00:00Z", **more):
    return takeover_json(generated_at=at, read_at=read_at, **more)


@pytest.fixture
def world(tmp_path, monkeypatch):
    world = World(tmp_path)
    # a short path: a socket's can't be longer than about 100 characters
    with tempfile.TemporaryDirectory(prefix="skuld-") as short:
        monkeypatch.setenv("XDG_RUNTIME_DIR", short)
        yield from _set_up(world, tmp_path, monkeypatch)


def _set_up(world, tmp_path, monkeypatch):
    for module, name, settings in ((SkuldConfig, "SKULD_CONFIG", {"db_path": str(tmp_path / "skuld.db"), "resolvers_path": str(world.resolvers)}), (MimirConfig, "MIMIR_CONFIG", {"db_path": str(world.db)}), (HeimdallConfig, "HEIMDALL_CONFIG", {"targets_path": str(world.targets)})):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(settings))
        monkeypatch.setattr(module, name, path)
        monkeypatch.setenv(f"TEST_{name}", str(path))

    def command(module):
        if module == "Mimir":
            return [sys.executable, str(REPO_ROOT / "Skuld" / "tests" / "mimir_here.py")]
        if module == "Argus":
            return [sys.executable, str(REPO_ROOT / "Skuld" / "tests" / "argus_here.py")]
        return [sys.executable, str(REPO_ROOT / "Skuld" / "tests" / "fake_module.py"), module]
    monkeypatch.setattr(SkuldModules, "module_command", command)
    monkeypatch.setenv("PYTHONPATH", environment()["PYTHONPATH"])
    monkeypatch.setenv("FAKE_MODULES", str(world.control))
    yield world
