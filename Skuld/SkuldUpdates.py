# The lists of others that modules work with, brought up to date: public resolvers (Huginn) and signatures (Kuebiko). Each module
# has an `update` command, which knows how old its list is, where it comes from and what a good one looks like. Skuld only
# says how old it may be, and starts it right before a pipeline that needs it.
from Skuld import SkuldModules
from common.exit_codes import DONE

PATIENCE = 300.0            # seconds an update gets; it takes about 20 at most
NOTHING = "nothing to do"   # what they say when the list isn't old enough yet


async def bring_up_to_date(module: str, days: int, *arguments: str, command=None) -> tuple[bool, str]:
    """Whether it is up to date, and what to say about it ("": nothing happened). command: SkuldModules.command, or a stand-in in tests."""
    try:
        code, out, errors = await (command or SkuldModules.command)(module, "update", "--older-than", str(days), *arguments, patience=PATIENCE)
    except TimeoutError:
        return False, f"it took longer than {PATIENCE / 60:g} minutes"
    except OSError as error:
        return False, str(error)
    lines = [line for line in (out + errors).strip().splitlines() if line.strip()]
    if code != DONE:
        return False, "; ".join(line for line in lines if "not updated" in line) or (lines[-1] if lines else f"it ended with code {code}")
    return True, "; ".join(line for line in lines if NOTHING not in line)
