"""deploy/models/fetch.py: pinned downloads, checked by hash, safe to repeat."""

import hashlib
import importlib.util
import io
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "deploy" / "models" / "fetch.py"
COMMIT = "a" * 40


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fetch_models", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while building
    spec.loader.exec_module(module)
    return module


fetch = load_script()


class Site:
    """Stands in for huggingface.co: serves `files` by URL and records every request."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files, self.requests = files, []

    def urlopen(self, url: str, timeout: float) -> io.BytesIO:
        self.requests.append(url)
        return io.BytesIO(self.files[url])


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest(tmp_path: Path, **overrides: object) -> Path:
    body: dict[str, object] = {
        "repo": "cross-encoder/tiny",
        "revision": COMMIT,
        "files": [
            {"path": "onnx/model_qint8.onnx", "save_as": "model.onnx", "sha256": sha(b"model")},
            {"path": "tokenizer.json", "save_as": "tokenizer.json", "sha256": sha(b"tok")},
        ],
    }
    body.update(overrides)
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(body))
    return path


BASE = f"https://huggingface.co/cross-encoder/tiny/resolve/{COMMIT}"
GOOD = {f"{BASE}/onnx/model_qint8.onnx": b"model", f"{BASE}/tokenizer.json": b"tok"}


def run(tmp_path: Path, site: Site, monkeypatch: pytest.MonkeyPatch, path: Path) -> Path:
    monkeypatch.setattr(fetch.urllib.request, "urlopen", site.urlopen)
    dest = tmp_path / "models"
    fetch.fetch(fetch.load_manifest(path), dest)
    return dest


def test_files_are_fetched_at_the_pinned_revision_and_saved_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = Site(GOOD)
    dest = run(tmp_path, site, monkeypatch, manifest(tmp_path))
    assert site.requests == list(GOOD)
    assert (dest / "model.onnx").read_bytes() == b"model"
    assert (dest / "tokenizer.json").read_bytes() == b"tok"
    assert sorted(p.name for p in dest.iterdir()) == ["model.onnx", "tokenizer.json"]
    for name in ("model.onnx", "tokenizer.json"):
        assert (dest / name).stat().st_mode & 0o777 == 0o644  # readable by the app user


def test_files_already_present_are_not_fetched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = manifest(tmp_path)
    run(tmp_path, Site(GOOD), monkeypatch, path)
    again = Site(GOOD)
    run(tmp_path, again, monkeypatch, path)
    assert again.requests == []


def test_a_changed_local_file_is_fetched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = manifest(tmp_path)
    dest = run(tmp_path, Site(GOOD), monkeypatch, path)
    (dest / "model.onnx").write_bytes(b"tampered")
    again = Site(GOOD)
    run(tmp_path, again, monkeypatch, path)
    assert again.requests == [f"{BASE}/onnx/model_qint8.onnx"]
    assert (dest / "model.onnx").read_bytes() == b"model"


def test_a_wrong_hash_fails_and_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = Site({**GOOD, f"{BASE}/tokenizer.json": b"swapped"})
    with pytest.raises(fetch.FetchError, match=r"tokenizer\.json: sha256 is"):
        run(tmp_path, site, monkeypatch, manifest(tmp_path))
    assert sorted(p.name for p in (tmp_path / "models").iterdir()) == ["model.onnx"]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"revision": "main"}, "revision must be a full 40-character commit hash"),
        ({"revision": "A" * 40}, "revision must be"),
        ({"repo": "../etc"}, "repo must be owner/name"),
        ({"repo": "x/y?z=1"}, "repo must be owner/name"),
        ({"files": []}, "lists no files"),
        ({"files": [{"path": "a", "save_as": "../a", "sha256": "0" * 64}]}, "save_as"),
        ({"files": [{"path": "../a", "save_as": "a", "sha256": "0" * 64}]}, "path"),
        ({"files": [{"path": "a?b", "save_as": "a", "sha256": "0" * 64}]}, "path"),
        ({"files": [{"path": "a", "save_as": "a", "sha256": "0" * 63}]}, "sha256"),
    ],
)
def test_a_manifest_that_is_not_pinned_or_safe_is_refused(
    tmp_path: Path, overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(fetch.FetchError, match=message):
        fetch.load_manifest(manifest(tmp_path, **overrides))


def test_main_reports_a_failure_with_exit_code_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = manifest(tmp_path, revision="main")
    assert fetch.main(["fetch.py", str(path), str(tmp_path / "out")]) == 1
    assert "fetch failed: revision" in capsys.readouterr().err


def test_main_needs_two_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert fetch.main(["fetch.py"]) == 2
    assert "fetch.py deploy/models/rerank.json" in capsys.readouterr().err
