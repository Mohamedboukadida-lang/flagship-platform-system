"""Versioned prompts: `prompts/<module>/<name>/vN.md`, each with a content hash.

A prompt is never edited in place: a change is a new file `vN+1.md`, and the highest version is
the live one. Older versions stay for evaluation and for reading old ledger rows. The hash is
the sha256 of the text the model receives (line endings unified, outer whitespace removed), so
it changes with every change of content and with nothing else. It goes into `llm_calls`, cache
keys and spans.

Everything is read and checked once at startup; a prompt the code needs that is missing, or a
file that does not fit the layout, stops the process before it serves anything.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

# The prompts this build uses. A module that starts using a prompt adds its name here, so a
# deployment without the file fails at startup instead of on the first request.
REQUIRED: tuple[str, ...] = ("rag/rewrite", "rag/answer", "rag/answer_repair")

_PART = re.compile(r"^[a-z][a-z0-9_]*$")
_VERSION = re.compile(r"^v([1-9][0-9]*)\.md$")


class PromptError(Exception):
    """The prompt directory is missing, malformed, or lacks a prompt the code needs."""


@dataclass(frozen=True)
class Prompt:
    name: str  # "<module>/<name>"
    version: int
    text: str
    hash: str  # sha256 hex of `text`


def make_prompt(name: str, version: int, raw: str) -> Prompt:
    text = raw.replace("\r\n", "\n").strip()
    if not text:
        raise PromptError(f"prompt {name} v{version} is empty")
    return Prompt(name, version, text, sha256(text.encode()).hexdigest())


class Prompts:
    def __init__(self, prompts: Iterable[Prompt]) -> None:
        self._versions: dict[str, dict[int, Prompt]] = {}
        for prompt in prompts:
            versions = self._versions.setdefault(prompt.name, {})
            if prompt.version in versions:
                raise PromptError(f"prompt {prompt.name} v{prompt.version} given twice")
            versions[prompt.version] = prompt

    @classmethod
    def load(cls, root: Path, required: Iterable[str] = REQUIRED) -> "Prompts":
        """Read every prompt under `root` and check that each of `required` exists."""
        if not root.is_dir():
            raise PromptError(f"prompt directory {root} not found")
        prompts = cls(_read(root))
        missing = sorted(set(required) - prompts.names())
        if missing:
            raise PromptError(f"prompts missing under {root}: {', '.join(missing)}")
        return prompts

    def names(self) -> frozenset[str]:
        return frozenset(self._versions)

    def get(self, name: str, version: int | None = None) -> Prompt:
        """The live (highest) version, or the version asked for."""
        versions = self._versions.get(name)
        if not versions:
            raise PromptError(f"no prompt {name}")
        if version is None:
            return versions[max(versions)]
        if version not in versions:
            raise PromptError(f"no prompt {name} v{version}")
        return versions[version]

    def by_hash(self) -> Mapping[str, Prompt]:
        """Every version by its hash, to tell which prompt a ledger row or trace used."""
        return {p.hash: p for versions in self._versions.values() for p in versions.values()}


def _read(root: Path) -> list[Prompt]:
    prompts: list[Prompt] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_dir() or path.name.startswith("."):  # .gitkeep, editor and OS files
            continue
        match = _VERSION.match(path.name)
        if (
            len(relative.parts) != 3
            or not all(_PART.match(part) for part in relative.parts[:2])
            or match is None
        ):
            raise PromptError(
                f"unexpected file in prompts, expected <module>/<name>/vN.md: {relative}"
            )
        try:
            raw = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise PromptError(f"prompt {relative} is not UTF-8") from None
        name = f"{relative.parts[0]}/{relative.parts[1]}"
        prompts.append(make_prompt(name, int(match.group(1)), raw))
    return prompts
