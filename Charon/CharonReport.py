# What a run of Charon shows: a line for each kind of check, the dashboard's panels, and the report at the end. It only reads what
# the checks found and the verdicts on it (CharonJudge).
from Charon.CharonDNS import DnsChecker
from Charon.CharonHTTP import HttpChecker
from Charon.CharonRDAP import RdapChecker
from Charon.CharonResults import CLAIMABLE, COMMUNITY, EDGE_CASE, EXISTS, FAILED, NEEDS_REVIEW, NOT_CLAIMABLE, NXDOMAIN, RDAP_FOUND, RDAP_NO_SERVER, RDAP_NOT_FOUND, UNREGISTERED, VERDICTS, CharonResult, Finding, Kind
from common.console import format_duration
from common.display import PanelData, Section

VERDICT_WORDS = {CLAIMABLE: "claimable", EDGE_CASE: "edge cases", NEEDS_REVIEW: "to review", NOT_CLAIMABLE: "not claimable"}


# --- while it runs ---

def dns_line(findings: list[Finding], dns: DnsChecker) -> str:
    changed = sum(1 for f in findings if f.dns is not None and f.dns.changed is not None)
    checked = [f.dns for f in findings if f.dns is not None and f.dns.changed is None and f.candidate.kind != Kind.RESOLVES]

    def count(test):
        return sum(1 for check in checked if test(check))
    return (f"DNS checks ({dns.lookups} lookups): of {len(checked)} dangling targets, {count(lambda c: c.target == NXDOMAIN)} still don't exist, "
            f"{count(lambda c: c.target == EXISTS)} exist now, {count(lambda c: c.target == FAILED)} failed; "
            f"{count(lambda c: c.own_zone)} in the target's own zone, {count(lambda c: c.domain_status == UNREGISTERED)} under a domain that seems unregistered"
            + (f"; {changed} names lead somewhere else than in the file" if changed else ""))


def rdap_line(findings: list[Finding], rdap: RdapChecker) -> str:
    answers = list({f.dns.domain: f.dns.rdap for f in findings if f.dns is not None and f.dns.rdap is not None}.values())     # several names can be under one
    return (f"RDAP ({rdap.requests} requests): of {len(answers)} domains DNS calls unregistered, {answers.count(RDAP_NOT_FOUND)} confirmed, "
            f"{answers.count(RDAP_FOUND)} registered after all, {answers.count(RDAP_NO_SERVER)} without RDAP, {answers.count(FAILED)} failed")


def http_line(findings: list[Finding], http: HttpChecker, sources: list[str]) -> str:
    pages = [f for f in findings if f.http is not None]
    answered = sum(1 for f in pages if any(r.status is not None for r in f.http))
    found = {source: sum(1 for f in pages if any(r.matched.get(source) for r in f.http)) for source in sources}
    by_page = sum(1 for f in pages if COMMUNITY in f.matches and f.matches[COMMUNITY].matched_by == "fingerprint")
    busy = sum(1 for f in pages if any(r.too_many for r in f.http))
    found_text = ", ".join(f"{source} {count}" for source, count in found.items())
    return (f"HTTP checks ({http.requests} requests): of {len(pages)} names, {answered} answered, {len(pages) - answered} never did; "
            f"a fingerprint found: {found_text} ({by_page} recognised by the page alone)" + (f"; {busy} not seen whole: too many requests" if busy else ""))


