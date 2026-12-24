# What whatever started a run can tell it while it runs (`--output events`): one JSON object per line on stdin.
#   {"do": "stop"}      stop cleanly, and save what was found
# Later: pausing, another rate. An instruction a module doesn't know is reported and ignored.
#
# When stdin closes, the one in control is gone, and that counts as "stop": a scanner nobody controls shouldn't go on
# sending traffic.
import json
import os
import sys
import threading

STOP = "stop"


class Instructions:
    """Reads instructions in a thread of its own and calls handlers[name]() for each. The handlers run in that thread, so
    they may only do what is safe from there (set a flag, or loop.call_soon_threadsafe).
    Reads the file descriptor itself, not sys.stdin: a thread waiting inside sys.stdin's buffer when Python exits makes
    it abort."""

    def __init__(self, handlers: dict, problem, fd: int | None = None):
        # problem(message): where an instruction that can't be followed is reported
        self.handlers, self.problem = handlers, problem
        self.fd = sys.stdin.fileno() if fd is None else fd
        threading.Thread(target=self._read, name="instructions", daemon=True).start()

    def _read(self) -> None:
        waiting = b""
        while True:
            try:
                data = os.read(self.fd, 4096)
            except OSError:
                data = b""
            if not data:
                self.handlers[STOP]()
                return
            *lines, waiting = (waiting + data).split(b"\n")
            for line in lines:
                if line.strip():
                    self._follow(line)

    def _follow(self, line: bytes) -> None:
        try:
            handler = self.handlers.get(json.loads(line)["do"])
        except (ValueError, TypeError, KeyError):
            handler = None
        if handler is None:
            self.problem(f"not an instruction this module knows: {line[:200].decode(errors='replace')}")
        else:
            handler()
