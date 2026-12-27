# What the store last knew about every name of a target, as a resolved.json: for a module whose usual input couldn't be made (Skuld's
# decision OR6). The second writer of that format, next to Huginn: tests in the root tests/ keep it readable for who reads those.
from Mimir.MimirIO import timestamp, utc_now
from Mimir.MimirQuery import NEWEST_FIRST, RUN_TIME, MimirQuery
from Mimir.MimirResults import CONCLUSIVE


def last_known(store: MimirQuery, target: str) -> dict:
    # the best the store knows about every name, in the shape of a resolved.json: input for a module whose usual input
    # couldn't be made (Skuld's decision OR6). Each name goes by the last run that could tell whether it exists; a later one
    # that got no answer (failed, unverified) doesn't take that away. Marked with from_store, so it can never come
    # back in as a new run
    target_id = store.target_id(target)
    rows = store.conn.execute(f"""
        SELECT * FROM (
            SELECT names.name, names.id AS name_id, sightings.*, {RUN_TIME} AS time,
                   ROW_NUMBER() OVER (PARTITION BY names.id ORDER BY {NEWEST_FIRST}) AS newest
            FROM names
            JOIN sightings ON sightings.name_id = names.id
            JOIN runs ON runs.id = sightings.run_id
            WHERE names.target_id = ? AND sightings.status IN ({', '.join('?' * len(CONCLUSIVE))}))
        WHERE newest = 1
        ORDER BY name""", (target_id, *CONCLUSIVE)).fetchall()
    wildcards = last_wildcards(store, target, target_id)
    if not rows and not wildcards:
        # not an empty list: whoever reads that would take it for "everything is gone"
        raise ValueError(f"no run could tell yet whether any name of {target} exists")
    lists = {"resolved": [], "no_ip": [], "dangling": []}
    for row in rows:
        if row["status"] == "gone":
            continue
        records = store.conn.execute("SELECT owner, rtype, value FROM records WHERE run_id = ? AND name_id = ? ORDER BY rowid", (row["run_id"], row["name_id"]))
        entry = {"name": row["name"], "source": row["source"], "records": [dict(record) for record in records]}
        if row["status"] == "dangling":
            entry["target"] = row["dangling_target"]
        lists[row["status"]].append(entry)
    return {"format": "resolved", "format_version": 1, "from_store": True, "generated_at": timestamp(utc_now()),
            "complete": True, "stop_reason": None, "unchecked": 0,
            "resolved": lists["resolved"], "exist_without_ip": lists["no_ip"], "dangling": lists["dangling"],
            "gone": [row["name"] for row in rows if row["status"] == "gone"], "failed": [],
            "wildcards_checked": True, "wildcards": wildcards, "unknown_parents": [], "unverified": [], "liars": []}


def last_wildcards(store: MimirQuery, target: str, target_id: int) -> list[dict]:
    # per parent, the wildcard as the last run that found one saw it; without the ones a later run looked for and didn't find
    line = store.timeline(target)
    order = {run.folder: place for place, run in enumerate(line.runs)}

    def gone(row) -> bool:
        later = [run for run in line.looked_at(f"*.{row['parent']}") if order[run] > order[row["folder"]] and line.runs[order[run]].complete is not False]
        # a wildcard seen at several levels is in the file once, at the highest
        return any(not any(row["parent"].endswith(f".{parent}") for parent in line.wildcards.get(run, ())) for run in later)
    rows = store.conn.execute(f"""
        SELECT * FROM (
            SELECT wildcards.*, runs.folder, ROW_NUMBER() OVER (PARTITION BY wildcards.parent ORDER BY {NEWEST_FIRST}) AS newest
            FROM wildcards JOIN runs ON runs.id = wildcards.run_id
            WHERE runs.target_id = ?)
        WHERE newest = 1 ORDER BY parent""", (target_id,)).fetchall()
    found = []
    for row in rows:
        if gone(row):
            continue
        answers = store.conn.execute("SELECT kind, value FROM wildcard_answers WHERE run_id = ? AND parent = ? ORDER BY value", (row["run_id"], row["parent"])).fetchall()
        # one without an answer of its own is an empty one: every name below it seems to exist
        found.append({"name": row["parent"], "ips": [a["value"] for a in answers if a["kind"] == "ip"],
                      "dangling_targets": [a["value"] for a in answers if a["kind"] == "dangling_target"], "empty": not answers, "rejected": row["rejected"]})
    return found
