import sys
from Skuld import SkuldInstall
from Skuld.tests.test_skuld import main
from tests.separate_process import REPO_ROOT       # the paths the unit has to name


def test_install_writes_the_unit_and_says_how_to_turn_it_on(tmp_path, monkeypatch, capsys, world):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert main(monkeypatch, "install") == 0
    unit = (tmp_path / "config" / "systemd" / "user" / "skuld.service").read_text()
    assert f'ExecStart="{sys.executable}" -m Skuld service\n' in unit and f"WorkingDirectory={REPO_ROOT}\n" in unit
    said = capsys.readouterr().out
    assert "systemctl --user enable --now skuld" in said and "loginctl enable-linger" in said


def test_a_percent_sign_in_a_path_is_escaped(monkeypatch):
    monkeypatch.setattr(SkuldInstall, "REPO_ROOT", "/home/me/100%/Yggdrasil")
    assert "WorkingDirectory=/home/me/100%%/Yggdrasil" in SkuldInstall.unit_text()


def test_the_service_gets_longer_to_stop_than_a_step_does():
    from Skuld.SkuldRunner import STOP_PATIENCE
    limit = next(int(line.split("=")[1]) for line in SkuldInstall.UNIT.splitlines() if line.startswith("TimeoutStopSec="))
    assert limit > 2 * STOP_PATIENCE
