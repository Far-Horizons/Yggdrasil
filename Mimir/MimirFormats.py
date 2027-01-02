# The formats Mimir imports: one place that says, of each, up to which version it can be read, where the names in it are (for the
# check of the scope), which other file it was made from, and how it becomes rows. A new module's file starts here.
# Mimir's own knowledge: it imports nothing from the modules that write the files. Tests in the root tests/ keep the two in step.
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit
import json
import sqlite3

# the parts of a finding that are columns of their own; the rest goes into `details` (decision ST4)
FINDING_COLUMNS = ("name", "kind", "target", "verdict", "score", "verdict_from")

# the parts of a site that are columns of their own; the rest goes into `details`
SITE_COLUMNS = ("url", "status", "error", "final_url", "redirect", "title", "firewall", "page")

LOOK_COLUMNS = ("url", "status", "error", "picture", "taken_at")

TEXT_COLUMNS = ("url", "kind", "text", "status", "first_seen", "last_seen")
HOLE = "{}"             # in an address of a mentions.json: a part that isn't known

# a name's one status in a run, from the lists of resolved.json in this order: a name that resolved (or exists without
# an address, or dangles) can also be in `failed` for another record type, and keeps the stronger status; its failed
# record types go into `failures` either way
STATUS_LISTS = (("resolved", "resolved"), ("exist_without_ip", "no_ip"), ("dangling", "dangling"), ("unverified", "unverified"))


@dataclass(frozen=True)
class Format:
    version: int                    # the newest one Mimir can read (the project plan's decision S5)
    names_in: tuple[str, ...]       # lists of things with a "name": the names it is about. A resolved.json has a few more, of another shape (names_about)
    rows: Callable[[sqlite3.Connection, int, int, dict], dict[str, int]]        # (conn, run_id, target_id, data) -> how many of what
    made_from: str | None = None    # the format it read: its run points at the run that wrote that file (decision MP4)
    names_of: Callable[[dict], list[str]] | None = None      # when the names aren't in such a list: what finds them


# --- the names in a file ---

def names_about(file_format: str, data: dict) -> list[str]:
    if FORMATS[file_format].names_of is not None:
        return FORMATS[file_format].names_of(data)
    if file_format != "resolved":
        # a wildcard is called "*.parent" in a takeover or changes file, which asks the scope the right question by itself: are the
        # names below it in scope?
        return [one["name"] for key in FORMATS[file_format].names_in for one in data[key]]
    names = [one["name"] for key in FORMATS["resolved"].names_in for one in data.get(key, [])]
    names += list(data.get("gone", []))
    # a parent was only probed for names below it, and needn't be in scope itself (example.com, with scope *.example.com)
    names += [f"*.{wildcard['name']}" for wildcard in data.get("wildcards", [])]
    names += [f"*.{parent}" for parent in data.get("unknown_parents", [])]
    return names


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").rstrip(".")


def name_of(mention: dict) -> str | None:
    """Of a mention that is in scope: the name it is about, or "*.name" for what is below it. None: it isn't about one name of the target."""
    if not mention.get("in_scope"):
        return None
    name = mention["value"] if mention["what"] == "name" else host_of(mention["value"])
    return name if HOLE not in name else None


def names_in_texts(data: dict) -> list[str]:
    # a mentions.json (Seshat): the target's servers its texts came from, and the names in scope they mention
    if any(text["target_server"] is None for text in data["texts"]):
        raise ValueError("this mentions.json was made without a scope, so it doesn't say what is the target's: run Seshat with --target")
    return [host_of(text["url"]) for text in data["texts"] if text["target_server"]] + [name for text in data["texts"] for mention in text["mentions"] if (name := name_of(mention)) is not None]


