# Takeover findings that are new, or more serious than they were (decision AG7: this was Skuld's until 2026-12-25).
from Argus.ArgusResults import FINDING, Change
from Mimir.MimirQuery import VERDICTS
from Mimir.MimirResults import StoredFinding
from Mimir.MimirTimeline import Timeline

WORTH_TELLING = ("claimable", "edge_case", "needs_review")


def seriousness(finding: StoredFinding | None) -> int:
    # lower is more serious; nothing, or a verdict not known here, comes last
    return VERDICTS.index(finding.verdict) if finding is not None and finding.verdict in VERDICTS else len(VERDICTS)


def finding_changes(timeline: Timeline, before: set[str], after: set[str]) -> list[Change]:
    # before, after: the runs earlier reports covered, and those with the new ones added. A finding that was over and comes back is new again
    def standing(runs: set[str]) -> dict[tuple, StoredFinding]:
        return {(finding.name, finding.kind, finding.points_at): finding for finding in timeline.standing(runs)}
    known, now = standing(before), standing(after)
    news = {key: finding for key, finding in now.items() if finding.verdict in WORTH_TELLING and seriousness(finding) < seriousness(known.get(key))}
    return [Change(FINDING, finding.name, finding.time, finding.run, (finding.kind, finding.points_at, finding.verdict),
                   {"finding": finding.kind, "points_at": finding.points_at, "verdict": finding.verdict, "score": finding.score,
                    "before": known[key].verdict if key in known else None, "next_step": finding.details.get("next_step")})
            for key, finding in sorted(news.items(), key=lambda one: (seriousness(one[1]), -(one[1].score or 0), one[1].name, one[1].points_at or ""))]
