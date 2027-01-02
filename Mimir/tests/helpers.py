# Shared by Mimir's tests: a target in a temporary folder, and resolved.json contents written by hand (Mimir imports
# files, never the modules' code; tests/test_file_formats.py in the repo root checks a file Huginn really writes).
import datetime
import json
from Heimdall.HeimdallTarget import Target


def make_target(tmp_path, name="acme", scope=("example.com", "*.example.com"), exclude=()):
    folder = tmp_path / "targets" / name
    folder.mkdir(parents=True, exist_ok=True)
    return Target(name=name, path=str(folder / "target.toml"), rules_checked=datetime.date.today(), scope=list(scope),
                  scope_exclude=list(exclude), allowed=frozenset())


def a(name, ip="192.0.2.1"):
    return {"owner": name, "rtype": "A", "value": ip}


def entry(name, source="generated", records=None):
    return {"name": name, "source": source, "records": [a(name)] if records is None else records}


def resolved_json(version=1, **lists):
    # every list Huginn writes, empty unless given; version 0: without the format fields, as before 2026-12-22
    data = {"generated_at": "2026-12-19T03:35:13Z", "complete": True, "stop_reason": None, "unchecked": 0,
            "resolved": [], "exist_without_ip": [], "dangling": [], "gone": [], "failed": [], "wildcards": [],
            "unknown_parents": [], "unverified": [], "liars": []}
    data.update(lists)
    if version:
        data = {"format": "resolved", "format_version": version} | data
    return data


def finding(name="old.example.com", kind="dangling", target="gone.provider.net", verdict="needs_review", score=30):
    # one finding as Charon writes it: the main fields, and details whose shape is Charon's own
    return {"name": name, "source": "input", "kind": kind, "target": target, "verdict": verdict, "score": score,
            "verdict_from": "curated", "disagreement": False, "next_step": "look at it — by hand",
            "evidence": [{"text": f"{target} still doesn't exist", "points": score}], "opinions": {}, "chain": [], "providers": {},
            "dns": {"target": "nxdomain"}, "http": None}


def takeover_json(version=1, read_at="2026-12-19T03:35:13Z", generated_at="2026-12-19T03:40:00Z", findings=()):
    data = {"generated_at": generated_at,
            "input": {"path": "resolved.json", "format_version": 1, "generated_at": read_at, "complete": True, "stop_reason": None,
                      "out_of_scope": 0, "no_known_service": 0, "unverified_not_checked": 0},
            "providers": {"curated": 16}, "summary": {"candidates": len(findings)}, "findings": list(findings)}
    if version:
        data = {"format": "takeover", "format_version": version} | data
    return data


def change(kind="gone", name="www.example.com", **details):
    return {"kind": kind, "name": name, "time": "2026-12-20T00:00:00Z", "run": "20261220-000000-resolved", "notable": True} | details


def changes_json(generated_at="2026-12-20T00:10:00Z", changes=(), runs=(), asked_since=None):
    # a report as Argus writes it
    return {"format": "changes", "format_version": 1, "generated_at": generated_at, "complete": True, "target": "acme", "first_report": False,
            "asked_since": asked_since, "runs": list(runs), "names": 3, "message": None, "changes": list(changes)}


def found_by(source="certspotter", wildcard=False, first=None, last=None, until=None):
    return {"source": source, "wildcard": wildcard, "first_seen": first, "last_seen": last, "valid_until": until}


def collected_json(generated_at="2026-12-21T00:00:00Z", names=None, **more):
    # the names outside sources gave, as Vor writes them. names: name -> its found_by entries
    names = names if names is not None else {"www.example.com": [found_by(until="2027-01-01")]}
    return {"format": "collected", "format_version": 1, "generated_at": generated_at, "complete": True, "stop_reason": None, "questions": ["example.com"],
            "sources": [{"source": "certspotter", "knows_from": "certificates", "outcome": "done", "message": "", "requests": 1, "names": 1},
                        {"source": "thc", "knows_from": "dns", "outcome": "done", "message": "", "requests": 1, "names": 1}],
            "continue_from": {}, "outside_scope": 0, "invalid": 0, "names": [{"name": name, "found_by": seen} for name, seen in names.items()]} | more


