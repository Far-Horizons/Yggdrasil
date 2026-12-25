# Telling me what a run without a spectator would otherwise keep to itself (decision OR12): a message on the desktop.
# Until there is a Notifications module; then only Notifier changes.
from Skuld.SkuldPipeline import CHANGES, STEPS
from Skuld.SkuldRunner import PipelineResult
from common.text import plain, safe
import html
import json
import pathlib
import subprocess


class Notifier:
    """notifier(title, text, urgent) shows a message on the desktop. It never fails: a message that can't be shown is no
    reason to stop anything, and everything it says is in Skuld's own output too."""

    COMMAND = ["busctl", "--user", "--", "call", "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "Notify"]

    def __init__(self, on: bool = True):
        self.on = on

    def __call__(self, title: str, text: str = "", urgent: bool = False) -> None:
        if not self.on:
            return
        # what the call takes: the program, a message it replaces (0: none), an icon, title, text, buttons (0), hints (1:
        # the urgency, 2 stays on screen until it's read), and how long to show it (-1: up to the desktop).
        # The text is read as markup, and it can hold names from a target: escaped
        message = ["susssasa{sv}i", "Skuld", "0", "", plain(title), html.escape(safe(text), quote=False), "0", "1", "urgency", "y", "2" if urgent else "1", "-1"]
        try:
            subprocess.run([*self.COMMAND, *message], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


def message_about(result: PipelineResult) -> tuple[str, str, bool] | None:
    # what a pipeline's Argus step found worth telling (Argus's decision AG7): title, text, urgent. None: nothing, or no
    # such step. What is worth it is up to Argus; this only passes it on
    return next((message_in(step.folder) for step in result.steps if STEPS[step.step].makes == CHANGES and step.has_results), None)


def message_in(folder: pathlib.Path) -> tuple[str, str, bool] | None:
    # the same for one run folder; None too when it holds something else than a report
    path = folder / f"{CHANGES}.json"
    message = json.loads(path.read_text())["message"] if path.is_file() else None
    return (message["title"], message["text"], message["urgent"]) if message is not None else None
