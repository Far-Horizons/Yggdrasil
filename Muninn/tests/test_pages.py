import hashlib
import zipfile
from Muninn.MuninnPages import KeptPages, pages_path


def test_it_goes_next_to_the_results():
    assert str(pages_path("/x/web.json")) == "/x/web.pages.zip" and pages_path(None) is None


def test_every_different_page_is_kept_once_under_its_hash(tmp_path):
    kept = KeptPages(tmp_path / "new" / "web.pages.zip")
    names = [kept.add(body) for body in (b"one", b"two", b"one", b"\x00\xff")]
    assert names[0] == names[2] == hashlib.sha256(b"one").hexdigest() and not (tmp_path / "new" / "web.pages.zip").exists()
    assert kept.file == "web.pages.zip" and kept.close(keep=True) is None and [path.name for path in (tmp_path / "new").iterdir()] == ["web.pages.zip"]
    with zipfile.ZipFile(tmp_path / "new" / "web.pages.zip") as file:
        assert file.namelist() == [names[0], names[1], names[3]] and file.read(names[3]) == b"\x00\xff" and file.getinfo(names[0]).compress_type == zipfile.ZIP_DEFLATED


def test_without_pages_or_a_path_there_is_no_file(tmp_path):
    empty = KeptPages(tmp_path / "web.pages.zip")
    empty.close(keep=True)
    assert empty.file is None
    kept = KeptPages(None)
    assert kept.add(b"one") == hashlib.sha256(b"one").hexdigest() and kept.file is None and kept.names and list(tmp_path.iterdir()) == []


def test_the_old_pages_stay_when_the_new_ones_arent_wanted(tmp_path):
    (tmp_path / "web.pages.zip").write_text("old")
    kept = KeptPages(tmp_path / "web.pages.zip")
    kept.add(b"new")
    kept.close(keep=False)
    assert [(path.name, path.read_text()) for path in tmp_path.iterdir()] == [("web.pages.zip", "old")]
