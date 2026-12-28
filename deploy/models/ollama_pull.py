"""Pull the evaluation models into Ollama, each checked by the sha256 of its weights.

    python3 deploy/models/ollama_pull.py deploy/models/ollama.json --host 127.0.0.1:11434

The manifest names each model as the application calls it (`qwen2.5:7b`), where it comes from
(a Hugging Face GGUF file, as the baselines ran it) and the sha256 of its weights. A tag on
Hugging Face can move, so the digest is what pins the model: a pull that brings other weights
is deleted again and the command fails. A model already present with the right weights is
kept, so the command is safe to repeat. It talks to Ollama's HTTP API (`/api/show`, `pull`,
`copy`, `delete`). Standard library only, like fetch.py.
"""

import argparse
import http.client
import json
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*(:[a-z0-9][a-z0-9._-]*)?$")
_PART = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_SOURCE = re.compile(rf"^huggingface\.co/{_PART}/{_PART}:[A-Za-z0-9_.-]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FROM = re.compile(r"^FROM \S*sha256-([0-9a-f]{64})$", re.MULTILINE)
_HOST = re.compile(r"^([A-Za-z0-9.-]+):([0-9]{1,5})$")
_PULL_SECONDS = 3600  # one request per pull, which returns when the download is done

# Sends one request to Ollama: method, path, JSON body; returns the status and JSON reply.
Ollama = Callable[[str, str, dict[str, Any]], tuple[int, dict[str, Any]]]


class PullError(Exception):
    pass


@dataclass(frozen=True)
class Model:
    name: str
    source: str
    sha256: str


def read_manifest(path: Path) -> list[Model]:
    data = json.loads(path.read_text())
    models = []
    for entry in data["models"]:
        model = Model(entry["name"], entry["source"], entry["sha256"])
        if not _NAME.fullmatch(model.name):
            raise PullError(f"bad model name: {model.name!r}")
        if not _SOURCE.fullmatch(model.source):
            raise PullError(f"{model.name}: the source must be a huggingface.co GGUF tag")
        if not _SHA256.fullmatch(model.sha256):
            raise PullError(f"{model.name}: bad sha256")
        models.append(model)
    if not models:
        raise PullError("the manifest names no model")
    return models


def weights(ollama: Ollama, name: str) -> str | None:
    """The sha256 of the model's weights, or None when Ollama does not have it."""
    status, reply = ollama("POST", "/api/show", {"model": name})
    if status == 404:
        return None
    if status != 200:
        raise PullError(f"{name}: show answered {status}: {reply.get('error', '')}")
    found = _FROM.search(reply.get("modelfile", ""))
    if found is None:
        raise PullError(f"{name}: no weights in its modelfile")
    return found.group(1)


def ensure(ollama: Ollama, model: Model) -> str:
    """Make `model.name` the pinned weights; returns what was done."""
    if weights(ollama, model.name) == model.sha256:
        return "present"
    steps: list[tuple[str, dict[str, Any]]] = [
        ("/api/pull", {"model": model.source, "stream": False}),
        ("/api/copy", {"source": model.source, "destination": model.name}),
    ]
    for path, body in steps:
        status, reply = ollama("POST", path, body)
        if status != 200 or "error" in reply:
            raise PullError(f"{model.name}: {path} answered {status}: {reply.get('error', '')}")
    got = weights(ollama, model.name)
    if got != model.sha256:
        ollama("DELETE", "/api/delete", {"model": model.name})
        raise PullError(f"{model.name}: the weights are {got}, the manifest pins {model.sha256}")
    return "pulled"


def client(host: str) -> Ollama:
    parts = _HOST.fullmatch(host)
    if parts is None:
        raise PullError(f"--host must be HOST:PORT, not {host!r}")

    def send(method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        connection = http.client.HTTPConnection(
            parts.group(1), int(parts.group(2)), timeout=_PULL_SECONDS
        )
        try:
            connection.request(method, path, json.dumps(body), {"Content-Type": "application/json"})
            response = connection.getresponse()
            text = response.read().decode()
        finally:
            connection.close()
        try:
            reply = json.loads(text) if text else {}
        except json.JSONDecodeError:
            reply = {"error": text[:500]}
        return response.status, reply if isinstance(reply, dict) else {}

    return send


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--host", default="127.0.0.1:11434", help="Ollama's HOST:PORT")
    args = parser.parse_args(argv)
    try:
        ollama = client(args.host)
        for model in read_manifest(args.manifest):
            sys.stdout.write(f"{ensure(ollama, model)}: {model.name}\n")
            sys.stdout.flush()
    except (PullError, OSError) as error:
        sys.stderr.write(f"pull failed: {error}\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