def site(name="www.example.com", status=200, url=None, final_url=None, **more):
    # one address as Muninn writes it; status None: nothing answered
    url = url or f"https://{name}/"
    return {"name": name, "url": url, "status": status, "error": None if status else "timeout", "hops": [], "final_url": (final_url or url) if status else None, "redirect": None, "address": "192.0.2.1",
            "headers": {"server": "nginx"}, "cookies": [], "title": None, "page": None, "size": 0, "cut": False, "favicon": None, "certificate": None, "tls_version": None, "tls_error": None,
            "as_browser": False, "firewall": None} | more


def web_json(generated_at="2026-12-21T12:00:00Z", sites=None, certificate_names=(), **more):
    return {"format": "web", "format_version": 1, "generated_at": generated_at, "complete": True, "stop_reason": None, "unchecked": 0, "input": {"path": "resolved.json"}, "summary": {},
            "pages_file": None, "pages": 0, "certificate_names": [{"name": name, "wildcard": wildcard, "valid_from": start, "valid_until": end} for name, wildcard, start, end in certificate_names],
            "sites": list(sites if sites is not None else [site()])} | more


def product(name="Swifty", versions=(), shown=True, **more):
    # software as Kuebiko writes it
    return {"name": name, "versions": list(versions), "cpe": None, "kinds": ["Web servers"], "certainty": 100, "shown": shown, "implied_by": [],
            "signs": [{"where": "header", "name": "server", "found": "swifty", "source": "webappanalyzer", "certainty": 100}]} | more


def software_site(name="www.example.com", products=None, url=None, **more):
    return {"name": name, "url": url or f"https://{name}/", "status": 200, "reached_from": [url or f"https://{name}/"], "firewall": None, "notes": [], "products": list(products if products is not None else [product()])} | more


def technologies_json(generated_at="2026-12-21T12:30:00Z", read_at="2026-12-21T12:00:00Z", sites=None, signatures="aa11", **more):
    return {"format": "technologies", "format_version": 1, "generated_at": generated_at, "complete": True, "stop_reason": None, "unchecked": 0, "signatures": signatures, "lists": [], "summary": {},
            "input": {"path": "web.json", "format": "web", "generated_at": read_at}, "sites": list(sites if sites is not None else [software_site()])} | more


def look(name="www.example.com", url=None, status=200, picture="ab.webp", **more):
    # what a place looks like, as Eidolon writes it
    return {"name": name, "url": url or f"https://{name}/", "reached_from": [url or f"https://{name}/"], "status": status, "error": None if status else "timeout", "final_url": url or f"https://{name}/", "finished": True,
            "picture": picture, "taken_at": "2026-12-21T12:40:00Z" if picture else None, "fingerprint": "AQID" if picture else None, "looked_at": "2026-12-21T12:40:00Z", "visited": True, "skipped": None, "requests": 3,
            "pings": 0, "missing": [], "marks": [], "as_browser": True, "account": None, "seen": {"status": status, "title": None, "firewall": None}} | more


def looks_json(generated_at="2026-12-21T12:45:00Z", read_at="2026-12-21T12:00:00Z", sites=None, **more):
    return {"format": "looks", "format_version": 1, "generated_at": generated_at, "complete": True, "stop_reason": None, "unchecked": 0, "summary": {}, "pictures_folder": None, "model": "a model", "same_look": 0.055,
            "input": {"path": "web.json", "format": "web", "generated_at": read_at}, "sites": list(sites if sites is not None else [look()])} | more


def write_json(path, data):
    path.write_text(json.dumps(data))
    return path


def mention(value="https://www.example.com/a", what="address", found_as="link", in_scope=True, **more):
    # something a text mentions, as Seshat writes it: what has nothing in it isn't there
    return {"what": what, "value": value, "found_as": found_as} | ({"in_scope": in_scope} if in_scope is not None else {}) | more


def text(url="https://www.example.com/", mentions=(), **more):
    return {"url": url, "kind": "answer", "text": "ab", "content_type": "text/html", "status": 200, "target_server": True, "pages": [], "first_seen": "2026-12-20T09:00:00Z", "last_seen": "2026-12-21T09:00:00Z",
            "cut": False, "notes": []} | more | {"mentions": list(mentions)}


def mentions_json(generated_at="2026-12-21T13:00:00Z", texts=(), reader_version=1, **more):
    return {"format": "mentions", "format_version": 1, "generated_at": generated_at, "complete": True, "stop_reason": None, "unread": 0, "reader_version": reader_version, "copies": "/copies", "out_of_scope": 0, "summary": {},
            "read": [], "texts": list(texts)} | more
