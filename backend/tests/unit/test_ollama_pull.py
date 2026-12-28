"""deploy/models/ollama_pull.py: models pinned by the digest of their weights."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "deploy" / "models" / "ollama_pull.py"
MANIFEST = SCRIPT.with_name("ollama.json")
PINNED = "a" * 64
OTHER = "b" * 64
SOURCE = "huggingface.co/someone/Model-GGUF:Q4_K_M"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ollama_pull", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while building
    spec.loader.exec_module(module)
    return module


pull = load_script()


class FakeOllama:
    """Ollama's API over a dict of model name to weights digest."""

    def __init__(self, models: dict[str, str], *, registry: str = PINNED) -> None:
        self.models = dict(models)
        self.registry = registry  # what a pull of SOURCE brings
        self.calls: list[tuple[str, str]] = []
        self.fail: str | None = None  # a path that answers 500

    def __call__(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        self.calls.append((method, path))
        if path == self.fail:
            return 500, {"error": "pull model manifest: file does not exist"}
        if path == "/api/show":
            digest = self.models.get(body["model"])
            if digest is None:
                return 404, {"error": "not found"}
            return 200, {
                "modelfile": f"# FROM x\n\nFROM /root/.ollama/models/blobs/sha256-{digest}\n"
            }
        if path == "/api/pull":
            self.models[body["model"]] = self.registry
            return 200, {"status": "success"}
        if path == "/api/copy":
            self.models[body["destination"]] = self.models[body["source"]]
            return 200, {}
        if path == "/api/delete":
            del self.models[body["model"]]
            return 200, {}
        raise AssertionError(path)


MODEL = pull.Model("qwen2.5:7b", SOURCE, PINNED)


def test_a_model_with_the_pinned_weights_is_kept() -> None:
    ollama = FakeOllama({"qwen2.5:7b": PINNED})
    assert pull.ensure(ollama, MODEL) == "present"
    assert ollama.calls == [("POST", "/api/show")]


@pytest.mark.parametrize("before", [{}, {"qwen2.5:7b": OTHER}])
def test_a_missing_or_different_model_is_pulled_and_named(before: dict[str, str]) -> None:
    ollama = FakeOllama(before)
    assert pull.ensure(ollama, MODEL) == "pulled"
    assert ollama.models["qwen2.5:7b"] == PINNED
    assert ("POST", "/api/pull") in ollama.calls


def test_a_pull_that_brings_other_weights_is_deleted_and_fails() -> None:
    ollama = FakeOllama({}, registry=OTHER)  # the tag on Hugging Face moved
    with pytest.raises(pull.PullError, match="the manifest pins"):
        pull.ensure(ollama, MODEL)
    assert "qwen2.5:7b" not in ollama.models


def test_a_failed_pull_fails() -> None:
    ollama = FakeOllama({})
    ollama.fail = "/api/pull"
    with pytest.raises(pull.PullError, match="answered 500"):
        pull.ensure(ollama, MODEL)


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"name": "Qwen 7B", "source": SOURCE, "sha256": PINNED}, "bad model name"),
        ({"name": "q:7b", "source": "qwen2.5:7b", "sha256": PINNED}, "huggingface.co"),
        (
            {"name": "q:7b", "source": "https://huggingface.co/a/b:Q4", "sha256": PINNED},
            "huggingface",
        ),
        ({"name": "q:7b", "source": SOURCE, "sha256": "abc"}, "bad sha256"),
    ],
)
def test_the_manifest_is_checked(tmp_path: Path, entry: dict[str, str], message: str) -> None:
    (tmp_path / "m.json").write_text(json.dumps({"models": [entry]}))
    with pytest.raises(pull.PullError, match=message):
        pull.read_manifest(tmp_path / "m.json")


def test_the_manifest_pins_every_model_the_evaluations_use() -> None:
    from lotse.settings import DEFAULT_TIERS, Settings

    names = {m.name for m in pull.read_manifest(MANIFEST)}
    used = {target.model for targets in DEFAULT_TIERS.values() for target in targets}
    assert used | {Settings.model_fields["embed_model"].default} == names


def test_an_unreachable_server_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        pull.main([str(MANIFEST), "--host", "127.0.0.1:1"])
    assert error.value.code == 1
    assert capsys.readouterr().err.startswith("pull failed:")
