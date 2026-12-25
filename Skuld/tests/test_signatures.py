import asyncio
import sys
import pytest
from Skuld import SkuldModules, SkuldUpdates
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldPipeline import parse_pipeline
from Skuld.SkuldModules import command
from Skuld.SkuldSignatures import SignatureLists
from tests.separate_process import environment

STEPS = ["huginn", "muninn", "kuebiko"]


def pipeline(steps=STEPS, **settings):
    return parse_pipeline("web", {"every": "1d", "steps": steps, **settings})


def lists(answer, on=True, days=7):
    calls = []

    async def fake(module, *arguments, patience):
        calls.append((module, *arguments))
        assert patience == SkuldUpdates.PATIENCE
        if isinstance(answer, Exception):
            raise answer
        return answer
    made = SignatureLists(SkuldConfig(signatures_update=on, signatures_days=days), fake)
    return made, calls


def refresh(made, of=None):
    return asyncio.run(made.refresh(of or pipeline()))


def test_only_when_it_is_on_and_for_a_pipeline_that_uses_them():
    assert SignatureLists(SkuldConfig()).takers(pipeline()) == []
    on = SignatureLists(SkuldConfig(signatures_update=True))
    assert on.takers(pipeline()) == ["kuebiko"] and on.takers(pipeline(["huginn", "muninn"])) == []


def test_kuebiko_is_told_how_old_they_may_be():
    made, calls = lists((0, "webappanalyzer: version of 2026-12-20: 5 signatures\nrecog: no newer version\n", ""), days=3)
    assert refresh(made) == (True, "webappanalyzer: version of 2026-12-20: 5 signatures; recog: no newer version") and made.problem is None
    assert calls == [("Kuebiko", "update", "--older-than", "3")]
    refresh(made, pipeline(kuebiko={"lists_path": "/mine"}))
    assert calls[1] == ("Kuebiko", "update", "--older-than", "3", "--lists-path", "/mine")


def test_nothing_to_do_is_nothing_to_say():
    assert refresh(lists((0, "the lists are less than 7 days old: nothing to do\n", ""))[0]) == (True, "")


@pytest.mark.parametrize("answer, said", [
    ((3, "webappanalyzer: not updated: no answer; the one we have stays\nrecog: no newer version\n", ""), "webappanalyzer: not updated: no answer; the one we have stays"),
    ((2, "", "usage\nkuebiko update: error: something\n"), "kuebiko update: error: something"), ((1, "", ""), "it ended with code 1"),
    (TimeoutError(), "it took longer than 5 minutes"), (OSError("no memory"), "no memory"),
])
def test_what_goes_wrong_is_said_and_remembered_until_it_works(answer, said):
    made, _ = lists(answer)
    assert refresh(made) == (False, said) and made.problem == said
    made.command = lists((0, "", ""))[0].command
    assert refresh(made) == (True, "") and made.problem is None


def test_what_the_modules_say_when_there_is_nothing_to_do_is_what_skuld_looks_for(tmp_path):
    # the two only share these words
    import inspect
    from Huginn import HuginnResolverList
    from Kuebiko import KuebikoUpdate
    assert SkuldUpdates.NOTHING in inspect.getsource(HuginnResolverList.update) and "not updated" in inspect.getsource(HuginnResolverList.update)
    assert SkuldUpdates.NOTHING in inspect.getsource(KuebikoUpdate.update) and "not updated" in inspect.getsource(KuebikoUpdate.update)


# --- running a command (SkuldModules) ---

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    # for the processes started here
    monkeypatch.setenv("PYTHONPATH", environment()["PYTHONPATH"])

def test_a_command_gives_its_code_and_what_it_said(monkeypatch):
    monkeypatch.setattr(SkuldModules, "module_command", lambda module: [sys.executable, "-c", f"import sys; print('{module}', *sys.argv[1:]); print('oh', file=sys.stderr); sys.exit(4)"])
    assert asyncio.run(command("X", "a", "b")) == (4, "X a b\n", "oh\n")


def test_a_command_that_takes_too_long_is_ended(monkeypatch, tmp_path):
    monkeypatch.setattr(SkuldModules, "module_command", lambda module: [sys.executable, "-c", f"import time, pathlib; time.sleep(1.5); pathlib.Path({str(tmp_path / 'late')!r}).write_text('')"])

    async def go():
        with pytest.raises(TimeoutError):
            await command("X", patience=0.3)
        await asyncio.sleep(1.8)
    asyncio.run(go())
    assert not (tmp_path / "late").exists()
