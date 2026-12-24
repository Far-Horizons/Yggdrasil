import sys
import pytest
from Skuld import Skuld
from Skuld.tests.conftest import TARGET, checked, found
from tests.separate_process import run_module


def main(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["skuld", *arguments])
    with pytest.raises(SystemExit) as exit_info:
        Skuld.main()
    return exit_info.value.code


def test_add_makes_the_file_that_run_needs(world, monkeypatch, capsys):
    folder = world.targets / "acme"
    folder.mkdir(parents=True)
    (folder / "target.toml").write_text(TARGET)
    assert main(monkeypatch, "run", "acme", "check") == 2 and "skuld add acme" in capsys.readouterr().err
    assert main(monkeypatch, "add", "acme") == 0 and (folder / "pipeline.toml").exists()
    assert main(monkeypatch, "add", "acme") == 2 and "already exists" in capsys.readouterr().err


def test_run_follows_the_steps_and_sums_them_up(world, monkeypatch, capsys):
    world.target()
    world.modules(Huginn={"writes": found("www.example.com"), "warning": "slow resolver"}, Charon={"writes": checked()})
    assert main(monkeypatch, "run", "acme", "check") == 0
    said = capsys.readouterr()
    assert "acme check: done" in said.out and "huginn: slow resolver" in said.err and "huginn: resolving 5/10" in said.err


@pytest.mark.parametrize("code, expected", [(1, 1), (4, 4), (130, 130)])
def test_the_exit_code_says_how_it_went(world, monkeypatch, code, expected):
    world.target()
    world.modules(Huginn={"code": code})
    assert main(monkeypatch, "run", "acme", "check") == expected


@pytest.mark.parametrize("arguments, message", [
    (("run", "nope", "check"), "no target file"),
    (("run", "acme", "nightly"), "no pipeline called 'nightly'; it has check, full"),
    (("run", "../acme", "check"), "isn't a target's name"),
    (("add", "nope"), "no target file"),
])
def test_what_isnt_there_is_said(world, monkeypatch, capsys, arguments, message):
    world.target()
    assert main(monkeypatch, *arguments) == 2 and message in capsys.readouterr().err


def test_python_m_skuld_starts_it(tmp_path):
    done = run_module("Skuld", "--help", cwd=tmp_path)
    assert done.returncode == 0 and "orchestrator" in done.stdout
