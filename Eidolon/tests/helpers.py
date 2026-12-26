# Pictures without a browser, and a model that isn't one: it looks at the colours of a picture's four quarters.
from Eidolon.EidolonModel import DINO, Fingerprints
from Eidolon.EidolonResults import Look
from PIL import Image, ImageDraw
import dataclasses
import io
import numpy

SIZE = (200, 120)


def picture(colour="white", dot=None, size=SIZE):
    """dot: (x, y, width, height, colour) of a rectangle on it."""
    made = Image.new("RGB", size, colour)
    if dot is not None:
        ImageDraw.Draw(made).rectangle((dot[0], dot[1], dot[0] + dot[2] - 1, dot[1] + dot[3] - 1), fill=dot[4])
    return made


def png(*args, **more):
    content = io.BytesIO()
    picture(*args, **more).save(content, "PNG")
    return content.getvalue()


class Session:
    asked = 0

    def get_inputs(self):
        return [type("Input", (), {"name": "pixel_values"})]

    def run(self, _, given):
        self.asked += 1
        colours = given["pixel_values"]
        assert colours.shape == (1, 3, 224, 224) and colours.dtype == numpy.float32
        half = 112
        quarters = [colours[0, :, a:a + half, b:b + half].mean(axis=(1, 2)) for a in (0, half) for b in (0, half)]
        first = numpy.concatenate(quarters)
        return [numpy.stack([first, first * 0 + 9])[None]]        # the second line is about a part, and must not be used


def model(name="a-model"):
    return Fingerprints(Session(), dataclasses.replace(DINO, name=name))


def look(name="www", **more):
    return Look(**({"name": f"{name}.example.com", "url": f"https://{name}.example.com/", "status": 200, "finished": True, "seen": {"status": 200, "title": None, "firewall": None}} | more))
