import asyncio
import os
import pathlib
import shutil
import subprocess
import pytest
from Viracocha import ViracochaBox
from Viracocha.ViracochaBox import AS_A_PERSON, NoBrowser, command, program_of, start
from Viracocha.ViracochaConfig import ViracochaConfig

needs_the_box = pytest.mark.skipif(shutil.which("bwrap") is None or shutil.which("systemd-run") is None, reason="needs bubblewrap and systemd")


@pytest.fixture
def chrome(tmp_path):
    # as it is installed: a link to a script, with the program next to it
    folder = tmp_path / "opt" / "chrome"
    folder.mkdir(parents=True)
    for name in ("google-chrome", "chrome"):
        (folder / name).write_text("#!/bin/sh\n")
        (folder / name).chmod(0o755)
    (tmp_path / "google-chrome").symlink_to(folder / "google-chrome")
    return tmp_path / "google-chrome"


def test_the_program_itself_is_started_and_not_the_script_in_front_of_it(chrome, tmp_path):
    assert program_of(chrome) == tmp_path / "opt" / "chrome" / "chrome"
    alone = tmp_path / "chromium"
    alone.write_text("")
    assert program_of(alone) == alone


def test_no_browser_says_what_to_do(tmp_path):
    with pytest.raises(NoBrowser, match="install Chrome, or set `browser`"):
        program_of(tmp_path / "nothing")


@pytest.mark.parametrize("gone", ["bwrap", "systemd-run"])
def test_without_a_part_of_the_box_nothing_is_started(chrome, monkeypatch, gone):
    monkeypatch.setattr(ViracochaBox.shutil, "which", lambda name: None if name == gone else f"/usr/bin/{name}")
    with pytest.raises(NoBrowser, match=f"{gone} isn't installed.*nothing is opened"):
        command(ViracochaConfig(browser=chrome), True)


def test_the_command_keeps_everything_out(chrome, monkeypatch, tmp_path):
    monkeypatch.setattr(ViracochaBox.shutil, "which", lambda name: f"/usr/bin/{name}")
    line = command(ViracochaConfig(browser=chrome, browser_memory=700), True)
    box, browser = line[:line.index(str(tmp_path / "opt/chrome/chrome"))], line[line.index(str(tmp_path / "opt/chrome/chrome")):]
    assert line[0] == "systemd-run" and "MemoryMax=700M" in box and "MemorySwapMax=0" in box and "TasksMax=1000" in box
    assert "--unshare-all" in box and "--share-net" not in box and "--clearenv" in box and "--die-with-parent" in box and "--new-session" in box
    # what it may see of this computer, and nothing of it to write in
    shown = {box[at + 1] for at, word in enumerate(box) if word.startswith("--") and "bind" in word}
    assert shown == {"/usr", "/etc/fonts", str(tmp_path / "opt/chrome")} and not any(word in ("--bind", "--dev-bind") for word in box)
    assert "--remote-debugging-pipe" in browser and not any("no-sandbox" in word or "debugging-port" in word for word in browser)
    assert any("HttpsUpgrades" in word for word in browser)
    assert AS_A_PERSON in browser and AS_A_PERSON not in command(ViracochaConfig(browser=chrome), False)


def test_a_browser_in_usr_is_there_already(monkeypatch):
    monkeypatch.setattr(ViracochaBox.shutil, "which", lambda name: f"/usr/bin/{name}")
    line = command(ViracochaConfig(browser="/usr/bin/env"), True)
    assert line.count("--ro-bind") == 1


def in_the_box(script, memory=400):
    # the same box with a shell in it instead of a browser
    line = command(ViracochaConfig(browser="/usr/bin/env", browser_memory=memory), True)
    at = len(line) - 1 - line[::-1].index("--")
    return subprocess.run([*line[:at + 1], "/usr/bin/sh", "-c", script], capture_output=True, text=True, timeout=30, env=os.environ | {"SECRET": "x"})


@needs_the_box
def test_what_is_in_the_box():
    home = pathlib.Path.home()
    said = in_the_box(f"ls {home} /root /run /var 2>&1; ls / /tmp; echo net; tail -n +3 /proc/net/dev; echo env; env; echo who; /usr/bin/id -u; touch /usr/x 2>&1; ls /proc | grep -c '^[0-9]'").stdout
    seen, network = said.split("net\n")[0], said.split("net\n")[1].split("env\n")[0]
    assert seen.count("No such file") == 4 and [line.split(":")[0].strip() for line in network.splitlines()] == ["lo"]
    assert "SECRET" not in said and "HOME=/tmp" in said and "who\n1000\n" in said
    assert "Read-only file system" in said and int(said.splitlines()[-1]) < 10          # its own processes, and nobody else's


@needs_the_box
def test_more_memory_than_allowed_ends_it_and_nothing_else():
    done = in_the_box("exec /usr/bin/python3 -c 'a = bytearray(900 * 1024 * 1024); print(len(a))'", memory=300)
    assert done.returncode != 0 and done.stdout == ""


@needs_the_box
def test_only_what_takes_too_much_is_ended_and_the_rest_of_the_box_goes_on():
    # the second gives systemd the time to end the rest, which it does by itself (and then the desktop says that the memory is full)
    done = in_the_box("/usr/bin/python3 -c 'a = bytearray(900 * 1024 * 1024); print(len(a))'; echo ended with $?; sleep 1; echo still here", memory=300)
    assert done.stdout == "ended with 137\nstill here\n"


@needs_the_box
def test_a_browser_that_doesnt_start_says_why_and_leaves_nothing(tmp_path, monkeypatch):
    before = len(os.listdir("/proc/self/fd"))
    monkeypatch.setattr(ViracochaBox, "command", lambda config, as_browser: ["/usr/bin/sh", "-c", "echo first >&2; echo no display, or so >&2; exit 3"])

    async def go():
        boxed = await start(ViracochaConfig())
        await boxed.process.wait()
        said = boxed.said()
        await boxed.end()
        os.close(boxed.to_it)
        os.close(boxed.from_it)
        return said
    assert asyncio.run(go()) == "no display, or so" and len(os.listdir("/proc/self/fd")) <= before + 1
    monkeypatch.setattr(ViracochaBox, "command", lambda config, as_browser: ["/nowhere/at/all"])
    with pytest.raises(NoBrowser, match="didn't start"):
        asyncio.run(start(ViracochaConfig()))
    assert len(os.listdir("/proc/self/fd")) <= before + 1


@needs_the_box
def test_it_reads_from_3_and_writes_to_4(monkeypatch):
    monkeypatch.setattr(ViracochaBox, "command", lambda config, as_browser: ["/usr/bin/sh", "-c", "read line <&3; echo \"heard $line\" >&4"])

    async def go():
        boxed = await start(ViracochaConfig())
        os.write(boxed.to_it, b"hello\n")
        await boxed.process.wait()
        said = os.read(boxed.from_it, 100)
        await boxed.end()
        os.close(boxed.to_it)
        os.close(boxed.from_it)
        return said
    assert asyncio.run(go()) == b"heard hello\n"
