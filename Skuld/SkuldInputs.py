# What a step gets to read: the file an earlier step of the same run made, what the store last knew instead, and the names that are
# known already. The store is only read here, through its own questions (MimirQuery).
from Mimir.MimirConfig import MimirConfig
from Mimir.MimirQuery import MimirQuery, NeedsRebuild, unusable
from Skuld.SkuldModules import mimir
from Skuld.SkuldPipeline import COLLECTED, RESOLVED, STEPS, Step, TargetPlan
from common.exit_codes import DONE
import json
import pathlib


def store_problem() -> str | None:
    # why the store can't be used at all, if that is so
    return unusable(MimirConfig.from_json().db_path)


class Inputs:
    """For one run of a pipeline. done: the results of its steps so far (StepResult), which grows while it runs. test: nothing of it
    goes into the store, so what earlier steps found is read from their own files."""

    def __init__(self, plan: TargetPlan, done: list, test: bool):
        self.plan, self.done, self.test = plan, done, test

    def _ask(self, question, otherwise):
        # otherwise: when there is no store yet, or nothing of this target in it. One that has to be rebuilt isn't an empty one
        try:
            with MimirQuery(MimirConfig.from_json().db_path) as store:
                return question(store)
        except NeedsRebuild:
            raise
        except ValueError:
            return otherwise

    async def source(self, step: Step, folder: pathlib.Path) -> tuple[pathlib.Path | None, bool]:
        # the file a step reads, and whether it is the store's knowledge instead of a fresh run (decision OR6).
        # A complete run is read as it is; one that stopped halfway is in the store by now, so the store's knowledge has
        # what it found and, for the names it didn't reach, what was known before
        if step.reads_store and not self._ask(lambda store: bool(store.runs(self.plan.target)), otherwise=False):
            raise LookupError("there is nothing in the store yet for it to look at")
        if step.needs is None:
            return None, False
        makers = [result for result in self.done if STEPS[result.step].makes == step.needs]
        if self.test and makers and makers[-1].has_results and (makers[-1].folder / f"{step.needs}.json").is_file():
            return makers[-1].folder / f"{step.needs}.json", False      # also half a run: it isn't in the store
        if makers and makers[-1].has_results and makers[-1].outcome == "done":
            return makers[-1].folder / f"{step.needs}.json", False
        if step.needs != RESOLVED:
            # the store can't hand this one over as a file. What a run that stopped halfway did find is worth going on with
            if makers and makers[-1].has_results:
                return makers[-1].folder / f"{step.needs}.json", False
            raise LookupError(f"there is nothing for it to read: {' and '.join(maker.step for maker in makers) or 'no step'} made no {step.needs} file")
        known = folder / "input.json"
        code, said = await mimir("export", self.plan.target, "--output", str(known))
        if code != DONE:
            raise LookupError(f"there is nothing for it to read: no fresh {step.needs} file, and {said or 'nothing in the store'}")
        return known, True

    def arguments(self, step: Step, folder: pathlib.Path) -> list[str]:
        """The files with names that a step takes, written in its folder, and its own file of the last time."""
        arguments = []
        if step.takes_known is not None:
            known = folder / "known.txt"
            write_names(known, self.known_names())
            arguments += [step.takes_known, str(known)] if step.takes_known else [str(known)]
        for flag, name_of in ((step.takes_collected, "collected.txt"), (step.words_flag, "words.txt")):
            names = self.collected_names() if flag is not None else set()
            if names:
                write_names(folder / name_of, names)
                arguments += [flag, str(folder / name_of)]
        if step.previous_flag is not None:
            previous = self.last_file(step.makes)
            if previous is not None:
                arguments += [step.previous_flag, str(previous)]
        return arguments

    def last_file(self, made: str) -> pathlib.Path | None:
        # the newest file of this format among the target's runs, for a step that goes on from its own last time (Vor's CO8)
        folders = self._ask(lambda store: [run.folder for run in store.runs(self.plan.target) if run.format == made], otherwise=[])
        path = self.plan.folder / "runs" / folders[-1] / f"{made}.json" if folders else None
        return path if path is not None and path.is_file() else None

    def collected_names(self) -> set[str]:
        # every name an outside source ever gave (Vor). They may not exist: Huginn finds that out, and Proteus only takes
        # their words (its decision CO10). In a test Vor's names aren't in the store, so they come from its own file
        names = set()
        if self.test:
            for result in self.done:
                path = result.folder / f"{COLLECTED}.json" if STEPS[result.step].makes == COLLECTED and result.has_results else None
                if path is not None and path.is_file():
                    names |= {one["name"] for one in json.loads(path.read_text())["names"]}
        return names | self._ask(lambda store: set(store.collected(self.plan.target)), otherwise=set())

    def known_names(self) -> set[str]:
        # decision OR5: the target's file of known names, and every name the store has seen existing
        names = set(self.plan.known.read_text().split()) if self.plan.known is not None else set()
        return names | self._ask(lambda store: set(store.ever_existed(self.plan.target)), otherwise=set())


def write_names(path: pathlib.Path, names: set[str]) -> None:
    path.write_text("".join(f"{name}\n" for name in sorted(names)))
