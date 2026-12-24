# The list of public resolvers that Huginn's and Proteus's pool is made from, kept fresh by Skuld (decision OR9): fetched
# again after resolvers_days, checked, and only then put in place. When that fails the old list stays.
#
# A list that comes back the same keeps its old file date, so Huginn's own warning about an old list stays true: a source
# that nobody updates any more looks fresh otherwise.
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldPipeline import STEPS, Pipeline
from Skuld.SkuldQueue import from_text, to_text, utc_now
from Skuld.SkuldRunner import own_settings
from datetime import datetime, timedelta
import asyncio
import dataclasses
import ipaddress
import json
import pathlib
import urllib.request

FEWEST = 500                        # a list with fewer resolvers than this is a mistake (or a login page), not a list
MOST_BYTES = 20 * 1024 * 1024


def download(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Yggdrasil"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read(MOST_BYTES).decode("utf-8", errors="replace")


def addresses_in(text: str) -> list[str]:
    # the IP addresses in a list, one per line, each once and in the order they came
    found = {}
    for line in text.splitlines():
        try:
            found[str(ipaddress.ip_address(line.strip()))] = None
        except ValueError:
            pass
    return list(found)


class ResolverList:
    def __init__(self, config: SkuldConfig, fetch=download, now=utc_now):
        self.config, self.fetch, self.now = config, fetch, now
        self.path = pathlib.Path(config.resolvers_path)
        self.notes = self.path.with_name(self.path.name + ".json")      # when it was last fetched, and from where

    @property
    def there(self) -> bool:
        return self.path.is_file()

    def due(self) -> bool:
        if not self.there:
            return True
        try:
            notes = json.loads(self.notes.read_text())
            fetched, url = from_text(notes["fetched_at"]), notes["url"]
        except (OSError, ValueError, KeyError, TypeError):
            return True
        return url != self.config.resolvers_url or self.now() - fetched >= timedelta(days=self.config.resolvers_days)

    async def refresh(self) -> tuple[bool, str]:
        # whether it worked, and what to say about it
        try:
            new = addresses_in(await asyncio.to_thread(self.fetch, self.config.resolvers_url))
        except (OSError, ValueError) as error:      # urllib's errors are OSErrors
            return False, f"{self.config.resolvers_url} couldn't be fetched: {error}"
        if len(new) < FEWEST:
            return False, f"{self.config.resolvers_url} gave {len(new):,} resolvers, too few to be the real list"
        old = addresses_in(self.path.read_text()) if self.there else []
        if set(new) == set(old):
            since = datetime.fromtimestamp(self.path.stat().st_mtime).strftime("%Y-%m-%d")
            said = f"the resolver list is still the same {len(new):,} resolvers as on {since}: its source may not be kept up any more"
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.path.with_name(self.path.name + ".new")
            fresh.write_text("\n".join(new) + "\n")
            fresh.replace(self.path)            # in one go: a run never reads half a list
            said = f"new resolver list: {len(new):,} resolvers ({len(set(new) - set(old)):,} new, {len(set(old) - set(new)):,} gone)"
        self.notes.write_text(json.dumps({"fetched_at": to_text(self.now()), "url": self.config.resolvers_url}) + "\n")
        return True, said

    # --- giving it to the steps ---

    def takers(self, pipeline: Pipeline) -> list[str]:
        # the steps that use a pool and weren't given a list of their own, in the pipeline or in the module's config file
        return [step for step in pipeline.steps if STEPS[step].takes_pool
                and "resolvers_path" not in own_settings(STEPS[step]) | pipeline.settings.get(step, {})]

    def given_to(self, pipeline: Pipeline) -> Pipeline:
        settings = dict(pipeline.settings)
        for step in self.takers(pipeline):
            settings[step] = {"resolvers_path": str(self.path)} | settings.get(step, {})
        return dataclasses.replace(pipeline, settings=settings)
