import pathlib
import pytest
from Bifrost.BifrostPauses import Pauses

ADDRESS, OTHER = "2001:db8::1", "192.0.2.7"
DAY = 86_400


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


def pauses(tmp_path, clock=None, longest=DAY) -> Pauses:
    return Pauses(tmp_path / "limits", longest, clock or Clock())


def test_what_one_was_told_another_process_knows(tmp_path):
    clock = Clock()
    pauses(tmp_path, clock).rest([ADDRESS, "www.example.com"], 300)
    other = pauses(tmp_path, clock)
    assert (other.left([ADDRESS]), other.left(["www.example.com", OTHER]), other.left([OTHER]), other.left([])) == (300, 300, 0, 0)
    clock.now += 299
    assert other.left([ADDRESS]) == 1
    clock.now += 1
    assert other.left([ADDRESS]) == 0
    assert sorted(path.name for path in (tmp_path / "limits" / "rest").iterdir()) == [ADDRESS, "www.example.com"]


def test_the_longest_of_several_counts_and_a_shorter_one_doesnt_replace_it(tmp_path):
    one = pauses(tmp_path)
    one.rest([ADDRESS], 300)
    one.rest([ADDRESS, OTHER], 30)
    assert (one.left([ADDRESS]), one.left([OTHER]), one.left([OTHER, ADDRESS])) == (300, 30, 300)
    one.rest([OTHER], 60)
    assert one.left([OTHER]) == 60


def test_a_server_gets_no_more_than_the_setting(tmp_path):
    clock = Clock()
    pauses(tmp_path, clock).rest([ADDRESS], 10 ** 9)
    clock.now += 100
    assert [pauses(tmp_path, clock, longest).left([ADDRESS]) for longest in (DAY, 3600, 100, 50)] == [DAY - 100, 3500, 0, 0]     # another setting counts at once


def test_told_again_the_time_starts_again(tmp_path):
    # it asks for more than it gets: every 429 is a new beginning
    clock = Clock()
    one = pauses(tmp_path, clock, 3600)
    one.rest([ADDRESS], 10 ** 9)
    clock.now += 3000
    one.rest([ADDRESS], 10 ** 9)
    assert one.left([ADDRESS]) == 3600


def test_when_the_clock_was_put_back_it_is_no_pause_and_is_written_over(tmp_path):
    clock = Clock()
    one = pauses(tmp_path, clock)
    one.rest([ADDRESS], 300)
    clock.now -= 1
    assert one.left([ADDRESS]) == 301           # that little is only rounding
    clock.now -= 100
    assert one.left([ADDRESS]) == 0
    one.rest([ADDRESS], 5)
    assert one.left([ADDRESS]) == 5


@pytest.mark.parametrize("text", ["", "soon", "1000300", "nan 1000300", "1000000 nan", "-inf 1000300", "inf inf", "1000000 1000300 5", "a b"])
def test_a_file_that_isnt_ours_is_no_pause_and_is_written_over(tmp_path, text):
    one = pauses(tmp_path)
    one.rest([ADDRESS], 5)
    (tmp_path / "limits" / "rest" / ADDRESS).write_text(text)
    assert one.left([ADDRESS]) == 0
    one.rest([OTHER], 300)
    assert one.left([ADDRESS, OTHER]) == one.left([OTHER, ADDRESS]) == 300          # and it doesn't hide a real one
    one.rest([ADDRESS], 5)
    assert one.left([ADDRESS]) == 5


@pytest.mark.parametrize("name", ["", ".", "..", "../x", "/etc/passwd", "a/b"])
def test_only_a_plain_name_becomes_a_file(tmp_path, name):
    one = pauses(tmp_path)
    one.rest([name], 300)
    assert one.left([name]) == 0 and not (tmp_path / "limits").exists()


def test_without_a_target_there_is_nobody_to_share_with():
    one = Pauses(None, DAY)
    one.rest([ADDRESS], 300)
    assert one.left([ADDRESS]) == 0 and not pathlib.Path("rest").exists()
