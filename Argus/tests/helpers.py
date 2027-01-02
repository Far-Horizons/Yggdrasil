# Histories written by hand, for Argus's tests. Names are under example.com and addresses are documentation addresses.
import dataclasses
from Mimir.MimirResults import Collected, MentionHistory, Run, Sighting, StoredFinding, StoredLook, StoredProduct, StoredSite, StoredSoftware
from Mimir.MimirTimeline import Timeline
from common.fingerprints import packed

SCOPE = ["example.com", "*.example.com"]


def when(run):
    # run 1, 2, 3, ...: six hours apart
    return f"2026-12-{1 + run // 4:02}T{run % 4 * 6:02}:00:00Z"


def folder(run, kind="resolved"):
    return {"resolved": "r", "takeover": "t", "collected": "c", "web": "w", "technologies": "s", "looks": "l", "mentions": "m"}[kind] + str(run)


def seen(run, status="resolved", *addresses, cname=(), name="www.example.com", target=None, failed=(), source="input"):
    # cname: the chain from the name on. The addresses belong to its end
    chain = [name, *cname]
    records = [(owner, "CNAME", value) for owner, value in zip(chain, chain[1:])]
    records += [(chain[-1], "AAAA" if ":" in address else "A", address) for address in addresses]
    return Sighting(run=folder(run), time=when(run), status=status, source=source, dangling_target=target or (chain[-1] if status == "dangling" else None),
                    records=tuple(records), failed_types=tuple(failed))


def a_run(run, kind="resolved", complete=True, checked=None):
    return Run(folder=folder(run, kind), format=kind, format_version=1, time=when(run), complete=complete, stop_reason=None, input_folder=None, wildcards_checked=checked)


def found(run, verdict="needs_review", name="old.example.com", target="gone.provider.net", kind="dangling", score=30):
    return StoredFinding(run=folder(run, "takeover"), time=when(run), name=name, kind=kind, target=target, verdict=verdict, score=score,
                         verdict_from="curated", details={"next_step": "Look at it."})


def said(run, source="certspotter", until="2027-01-01", since=None, wildcard=False, knows_from="certificates"):
    # what an outside source said about a name in this run of Vor
    return Collected(run=folder(run, "collected"), time=when(run), source=source, knows_from=knows_from, wildcard=wildcard, first_seen=since, last_seen=None, valid_until=until)


def answers(run, status=200, name="www.example.com", url=None, final_url=None, title=None, firewall=None, until=None):
    # what an address answered in this run of Muninn; status None: nothing
    url = url or f"https://{name}/"
    return StoredSite(run=folder(run, "web"), time=when(run), name=name, url=url, status=status, error=None if status else "timeout", final_url=(final_url or url) if status else None, redirect=None,
                      title=title, as_browser=False, firewall=firewall, page=None, certificate_until=until, details={})


def runs_there(run, *products, name="www.example.com", url=None, status=200, firewall=None, notes=(), reached_from=None):
    # what Kuebiko recognised at a place in this run: "Swifty", "Swifty 1.2" or "Swifty 1.2/1.3"; "(Name)" is hidden, "Name?" only implied
    url = url or f"https://{name}/"
    made = []
    for text in products:
        product, _, versions = text.strip("()?").partition(" ")
        made.append(StoredProduct(name=product, versions=tuple(versions.split("/")) if versions else (), cpe="cpe:2.3:a:x:" + product if product.isupper() else None, certainty=100, shown="(" not in text, details={"signs": [] if "?" in text else [{}]}))
    return StoredSoftware(run=folder(run, "technologies"), time=when(run), name=name, url=url, status=status, firewall=firewall, products=tuple(made), details={"notes": list(notes), "reached_from": reached_from or [url]})


def looks_like(run, *numbers, name="www.example.com", url=None, status=200, visited=True, finished=True, firewall=None, title=None):
    # what a place looked like in this run of Eidolon: the numbers of its fingerprint; none: no picture
    return StoredLook(run=folder(run, "looks"), time=when(run), name=name, url=url or f"https://{name}/", status=status, error=None, picture=f"{numbers}.webp" if numbers else None, taken_at=None,
                      fingerprint=packed(numbers) if numbers and visited else None, finished=finished, visited=visited, details={"seen": {"status": status, "title": title, "firewall": firewall}})


def mentions(value, *runs, site="www.example.com", what="address", found_as="link", method=None, parameters=(), also=None):
    # a website's texts mention this in these runs of Seshat. also: other websites, with their runs
    return MentionHistory(what, value, found_as, method, tuple(parameters), {site: tuple(folder(run, "mentions") for run in runs)} | {other: tuple(folder(run, "mentions") for run in some) for other, some in (also or {}).items()})


def timeline(sightings=(), findings=(), wildcards=None, unknown=None, stopped=(), collected=None, sites=(), unchecked=(), software=(), lists=None, looks=(), models=None, mentioned=(), read=None, readers=None):
    # read: website -> the runs of Seshat that read it; readers: per run her version, when that isn't 1
    # lists: per run of Kuebiko, what it recognised software by when that isn't the usual
    # models: per run of Eidolon, what made its fingerprints when that isn't the usual
    # sightings: of any names, in any order; every run mentioned anywhere is a run
    per_name, resolved = {}, set(range(1, 1))
    for name, sighting in sightings:
        per_name.setdefault(name, []).append(sighting)
        resolved.add(int(sighting.run[1:]))
    resolved |= set(wildcards or {}) | set(unknown or {})
    runs = [a_run(run, complete=run not in stopped, checked=False if run in unchecked else None) for run in resolved] + [a_run(int(run[1:]), "takeover") for run in {one.run for one in findings}]
    runs += [a_run(int(run[1:]), "collected") for run in {one.run for some in (collected or {}).values() for one in some}]
    runs += [a_run(int(run[1:]), "web", complete=int(run[1:]) not in stopped) for run in {one.run for one in sites}]
    runs += [dataclasses.replace(a_run(int(run[1:]), "technologies"), signatures=(lists or {}).get(int(run[1:]), "usual"), input_folder="w" + run[1:]) for run in {one.run for one in software}]
    runs += [dataclasses.replace(a_run(int(run[1:]), "looks"), model=(models or {}).get(int(run[1:]), "usual"), same_look=0.055) for run in {one.run for one in looks}]
    runs += [dataclasses.replace(a_run(run, "mentions"), reader_version=(readers or {}).get(run, 1)) for run in {run for some in (read or {}).values() for run in some}]
    return Timeline(mentions=list(mentioned), sites_read={site: {folder(run, "mentions") for run in some} for site, some in (read or {}).items()}, looks=sorted(looks, key=lambda one: (one.time, one.name, one.url)), software=sorted(software, key=lambda one: (one.time, one.name, one.url)), runs=sorted(runs, key=lambda run: (run.time, run.format)), sightings={name: sorted(some, key=lambda one: one.time) for name, some in per_name.items()},
                    wildcards={folder(run): set(parents) for run, parents in (wildcards or {}).items()},
                    unknown_parents={folder(run): set(parents) for run, parents in (unknown or {}).items()}, findings=list(findings), collected=collected or {}, sites=sorted(sites, key=lambda one: (one.time, one.name, one.url)))
