# Starting the service with the computer: a unit file for systemd's part that belongs to this user (decision OR8: systemd
# only keeps the service alive; what runs when is up to Skuld). `skuld install` writes the file, turning it on is up to me.
import os
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).parent.parent
UNIT_NAME = "skuld.service"

# KillMode=mixed: only Skuld is told to stop, and it stops the step that is going on. TimeoutStopSec: the time that takes,
# with what a step gets to save its results (SkuldRunner.STOP_PATIENCE, twice). Code 2 is a mistake in the settings, or
# another Skuld that runs already: starting again won't help
UNIT = '''[Unit]
Description=Skuld, Yggdrasil's orchestrator

[Service]
ExecStart={python} -m Skuld service
WorkingDirectory={folder}
Restart=on-failure
RestartSec=30
RestartPreventExitStatus=2
KillMode=mixed
TimeoutStopSec=180

[Install]
WantedBy=default.target
'''


def unit_path() -> pathlib.Path:
    return pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config") / "systemd" / "user" / UNIT_NAME


def unit_text() -> str:
    # % means something in a unit file, and a path with a space needs quotes in ExecStart
    python, folder = (str(path).replace("%", "%%") for path in (sys.executable, REPO_ROOT))
    return UNIT.format(python=f'"{python}"', folder=folder)


def install() -> list[str]:
    # writes the unit file; returns what to say
    path = unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(unit_text())
    return [f"created {path}", "",
            "start it now, and from now on when you log in:   systemctl --user daemon-reload && systemctl --user enable --now skuld",
            "also while you're not logged in:                 loginctl enable-linger",
            "what it says:                                    journalctl --user -u skuld -f",
            "turn it off again:                               systemctl --user disable --now skuld"]
