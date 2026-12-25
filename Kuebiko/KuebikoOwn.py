# Our own list of signatures (own_signatures.json, in git), which wins from the public ones (decision TC1). Three parts:
#   "products":  software, with the same fields as webappanalyzer's, and "kinds" by name. What it says about a product that a public
#                list has too (its CPE, its kinds) replaces that; its clues are added
#   "same":      another name, or another CPE, for a product: {"nginx nginx": "Nginx"}
#   "leave_out": clues of the public lists that are wrong: {"product": "X", "where": "html", "because": "..."}; without "where" all of them
from Kuebiko.KuebikoResults import PLACES
from Kuebiko.KuebikoSignatures import Signature
from Kuebiko.KuebikoWebappanalyzer import signature_of
from dataclasses import dataclass, field
import hashlib
import json
import pathlib

NAME = "own"
PARTS = ("products", "same", "leave_out")
FIELDS = {"kinds", "needs_kinds", "cpe", "implies", "requires", "excludes", "headers", "cookies", "meta", "scriptSrc", "scripts", "html", "text", "css", "url", "certIssuer", "dom"}


@dataclass
class OwnList:
    signatures: list[Signature] = field(default_factory=list)
    same: dict[str, str] = field(default_factory=dict)
    leave_out: list[tuple[str, str | None]] = field(default_factory=list)       # product, where
    version: str = ""               # a hash of what is in the file


def read(path: str | pathlib.Path) -> OwnList:
    """A mistake in it is a ValueError that says where: it is our own, so it can be fixed."""
    content = pathlib.Path(path).read_bytes()
    try:
        data = json.loads(content)
        if not isinstance(data, dict) or set(data) - set(PARTS):
            raise ValueError(f"it needs to be an object with {', '.join(PARTS)}")
        signatures = [own_signature(name, entry) for name, entry in data.get("products", {}).items()]
        same = data.get("same", {})
        if not all(isinstance(name, str) for name in same.values()):
            raise ValueError("same needs a product's name for each other name")
        leave_out = [left_out(entry) for entry in data.get("leave_out", [])]
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        raise ValueError(f"{path}, our own list of signatures: {error}") from None
    return OwnList(signatures, same, leave_out, hashlib.sha256(content).hexdigest()[:12])


def own_signature(name: str, entry: dict) -> Signature:
    unknown = set(entry) - FIELDS
    if unknown:
        raise ValueError(f"{name} has fields that don't exist: {', '.join(sorted(unknown))}")
    try:
        return signature_of(name, entry, NAME, tuple(entry.get("kinds", [])), tuple(entry.get("needs_kinds", [])))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError(f"{name}: {error}") from None


def left_out(entry: dict) -> tuple[str, str | None]:
    if set(entry) - {"product", "where", "because"} or not entry.get("product") or not entry.get("because"):
        raise ValueError(f"leave_out needs a product and a because, and can have a where: {entry}")
    if entry.get("where") not in (None, *PLACES):
        raise ValueError(f"leave_out for {entry['product']}: where needs to be one of {', '.join(PLACES)}")
    return entry["product"], entry.get("where")
