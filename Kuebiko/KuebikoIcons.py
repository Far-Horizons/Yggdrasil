# Reading the icons nuclei knows (https://github.com/projectdiscovery/nuclei-templates, favicon-detect.yaml): products by the number
# search engines like Shodan give an icon. The file is a template for another program, and only its names and numbers are of use
# here, so those are looked for in the text instead of reading all of YAML.
from Kuebiko.KuebikoResults import ICON
from Kuebiko.KuebikoSignatures import Clue, ReadList, Signature
import re

NAME = "nuclei icons"
FILE = "favicon-detect.yaml"
NAMED = re.compile(r"^\s*(?:-\s+)?name:\s*[\"']?([^\"'\n]+?)[\"']?\s*$", re.MULTILINE)
NUMBER = re.compile(r"\"?(-?\d{1,10})\\?\"?\s*==\s*mmh3\(")


def read(text: str) -> ReadList:
    found: dict[str, list[str]] = {}
    names = list(NAMED.finditer(text))
    for place, name in enumerate(names):
        until = names[place + 1].start() if place + 1 < len(names) else len(text)
        numbers = NUMBER.findall(text, name.end(), until)
        if numbers:
            found.setdefault(name.group(1), []).extend(numbers)
    return ReadList([Signature(name, NAME, tuple(Clue(ICON, None, f"mmh3:{number}") for number in dict.fromkeys(numbers))) for name, numbers in found.items()])
