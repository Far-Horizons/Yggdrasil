import pathlib
import pytest
from Vor import VorKeys
from Vor.VorConfig import SOURCES
from Vor.VorKeys import load_keys, readable_by_others

OWN = pathlib.Path(VorKeys.__file__).parent


def keys(tmp_path, text):
    path = tmp_path / "keys.toml"
    path.write_text(text)
    return load_keys(path, SOURCES)


def test_no_file_means_no_keys(tmp_path):
    assert load_keys(tmp_path / "nope.toml", SOURCES) == {}


def test_keys_are_read_and_an_empty_one_counts_as_none(tmp_path):
    assert keys(tmp_path, 'chaos = "abc-123"\notx = ""\n') == {"chaos": "abc-123"}


@pytest.mark.parametrize("text, message", [
    ('chaos = SECRET', "isn't valid TOML"), ('crtsh = "SECRET"', "doesn't know: crtsh"), ('chaos = "SECRET with a space"', "the key for chaos isn't"),
    ('chaos = "SECRET\\n"', "the key for chaos isn't"), ('chaos = "SECRETé"', "the key for chaos isn't"), ('chaos = 5', "the key for chaos isn't"),
    ('chaos = ["SECRET"]', "the key for chaos isn't"),
])
def test_a_file_that_isnt_right_is_refused_without_showing_a_key(tmp_path, text, message):
    with pytest.raises(ValueError, match=message) as error:
        keys(tmp_path, text)
    assert "SECRET" not in str(error.value) and (error.value.__suppress_context__ or error.value.__context__ is None)


@pytest.mark.parametrize("mode, others", [(0o600, False), (0o640, True), (0o604, True)])
def test_who_can_read_the_file(tmp_path, mode, others):
    path = tmp_path / "keys.toml"
    assert not readable_by_others(path)
    path.write_text("")
    path.chmod(mode)
    assert readable_by_others(path) is others


def test_the_example_is_a_file_without_keys_that_names_the_sources():
    text = (OWN / "keys.example.toml").read_text()
    assert load_keys(OWN / "keys.example.toml", SOURCES) == {}
    assert all(f'\n{source} = ""' in text for source in SOURCES if source != "thc")      # which has no keys


def test_git_ignores_the_keys_and_not_the_example():
    ignored = (OWN.parent / ".gitignore").read_text().splitlines()
    assert "keys.toml" in ignored and "keys.example.toml" not in ignored