def panels(findings: list[Finding], dns: DnsChecker, rdap: RdapChecker, http: HttpChecker) -> list[PanelData]:
    counts = {kind: sum(f.candidate.kind == kind for f in findings) for kind in Kind}
    candidates = PanelData("candidates", [("dangling", f"{counts[Kind.DANGLING]:,}"), ("dangling wildcards", f"{counts[Kind.DANGLING_WILDCARD]:,}"),
                                          ("on a known service", f"{counts[Kind.RESOLVES]:,}")])
    sent = PanelData("sent", [("DNS lookups", f"{dns.lookups:,}"), ("RDAP requests", f"{rdap.requests:,}"), ("HTTP requests", f"{http.requests:,}")])
    unregistered = sum(1 for f in findings if f.dns is not None and f.dns.domain_status == UNREGISTERED)
    fingerprints = sum(1 for f in findings if f.http and any(any(r.matched.values()) for r in f.http))
    seen = PanelData("seen so far", [("domains not in DNS", f"{unregistered:,}"), ("unclaimed pages", f"{fingerprints:,}")],
                     border="green" if unregistered or fingerprints else "cyan")
    return [candidates, sent, seen]


def points_at(finding: Finding) -> str:
    # what the name points at, for the report: the hop the service was recognised on (Q5: "cdn.adobeaemcloud.com" next to
    # Adobe Experience Manager, not the end of the chain inside Adobe's own CDN), or the chain's end when no list knows it
    if finding.verdict_from is not None:
        return finding.matches[finding.verdict_from].host
    return finding.candidate.target


def opinion_text(finding: Finding, source: str) -> str:
    # one list's view for the report: "edge case 50 · Azure App Service", or "-" when that list doesn't know the service
    opinion = finding.opinions.get(source)
    if opinion is None:
        return "-"
    return f"{opinion.verdict.replace('_', ' ')} {opinion.score} · {finding.matches[source].provider.name}"


def report(display, result: CharonResult, times: dict, elapsed: float, dns, rdap, http, output_path) -> None:
    findings = sorted(result.findings, key=lambda f: (VERDICTS.index(f.verdict), -f.score, f.candidate.name))
    counts = {verdict: sum(f.verdict == verdict for f in findings) for verdict in VERDICTS}
    summary = ", ".join(f"{counts[v]} {VERDICT_WORDS[v]}" for v in VERDICTS)
    how = "done in" if result.complete else f"stopped with {result.unchecked:,} candidates not checked, after"
    headline = f"{how} {format_duration(elapsed)}: {len(findings)} candidates, {summary}"

    # each list's own view next to the headline, so a disagreement shows what each list thinks
    sources = list(result.providers)
    lines = [headline]
    for finding in findings:
        flag = " !" if finding.disagreement else ""
        views = "; ".join(f"{source}: {opinion_text(finding, source).replace(' · ', ', ')}" for source in sources if source in finding.opinions)
        lines.append(f"{finding.verdict}{flag} ({finding.score}): {finding.candidate.name} → {points_at(finding)} [{views or 'no list knows the service'}]")
        if finding.verdict != NOT_CLAIMABLE:
            lines.append(f"    next: {finding.next_step}")
    if any(f.disagreement for f in findings):
        lines.append("! = the lists disagree; the verdict is the curated list's")

    rows = [(f.verdict + (" !" if f.disagreement else ""), f.score, f.candidate.name, points_at(f), *(opinion_text(f, source) for source in sources))
            for f in findings]
    title = "Findings (! = the lists disagree; the verdict is the curated list's)" if any(f.disagreement for f in findings) else "Findings"
    sections = [Section(title, rows, header=("verdict", "score", "name", "points at", *sources))] if rows else []
    sections.append(Section("Checks", [("DNS lookups", f"{dns.lookups:,}"), ("RDAP requests", f"{rdap.requests:,}"), ("HTTP requests", f"{http.requests:,}")]
                            + [(label, format_duration(seconds)) for label, seconds in times.items()] + [("total", format_duration(elapsed))]))
    sections.append(Section("Input", [("file", result.input.path), ("complete", "yes" if result.input.complete else f"no ({result.input.stop_reason})"),
                                      ("outside the scope", f"{result.out_of_scope:,}"), ("no known service", f"{result.no_known_service:,}"),
                                      ("unverified, not checked", f"{result.input.unverified:,}")]))
    display.report(headline, lines, sections)
    if output_path is not None:
        display.info(f"Findings written to {output_path}")
