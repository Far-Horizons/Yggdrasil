# Reading Recog's lists (https://github.com/rapid7/recog): servers, devices and operating systems, from headers, titles, icons and
# certificates. An XML file per place to look; an entry can be about up to three things at once: the software (service), what it
# runs on (os) and the device (hw).
from Kuebiko.KuebikoResults import COOKIE, HEADER, ICON, ISSUER, SUBJECT, TITLE
from Kuebiko.KuebikoSignatures import Clue, ReadList, Signature, product_cpe
import re
import xml.etree.ElementTree as ElementTree

NAME = "recog"
# file -> where its patterns look, the header's name, and whether they are about each word of it
FILES = {
    "http_servers.xml": (HEADER, "server", False), "apache_modules.xml": (HEADER, "server", True), "http_xpoweredby.xml": (HEADER, "x-powered-by", False), "http_wwwauth.xml": (HEADER, "www-authenticate", False),
    "http_cookies.xml": (COOKIE, None, False), "html_title.xml": (TITLE, None, False), "favicons.xml": (ICON, None, False),
    "x509_subjects.xml": (SUBJECT, None, False), "x509_issuers.xml": (ISSUER, None, False),
}
ABOUT = ("service", "service.component", "os", "hw")
MD5 = re.compile(r"[0-9a-f]{32}")


def read(files: dict[str, bytes]) -> ReadList:
    found = ReadList()
    for file, content in files.items():
        for entry in ElementTree.fromstring(content).findall("fingerprint"):
            try:
                found.signatures += signatures_of(entry, *FILES[file])
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                found.refused.append(f"{file}: {entry.get('pattern')}: {type(error).__name__}: {error}")
    return found


def signatures_of(entry: ElementTree.Element, where: str, header: str | None, pieces: bool) -> list[Signature]:
    pattern = entry.attrib["pattern"]
    # a parameter is a text of its own (pos 0), or a group of the pattern
    said = {one.attrib["name"]: one.attrib.get("value", "") if one.attrib["pos"] == "0" else f"\\{int(one.attrib['pos'])}" for one in entry.findall("param")}
    signatures = []
    for about in ABOUT:
        name, certainty = name_of(said, about), round(100 * float(said.get(f"{about}.certainty", 1)))
        if name is None or certainty <= 0:
            continue
        version = said.get(f"{about}.version", "")
        # an icon's "pattern" is a choice of whole hashes: looked up as they are, instead of tried one by one
        patterns = [f"md5:{one}" for one in MD5.findall(pattern)] if where == ICON else [pattern]
        clues = tuple(Clue(where, header, one, "" if "{" in version else version, min(certainty, 100), pieces=pieces) for one in patterns)
        signatures.append(Signature(name, NAME, clues, product_cpe(said.get(f"{about}.cpe23")), kinds_of(said, about)))
    return signatures


def name_of(said: dict[str, str], about: str) -> str | None:
    # "Apache" and "HTTPD" are "Apache HTTPD"; "Microsoft" and "Microsoft Exchange" don't need the vendor twice. A device without a
    # name of its own is "Linksys Router". What a group of the pattern would name isn't one product
    vendor, product = said.get(f"{about}.vendor", ""), said.get(f"{about}.product", "")
    if (not product or product.startswith("\\")) and about == "hw":
        product = said.get("hw.device", "") if vendor else ""
    if not product or any(part.startswith("\\") or "{" in part for part in (vendor, product)):
        return None
    return product if not vendor or vendor.lower() in product.lower() else f"{vendor} {product}"


def kinds_of(said: dict[str, str], about: str) -> tuple[str, ...]:
    if about == "hw":
        return (said.get("hw.device") or "Device",)
    return {"os": ("Operating systems",), "service.component": ("Web server extensions",)}.get(about, ())
