# What a module's exit code says, the same for every module (Skuld's decision SK1), so whatever started it knows what happened
# without reading its output. A crash is Python's own 1: a module that crashes can't be counted on to say so itself.
from common.text import safe
import pathlib
import sys

DONE = 0
CRASH = 1
USAGE = 2           # wrong arguments, settings or input: starting it again the same way won't help (argparse's own code too)
STALLED = 3         # the target stopped answering; what was found is saved
NETWORK = 4         # the network can't be used: no internet, or something answers in the resolvers' place
STOPPED = 130       # asked to stop (Ctrl-C, kill, an instruction); what was found is saved


class WrongInput(ValueError):
    """An input file that isn't what it should be: a mistake to report (USAGE), not a crash."""


def usage_error(program: str, message) -> None:
    print(safe(f"{program}: error: {message}"), file=sys.stderr)      # it can quote a file
    sys.exit(USAGE)


def settings_or_exit(program: str, build):
    # build(): the module's config. A setting that is wrong, unknown (a TypeError: no such field) or breaks a target's
    # rules is a one-line message
    try:
        return build()
    except (ValueError, TypeError, FileNotFoundError) as error:
        usage_error(program, error)


def require_files(program: str, *paths) -> None:
    # the input files a run can't start without; None: not given
    for path in paths:
        if path is not None and not pathlib.Path(path).is_file():
            usage_error(program, f"{path} doesn't exist or isn't a file")
