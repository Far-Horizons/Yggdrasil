import json
import threading
from datetime import datetime
import pytest
from Mimir import MimirImport
from Mimir.MimirImport import import_file, import_in_place
from Mimir.MimirRebuild import rebuild
from Mimir.MimirSchema import only_writer, open_db
from Mimir.tests.helpers import entry, make_target, resolved_json, takeover_json, web_json, write_json

NOW = datetime(2026, 12, 24, 10, 0, 0)


@pytest.fixture
def conn(tmp_path):
    return open_db(tmp_path / "y.db")


def written(tmp_path, data, folder=".working-1", name="resolved.json"):
    # what a module leaves behind: its file in a folder of its own among the target's runs
    place = tmp_path / "targets" / "acme" / "runs" / folder
    place.mkdir(parents=True, exist_ok=True)
    return write_json(place / name, data)


def runs(tmp_path):
    return sorted(p.name for p in (tmp_path / "targets" / "acme" / "runs").iterdir())


def count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_the_folder_gets_its_real_name_and_nothing_is_copied(conn, tmp_path):
    path = written(tmp_path, resolved_json(resolved=[entry("a.example.com")]))
    (path.parent / "events.jsonl").write_text("{}")         # what else is in there comes along
    inode = path.stat().st_ino
    imported = import_in_place(conn, make_target(tmp_path), path, now=NOW)
    assert runs(tmp_path) == ["20261219-033513-resolved"] and imported.counts == {"resolved": 1}
    assert sorted(p.name for p in imported.folder.iterdir()) == ["events.jsonl", "resolved.json", "run.json"]
    assert (imported.folder / "resolved.json").stat().st_ino == inode
    assert json.loads((imported.folder / "run.json").read_text())["source_path"] == str(imported.folder / "resolved.json")


def test_the_rows_are_those_of_a_normal_import_and_a_rebuild_finds_the_run(conn, tmp_path):
    target = make_target(tmp_path)
    import_in_place(conn, target, written(tmp_path, resolved_json(resolved=[entry("a.example.com")])), now=NOW)
    second = import_in_place(conn, target, written(tmp_path, takeover_json(), name="takeover.json"), now=NOW)
    assert conn.execute("SELECT input_run_id FROM runs WHERE id = ?", (second.run_id,)).fetchone()[0] == 1 and count(conn, "names") == 1
    conn.close()
    assert len(rebuild(tmp_path / "y.db", tmp_path / "targets").imported) == 2


def test_two_runs_of_the_same_second_keep_their_own_folders(conn, tmp_path):
    target = make_target(tmp_path)
    import_in_place(conn, target, written(tmp_path, resolved_json(unchecked=1)), now=NOW)
    import_in_place(conn, target, written(tmp_path, resolved_json(unchecked=2)), now=NOW)
    assert runs(tmp_path) == ["20261219-033513-resolved", "20261219-033513-resolved-2"]


@pytest.mark.parametrize("folder, name", [
    ("working", "resolved.json"),               # no dot: it could be a finished run
    (".working-1", "result.json"),              # a rebuild wouldn't find this name
    (".working-1/deeper", "resolved.json"),
])
def test_a_file_that_isnt_in_place_is_refused(conn, tmp_path, folder, name):
    path = written(tmp_path, resolved_json(), folder, name)
    with pytest.raises(ValueError, match="isn't in place"):
        import_in_place(conn, make_target(tmp_path), path, now=NOW)
    assert path.exists() and count(conn, "runs") == 0


def test_another_targets_folder_isnt_in_place(conn, tmp_path):
    path = written(tmp_path, resolved_json())
    with pytest.raises(ValueError, match="isn't in place"):
        import_in_place(conn, make_target(tmp_path, "beta"), path, now=NOW)


def test_whatever_goes_wrong_the_modules_file_stays_where_it_is(conn, tmp_path, monkeypatch):
    target = make_target(tmp_path)
    outside = written(tmp_path, resolved_json(resolved=[entry("a.example.org")]))
    with pytest.raises(ValueError, match="outside acme's scope"):
        import_in_place(conn, target, outside, now=NOW)
    broken = written(tmp_path, resolved_json(failed=[{"name": "x.example.com", "source": "input"}]), ".working-2")
    with pytest.raises(ValueError, match="isn't shaped like"):
        import_in_place(conn, target, broken, now=NOW)

    def crash(*args):
        raise RuntimeError("disk full")
    fine = written(tmp_path, resolved_json(), ".working-3")
    monkeypatch.setattr(MimirImport, "write_run", crash)
    with pytest.raises(RuntimeError):
        import_in_place(conn, target, fine, now=NOW)
    assert runs(tmp_path) == [".working-1", ".working-2", ".working-3"] and count(conn, "runs") == 0
    assert [p.name for p in fine.parent.iterdir()] == ["resolved.json"]


def test_the_same_content_isnt_imported_twice_either_way(conn, tmp_path):
    target = make_target(tmp_path)
    import_file(conn, target, write_json(tmp_path / "r.json", resolved_json()), now=NOW)
    with pytest.raises(ValueError, match="already imported"):
        import_in_place(conn, target, written(tmp_path, resolved_json()), now=NOW)


def test_a_rebuild_leaves_unfinished_runs_alone(conn, tmp_path):
    target = make_target(tmp_path)
    import_in_place(conn, target, written(tmp_path, resolved_json()), now=NOW)
    conn.close()
    (tmp_path / "targets" / "acme" / "runs" / ".working-9").mkdir()        # a module is writing here right now
    rebuilt = rebuild(tmp_path / "y.db", tmp_path / "targets")
    assert len(rebuilt.imported) == 1 and rebuilt.notes == []


def test_pages_stay_in_the_folder_they_were_written_in(conn, tmp_path):
    path = written(tmp_path, web_json(pages_file="web.pages.zip"), name="web.json")
    (path.parent / "web.pages.zip").write_bytes(b"zip")
    imported = import_in_place(conn, make_target(tmp_path), path, now=NOW)
    assert runs(tmp_path) == ["20261221-120000-web"] and (imported.folder / "web.pages.zip").read_bytes() == b"zip"


# --- the logic review of 2026-12-25 ---

def test_an_import_that_was_killed_at_the_very_end_is_finished_by_the_next(conn, tmp_path, monkeypatch):
    # killed between the rows and the folder's name. Before, the name came first, and a run without rows was never found again
    path, target = written(tmp_path, resolved_json(resolved=[entry("a.example.com")])), make_target(tmp_path)
    real = type(path).rename

    def killed(self, to):
        raise KeyboardInterrupt
    monkeypatch.setattr(type(path), "rename", killed)
    with pytest.raises(KeyboardInterrupt):
        import_in_place(conn, target, path, now=NOW)
    monkeypatch.setattr(type(path), "rename", real)
    assert runs(tmp_path) == [".working-1"] and count(conn, "runs") == 1
    imported = import_in_place(conn, target, path, now=NOW)
    assert runs(tmp_path) == ["20261219-033513-resolved"] and count(conn, "runs") == 1 and "cut off" in imported.notes[0]
    assert (imported.folder.name, imported.run_id) == ("20261219-033513-resolved", 1) and (imported.folder / "run.json").is_file()


def test_an_import_waits_for_a_rebuild_and_the_other_way_round(tmp_path):
    # a run that was imported while a rebuild went on was in the old database only
    order = []

    def second():
        with only_writer(tmp_path / "y.db"):
            order.append("second")
    with only_writer(tmp_path / "y.db"):
        other = threading.Thread(target=second)
        other.start()
        other.join(0.2)
        order.append("first")
    other.join(5)
    assert order == ["first", "second"]
