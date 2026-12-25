import json
import shutil
from datetime import datetime
import pytest
from Mimir.MimirImport import import_file
from Mimir.MimirRebuild import rebuild
from Mimir.MimirSchema import SCHEMA_VERSION, open_db
from Mimir.tests.helpers import change, changes_json, collected_json, entry, finding, make_target, resolved_json, takeover_json, web_json, write_json

NOW = datetime(2026, 12, 23, 10, 0, 0)
TABLES = ("targets", "runs", "names", "sightings", "records", "failures", "wildcards", "wildcard_answers", "unknown_parents", "findings", "changes", "reported_runs", "collected", "sites")


@pytest.fixture
def filled(tmp_path):
    # two targets; acme's takeover imported last although it was written between its two resolved runs
    db = tmp_path / "y.db"
    conn = open_db(db)
    acme, beta = make_target(tmp_path, "acme"), make_target(tmp_path, "beta")
    one = resolved_json(resolved=[entry("www.example.com")], gone=["old.example.com"], unknown_parents=["dev.example.com"],
                        failed=[{"name": "slow.example.com", "source": "input", "rtype": "A", "fails": 3}],
                        wildcards=[{"name": "w.example.com", "ips": ["192.0.2.9"], "dangling_targets": [], "rejected": 4}])
    files = [(acme, one), (acme, resolved_json(resolved=[entry("www.example.com")], generated_at="2026-12-20T00:00:00Z")),
             (beta, one), (acme, takeover_json(findings=[finding()])), (acme, changes_json(changes=[change()], runs=["20261219-033513-resolved"])), (acme, collected_json()), (acme, web_json())]
    for i, (target, data) in enumerate(files):
        import_file(conn, target, write_json(tmp_path / f"{i}.json", data), now=NOW)
    conn.close()
    return db


def content(db):
    # everything in the database, with row ids left out where the import order decides them: every row by what it points at
    conn = open_db(db)
    runs = {row["id"]: (row["target"], row["folder"]) for row in conn.execute("SELECT runs.id, targets.name AS target, folder FROM runs JOIN targets ON targets.id = target_id")}
    names = {row["id"]: row["name"] for row in conn.execute("SELECT id, name FROM names")}
    pointers = {"run_id": runs, "input_run_id": runs | {None: None}, "name_id": names}
    everything = {}
    for table in TABLES:
        everything[table] = sorted(repr({key: pointers.get(key, {}).get(row[key], row[key]) for key in row.keys() if key not in ("id", "target_id")})
                                   for row in conn.execute(f"SELECT * FROM {table}"))
    conn.close()
    return everything


def folder_of(tmp_path, name, target="acme"):
    return tmp_path / "targets" / target / "runs" / name


def test_a_rebuild_gives_the_same_database(tmp_path, filled):
    before = content(filled)
    assert all(before[table] for table in TABLES)       # the comparison covers every table
    rebuilt = rebuild(filled, tmp_path / "targets")
    assert content(filled) == before and rebuilt.notes == []
    assert [(target, run.folder.name) for target, run in rebuilt.imported] == [
        ("acme", "20261219-033513-resolved"), ("beta", "20261219-033513-resolved"), ("acme", "20261219-034000-takeover"), ("acme", "20261220-000000-resolved"), ("acme", "20261220-001000-changes"), ("acme", "20261221-000000-collected"), ("acme", "20261221-120000-web")]


def test_a_rebuild_replaces_a_database_with_another_schema_version(tmp_path, filled):
    before = content(filled)
    conn = open_db(filled)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    rebuild(filled, tmp_path / "targets")
    assert content(filled) == before


def test_a_rebuild_needs_no_database_to_start_from(tmp_path, filled):
    before = content(filled)
    filled.unlink()
    rebuild(filled, tmp_path / "targets")
    assert content(filled) == before


def test_a_rebuild_makes_the_link_an_import_in_the_wrong_order_couldnt(tmp_path):
    conn, target = open_db(tmp_path / "y.db"), make_target(tmp_path)
    assert import_file(conn, target, write_json(tmp_path / "t.json", takeover_json()), now=NOW).notes
    import_file(conn, target, write_json(tmp_path / "r.json", resolved_json()), now=NOW)
    conn.close()
    rebuild(tmp_path / "y.db", tmp_path / "targets")
    linked = open_db(tmp_path / "y.db").execute("SELECT i.format FROM runs r JOIN runs i ON i.id = r.input_run_id").fetchall()
    assert [row["format"] for row in linked] == ["resolved"]


def test_a_broken_run_folder_stops_the_rebuild_and_leaves_the_old_database(tmp_path, filled):
    before = content(filled)
    write_json(folder_of(tmp_path, "20261220-000000-resolved") / "resolved.json", resolved_json(unchecked=9))
    with pytest.raises(ValueError, match="20261220-000000-resolved/resolved.json was changed after it was imported"):
        rebuild(filled, tmp_path / "targets")
    assert content(filled) == before
    assert not list(tmp_path.glob("*.rebuilding*"))


def test_a_run_whose_folder_was_removed_is_left_out_and_named(tmp_path, filled):
    shutil.rmtree(folder_of(tmp_path, "20261220-000000-resolved"))
    rebuilt = rebuild(filled, tmp_path / "targets")
    assert len(rebuilt.imported) == 6
    assert rebuilt.notes == ["acme: 20261220-000000-resolved was in the old database, but its run folder is gone, so it isn't in the new one"]


def test_two_folders_with_the_same_file_become_one_run(tmp_path, filled):
    # an import killed between keeping the file and writing the rows leaves a folder; importing again makes a second one
    first = folder_of(tmp_path, "20261219-033513-resolved")
    shutil.copytree(first, first.with_name(first.name + "-2"))
    rebuilt = rebuild(filled, tmp_path / "targets")
    assert len(rebuilt.imported) == 7
    assert rebuilt.notes == ["acme: 20261219-033513-resolved-2 holds the same file as 20261219-033513-resolved, skipped"]


def test_a_scope_narrowed_since_the_import_doesnt_undo_history(tmp_path, filled):
    # a rebuild doesn't look at target.toml at all: the scope was checked when the file was imported
    assert not (tmp_path / "targets" / "acme" / "target.toml").exists()
    assert len(rebuild(filled, tmp_path / "targets").imported) == 7


def test_without_run_folders_the_database_isnt_replaced_by_an_empty_one(tmp_path, filled):
    before = content(filled)
    (tmp_path / "elsewhere").mkdir()
    with pytest.raises(ValueError, match="no run folders under .*elsewhere"):
        rebuild(filled, tmp_path / "elsewhere")
    assert content(filled) == before


def test_a_file_that_isnt_a_database_is_never_replaced(tmp_path, filled):
    notes = tmp_path / "notes.json"
    notes.write_text(json.dumps({"mine": "keep this"}))
    with pytest.raises(ValueError, match="isn't a SQLite database, so a rebuild won't replace it"):
        rebuild(notes, tmp_path / "targets")
    assert json.loads(notes.read_text()) == {"mine": "keep this"}


def test_a_journal_left_by_a_crash_doesnt_reach_the_new_database(tmp_path, filled):
    # with the old database still there SQLite deals with its journal itself; one deleted by hand leaves the journal, which
    # SQLite would then apply to the new database
    journal = tmp_path / "y.db-journal"
    journal.write_bytes(b"left by the old database")
    filled.unlink()
    rebuild(filled, tmp_path / "targets")
    assert not journal.exists()
