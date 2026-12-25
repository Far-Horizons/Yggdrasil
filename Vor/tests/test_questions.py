import pytest
from Vor.VorQuestions import more_in_scope, questions_for


@pytest.mark.parametrize("scope, exclude, questions", [
    (["*.example.com"], None, ["example.com"]),
    (["*.example.com", "example.com"], None, ["example.com"]),
    (["www.example.com"], None, []),                                            # an exact host is one name, and known
    (["*.dev.example.com"], None, ["dev.example.com"]),                         # not example.com: the rest of it is none of ours
    (["*.a.dev.example.com", "*.dev.example.com", "*.example.com"], None, ["example.com"]),
    (["*.dev.example.com", "*.example.net", "*.example.com"], None, ["example.com", "example.net"]),
    (["*.dev.example.com", "*.notdev.example.com"], None, ["dev.example.com", "notdev.example.com"]),
    (["*.example.com", "*.dev.example.com"], ["*.dev.example.com"], ["example.com"]),
    (["*.badexample.com", "*.example.com"], None, ["badexample.com", "example.com"]),
])
def test_what_is_asked_about(scope, exclude, questions):
    assert questions_for(scope, exclude) == questions


@pytest.mark.parametrize("before, now, more", [
    ((["*.example.com"], []), (["*.example.com"], []), False),
    ((["*.example.com"], ["vpn.example.com"]), (["*.example.com"], []), True),                          # an exclusion is gone
    ((["*.example.com"], ["vpn.example.com"]), (["*.example.com"], ["*.example.com"]), False),
    ((["*.example.com"], ["*.vpn.example.com"]), (["*.example.com"], ["a.vpn.example.com"]), True),     # and a smaller one came in its place
    ((["*.example.com"], []), (["*.example.com"], ["vpn.example.com"]), False),
    ((["*.dev.example.com"], []), (["*.example.com"], []), True),
    ((["*.example.com"], []), (["*.dev.example.com"], []), False),
    ((["*.example.com"], ["x.example.net"]), (["*.example.com", "*.example.net"], []), False),          # another domain
    ((["*.dev.example.com"], []), (["*.dev.example.com", "example.com"], []), False)])
def test_whether_more_of_a_domain_is_in_scope(before, now, more):
    domain = "example.com" if before[0] != ["*.dev.example.com"] or now[0] == ["*.example.com"] else "dev.example.com"
    assert more_in_scope(domain, before, now) == more
