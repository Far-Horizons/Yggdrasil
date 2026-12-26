import hashlib
import io
import os
import pytest
from Eidolon import EidolonPictures
from Eidolon.EidolonPictures import BadPicture, Pictures, opened, pictures_path, smallest
from Eidolon.tests.helpers import look, picture, png
from PIL import Image


def pictures(folder, earlier=None, quality=80, same_picture=0.01):
    return Pictures(folder, earlier, quality, same_picture)


def test_where_they_go(tmp_path):
    assert pictures_path(tmp_path / "looks.json") == tmp_path / "looks.pictures" and pictures_path(None) is None


def test_the_smaller_of_two_ways_is_kept():
    # sharp edges are smaller when they are kept exactly, noise isn't
    lines = Image.new("RGB", (300, 300), "white")
    for at in range(0, 300, 4):
        lines.paste("black", (at, 0, at + 1, 300))
    noise = Image.frombytes("RGB", (300, 300), os.urandom(270_000))
    assert opened(smallest(lines, 80), "WEBP").tobytes() == lines.tobytes()
    assert opened(smallest(noise, 80), "WEBP").tobytes() != noise.tobytes() and len(smallest(noise, 10)) < len(smallest(noise, 90))


def test_a_picture_is_called_by_what_is_in_it_and_kept_once(tmp_path):
    kept = pictures(tmp_path / "p")
    first, second, again = kept.add(picture("red"), None), kept.add(picture("blue"), None), kept.add(picture("red"), None)
    assert first == again and first[0] != second[0] and first[1] is False and sorted(path.name for path in (tmp_path / "p").iterdir()) == sorted([first[0], second[0]])
    content = (tmp_path / "p" / first[0]).read_bytes()
    assert first[0] == hashlib.sha256(content).hexdigest() + ".webp" and opened(content, "WEBP").getpixel((5, 5)) == (255, 0, 0)


def before(tmp_path, *args):
    old = pictures(tmp_path / "old")
    return look(picture=old.add(picture(*args), None)[0])


@pytest.mark.parametrize("dot, same", [(None, True), ((0, 0, 1, 2, "black"), True), ((0, 0, 1, 3, "black"), False), ((0, 0, 100, 100, (240, 240, 240)), True), ((0, 0, 100, 100, (229, 255, 255)), False), ((0, 0, 100, 100, (255, 255, 230)), False)])
def test_practically_the_same_keeps_the_earlier_one(tmp_path, dot, same):
    # 0.01 percent of 24,000 pixels is 2.4 of them; a shade is another one when it differs more than 24
    old = before(tmp_path, "white")
    name, earlier = pictures(tmp_path / "new", tmp_path / "old").add(picture("white", dot), old)
    assert earlier is same and (name == old.picture) is same and (tmp_path / "new" / name).is_file()


def test_an_earlier_picture_takes_no_space_again(tmp_path):
    old = before(tmp_path, "white")
    pictures(tmp_path / "new", tmp_path / "old").add(picture("white"), old)
    assert (tmp_path / "new" / old.picture).stat().st_ino == (tmp_path / "old" / old.picture).stat().st_ino


def test_on_another_disk_it_is_copied(tmp_path, monkeypatch):
    def another_disk(*_):
        raise OSError(18, "Invalid cross-device link")
    monkeypatch.setattr(EidolonPictures.os, "link", another_disk)
    old = before(tmp_path, "white")
    assert pictures(tmp_path / "new", tmp_path / "old").carry(old.picture) and (tmp_path / "new" / old.picture).read_bytes() == (tmp_path / "old" / old.picture).read_bytes()


def test_another_size_is_another_picture(tmp_path):
    old = before(tmp_path, "white")
    assert pictures(tmp_path / "new", tmp_path / "old").add(picture("white", size=(200, 121)), old)[1] is False


def test_an_earlier_picture_that_is_gone_or_broken_is_no_reason_to_stop(tmp_path):
    kept = pictures(tmp_path / "new", tmp_path / "old")
    assert kept.add(picture("white"), look(picture="nothing.webp"))[1] is False and not kept.carry("gone.webp")
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "broken.webp").write_bytes(b"RIFF nonsense")
    assert kept.add(picture("red"), look(picture="broken.webp"))[1] is False and kept.earlier_picture("broken.webp") is None
    assert pictures(tmp_path / "new", None).carry("gone.webp") is False


def test_a_name_never_leads_out_of_the_folder(tmp_path):
    (tmp_path / "secret.webp").write_bytes(b"x")
    (tmp_path / "old").mkdir()
    assert not pictures(tmp_path / "new", tmp_path / "old").carry("../secret.webp")


def test_without_a_folder_nothing_is_written(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    kept = pictures(None)
    assert kept.add(picture("red"), None)[0].endswith(".webp") and list(tmp_path.iterdir()) == []
    kept.tidy()


def test_tidying_only_removes_what_was_a_picture_and_isnt_named_any_more(tmp_path):
    folder = tmp_path / "p"
    old = pictures(folder).add(picture("red"), None)[0]
    (folder / "half.webp.new").write_bytes(b"x")
    (folder / "mine.txt").write_text("a note")
    kept = pictures(folder, folder)
    new = kept.add(picture("blue"), None)[0]
    assert (folder / old).is_file()         # until the new results are in place
    kept.tidy()
    assert sorted(path.name for path in folder.iterdir()) == sorted([new, "mine.txt"])
    (folder / "mine.txt").unlink()
    pictures(folder).tidy()
    assert not folder.exists()


def test_what_the_browser_gives_is_only_read_as_a_png(monkeypatch):
    assert opened(png("red"), "PNG").getpixel((0, 0)) == (255, 0, 0)
    gif = io.BytesIO()
    picture("red").save(gif, "GIF")
    for content in (gif.getvalue(), b"", b"\x89PNG\r\n\x1a\n nonsense", png("red")[:60]):
        with pytest.raises(BadPicture):
            opened(content, "PNG")
    monkeypatch.setattr(EidolonPictures, "MOST_PIXELS", 200 * 120 - 1)
    with pytest.raises(BadPicture, match="200 by 120"):
        opened(png("red"), "PNG")
