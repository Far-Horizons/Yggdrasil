# For tests that start a module the way a terminal does. Every such test goes through run_module, so the process it
# starts can't send any traffic (no_network/sitecustomize.py).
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
