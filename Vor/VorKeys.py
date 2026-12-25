# The keys of the sources that want one (decision CO5): in a file of their own, outside git. Not in the settings, because
# Skuld writes those into every run's folder. A key only ever leaves in a request's header, never in a URL: the record of what
# was sent (Bifrost) holds every URL.
import pathlib
import re
import tomllib

KEY_RE = re.compile(r"[!-~]+")      # what a header can hold without surprises: visible characters, no spaces


def load_keys(path: str | pathlib.Path, sources: tuple[str, ...]) -> dict[str, str]:
    """source -> key. No file means no keys. Messages never show a key, not even a wrong one."""
    path = pathlib.Path(path)
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    try:
        keys = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        # without the parser's own words: they can quote the line, and so the key
        raise ValueError(f"{path} isn't valid TOML; a line looks like: chaos = \"the key\"") from None
    unknown = [name for name in keys if name not in sources]
    if unknown:
        raise ValueError(f"{path} has keys for sources Vor doesn't know: {', '.join(unknown)}; it knows {', '.join(sources)}")
    wrong = [name for name, key in keys.items() if not isinstance(key, str) or (key and not KEY_RE.fullmatch(key))]
    if wrong:
        raise ValueError(f"{path}: the key for {', '.join(wrong)} isn't a text without spaces")
    return {name: key for name, key in keys.items() if key}      # "": not filled in yet


def readable_by_others(path: str | pathlib.Path) -> bool:
    path = pathlib.Path(path)
    return path.is_file() and bool(path.stat().st_mode & 0o077)
