import sqlite3
import pytest
from Mimir.MimirSchema import SCHEMA_VERSION, is_database, open_db


def test_a_new_database_gets_every_table_and_the_schema_version(tmp_path):
    conn = open_db(tmp_path / "deeper" / "y.db")       # the folder is created too
    tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables == {"targets", "runs", "names", "sightings", "records", "failures", "wildcards", "wildcard_answers",
                      "unknown_parents", "findings", "changes", "reported_runs", "collected", "sites", "software_sites", "software", "looks", "mentions", "texts", "mentioned"}
    # another table or column needs another version, or an older database is opened as if it had it
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 8


def test_an_existing_database_is_opened_as_it_is(tmp_path):
    conn = open_db(tmp_path / "y.db")
    with conn:
        conn.execute("INSERT INTO targets (name) VALUES ('acme')")
    conn.close()
    assert [row["name"] for row in open_db(tmp_path / "y.db").execute("SELECT name FROM targets")] == ["acme"]


def test_a_database_with_another_schema_version_is_refused_with_what_to_do(tmp_path):
    conn = open_db(tmp_path / "y.db")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(ValueError, match=f"schema version {SCHEMA_VERSION + 1}, this Mimir uses {SCHEMA_VERSION}: run `mimir rebuild`"):
        open_db(tmp_path / "y.db")


def test_rows_must_point_at_rows_that_exist(tmp_path):
    # foreign keys are off by default in SQLite; open_db turns them on
    conn = open_db(tmp_path / "y.db")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO names (target_id, name) VALUES (99, 'x.example.com')")


def test_a_status_must_be_one_of_the_known_ones(tmp_path):
    conn = open_db(tmp_path / "y.db")
    with conn:
        conn.execute("INSERT INTO targets (name) VALUES ('acme')")
        conn.execute("INSERT INTO runs (target_id, folder, format, format_version, imported_at, sha256) VALUES (1, 'r', 'resolved', 1, 't', 'h')")
        conn.execute("INSERT INTO names (target_id, name) VALUES (1, 'x.example.com')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO sightings (run_id, name_id, status) VALUES (1, 1, 'maybe')")


def test_a_file_that_isnt_a_database_is_refused(tmp_path):
    (tmp_path / "notes.txt").write_text("not a database, but long enough to look like something")
    assert not is_database(tmp_path / "notes.txt")
    with pytest.raises(ValueError, match="isn't a SQLite database"):
        open_db(tmp_path / "notes.txt")
    open_db(tmp_path / "y.db").close()
    assert is_database(tmp_path / "y.db")
