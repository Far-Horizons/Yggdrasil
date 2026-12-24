# Telling me what a run without a spectator would otherwise keep to itself (decision OR12): a message on the desktop.
# Until there is a Notifications module; then only Notifier changes.
from Mimir.MimirConfig import MimirConfig
from Mimir.MimirQuery import VERDICTS, MimirQuery
import html
import subprocess

# worth a message, most serious first, and how each is called in one
NEWS = {"claimable": "claimable", "edge_case": "edge case", "needs_review": "to review"}
SHOWN = 5       # names in one message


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
        message = ["susssasa{sv}i", "Skuld", "0", "", title, html.escape(text, quote=False), "0", "1", "urgency", "y", "2" if urgent else "1", "-1"]
        try:
            subprocess.run([*self.COMMAND, *message], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


def standing_findings(target: str) -> dict[tuple, str]:
    # the store's findings of a target that are worth a message: which finding -> its verdict
    try:
        with MimirQuery(MimirConfig.from_json().db_path) as store:
            return {(found.name, found.kind, found.target): found.verdict for found in store.findings(target) if found.verdict in NEWS}
    except ValueError:
        return {}       # no store yet, or nothing of this target in it


def news(target: str, before: dict[tuple, str], after: dict[tuple, str]) -> tuple[str, str, bool] | None:
    # the message about findings that are new, or more serious than they were: title, text, urgent. None: nothing new
    def seriousness(verdict):
        return VERDICTS.index(verdict) if verdict is not None else len(VERDICTS)
    new = [(verdict, finding) for finding, verdict in after.items() if seriousness(verdict) < seriousness(before.get(finding))]
    if not new:
        return None
    new.sort(key=lambda one: (seriousness(one[0]), one[1][0], str(one[1])))
    counts = [f"{sum(verdict == wanted for verdict, _ in new)} {called}" for wanted, called in NEWS.items() if any(verdict == wanted for verdict, _ in new)]
    lines = [f"{NEWS[verdict]}: {name} → {points_to}" for verdict, (name, _, points_to) in new[:SHOWN]]
    if len(new) > SHOWN:
        lines.append(f"and {len(new) - SHOWN} more")
    return f"{target}: takeover candidates, {', '.join(counts)}", "\n".join(lines), new[0][0] == "claimable"
