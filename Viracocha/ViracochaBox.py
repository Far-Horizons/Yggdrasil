# The box around the browser (Eidolon's decision SH6), and starting a browser in it. A page from a stranger runs its scripts in there, so:
#   no network           not even this machine's own services: every file is asked for over the pipe, and Bifrost decides
#   none of my files     only programs, libraries and fonts, and only to read. Its profile is in memory, and gone afterwards
#   a limit on memory    a page that wants more is ended, and never costs the computer
#   Chrome's own sandbox stays on; this is around it
# When a part of the box is missing nothing is started. This is the only place in Yggdrasil that starts a browser (a test holds that).
from Viracocha.ViracochaConfig import ViracochaConfig
import asyncio
import fcntl
import os
import pathlib
import shutil
import tempfile

BOX, LIMITS = "bwrap", "systemd-run"        # the programs the box is made with
MOST_PROCESSES = 1000
NOBODY_SPECIAL = "1000"                     # who the browser is in there: Chrome refuses to be root, which one is in a sealed test

FLAGS = ("--headless", "--remote-debugging-pipe", "--user-data-dir=/tmp/profile", "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
         "--disable-default-apps", "--disable-extensions", "--disable-sync", "--mute-audio", "--hide-scrollbars", "--force-color-profile=srgb",
         # by itself Chrome turns http:// into https://, and an http-only site would look dead
         "--disable-features=HttpsUpgrades,HttpsFirstBalancedModeAutoEnable,Translate,OptimizationHints,MediaRouter")
# without this every page's scripts hear that a program is in control (Eidolon's decision SH21)
AS_A_PERSON = "--disable-blink-features=AutomationControlled"


class NoBrowser(Exception):
    """The browser can't be started, or not safely."""


def program_of(browser: str | pathlib.Path) -> pathlib.Path:
    # /usr/bin/google-chrome leads to a script that starts the "chrome" next to it; in the box that is started directly
    real = pathlib.Path(browser).resolve()
    if not real.is_file():
        raise NoBrowser(f"{browser} isn't there: install Chrome, or set `browser` to where it is")
    beside = real.with_name("chrome")
    return beside if beside.is_file() else real


def command(config: ViracochaConfig, as_browser: bool) -> list[str]:
    """The command that starts the browser in its box."""
    missing = [name for name in (BOX, LIMITS) if shutil.which(name) is None]
    if missing:
        raise NoBrowser(f"{' and '.join(missing)} isn't installed, and without it a page could reach this computer: nothing is opened (on Debian: bubblewrap, systemd)")
    program = program_of(config.browser)
    # what the browser may see: read only. A Chrome in /usr is in there already
    seen = ["--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin", "--ro-bind-try", "/etc/fonts", "/etc/fonts"]
    if not program.is_relative_to("/usr"):
        seen += ["--ro-bind", str(program.parent), str(program.parent)]
    # OOMPolicy=continue: at the limit Linux ends one process, the page that takes the most. By itself systemd would end the whole
    # browser for it, and the desktop would say that the computer's memory is full
    return [LIMITS, "--user", "--scope", "--quiet", "-p", f"MemoryMax={config.browser_memory}M", "-p", "MemorySwapMax=0", "-p", "OOMPolicy=continue", "-p", f"TasksMax={MOST_PROCESSES}", "--",
            BOX, "--unshare-all", "--uid", NOBODY_SPECIAL, "--gid", NOBODY_SPECIAL, "--die-with-parent", "--new-session", *seen,
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/dev/shm", "--clearenv", "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin", "--setenv", "LANG", "en_US.UTF-8", "--",
            str(program), *FLAGS, *([AS_A_PERSON] if as_browser else [])]


class Boxed:
    """A running browser: its process, and the two ends of the pipe it is controlled with."""

    def __init__(self, process: asyncio.subprocess.Process, to_it: int, from_it: int, complaints):
        self.process, self.to_it, self.from_it, self._complaints = process, to_it, from_it, complaints

    def said(self) -> str:
        # the end of what it complained about, for when it doesn't start
        self._complaints.seek(0)
        lines = [line for line in self._complaints.read().decode(errors="replace").splitlines() if line.strip()]
        return lines[-1][:300] if lines else "it said nothing"

    async def end(self) -> None:
        # the box dies with the process that made it, and everything in it as well
        if self.process.returncode is None:
            self.process.kill()
        await self.process.wait()
        self._complaints.close()


async def start(config: ViracochaConfig, as_browser: bool = True) -> Boxed:
    """Starts a browser in its box. It reads what it has to do from file 3 and answers on file 4, as Chrome does with a pipe."""
    line = command(config, as_browser)
    its_in, to_it = os.pipe()
    from_it, its_out = os.pipe()
    # well above 3 and 4, so that putting them there can't overwrite one of them
    ends = [fcntl.fcntl(end, fcntl.F_DUPFD, 10) for end in (its_in, its_out)]

    def in_place():
        os.dup2(ends[0], 3)
        os.dup2(ends[1], 4)
    complaints = tempfile.TemporaryFile()
    try:
        process = await asyncio.create_subprocess_exec(*line, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=complaints, preexec_fn=in_place, pass_fds=(3, 4))
    except OSError as error:
        os.close(to_it)
        os.close(from_it)
        complaints.close()
        raise NoBrowser(f"the browser didn't start: {error}") from None
    finally:
        for end in (its_in, its_out, *ends):
            os.close(end)
    return Boxed(process, to_it, from_it, complaints)
