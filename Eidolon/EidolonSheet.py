# The overview (decision SH17): one page with every picture, lookalikes together, to judge many websites by eye. It is opened in my own browser and has the
# target's words on it, so: everything is escaped, there is no script in it, and it isn't allowed to load anything but its own pictures.
from Eidolon.EidolonGroups import alike
from Eidolon.EidolonResults import EidolonResult, Look
from common.files import whole_file
from common.text import plain
from html import escape
from urllib.parse import quote
import pathlib

STYLE = """
:root { color-scheme: light dark; --line: #8884; --soft: #888; --mark: #b45309 }
body { font: 15px/1.45 system-ui, sans-serif; margin: 24px auto; max-width: 1500px; padding: 0 20px }
h1 { font-size: 22px; margin: 0 } h2 { font-size: 16px; margin: 36px 0 10px; border-top: 1px solid var(--line); padding-top: 14px }
p { color: var(--soft); margin: 4px 0 }
.sites { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 20px }
figure { margin: 0; border: 1px solid var(--line); border-radius: 6px; overflow: hidden }
img { display: block; width: 100%; aspect-ratio: var(--shape); object-fit: cover; object-position: top; background: #fff }
figcaption { padding: 8px 10px; overflow-wrap: anywhere } figcaption b { font-weight: 600 } figcaption span { color: var(--soft); display: block }
.mark { color: var(--mark) !important }
summary { cursor: pointer; margin: 10px 0 }
"""
# nothing but this page's own style, and pictures from the disk
ONLY = "default-src 'none'; style-src 'unsafe-inline'; img-src file: 'self'; base-uri 'none'; form-action 'none'"
SHOWN = 6           # of a group; the rest is folded away


def sheet_path(output_path) -> pathlib.Path | None:
    # looks.json -> looks.html
    return pathlib.Path(output_path).with_suffix(".html") if output_path is not None else None


def write_sheet(result: EidolonResult, path: pathlib.Path | None, title: str, shape: tuple[int, int]) -> None:
    if path is None:
        return
    with whole_file(path) as file:
        file.write(page(result, title, shape))


def page(result: EidolonResult, title: str, shape: tuple[int, int]) -> str:
    looks = sorted(result.looks, key=lambda look: (look.name, look.url))
    pictured, without = [look for look in looks if look.picture is not None], [look for look in looks if look.picture is None]
    groups = alike(pictured, result.same_look)
    several, single = [group for group in groups if len(group) > 1], [look for group in groups if len(group) == 1 for look in group]
    parts = [f"<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta http-equiv=Content-Security-Policy content=\"{ONLY}\"><meta name=referrer content=no-referrer>",
             f"<title>{text(title)}</title><style>{STYLE}:root {{ --shape: {shape[0]} / {shape[1]} }}</style></head><body><h1>{text(title)}</h1>",
             f"<p>{len(pictured):,} websites with a picture, {len(several):,} {'group that looks' if len(several) == 1 else 'groups that look'} alike{'' if result.complete else f'. The run was {text(result.stop_reason)}: not every website is in it'}</p>"]
    if result.model is None and pictured:
        parts.append("<p>Nothing is grouped: there is no model to compare pictures with (<code>eidolon update</code>)</p>")
    if single:
        parts += [f"<h2>Like no other ({len(single):,})</h2><div class=sites>", *(figure(look, result.pictures_folder) for look in single), "</div>"]
    for group in several:
        parts += [f"<h2>{len(group):,} that look alike</h2><div class=sites>", *(figure(look, result.pictures_folder) for look in group[:SHOWN]), "</div>"]
        if len(group) > SHOWN:
            parts += [f"<details><summary>and {len(group) - SHOWN:,} more</summary><div class=sites>", *(figure(look, result.pictures_folder) for look in group[SHOWN:]), "</div></details>"]
    if without:
        parts += [f"<h2>Without a picture ({len(without):,})</h2><ul>", *(f"<li>{link(look.url)} <span>{text(look.error or look.skipped or '')}</span>" for look in without), "</ul>"]
    return "\n".join([*parts, "</body></html>\n"])


def figure(look: Look, folder: str | None) -> str:
    notes = [f"{look.status}" + (f", {look.seen['title']}" if look.seen.get("title") else "")]
    if look.final_url and look.final_url != look.url:
        notes.append(f"sends on to {look.final_url}")
    notes += [f"picture of {look.taken_at[:10]}"] if look.taken_at else []
    marks = ["may be incomplete: " + ", ".join(look.marks)] if look.marks else []
    marks += [] if look.finished else ["it wasn't finished when the time was up"]
    marks += [f"{look.seen['firewall']} refused Muninn here"] if look.seen.get("firewall") else []
    place = f"{quote(folder or '')}/{quote(look.picture)}"
    lines = "".join(f"<span>{text(note)}</span>" for note in notes) + "".join(f"<span class=mark>{text(mark)}</span>" for mark in marks)
    return f"<figure><a href=\"{place}\"><img loading=lazy src=\"{place}\" alt=\"\"></a><figcaption><b>{link(look.url)}</b>{lines}</figcaption></figure>"


def link(url: str) -> str:
    # an address from outside: only one of a website can be clicked
    return f"<a rel=\"noreferrer noopener\" href=\"{text(url)}\">{text(url)}</a>" if url.startswith(("http://", "https://")) else text(url)


def text(words: str) -> str:
    return escape(plain(str(words)), quote=True)
