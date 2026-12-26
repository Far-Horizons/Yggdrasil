import pytest
from common.fingerprints import distance, packed


def test_how_far_apart():
    one = packed([1.0, 2.0, -3.0])
    assert distance(one, one) == pytest.approx(0, abs=1e-6) and distance(one, packed([10.0, 20.0, -30.0])) == pytest.approx(0, abs=1e-6)      # how large the numbers are says nothing
    assert distance(packed([1.0, 0.0]), packed([0.0, 1.0])) == 1 and distance(packed([1.0, 0.0]), packed([-1.0, 0.0])) == 2
    assert distance(packed([1.0, 0.0]), packed([1.0, 1.0])) == pytest.approx(0.293, abs=0.001) and distance(one, packed([3.0, 1.0, 1.0])) == distance(packed([3.0, 1.0, 1.0]), one)


@pytest.mark.parametrize("other", ["AAAA", "AQ==", "not base64!", "", "\u00e9"])
def test_what_cant_be_compared(other):
    assert distance(packed([1.0, 2.0, 3.0]), other) is None and distance(other, packed([1.0, 2.0, 3.0])) is None


def test_every_number_is_one_byte():
    assert len(packed([0.5] * 384)) == 512 and packed([1.0, -1.0, 0.001]) == "f4EA"
