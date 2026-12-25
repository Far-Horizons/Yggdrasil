import os
import queue
import threading
import pytest
from common.instructions import STOP, Instructions


@pytest.fixture
def told():
    # an Instructions on a pipe: told.write(...) is what the one in control sends; told.next() what came of it
    read_end, write_end = os.pipe()

    class Told:
        happened = queue.Queue()

        def write(self, text):
            os.write(write_end, text.encode())

        def hang_up(self):
            os.close(write_end)

        def next(self):
            return self.happened.get(timeout=5)
    made = Told()
    Instructions({STOP: lambda: made.happened.put("stop"), "pause": lambda: made.happened.put("pause")}, problem=made.happened.put, fd=read_end)
    yield made
    try:
        os.close(write_end)
    except OSError:
        pass
    # the thread stops when that is closed. Only then the other end: the next test's pipe gets the same number, and a thread that
    # was still busy would read what is meant for that one
    for thread in threading.enumerate():
        if thread.name == "instructions":
            thread.join(5)
    os.close(read_end)


def test_an_instruction_is_followed(told):
    told.write('{"do": "stop"}\n')
    assert told.next() == "stop"


def test_instructions_come_in_pieces_and_several_at_once(told):
    told.write('{"do": "pause"}\n\n{"do": "st')
    assert told.next() == "pause"           # so the half line has been read by now, on its own
    told.write('op"}\n{"do": "pause"}\n')
    assert (told.next(), told.next()) == ("stop", "pause")


@pytest.mark.parametrize("line", ["stop", '{"do": "dance"}', '{"what": "stop"}', '["stop"]', "\xff"])
def test_what_isnt_an_instruction_is_reported_and_the_next_one_still_followed(told, line):
    told.write(line + '\n{"do": "stop"}\n')
    assert told.next().startswith("not an instruction this module knows: ") and told.next() == "stop"


def test_when_the_one_in_control_is_gone_that_means_stop(told):
    told.hang_up()
    assert told.next() == "stop"
