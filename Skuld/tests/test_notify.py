import subprocess
import pytest
from Skuld import SkuldNotify
from Skuld.SkuldNotify import Notifier, news, standing_findings


def one(name="a.example.com", target="x.net", kind="dangling"):
    return (name, kind, target)


def test_only_what_is_new_or_more_serious_is_news():
    before = {one(): "needs_review", one("b.example.com"): "claimable"}
    assert news("acme", before, before) is None
    assert news("acme", before, {one("b.example.com"): "needs_review"}) is None          # it got better
    assert news("acme", before, {one(): "edge_case"}) == ("acme: takeover candidates, 1 edge case", "edge case: a.example.com → x.net", False)


def test_the_most_serious_comes_first_and_the_rest_is_counted():
    after = {one(f"n{i}.example.com"): "needs_review" for i in range(6)} | {one("z.example.com"): "claimable"}
    title, text, urgent = news("acme", {}, after)
    assert title == "acme: takeover candidates, 1 claimable, 6 to review" and urgent
    assert text.splitlines()[0] == "claimable: z.example.com → x.net" and text.splitlines()[-1] == "and 2 more" and len(text.splitlines()) == 6


def test_a_name_pointing_somewhere_else_is_a_new_finding():
    assert news("acme", {one(): "claimable"}, {one(target="y.net"): "claimable"}) is not None


def test_without_a_store_there_are_no_findings(world):
    assert standing_findings("acme") == {}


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
