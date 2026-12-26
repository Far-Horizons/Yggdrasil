# `eidolon update`: getting the model that compares pictures, once. The only part of Eidolon that sends anything that isn't about a target,
# and nothing of a target goes along. Only the one file that EidolonModel names is taken.
from Bifrost.BifrostDownload import download
from Eidolon.EidolonConfig import EidolonConfig
from Eidolon.EidolonModel import DINO, Model, is_it
from common.exit_codes import STALLED, settings_or_exit
from common.text import safe
import argparse
import os
import pathlib
import sys


def update(path: str | pathlib.Path, fetch=download, model: Model = DINO, say=print) -> bool:
    """Whether the model is there now."""
    path = pathlib.Path(path)
    if path.is_file() and is_it(path.read_bytes(), model):
        say(f"{model.name} is there already: nothing to do")
        return True
    say(f"downloading {model.name} ({model.size / 1_000_000:.0f} MB) ...")
    try:
        content = fetch(model.url, most=model.size)
    except OSError as error:            # DownloadFailed is one
        say(safe(f"{model.name}: not downloaded: {error}"))
        return False
    if not is_it(content, model):
        say(f"{model.name}: what came isn't the file it should be, so it isn't used")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    half = path.with_name(path.name + ".new")
    half.write_bytes(content)
    os.replace(half, path)
    say(f"{model.name} is in {path}")
    return True


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="eidolon update", description="Download the model that compares pictures from Hugging Face, once. Nothing about a target goes along")
    parser.add_argument("--model-path", metavar="PATH", help="where it goes (default Eidolon/model/dinov2-small.onnx)")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default eidolon_config.json")
    args = parser.parse_args(argv)
    # the scope says nothing about this; it is only required because every other command sends to a target
    config = settings_or_exit("eidolon update", lambda: EidolonConfig.from_json(args.cfg_path, {"scope": ["*.example.com"], "scope_exclude": None} | ({"model_path": args.model_path} if args.model_path else {})))
    if not update(config.model_path):
        sys.exit(STALLED)
