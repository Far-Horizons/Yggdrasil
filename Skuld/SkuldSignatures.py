# Keeping the public lists that Kuebiko recognises software by up to date, for who turned that on (signatures_update, Kuebiko's
# decision TC7). Kuebiko has a command for it, which also knows how old the lists are and checks what it gets; this only starts it,
# right before a pipeline that uses them. When it fails the lists stay as they were.
from Skuld import SkuldRunner
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldPipeline import STEPS, Pipeline
from common.exit_codes import DONE

PATIENCE = 300.0            # seconds an update gets; it takes about 20
NOTHING = "nothing to do"   # what Kuebiko says when the lists aren't old enough yet


class SignatureLists:
    def __init__(self, config: SkuldConfig, command=None):
        # command: SkuldRunner.command, or a stand-in in tests
        self.config, self.command = config, command
        self.problem: str | None = None         # why the last update failed

    def takers(self, pipeline: Pipeline) -> list[str]:
        """The steps that an update is for; none when it is off."""
        return [step for step in pipeline.steps if STEPS[step].takes_signatures] if self.config.signatures_update else []

    async def refresh(self, pipeline: Pipeline) -> tuple[bool, str]:
        """Whether the lists are up to date, and what to say about it ("": nothing happened)."""
        said = []
        for step in self.takers(pipeline):
            own = pipeline.settings.get(step, {}).get("lists_path")     # a pipeline can have lists of its own
            try:
                code, out, errors = await (self.command or SkuldRunner.command)(STEPS[step].module, "update", "--older-than", str(self.config.signatures_days), *(["--lists-path", str(own)] if own else []), patience=PATIENCE)
            except (TimeoutError, OSError) as error:
                self.problem = f"it took longer than {PATIENCE / 60:g} minutes" if isinstance(error, TimeoutError) else str(error)
                return False, self.problem
            lines = [line for line in (out + errors).strip().splitlines() if line.strip()]
            if code != DONE:
                self.problem = "; ".join(line for line in lines if "not updated" in line) or (lines[-1] if lines else f"it ended with code {code}")
                return False, self.problem
            said += [line for line in lines if NOTHING not in line]
        self.problem = None
        return True, "; ".join(said)
