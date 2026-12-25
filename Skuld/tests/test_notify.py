import json
import subprocess
import pytest
from Skuld import SkuldNotify
from Skuld.SkuldNotify import Notifier, message_about
from Skuld.SkuldRunner import PipelineResult, StepResult


def ended(tmp_path, message, outcome="done", step="argus"):
    (tmp_path / "changes.json").write_text(json.dumps({"format": "changes", "message": message}))
    return PipelineResult("acme", "check", [StepResult("huginn", "done", folder=tmp_path), StepResult(step, outcome, folder=tmp_path)])


def test_argus_says_what_is_worth_a_message(tmp_path):
    told = {"title": "acme: 1 gone", "text": "gone: a.example.com", "urgent": False}
    assert message_about(ended(tmp_path, told)) == ("acme: 1 gone", "gone: a.example.com", False)
    assert message_about(ended(tmp_path, None)) is None


def test_without_a_report_there_is_no_message(tmp_path):
    told = {"title": "x", "text": "y", "urgent": True}
    assert message_about(ended(tmp_path, told, step="charon")) is None and message_about(ended(tmp_path, told, outcome="crashed")) is None
    assert message_about(PipelineResult("acme", "check", [StepResult("argus", "skipped")])) is None


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda command, **more: calls.append(command))
    return calls


def test_the_message_is_escaped_and_no_text_can_be_an_option(sent):
    Notifier()("--title", "<b>x</b> & y", urgent=True)
    (command,) = sent
    assert command[:4] == ["busctl", "--user", "--", "call"] and "&lt;b&gt;x&lt;/b&gt; &amp; y" in command and command[-2:] == ["2", "-1"]


def test_turned_off_it_sends_nothing(sent):
    Notifier(on=False)("title")
    assert sent == []


@pytest.mark.parametrize("error", [FileNotFoundError("busctl"), subprocess.TimeoutExpired("busctl", 5)])
def test_a_message_that_cant_be_shown_is_no_problem(monkeypatch, error):
    def fail(*args, **more):
        raise error
    monkeypatch.setattr(SkuldNotify.subprocess, "run", fail)
    Notifier()("title", "text")


def test_a_message_holds_nothing_that_could_make_it_look_like_something_else(sent):
    Notifier()("acme\u202e", "one\x1b[2J\ntwo")
    assert "acme" in sent[0] and "one[2J\ntwo" in sent[0]
