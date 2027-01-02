import json
from datetime import datetime
import pytest
from Mimir.MimirIO import folder_name, format_of, keep, kept_run, make_run_folder, read_output
from Mimir.tests.helpers import resolved_json, takeover_json, write_json

NOW = datetime(2026, 12, 23, 10, 0, 0)


def test_a_versioned_file_is_read_with_its_format_version_and_hash(tmp_path):
    output = read_output(write_json(tmp_path / "r.json", resolved_json()))
    assert (output.format, output.format_version, output.generated_at) == ("resolved", 1, "2026-12-19T03:35:13Z")
    assert len(output.sha256) == 64 and output.raw == (tmp_path / "r.json").read_bytes()


def test_a_file_from_before_format_versions_is_recognised_by_its_lists_as_version_0(tmp_path):
    assert format_of(resolved_json(version=0), "f") == ("resolved", 0)
    assert format_of(takeover_json(version=0), "f") == ("takeover", 0)


@pytest.mark.parametrize("data, message", [
    ({"findings": []}, "no \"format\" and doesn't look like a file from before format versions"),
    ({"resolved": [], "dangling": []}, "no \"format\" and doesn't look like a file from before format versions"),    # two of its four lists aren't enough
    ({"input": {}, "findings": []}, "no \"format\" and doesn't look like a file from before format versions"),        # nor two of takeover's three parts
    ({"format": "screenshots", "format_version": 1}, "is a 'screenshots' file; Mimir imports \\['changes', 'collected', 'looks', 'mentions', 'resolved', 'takeover', 'technologies', 'web'\\]"),
    ({"format": ["resolved"], "format_version": 1}, "Mimir imports"),
    ({"format": "takeover", "format_version": 2}, "takeover format version 2; this Mimir reads up to version 1: update Mimir"),
    ({"format": "resolved", "format_version": 2}, "resolved format version 2; this Mimir reads up to version 1: update Mimir"),
    ({"format": "resolved", "format_version": True}, "no valid format_version"),
    ({"format": "resolved", "format_version": 0}, "no valid format_version"),
    ({"format": "resolved"}, "no valid format_version"),
])
def test_a_format_or_version_mimir_doesnt_know_is_refused(data, message):
    with pytest.raises(ValueError, match=message):
        format_of(data, "f")


@pytest.mark.parametrize("text", ["not json", "[1, 2]"])
def test_a_file_that_isnt_a_json_object_is_refused(tmp_path, text):
    (tmp_path / "x.json").write_text(text)
    with pytest.raises(ValueError, match="isn't"):
        read_output(tmp_path / "x.json")


def test_a_run_folder_is_named_after_when_the_file_was_written():
    assert folder_name("2026-12-19T03:35:13Z", "resolved", NOW) == "20261219-033513-resolved"
    assert folder_name(None, "resolved", NOW) == "20261223-100000-resolved"      # no time in the file: the import time
    with pytest.raises(ValueError, match="generated_at"):
        folder_name("yesterday", "resolved", NOW)


def test_a_second_run_folder_with_the_same_name_gets_a_number(tmp_path):
    first = make_run_folder(tmp_path / "runs", "20261219-033513-resolved")
    second = make_run_folder(tmp_path / "runs", "20261219-033513-resolved")
    third = make_run_folder(tmp_path / "runs", "20261219-033513-resolved")
    assert [f.name for f in (first, second, third)] == ["20261219-033513-resolved", "20261219-033513-resolved-2", "20261219-033513-resolved-3"]


def test_the_file_is_kept_unchanged_with_what_only_the_import_knows(tmp_path):
    source = tmp_path / "some name.json"
    source.write_text(json.dumps(resolved_json()) + "\n\n")        # byte for byte, odd whitespace included
    output = read_output(source)
    folder = make_run_folder(tmp_path / "runs", "r")
    keep(output, folder, "2026-12-23T10:00:00Z")
    assert (folder / "resolved.json").read_bytes() == source.read_bytes()
    assert json.loads((folder / "run.json").read_text()) == {"imported_at": "2026-12-23T10:00:00Z", "source_path": str(source.resolve()),
                                                            "sha256": output.sha256}


# --- reading a kept run back, for a rebuild ---

def kept(tmp_path):
    output = read_output(write_json(tmp_path / "r.json", resolved_json()))
    folder = make_run_folder(tmp_path / "runs", "r")
    keep(output, folder, "2026-12-23T10:00:00Z")
    return folder, output


def test_a_kept_run_reads_back_as_it_was_imported(tmp_path):
    folder, output = kept(tmp_path)
    again, info = kept_run(folder)
    assert (again.raw, again.format, again.sha256) == (output.raw, "resolved", output.sha256)
    assert info == {"imported_at": "2026-12-23T10:00:00Z", "source_path": str((tmp_path / "r.json").resolve()), "left_out": []}


def test_a_kept_file_changed_since_its_import_is_refused(tmp_path):
    folder, _ = kept(tmp_path)
    write_json(folder / "resolved.json", resolved_json(unchecked=1))
    with pytest.raises(ValueError, match="was changed after it was imported"):
        kept_run(folder)


@pytest.mark.parametrize("missing", ["run.json", "resolved.json"])
def test_a_run_folder_missing_a_file_is_refused_with_what_to_do(tmp_path, missing):
    folder, _ = kept(tmp_path)
    (folder / missing).unlink()
    with pytest.raises(ValueError, match="isn't a complete run folder .* remove the folder and import the file again"):
        kept_run(folder)


def test_a_run_file_that_cant_be_read_is_refused(tmp_path):
    folder, _ = kept(tmp_path)
    (folder / "run.json").write_text('{"imported_at": "x"}')
    with pytest.raises(ValueError, match="run.json can't be read .KeyError"):
        kept_run(folder)
