# What makes a picture's fingerprint (decision SH24): DINOv2-small, a model that has learned from millions of images what makes two of them look
# alike. Measured on 60 made-up pages, it never took two kinds of page for each other, where comparing light and dark did so all the time.
# It isn't in git; `eidolon update` downloads it (EidolonUpdate). Only this exact file is ever used: its checksum is here.
from common.fingerprints import packed
from dataclasses import dataclass
from PIL import Image
import hashlib
import pathlib
import numpy
import onnxruntime


@dataclass(frozen=True)
class Model:
    name: str
    url: str
    sha256: str
    size: int           # bytes
    side: int           # of the square picture it looks at, in pixels
    mean: tuple[float, float, float]        # how it wants its colours
    spread: tuple[float, float, float]

    @property
    def identity(self) -> str:
        """In looks.json, since fingerprints of two models can't be compared."""
        return f"{self.name} {self.sha256[:12]}"


# Apache 2.0, by Meta. In a smaller form (each number in one byte), from one commit
DINO = Model("dinov2-small", "https://huggingface.co/onnx-community/dinov2-small/resolve/8b1f705a3a7f6f062f6bdd21986c1583d3ef105d/onnx/model_quantized.onnx",
             "c179f8f7f592449c4c1bca4cd124a7538021428c5ffb89afde9503935b197efb", 24_446_700, 224, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225))


class NoModel(Exception):
    """There is no model to make fingerprints with; the text says what to do."""


class Fingerprints:
    """The model, ready to use. load() makes one."""

    def __init__(self, session, model: Model):
        self.session, self.model = session, model
        self._input = session.get_inputs()[0].name

    @classmethod
    def load(cls, path: str | pathlib.Path, threads: int, model: Model = DINO) -> "Fingerprints":
        path = pathlib.Path(path)
        if not path.is_file():
            raise NoModel(f"there is no model at {path}: `eidolon update` downloads it, once")
        content = path.read_bytes()
        if not is_it(content, model):
            raise NoModel(f"{path} isn't the model it should be: `eidolon update` downloads it again")
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads, options.inter_op_num_threads = threads, 1
        return cls(onnxruntime.InferenceSession(content, options, providers=["CPUExecutionProvider"]), model)

    def of(self, picture: Image.Image) -> str:
        small = picture.convert("RGB").resize((self.model.side, self.model.side), Image.Resampling.BICUBIC)
        colours = (numpy.asarray(small, numpy.float32) / 255 - numpy.array(self.model.mean, numpy.float32)) / numpy.array(self.model.spread, numpy.float32)
        said = self.session.run(None, {self._input: colours.transpose(2, 0, 1)[None]})[0]
        return packed(said[0, 0].tolist())      # its first line is about the picture as a whole, the others about parts of it


def is_it(content: bytes, model: Model) -> bool:
    return hashlib.sha256(content).hexdigest() == model.sha256
