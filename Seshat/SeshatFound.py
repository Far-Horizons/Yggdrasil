# What a reader finds in a text, before it is known where that leads: an address as it was written, and what it has to be read from. Making it
# whole, and saying whether it is in scope, is for SeshatAddresses. Plain data, no imports from the rest of Yggdrasil.
from dataclasses import dataclass


@dataclass(frozen=True)
class Found:
    what: str                           # as in SeshatResults
    written: str
    found_as: str
    base: str | None = None             # the address that a part like "/api" belongs to; None: every page that uses this text
    method: str | None = None
    parameters: tuple[str, ...] = ()
