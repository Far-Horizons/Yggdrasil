# The kept pictures (decisions SH12, SH14, SH23): a folder next to looks.json with every different picture once, called by its sha256, as WebP.
# A page full of text is much smaller when it is kept exactly, a photo when it isn't, so both are made and the smaller one stays.
#
# A place that still looks the same keeps its earlier picture, linked into this folder: that takes no space, and every run's folder is whole.
from Eidolon.EidolonResults import Look
from PIL import Image, ImageChops, UnidentifiedImageError
import hashlib
import io
import os
import pathlib
import shutil

NOISE = 24                  # shades (of 255) that a pixel may differ and still be the same: what keeping a photo smaller does to it
MOST_PIXELS = 4096 * 4096   # the largest window there is a setting for


def pictures_path(output_path) -> pathlib.Path | None:
    # looks.json -> looks.pictures; without results there are no pictures either
    if output_path is None:
        return None
    output_path = pathlib.Path(output_path)
    return output_path.with_name(output_path.stem + ".pictures")


class BadPicture(Exception):
    """What the browser gave isn't a picture of the size it should be."""


class Pictures:
    """folder None: nothing is kept, only named. earlier: the folder of the run before. same_picture: percent of the pixels."""

    def __init__(self, folder: pathlib.Path | None, earlier: pathlib.Path | None, quality: int, same_picture: float):
        self.folder, self.earlier, self.quality, self.same_picture = folder, earlier, quality, same_picture
        self.names: set[str] = set()

    def add(self, picture: Image.Image, before: Look | None) -> tuple[str, bool]:
        """Keeps this picture, or the one from before when they are practically the same. Its name, and whether it is the earlier one."""
        content = smallest(picture, self.quality)
        if before is not None and before.picture is not None and (old := self.earlier_picture(before.picture)) is not None and self._same(opened(content, "WEBP"), old) and self.carry(before.picture):
            return before.picture, True
        name = hashlib.sha256(content).hexdigest() + ".webp"
        if name not in self.names and self.folder is not None:
            self.folder.mkdir(parents=True, exist_ok=True)
            half = self.folder / (name + ".new")
            half.write_bytes(content)
            os.replace(half, self.folder / name)
        self.names.add(name)
        return name, False

    def carry(self, name: str) -> bool:
        """Takes a picture along from the run before. False when it isn't there any more."""
        if name in self.names:
            return True
        source = self._place(name)
        if source is None:
            return False
        if self.folder is not None and not (self.folder / name).exists():
            self.folder.mkdir(parents=True, exist_ok=True)
            try:
                os.link(source, self.folder / name)
            except OSError:         # another disk
                shutil.copyfile(source, self.folder / name)
        self.names.add(name)
        return True

    def _place(self, name: str) -> pathlib.Path | None:
        # only ever a file right in that folder, whatever an old looks.json says
        path = self.earlier / name if self.earlier is not None and pathlib.PurePath(name).name == name else None
        return path if path is not None and path.is_file() else None

    def earlier_picture(self, name: str) -> Image.Image | None:
        """A picture of the run before; None when it isn't there or can't be read."""
        path = self._place(name)
        try:
            return opened(path.read_bytes(), "WEBP") if path is not None else None
        except (BadPicture, OSError):
            return None

    def _same(self, one: Image.Image, other: Image.Image) -> bool:
        if one.size != other.size:
            return False
        # of each pixel the colour that differs most
        red, green, blue = ImageChops.difference(one, other).split()
        most = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        return sum(most.histogram()[NOISE + 1:]) <= self.same_picture / 100 * one.width * one.height

    def tidy(self) -> None:
        """Removes the pictures of the results that were here before. After the new results are in place: until then those name them."""
        if self.folder is None or not self.folder.is_dir():
            return
        for path in self.folder.iterdir():
            if path.name not in self.names and path.name.endswith((".webp", ".webp.new")):
                path.unlink()
        if not any(self.folder.iterdir()):
            self.folder.rmdir()


def opened(content: bytes, kind: str) -> Image.Image:
    """A picture as plain colours. kind: only this kind is read. What comes from the browser is what a page made of it, so it isn't trusted."""
    try:
        with Image.open(io.BytesIO(content), formats=[kind]) as picture:
            if picture.width * picture.height > MOST_PIXELS:
                raise BadPicture(f"it is {picture.width} by {picture.height}")
            return picture.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise BadPicture(f"it can't be read ({type(error).__name__})") from None


def smallest(picture: Image.Image, quality: int) -> bytes:
    made = []
    for how in ({"lossless": True, "quality": 60, "method": 4}, {"quality": quality, "method": 4}):
        content = io.BytesIO()
        picture.save(content, "WEBP", **how)
        made.append(content.getvalue())
    return min(made, key=len)
