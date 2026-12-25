# The list of public resolvers for the steps that spread their lookups over a pool (decision OR9): kept in one place for all of
# them, fresh, and given to each. Getting it is Huginn's own job (SkuldUpdates); when that fails the old list stays.
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldPipeline import STEPS, Pipeline
from Skuld.SkuldModules import own_settings
from Skuld.SkuldUpdates import bring_up_to_date
import dataclasses
import pathlib


class ResolverList:
    def __init__(self, config: SkuldConfig, command=None):
        self.config, self.command = config, command
        self.path = pathlib.Path(config.resolvers_path)

    @property
    def there(self) -> bool:
        return self.path.is_file()

    async def refresh(self) -> tuple[bool, str]:
        """Whether it is up to date, and what to say about it ("": nothing happened)."""
        return await bring_up_to_date("Huginn", self.config.resolvers_days, "--resolvers-path", str(self.path), command=self.command)

    def takers(self, pipeline: Pipeline) -> list[str]:
        # the steps that use a pool and weren't given a list of their own, in the pipeline or in the module's config file
        return [step for step in pipeline.steps if STEPS[step].takes_pool
                and "resolvers_path" not in own_settings(STEPS[step]) | pipeline.settings.get(step, {})]

    def given_to(self, pipeline: Pipeline) -> Pipeline:
        settings = dict(pipeline.settings)
        for step in self.takers(pipeline):
            settings[step] = {"resolvers_path": str(self.path)} | settings.get(step, {})
        return dataclasses.replace(pipeline, settings=settings)
