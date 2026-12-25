# Takeover findings that are new, or more serious than they were (decision AG7: this was Skuld's until 2026-12-25).
from Argus.ArgusResults import FINDING, Change
from Mimir.MimirQuery import VERDICTS, StoredFinding

WORTH_TELLING = ("claimable", "edge_case", "needs_review")


def standing(findings: list[StoredFinding], runs: set[str]) -> dict[tuple, StoredFinding]:
    # what counted after these runs: each name's findings from the last of them that judged it
    last_run = {finding.name: finding.run for finding in findings if finding.run in runs}       # they come oldest first
    return {(finding.name, finding.kind, finding.target): finding for finding in findings if finding.run == last_run.get(finding.name)}


def seriousness(finding: StoredFinding | None) -> int:
    # lower is more serious; nothing, or a verdict not known here, comes last
    return VERDICTS.index(finding.verdict) if finding is not None and finding.verdict in VERDICTS else len(VERDICTS)


def finding_changes(findings: list[StoredFinding], before: set[str], after: set[str]) -> list[Change]:
    # before, after: the runs earlier reports covered, and those with the new ones added
    known, now = standing(findings, before), standing(findings, after)
    news = [finding for key, finding in now.items() if finding.verdict in WORTH_TELLING and seriousness(finding) < seriousness(known.get(key))]
    return [Change(FINDING, finding.name, finding.time, finding.run, (finding.kind, finding.target, finding.verdict),
                   {"finding": finding.kind, "points_at": finding.target, "verdict": finding.verdict, "score": finding.score,
                    "before": known[key].verdict if (key := (finding.name, finding.kind, finding.target)) in known else None,
                    "next_step": finding.details.get("next_step")})
            for finding in sorted(news, key=lambda one: (seriousness(one), -(one.score or 0), one.name, one.target or ""))]
