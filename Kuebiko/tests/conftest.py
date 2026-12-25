import dataclasses
import pytest
from Kuebiko import KuebikoLists
from Kuebiko.KuebikoUpdate import update
from Kuebiko.tests.lists import GitHub


@pytest.fixture
def github(monkeypatch):
    # the made-up lists have a few signatures: too few for a real one
    monkeypatch.setattr(KuebikoLists, "PUBLIC_LISTS", tuple(dataclasses.replace(one, fewest=1) for one in KuebikoLists.PUBLIC_LISTS))
    return GitHub()


@pytest.fixture
def lists_path(tmp_path, github):
    # the made-up lists, as an update puts them there
    assert update(tmp_path / "lists", github, say=lambda text: None)
    return tmp_path / "lists"
