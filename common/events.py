# What a run tells whatever started it (`--output events`, Skuld's decision OR2): one JSON object per line on stdout, as things
# happen. Skuld reads them for its log and its status; later a web interface can show the same. stderr stays free for
# what isn't said on purpose: a traceback.
#
#   {"event": "start", "format": "events", "format_version": 1, "time": "..."}       always the first line
#   {"event": "info" | "warning", "text": "..."}
#   {"event": "title", "text": "..."}
#   {"event": "phase", "name": "resolving", "total": 141149}
#   {"event": "progress", "phase": "resolving", "done": 5000, "total": 141149, "seconds": 12.3, "note": "...", "panels": {...}}
#   {"event": "phase_end", ...}                                                      as progress, at the phase's end
#   {"event": "happened", "kind": "lie", "level": 1, "text": "..."}                  a rate change, a find, ...
#   {"event": "report", "headline": "...", "lines": [...], "sections": [...]}
# Every line has "time" (UTC). As with the files: readers ignore what they don't know, and the version goes up only when
# a reader could misread a line otherwise.
from datetime import datetime, timezone
import json
import sys
import threading
import time

FORMAT, FORMAT_VERSION = "events", 1


class EventStream:
    """Writes the lines. When nobody reads them any more (the one who started this is gone), it falls silent instead of
    raising: the run still has results to save, and it learns that it's alone from its instructions (common.instructions)."""

    def __init__(self, out):
        self.out = out
        self.closed = False
        self.lock = threading.Lock()        # the instructions thread can have something to say too
        self.send("start", format=FORMAT, format_version=FORMAT_VERSION)

    def send(self, event: str, **fields) -> None:
        if self.closed:
            return
        line = {"event": event, "time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")} | fields
        try:
            with self.lock:
                self.out.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
                self.out.flush()        # line by line: a reader sees it when it happens, not when a buffer is full
        except (BrokenPipeError, ValueError):       # ValueError: the stream was closed on this side
            self.closed = True

    # the two every place that prints a message knows (common.console.Console has them too)
    def info(self, message: str) -> None:
        self.send("info", text=message)

    def error(self, message: str) -> None:
        self.send("warning", text=message)


_shared: EventStream | None = None


def event_stream() -> EventStream:
    # the process's one stream, so there is one start line, whichever part speaks first
    global _shared
    if _shared is None or _shared.out is not sys.stdout:
        _shared = EventStream(sys.stdout)
    return _shared


class EventDisplay:
    """A display (see common.display) that sends events instead of drawing anything."""

    def __init__(self, stream: EventStream | None = None, verbose: int = 0, clock=time.monotonic, heartbeat_every: float = 1.0):
        self.stream = stream if stream is not None else event_stream()
        self.level = max(1, verbose)        # the events worth keeping; level 2 (every dropped resolver) only when asked for
        self.clock, self.heartbeat_every = clock, heartbeat_every
        self.panels = None
        self.phase = None                   # (label, progress, note) of the phase that is going on
        self.last_progress = None

    def set_title(self, title: str) -> None:
        self.stream.send("title", text=title)

    def set_panels(self, panels) -> None:
        self.panels = panels

    def info(self, message: str) -> None:
        self.stream.info(message)

    def error(self, message: str) -> None:
        self.stream.error(message)

    def event(self, kind: str, message: str, level: int = 1) -> None:
        if level <= self.level:
            self.stream.send("happened", kind=kind, level=level, text=message)

    def start_phase(self, label: str, progress, describe, note=None) -> None:
        self.phase = (label, progress, note)
        self.last_progress = self.clock()
        self.stream.send("phase", name=label, total=progress.total)

    def tick(self) -> None:
        self._send_progress("progress")

    def heartbeat(self) -> None:
        # for a run without ticks of its own: called often, sends once every heartbeat_every seconds
        if self.phase is not None and self.clock() - self.last_progress >= self.heartbeat_every:
            self._send_progress("progress")

    def end_phase(self) -> None:
        self._send_progress("phase_end")
        self.phase = None

    def _send_progress(self, event: str) -> None:
        if self.phase is None:
            return
        label, progress, note = self.phase
        self.last_progress = self.clock()
        fields = {"phase": label, "done": progress.done, "total": progress.total, "seconds": round(progress.elapsed(), 1)}
        if note is not None and note():
            fields["note"] = note()
        if self.panels is not None:
            # a row is (label, value) or (label, value, style): how it's drawn is up to whoever shows it
            fields["panels"] = {panel.title: {str(row[0]): str(row[1]) for row in panel.rows} for panel in self.panels()}
        self.stream.send(event, **fields)

    def report(self, headline: str, lines: list[str], sections: list) -> None:
        self.stream.send("report", headline=headline, lines=list(lines), sections=[
            {"title": s.title, "header": list(s.header) if s.header else None, "rows": [list(row) for row in s.rows]} for s in sections])

    def close(self) -> None:
        pass
