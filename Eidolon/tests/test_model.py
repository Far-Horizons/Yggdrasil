import dataclasses
import hashlib
import pytest
from Bifrost.BifrostDownload import DownloadFailed
from Eidolon import EidolonModel, EidolonUpdate
from Eidolon.EidolonConfig import EidolonConfig
from Eidolon.EidolonModel import DINO, Fingerprints, NoModel
from Eidolon.EidolonUpdate import update
from Eidolon.tests.helpers import model, picture
from common.fingerprints import distance

CONTENT = b"a model"
OURS = dataclasses.replace(DINO, sha256=hashlib.sha256(CONTENT).hexdigest(), size=len(CONTENT))


def test_a_fingerprint_says_what_a_picture_looks_like():
    one = model()
    white, spot, black = one.of(picture("white")), one.of(picture("white", (0, 0, 20, 10, "black"))), one.of(picture("black"))
    assert distance(white, white) == pytest.approx(0, abs=1e-6) and distance(white, spot) < 0.05 < 1 < distance(white, black)
    assert one.of(picture("white").convert("RGBA")) == white


def test_without_the_right_file_there_is_no_model(tmp_path):
    with pytest.raises(NoModel, match="`eidolon update` downloads it, once"):
        Fingerprints.load(tmp_path / "m.onnx", 1)
    (tmp_path / "m.onnx").write_bytes(b"something else")
    with pytest.raises(NoModel, match="isn't the model it should be"):
        Fingerprints.load(tmp_path / "m.onnx", 1)


def test_the_model_is_started_with_the_threads_it_may_have(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(EidolonModel.onnxruntime, "InferenceSession", lambda content, options, providers: started.append((content, options.intra_op_num_threads, providers)) or model().session)
    (tmp_path / "m.onnx").write_bytes(CONTENT)
    assert Fingerprints.load(tmp_path / "m.onnx", 3, OURS).model is OURS and started == [(CONTENT, 3, ["CPUExecutionProvider"])]


def test_which_model_made_a_fingerprint_is_known():
    assert DINO.identity == "dinov2-small c179f8f7f592" and model("other").model.identity != model().model.identity


@pytest.mark.skipif(not EidolonConfig(scope=["example.com"]).model_path.is_file(), reason="needs the model (`eidolon update`)")
def test_the_real_model():
    one = Fingerprints.load(EidolonConfig(scope=["example.com"]).model_path, 2)
    page, moved, other = (one.of(picture("white", dot, (1280, 800))) for dot in ((100, 100, 400, 300, "navy"), (110, 104, 400, 300, "navy"), None))
    assert len(page) == 512 and distance(page, moved) < distance(page, other)


# --- eidolon update ---

def get(tmp_path, fetch, path="new/m.onnx"):
    said = []
    return update(tmp_path / path, fetch, OURS, said.append), " ".join(said)


def test_the_model_is_downloaded_once(tmp_path):
    asked = []

    def fetch(url, most):
        asked.append((url, most))
        return CONTENT
    worked, said = get(tmp_path, fetch)
    assert worked and (tmp_path / "new" / "m.onnx").read_bytes() == CONTENT and asked == [(DINO.url, len(CONTENT))] and [path.name for path in (tmp_path / "new").iterdir()] == ["m.onnx"]
    worked, said = get(tmp_path, fetch)
    assert worked and "nothing to do" in said and len(asked) == 1


def test_another_file_than_it_should_be_is_never_used(tmp_path):
    (tmp_path / "m.onnx").write_bytes(b"old")
    worked, said = get(tmp_path, lambda url, most: b"swapped", "m.onnx")
    assert not worked and "isn't the file it should be" in said and (tmp_path / "m.onnx").read_bytes() == b"old"


def test_a_download_that_fails_says_why(tmp_path):
    def fetch(url, most):
        raise DownloadFailed("timeout")
    assert get(tmp_path, fetch) == (False, f"downloading {OURS.name} (0 MB) ... {OURS.name}: not downloaded: timeout") and not (tmp_path / "new").exists()


def test_the_command(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(EidolonUpdate, "update", lambda path: asked.append(path) or len(asked) == 1)
    EidolonUpdate.main(["--model-path", str(tmp_path / "a")])
    (tmp_path / "c.json").write_text('{"model_path": "b", "scope": ["example.com"], "scope_exclude": ["example.com"]}')
    with pytest.raises(SystemExit) as end:
        EidolonUpdate.main(["-c", str(tmp_path / "c.json")])
    assert asked == [str(tmp_path / "a"), "b"] and end.value.code == 3


def test_it_comes_from_a_listed_service_and_one_commit():
    from Bifrost.BifrostServices import Services
    host, commit = DINO.url.split("/")[2], DINO.url.split("/resolve/")[1].split("/")[0]
    assert Services().why_not(host) is None and len(commit) == 40
