# Keeping the public lists that Kuebiko recognises software by up to date, for who turned that on (signatures_update, Kuebiko's
# decision TC7). Getting them is Kuebiko's own job (SkuldUpdates). When it fails the lists stay as they were.
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldPipeline import STEPS, Pipeline
from Skuld.SkuldUpdates import bring_up_to_date


class SignatureLists:
    def __init__(self, config: SkuldConfig, command=None):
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
            worked, text = await bring_up_to_date(STEPS[step].module, self.config.signatures_days, *(["--lists-path", str(own)] if own else []), command=self.command)
            self.problem = None if worked else text
            if not worked:
                return False, text
            said += [text] if text else []
        return True, "; ".join(said)
