import pytest
from common.settings import check_resolvers, read_settings


def test_the_own_file_may_be_missing_and_a_named_one_may_not(tmp_path):
    own, named = tmp_path / "own.json", tmp_path / "named.json"
    assert read_settings(None, own) == {}
    with pytest.raises(FileNotFoundError):
        read_settings(named, own)
    own.write_text('{"a": 1}')
    named.write_text('{"b": 2}')
    assert (read_settings(None, own), read_settings(str(named), own)) == ({"a": 1}, {"b": 2})


@pytest.mark.parametrize("text, message", [("{", "own.json isn't valid JSON: Expecting"), ("", "isn't valid JSON"), ("[1]", "own.json needs to hold settings"), ("null", "needs to hold settings")])
def test_a_broken_file_says_which_one(tmp_path, text, message):
    (tmp_path / "own.json").write_text(text)
    for cfg_path in (None, tmp_path / "own.json"):
        with pytest.raises(ValueError, match=message):
            read_settings(cfg_path, tmp_path / "own.json")


@pytest.mark.parametrize("addresses, message", [([], "at least one"), (None, "at least one"), ("1.1.1.1", "at least one"), (["1.1.1.1", "dns.example.com", None], "resolvers contains 'dns.example.com', None, which isn't an IP address"), ([16843009], "16843009, which")])
def test_a_list_of_resolvers_that_isnt_right(addresses, message):
    with pytest.raises(ValueError, match=message):
        check_resolvers("resolvers", addresses)


def test_a_list_of_resolvers_that_is():
    check_resolvers("resolvers", ["192.0.2.1", "2001:db8::1"])
