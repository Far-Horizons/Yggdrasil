import pytest
from common.headers import check_headers, header_dict, header_name


def test_good_headers_pass_and_come_back():
    headers = ["X-Bug-Bounty: me", "User-Agent: research-bot/1.0", "X-Empty:"]
    assert check_headers("headers", headers) == headers


@pytest.mark.parametrize("headers, message", [
    ("X-Bug-Bounty: me", "must be a list"),
    (["no colon"], "aren't \"Name: value\""),
    (["Bad Name: x"], "aren't \"Name: value\""),
    (["X-Evil: a\r\nX-Injected: b"], "aren't \"Name: value\""),     # one header can't smuggle in a second
    (["X-Evil: a\rb"], "aren't \"Name: value\""),       # a lone \r too (the pattern's "." refuses only \n by itself)
    ([5], "aren't \"Name: value\""),
])
def test_bad_headers_are_refused_with_the_settings_name(headers, message):
    with pytest.raises(ValueError, match=message) as error:
        check_headers("rules.headers", headers)
    assert str(error.value).startswith("rules.headers")


def test_header_names_compare_in_lower_case():
    assert header_name("X-Bug-Bounty: me") == "x-bug-bounty"


def test_header_dict_keeps_the_last_of_two_with_the_same_name():
    assert header_dict(["A: 1", "B: 2", "A:  3", "Empty:"]) == {"A": "3", "B": "2", "Empty": ""}


@pytest.mark.parametrize("header, value", [("X-A: me ", "me"), ("X-A:\tme\t", "me"), ("X-A:me", "me"), ("X-A: a b", "a b"), ("X-A:", ""), ("X-A:   ", "")])
def test_spaces_around_a_value_arent_part_of_it(header, value):
    # with one behind it, every request to the target failed
    assert header_dict(check_headers("headers", [header])) == {"X-A": value}


@pytest.mark.parametrize("header", ["X-A: Jos\u00e9", "X-A: \u201cme\u201d", "X-A: a\x00b", "X-A: a\x7f", "X-A: a\nb", "X-A: a\n", "X-A: a\r"])
def test_what_a_header_cant_hold_is_refused(header):
    with pytest.raises(ValueError, match="characters a header can't hold"):
        check_headers("headers", [header])
