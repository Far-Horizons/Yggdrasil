# What every module's config class does in the same way: reading its config file, and checking a list of resolver addresses. Which
# settings there are, and what they may be, stays with the module that owns them.
import ipaddress
import json
import pathlib


def read_settings(cfg_path: str | pathlib.Path | None, default: pathlib.Path) -> dict:
    """What a config file sets. cfg_path None: the module's own file (default), which doesn't have to exist. One that is named does."""
    path = default if cfg_path is None else pathlib.Path(cfg_path)
    try:
        settings = json.loads(path.read_text())
    except FileNotFoundError:
        if cfg_path is not None:
            raise
        return {}
    except ValueError as error:
        raise ValueError(f"{path} isn't valid JSON: {error}") from None
    if not isinstance(settings, dict):
        raise ValueError(f"{path} needs to hold settings, like {{\"verbose\": 1}}")
    return settings


def check_resolvers(setting: str, addresses) -> None:
    if not isinstance(addresses, list) or not addresses:
        raise ValueError(f"{setting} ({addresses!r}) needs to be a list of at least one resolver IP address")
    wrong = [address for address in addresses if not is_address(address)]
    if wrong:
        raise ValueError(f"{setting} contains {', '.join(map(repr, wrong))}, which isn't an IP address")


def is_address(text) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return isinstance(text, str)        # a number is an address too, says Python
