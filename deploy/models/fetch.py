"""Download model files from Hugging Face at a pinned revision, each checked by sha256.

    python deploy/models/fetch.py deploy/models/rerank.json models/rerank

The manifest names a repository, a full commit hash (never a branch, which can move) and,
per file, its path in the repository, the name to save it as and its sha256. A file already
present with the right hash is kept, so the command is safe to repeat. A download with a wrong
hash is deleted and the command fails. Standard library only: the image build runs it before
the application's environment exists.
"""

import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CHUNK = 1 << 20


class FetchError(Exception):
    pass


@dataclass(frozen=True)
class ModelFile:
    path: str
    save_as: str
    sha256: str


@dataclass(frozen=True)
class Manifest:
    repo: str
    revision: str
    files: tuple[ModelFile, ...]


def _field(entry: dict[str, object], key: str, pattern: re.Pattern[str], what: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not pattern.match(value):
        raise FetchError(f"{key} must be {what}, got {value!r}")
    return value


def load_manifest(path: Path) -> Manifest:
    raw = json.loads(path.read_text())
    files = raw.get("files")
    if not isinstance(files, list) or not files:
        raise FetchError("manifest lists no files")
    return Manifest(
        repo=_field(raw, "repo", _REPO, "owner/name"),
        revision=_field(raw, "revision", _COMMIT, "a full 40-character commit hash"),
        files=tuple(
            ModelFile(
                path=_field(f, "path", _PATH, "a relative path in the repository"),
                save_as=_field(f, "save_as", _NAME, "a plain file name"),
                sha256=_field(f, "sha256", _SHA256, "64 lowercase hex characters"),
            )
            for f in files
        ),
    )


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def fetch(manifest: Manifest, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for file in manifest.files:
        target = dest / file.save_as
        if target.is_file() and sha256_of(target) == file.sha256:
            sys.stdout.write(f"{target}: present\n")
            continue
        handle, name = tempfile.mkstemp(dir=dest, prefix=".download-")
        partial = Path(name)
        try:
            with (
                os.fdopen(handle, "wb") as out,
                urllib.request.urlopen(
                    # Literal https: the parts are checked by load_manifest, the site is fixed.
                    f"https://huggingface.co/{manifest.repo}/resolve/{manifest.revision}/{file.path}",
                    timeout=60,
                ) as response,
            ):
                while block := response.read(_CHUNK):
                    out.write(block)
            actual = sha256_of(partial)
            if actual != file.sha256:
                raise FetchError(f"{file.path}: sha256 is {actual}, expected {file.sha256}")
            partial.chmod(0o644)  # mkstemp makes it private; the image reads it as another user
            partial.replace(target)
            sys.stdout.write(f"{target}: downloaded\n")
        finally:
            partial.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        sys.stderr.write(__doc__ or "")
        return 2
    try:
        fetch(load_manifest(Path(argv[1])), Path(argv[2]))
    except (FetchError, OSError, ValueError) as exc:
        sys.stderr.write(f"fetch failed: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