def without(file_format: str, data: dict, names: list[str]) -> dict:
    # the file's content without what it says about these names, called as names_about calls them
    if not names:
        return data
    gone, data = set(names), dict(data)
    for key in FORMATS[file_format].names_in:
        data[key] = [one for one in data.get(key, []) if one["name"] not in gone]
    if file_format == "mentions":
        data["texts"] = [text | {"mentions": [one for one in text["mentions"] if name_of(one) not in gone]} for text in data["texts"] if not (text["target_server"] and host_of(text["url"]) in gone)]
    if file_format == "resolved":
        data["gone"] = [name for name in data.get("gone", []) if name not in gone]
        data["wildcards"] = [one for one in data.get("wildcards", []) if f"*.{one['name']}" not in gone]
        data["unknown_parents"] = [parent for parent in data.get("unknown_parents", []) if f"*.{parent}" not in gone]
    return data


# --- as rows ---

def name_row(conn: sqlite3.Connection, target_id: int, name: str) -> int:
    # the name as a thing: added the first time it's seen for this target, the same row ever after
    conn.execute("INSERT OR IGNORE INTO names (target_id, name) VALUES (?, ?)", (target_id, name))
    return conn.execute("SELECT id FROM names WHERE target_id = ? AND name = ?", (target_id, name)).fetchone()["id"]


def as_flag(value) -> int | None:
    return None if value is None else int(bool(value))


