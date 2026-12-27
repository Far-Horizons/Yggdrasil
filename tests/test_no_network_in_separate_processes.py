import os
import pathlib
import subprocess
import sys
import pytest
from tests.separate_process import REPO_ROOT, environment, run_sealed


@pytest.mark.parametrize("code", [
    # 192.0.2.1 is a documentation address: nothing answers there, even if this guard were broken
    "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sendto(b'x', ('192.0.2.1', 53))",
    "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('192.0.2.1', 53))",
    "socket.create_connection(('192.0.2.1', 443), timeout=1)",
    "socket.getaddrinfo('name.invalid', 80)",
    "from Bifrost import BifrostConnection, BifrostCurl; BifrostConnection.is_public = lambda address: True; BifrostCurl.open_socket('192.0.2.1', 443)",
])
def test_a_process_a_test_starts_cant_send_anything(code):
    done = subprocess.run([sys.executable, "-c", f"import socket; {code}"], capture_output=True, text=True, timeout=30, env=environment())
    assert done.returncode != 0 and "tried to use the network" in done.stderr


def test_a_sealed_script_has_no_network_at_all(tmp_path):
    script = tmp_path / "look.py"
    script.write_text("import os, socket; print([name for _, name in socket.if_nameindex()], os.readlink('/proc/self/ns/net'))")
    said = run_sealed(script, timeout=30).stdout
    assert said.startswith("['lo'] ")
    assert os.readlink("/proc/self/ns/net") not in said     # one of its own, also when these tests run where there is no network already


def test_every_python_process_in_the_tests_is_started_with_the_guard():
    # a test that starts sys.executable by itself would be free to send: it has to use separate_process
    for path in REPO_ROOT.glob("**/tests/**/*.py"):
        if ".venv" in path.parts or path.parent == pathlib.Path(__file__).parent:
            continue
        text = path.read_text()
        assert "sys.executable" not in text or "separate_process" in text, path
