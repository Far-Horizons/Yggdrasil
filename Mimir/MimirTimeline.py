# A target's whole history at once, and what follows from it: which runs looked at something, and which findings still count. Comparing
# runs needs all of it (Argus), and so does what the store last knew (MimirExport).
from Mimir.MimirResults import Collected, MentionHistory, Run, Sighting, StoredFinding, StoredLook, StoredSite, StoredSoftware
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Timeline:
    """Everything a target's runs said, in the order they happened: for comparing them (Argus)."""
    runs: list[Run]                             # the runs that say something about the target (ABOUT_TARGET)
    sightings: dict[str, list[Sighting]]        # per name, only the ones that could tell whether it exists (CONCLUSIVE)
    wildcards: dict[str, set[str]]              # per run: the parents that were a wildcard
    unknown_parents: dict[str, set[str]]        # per run: the parents whose probes never got an answer
    findings: list[StoredFinding]
    collected: dict[str, list[Collected]] = field(default_factory=dict)     # per name, what outside sources said
    sites: list[StoredSite] = field(default_factory=list)                   # what answered over HTTP, oldest first
    software: list[StoredSoftware] = field(default_factory=list)            # and what runs there, oldest first
    looks: list[StoredLook] = field(default_factory=list)                   # and what it looks like, oldest first
    mentions: list[MentionHistory] = field(default_factory=list)            # the links, forms and calls in scope that its texts mention
    sites_read: dict[str, set[str]] = field(default_factory=dict)           # per website, the runs that read its texts

    def looked_at(self, name: str) -> set[str]:
        """The resolved runs that could tell what this name is; for "*.parent": the ones that looked for a wildcard there. Huginn does
        that for the parent of every name it checks."""
        if not name.startswith("*."):
            return {sighting.run for sighting in self.sightings.get(name, [])}
        parent = name.removeprefix("*.")
        silent = {run.folder for run in self.runs if run.wildcards_checked is False} | {run for run, parents in self.unknown_parents.items() if parent in parents}
        return {sighting.run for below, seen in self.sightings.items() if below.partition(".")[2] == parent for sighting in seen} - silent

    def standing(self, runs: set[str]) -> list[StoredFinding]:
        """The findings that count after these runs: each name's from the last takeover run that judged it, unless that is over. It is
        when a later one read a file in which the name was looked at, and had nothing to say about it: the record was fixed. A run
        that was stopped adds to what was known, and ends nothing."""
        said: dict[str, dict[str, list[StoredFinding]]] = {}        # per run, per name
        for finding in self.findings:
            said.setdefault(finding.run, {}).setdefault(finding.name, []).append(finding)
        order = {run.folder: place for place, run in enumerate(self.runs) if run.folder in runs}
        now: dict[str, dict[tuple, StoredFinding]] = {}
        judged: dict[str, int] = {}         # when each name was last judged
        for run in self.runs:
            if run.folder not in order or run.format != "takeover":
                continue
            here = said.get(run.folder, {})
            for name, findings in here.items():
                fresh = {(finding.kind, finding.points_at): finding for finding in findings}
                now[name], judged[name] = (now.get(name, {}) | fresh if run.complete is False else fresh), order[run.folder]
            if run.complete is False:
                continue
            for name in now.keys() - here.keys():
                looked = self.looked_at(name)
                # without a link it read what the store knew: then a look since the last verdict is what it went by
                if run.input_folder in looked if run.input_folder is not None else any(judged[name] < order.get(folder, -1) < order[run.folder] for folder in looked):
                    del now[name]
        return [finding for findings in now.values() for finding in findings.values()]