def import_resolved(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a resolved.json (Huginn or Proteus) as sightings, records, failures, wildcards and unknown parents.
    # Not as rows (decision ST4): the generated names that don't exist (not in the file), liars and other diagnostics
    # about our own tools (kept in the file)
    status_of: dict[str, str] = {}
    ids: dict[str, int] = {}

    def sight(name: str, status: str, source: str | None, dangling_target: str | None = None) -> int:
        ids[name] = name_row(conn, target_id, name)
        conn.execute("INSERT INTO sightings (run_id, name_id, status, source, dangling_target) VALUES (?, ?, ?, ?, ?)",
                     (run_id, ids[name], status, source, dangling_target))
        status_of[name] = status
        return ids[name]

    for key, status in STATUS_LISTS:
        for entry in data.get(key, []):
            if entry["name"] in status_of:
                continue
            name_id = sight(entry["name"], status, entry.get("source"), entry.get("target") if status == "dangling" else None)
            conn.executemany("INSERT INTO records (run_id, name_id, owner, rtype, value) VALUES (?, ?, ?, ?, ?)",
                             [(run_id, name_id, r["owner"], r["rtype"], r["value"]) for r in entry.get("records", [])])
    for name in data.get("gone", []):
        if name not in status_of:
            sight(name, "gone", None)       # known or collected: the file doesn't say which
    for failure in data.get("failed", []):
        name = failure["name"]
        if name not in status_of:
            sight(name, "failed", failure.get("source"))
        conn.execute("INSERT INTO failures (run_id, name_id, rtype, fails) VALUES (?, ?, ?, ?)",
                     (run_id, ids.get(name) or name_row(conn, target_id, name), failure["rtype"], failure["fails"]))
    for wildcard in data.get("wildcards", []):
        conn.execute("INSERT INTO wildcards (run_id, parent, rejected) VALUES (?, ?, ?)", (run_id, wildcard["name"], wildcard["rejected"]))
        answers = [("ip", ip) for ip in wildcard.get("ips", [])] + [("dangling_target", t) for t in wildcard.get("dangling_targets", [])]
        conn.executemany("INSERT INTO wildcard_answers (run_id, parent, kind, value) VALUES (?, ?, ?, ?)",
                         [(run_id, wildcard["name"], kind, value) for kind, value in answers])
    conn.executemany("INSERT INTO unknown_parents (run_id, parent) VALUES (?, ?)",
                     [(run_id, parent) for parent in data.get("unknown_parents", [])])
    return dict(Counter(status_of.values()))


def import_takeover(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a takeover.json (Charon) as findings: what every question asks about as columns, the rest (evidence, opinions,
    # chain, DNS and HTTP results, next step) as JSON text, since its shape is Charon's own (decision ST4)
    for finding in data["findings"]:
        details = {key: value for key, value in finding.items() if key not in FINDING_COLUMNS}
        conn.execute("INSERT INTO findings (run_id, name, kind, target, verdict, score, verdict_from, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (run_id, *(finding[column] for column in FINDING_COLUMNS), json.dumps(details, ensure_ascii=False)))
    return dict(Counter(finding["verdict"] for finding in data["findings"]))


def import_changes(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a changes.json (Argus): what it reported, and the runs it covered, which is where its next report goes on from
    if data["asked_since"] is not None:
        raise ValueError(f"this report was made for a time asked for by hand (--since, {data['asked_since']}), so it isn't one of the series "
                         f"the store keeps; `argus` without --since makes one that is")
    for change in data["changes"]:
        details = {key: value for key, value in change.items() if key not in ("name", "kind", "time", "run")}
        conn.execute("INSERT INTO changes (run_id, name, kind, time, shown_by, details) VALUES (?, ?, ?, ?, ?, ?)",
                     (run_id, change["name"], change["kind"], change["time"], change["run"], json.dumps(details, ensure_ascii=False)))
    conn.executemany("INSERT INTO reported_runs (run_id, folder) VALUES (?, ?)", [(run_id, folder) for folder in data["runs"]])
    return {"changes": len(data["changes"])}


def import_collected(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a collected.json (Vor): which outside source knows which name. What became of each source is in the kept file
    knows_from = {source["source"]: source["knows_from"] for source in data["sources"]}
    for entry in data["names"]:
        name_id = name_row(conn, target_id, entry["name"])
        conn.executemany("INSERT INTO collected (run_id, name_id, source, knows_from, wildcard, first_seen, last_seen, valid_until) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         [(run_id, name_id, one["source"], knows_from[one["source"]], as_flag(one["wildcard"]), one["first_seen"], one["last_seen"], one["valid_until"])
                          for one in entry["found_by"]])
    return {"collected": len(data["names"])}


def import_web(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a web.json (Muninn): what answered at each address. The names on the certificates go with the ones outside sources know
    # (`collected`): they are names somebody uses, and whether they exist is for Huginn (Muninn's decision HP10)
    for site in data["sites"]:
        details = {key: value for key, value in site.items() if key not in (*SITE_COLUMNS, "name", "as_browser")}
        until = site["certificate"]["valid_until"] if site["certificate"] is not None else None
        conn.execute(f"INSERT INTO sites (run_id, name_id, {', '.join(SITE_COLUMNS)}, as_browser, certificate_until, details) VALUES ({', '.join('?' * (len(SITE_COLUMNS) + 5))})",
                     (run_id, name_row(conn, target_id, site["name"]), *(site[column] for column in SITE_COLUMNS), as_flag(site["as_browser"]), until, json.dumps(details, ensure_ascii=False)))
    conn.executemany("INSERT INTO collected (run_id, name_id, source, knows_from, wildcard, first_seen, valid_until) VALUES (?, ?, 'muninn', 'certificates', ?, ?, ?)",
                     [(run_id, name_row(conn, target_id, one["name"]), as_flag(one["wildcard"]), one["valid_from"], one["valid_until"]) for one in data["certificate_names"]])
    return {"websites": sum(site["status"] is not None for site in data["sites"]), "silent": sum(site["status"] is None for site in data["sites"])}


def import_technologies(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a technologies.json (Kuebiko): what software it recognised at each place where answers come from, and that it looked at the others
    for site in data["sites"]:
        details = {key: value for key, value in site.items() if key not in ("name", "url", "status", "firewall", "products")}
        conn.execute("INSERT INTO software_sites (run_id, name_id, url, status, firewall, details) VALUES (?, ?, ?, ?, ?, ?)",
                     (run_id, name_row(conn, target_id, site["name"]), site["url"], site["status"], site["firewall"], json.dumps(details, ensure_ascii=False)))
        for product in site["products"]:
            details = {key: product[key] for key in ("kinds", "implied_by", "signs")}
            conn.execute("INSERT INTO software (run_id, url, product, versions, cpe, certainty, shown, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (run_id, site["url"], product["name"], json.dumps(product["versions"], ensure_ascii=False), product["cpe"], product["certainty"], as_flag(product["shown"]), json.dumps(details, ensure_ascii=False)))
    return {"looked_at": len(data["sites"]), "products": len({product["name"] for site in data["sites"] for product in site["products"] if product["shown"]})}


def import_looks(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a looks.json (Eidolon): what each place looks like. The pictures stay files, next to it (the project plan's decision S1d)
    for site in data["sites"]:
        details = {key: value for key, value in site.items() if key not in (*LOOK_COLUMNS, "name", "finished", "visited", "fingerprint")}
        conn.execute(f"INSERT INTO looks (run_id, name_id, {', '.join(LOOK_COLUMNS)}, fingerprint, finished, visited, details) VALUES ({', '.join('?' * (len(LOOK_COLUMNS) + 6))})",
                     (run_id, name_row(conn, target_id, site["name"]), *(site[column] for column in LOOK_COLUMNS), site["fingerprint"] if site["visited"] else None, as_flag(site["finished"]), as_flag(site["visited"]),
                      json.dumps(details, ensure_ascii=False)))
    return {"places": len(data["sites"]), "visited": sum(bool(site["visited"]) for site in data["sites"]), "pictures": len({site["picture"] for site in data["sites"]} - {None})}


def import_mentions(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a mentions.json (Seshat): each text it read, and what that mentions. The names in scope go with the ones outside sources know (`collected`), as
    # the ones on certificates do: whether they exist is for Huginn
    ids: dict[tuple, int] = {}
    names: dict[str, tuple[str, str]] = {}      # name -> the first and the last day it was seen
    for text in data["texts"]:
        details = {key: value for key, value in text.items() if key not in (*TEXT_COLUMNS, "target_server", "mentions")}
        text_id = conn.execute(f"INSERT INTO texts (run_id, {', '.join(TEXT_COLUMNS)}, target_server, sites, details) VALUES ({', '.join('?' * (len(TEXT_COLUMNS) + 4))})",
                               (run_id, *(text[column] for column in TEXT_COLUMNS), as_flag(text["target_server"]), json.dumps(sorted({host_of(page) for page in text["pages"] or [text["url"]]})), json.dumps(details, ensure_ascii=False))).lastrowid
        for mention in text["mentions"]:
            one = (target_id, mention["what"], mention["value"], mention["found_as"], mention.get("method"), json.dumps(mention.get("parameters", []), ensure_ascii=False), as_flag(mention.get("in_scope")))
            if one not in ids:
                conn.execute("INSERT OR IGNORE INTO mentions (target_id, what, value, found_as, method, parameters, in_scope) VALUES (?, ?, ?, ?, ?, ?, ?)", one)
                ids[one] = conn.execute("SELECT id FROM mentions WHERE target_id = ? AND what = ? AND value = ? AND found_as = ? AND ifnull(method, '') = ifnull(?, '') AND parameters = ? "
                                        "AND ifnull(in_scope, -1) = ifnull(?, -1)", one).fetchone()["id"]
            conn.execute("INSERT OR IGNORE INTO mentioned (text_id, mention_id) VALUES (?, ?)", (text_id, ids[one]))
            name = name_of(mention)
            if name is not None:
                first, last = names.get(name, (text["first_seen"], text["last_seen"]))
                names[name] = min(first, text["first_seen"]), max(last, text["last_seen"])
    conn.executemany("INSERT INTO collected (run_id, name_id, source, knows_from, wildcard, first_seen, last_seen) VALUES (?, ?, 'seshat', 'texts', ?, ?, ?)",
                     [(run_id, name_row(conn, target_id, name.removeprefix("*.")), as_flag(name.startswith("*.")), first[:10], last[:10]) for name, (first, last) in names.items()])
    return {"texts": len(data["texts"]), "mentions": len(ids), "mentioned_names": len(names)}


FORMATS = {
    "resolved": Format(1, (*(key for key, _ in STATUS_LISTS), "failed"), import_resolved),
    "takeover": Format(1, ("findings",), import_takeover, made_from="resolved"),
    "changes": Format(1, ("changes",), import_changes),
    "collected": Format(1, ("names",), import_collected),
    "web": Format(2, ("sites", "certificate_names"), import_web),
    "technologies": Format(1, ("sites",), import_technologies, made_from="web"),
    "looks": Format(1, ("sites",), import_looks, made_from="web"),
    "mentions": Format(1, (), import_mentions, names_of=names_in_texts),
}
