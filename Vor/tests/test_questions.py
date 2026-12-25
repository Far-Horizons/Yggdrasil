import pytest
from Vor.VorQuestions import questions_for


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
