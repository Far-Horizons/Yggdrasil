# From a visit to what is kept of it: the picture, and the fingerprint it is compared by. Reading and packing a picture takes a moment, so it
# happens next to everything else and not in its way.
from Eidolon.EidolonModel import Fingerprints
from Eidolon.EidolonPictures import BadPicture, Pictures, opened
from Eidolon.EidolonResults import Look
import asyncio


class Looks:
    """pictures: where they go. fingerprints None: there is no model, so nothing is compared. before: address -> its look in the run before."""

    def __init__(self, pictures: Pictures, fingerprints: Fingerprints | None, before: dict[str, Look], before_by: str | None):
        self.pictures, self.fingerprints, self.before, self.before_by = pictures, fingerprints, before, before_by
        self._one_at_a_time = asyncio.Lock()        # the model has threads of its own

    @property
    def model(self) -> str | None:
        return self.fingerprints.model.identity if self.fingerprints is not None else None

    async def take(self, look: Look, png: bytes | None) -> Look:
        """Fills in what a visited place looks like."""
        look.looked_at = look.looked_at or look.taken_at
        if png is not None:
            async with self._one_at_a_time:
                await asyncio.to_thread(self._take, look, png)
        return look

    def _take(self, look: Look, png: bytes) -> None:
        before = self.before.get(look.url)
        try:
            picture = opened(png, "PNG")
            look.picture, earlier = self.pictures.add(picture, before)
        except BadPicture as problem:
            look.taken_at, look.error = None, f"no picture: {problem}"
            return
        if earlier:
            look.taken_at = before.taken_at
        look.fingerprint = self.fingerprints.of(picture) if self.fingerprints is not None else None

    async def compare_again(self, looks: list[Look]) -> None:
        """Looks from the run before, whose fingerprints another model made, or none: made again from their pictures."""
        if self.before_by == self.model:
            return
        for look in looks:
            picture = self.pictures.earlier_picture(look.picture) if self.fingerprints is not None and look.picture is not None else None
            look.fingerprint = await asyncio.to_thread(self.fingerprints.of, picture) if picture is not None else None
