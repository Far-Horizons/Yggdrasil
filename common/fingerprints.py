# How alike two pages look, from their fingerprints (Eidolon's decision SH24): a fingerprint is a list of numbers in which a model wrote
# down what a picture looks like, and two that point the same way look alike. Eidolon makes them; Argus compares them too.
import array
import base64
import binascii
import functools
import math


@functools.lru_cache(maxsize=20_000)
def _numbers(fingerprint: str) -> tuple[array.array, float]:
    numbers = array.array("b", base64.b64decode(fingerprint, validate=True))
    return numbers, math.sqrt(sum(number * number for number in numbers))


def packed(values) -> str:
    """Numbers as a fingerprint: each as one byte, which is precise enough to compare them. values: at least one isn't 0."""
    largest = max(abs(value) for value in values)
    return base64.b64encode(array.array("b", [round(value / largest * 127) for value in values]).tobytes()).decode("ascii")


def distance(one: str, other: str) -> float | None:
    """0: the same; 1: nothing in common. None when they can't be compared. Only for two of the same model."""
    try:
        (first, long), (second, wide) = _numbers(one), _numbers(other)
    except (binascii.Error, ValueError):
        return None
    if len(first) != len(second) or not long or not wide:
        return None
    return max(0.0, 1 - sum(a * b for a, b in zip(first, second)) / (long * wide))
