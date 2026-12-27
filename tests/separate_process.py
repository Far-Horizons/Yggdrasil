# For tests that start a module the way a terminal does. Every such test goes through run_module, so the process it
# starts can't send any traffic (no_network/sitecustomize.py). The exception is a script that has to use the network for real:
# run_sealed starts it where there is none.
import os
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).parent.parent
NO_NETWORK = REPO_ROOT / "tests" / "no_network"


def environment() -> dict[str, str]:
    # REPO_ROOT stands in for the editable install
    return os.environ | {"PYTHONPATH": os.pathsep.join([str(NO_NETWORK), str(REPO_ROOT)])}


def run_module(module: str, *arguments: str, cwd) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", module, *arguments], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, env=environment())


def run_sealed(script: pathlib.Path, *arguments: str, timeout: float) -> subprocess.CompletedProcess:
    # unshare: a user, a network and a file system of its own. The network is empty, so whatever the script builds in it (the
    # tunnel's made-up internet, in deploy/vps/tests) can't reach a real one, and nothing it mounts changes this computer
    return subprocess.run(["unshare", "--map-root-user", "--net", "--mount", sys.executable, str(script), *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
