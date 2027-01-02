# The box: reading one text in a process of its own, with a limit on time and memory (decision RD1). A page can be made to choke whoever reads
# it: 200 KB of open brackets kept the parser busy for 21 seconds. A process can be ended, whatever it is doing; a function can't.
#
# A Box has one process, which reads one text after another, and is started again after one that went wrong. What goes wrong costs that text,
# never the run: it is read once more, only as text. Several boxes are used side by side, each by one thread.
#
# What comes back is JSON and not Python's own pickle: the process has read something hostile, and a pickle can run code in who opens it.
from Seshat.SeshatFound import Found
from Seshat.SeshatReader import Text, read, read_as_text
import dataclasses
import json
import multiprocessing
import resource

MB = 1024 * 1024
WELL = "well"
SLOW, LARGE, DIED, MISTAKE = "slow", "large", "died", "mistake"
GRACE = 5.0                 # seconds for a process that was told to end


class Box:
    """Used as `with Box(20, 1024) as box`, by one thread. time: seconds for one text. memory: in MB."""

    def __init__(self, time: float, memory: int, start: float = 60.0):
        self.time, self.memory, self.start = time, memory, start       # start: seconds a process may take to be ready
        self.started = 0                    # processes, for who wants to know
        self._process = self._pipe = None

    def __enter__(self) -> "Box":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def read(self, text: Text, domains: tuple[str, ...]) -> tuple[list[Found], list[str]]:
        """What it mentions, and what has to be said about that: the text couldn't be read as it should."""
        how, found = self._ask(text, domains, as_text=False)
        if how == WELL:
            return found, []
        why = {SLOW: f"reading it took longer than {self.time:g} seconds", LARGE: f"reading it took more than {self.memory:,} MB of memory", DIED: "what reads it crashed on it"}.get(how, f"a mistake in Seshat ({how})")
        how, found = self._ask(text, domains, as_text=True)
        if how == WELL:
            return found, [f"{why}, so it was only searched as text"]
        return [], [f"{why}, and it couldn't be searched as text either"]

    def _ask(self, text: Text, domains: tuple[str, ...], as_text: bool) -> tuple[str, list[Found]]:
        try:
            pipe = self._ready()
            pipe.send((dataclasses.astuple(text), domains, as_text))
            if not pipe.poll(self.time):
                self._end()
                return SLOW, []
            answer = json.loads(pipe.recv_bytes())
        except (EOFError, OSError):         # it is gone
            self._end()
            return DIED, []
        if "found" not in answer:
            self._end()                     # after running out of memory it can't be counted on
            return answer["problem"], []
        return WELL, [Found(what, written, found_as, base, method, tuple(parameters)) for what, written, found_as, base, method, parameters in answer["found"]]

    def _ready(self):
        if self._process is None or not self._process.is_alive():
            self._end()
            # spawn: a clean process. A copy of this one would have its threads, its open files and everything it knows
            context = multiprocessing.get_context("spawn")
            self._pipe, other = context.Pipe()
            self._process = context.Process(target=work, args=(other, self.memory), daemon=True)
            self._process.start()
            self.started += 1
            other.close()
            if not self._pipe.poll(self.start):
                raise EOFError("it never got ready")
            self._pipe.recv_bytes()         # it is ready, so its start isn't taken from a text's time
        return self._pipe

    def _end(self) -> None:
        if self._process is not None:
            self._process.kill()
            self._process.join(GRACE)
            self._process.close()
            self._pipe.close()
        self._process = self._pipe = None

    def close(self) -> None:
        self._end()


def work(pipe, memory: int) -> None:
    """What the process does, until it is ended."""
    resource.setrlimit(resource.RLIMIT_AS, (memory * MB, memory * MB))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))        # no large files left behind by a crash
    pipe.send_bytes(b"ready")
    while True:
        try:
            text, domains, as_text = pipe.recv()
        except EOFError:                    # whoever started it is gone
            return
        try:
            found = (read_as_text if as_text else read)(Text(*text), tuple(domains))
            answer = {"found": [dataclasses.astuple(one) for one in found]}
        except MemoryError:
            answer = {"problem": LARGE}
        except Exception as error:          # something nobody thought of
            answer = {"problem": f"{MISTAKE}: {type(error).__name__}: {error}"[:300]}
        pipe.send_bytes(json.dumps(answer).encode())
