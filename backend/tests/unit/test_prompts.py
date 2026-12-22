"""Versioned prompts: layout, hashes, versions, and the startup check."""

from hashlib import sha256
from pathlib import Path

import pytest

from lotse.core.resources import Resources
from lotse.llm.prompts import REQUIRED, Prompt, PromptError, Prompts, make_prompt
from lotse.llm.rerank import RerankError
from lotse.settings import Settings

REPO_PROMPTS = Path(__file__).resolve().parents[3] / "prompts"


def write(root: Path, relative: str, content: str | bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def load(root: Path, required: tuple[str, ...] = ()) -> Prompts:
    return Prompts.load(root, required=required)


def test_the_repository_holds_every_required_prompt() -> None:
    prompts = Prompts.load(REPO_PROMPTS)
    assert set(REQUIRED) <= prompts.names()
    for name in REQUIRED:
        prompt = prompts.get(name)
        assert len(prompt.hash) == 64
        assert prompt.text == prompt.text.strip()


def test_hash_is_the_sha256_of_the_text(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", "Answer from the sources.\n")
    prompt = load(tmp_path).get("rag/answer")
    assert prompt == Prompt(
        name="rag/answer",
        version=1,
        text="Answer from the sources.",
        hash=sha256(b"Answer from the sources.").hexdigest(),
    )


def test_hash_follows_the_content() -> None:
    first = make_prompt("rag/answer", 1, "Answer from the sources.")
    assert make_prompt("rag/answer", 1, "Answer from the sources only.").hash != first.hash
    assert make_prompt("rag/answer", 1, "answer from the sources.").hash != first.hash


def test_hash_ignores_line_endings_and_outer_whitespace() -> None:
    lf = make_prompt("rag/answer", 1, "Line one.\nLine two.\n")
    assert make_prompt("rag/answer", 1, "Line one.\r\nLine two.\r\n").hash == lf.hash
    assert make_prompt("rag/answer", 1, "\n  Line one.\nLine two.  \n\n").hash == lf.hash
    assert make_prompt("rag/answer", 1, "Line one.\n\nLine two.").hash != lf.hash


def test_the_highest_version_is_live(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", "one")
    write(tmp_path, "rag/answer/v2.md", "two")
    write(tmp_path, "rag/answer/v10.md", "ten")
    prompts = load(tmp_path)
    assert prompts.get("rag/answer").version == 10
    assert prompts.get("rag/answer", version=2).text == "two"


def test_unknown_names_and_versions_fail(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", "one")
    prompts = load(tmp_path)
    with pytest.raises(PromptError, match="no prompt rag/rewrite"):
        prompts.get("rag/rewrite")
    with pytest.raises(PromptError, match="no prompt rag/answer v2"):
        prompts.get("rag/answer", version=2)


def test_a_missing_required_prompt_fails_the_load(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", "one")
    with pytest.raises(PromptError, match=r"missing .*: rag/rewrite, sql/plan$"):
        load(tmp_path, required=("sql/plan", "rag/answer", "rag/rewrite"))


def test_a_missing_directory_fails_the_load(tmp_path: Path) -> None:
    with pytest.raises(PromptError, match="not found"):
        load(tmp_path / "nowhere")


def test_an_empty_prompt_fails_the_load(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", " \n\n ")
    with pytest.raises(PromptError, match="rag/answer v1 is empty"):
        load(tmp_path)


@pytest.mark.parametrize(
    "relative",
    [
        "rag/answer/v0.md",
        "rag/answer/v01.md",
        "rag/answer/latest.md",
        "rag/answer/v1.txt",
        "rag/answer.md",
        "rag/v1.md",
        "v1.md",
        "rag/answer/old/v1.md",
        "Rag/answer/v1.md",
        "rag/an-swer/v1.md",
    ],
)
def test_files_outside_the_layout_fail_the_load(tmp_path: Path, relative: str) -> None:
    write(tmp_path, relative, "text")
    with pytest.raises(PromptError, match="unexpected"):
        load(tmp_path)


def test_hidden_files_are_ignored(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", "one")
    write(tmp_path, "rag/answer/.v2.md.swp", "junk")
    write(tmp_path, ".gitkeep", "")
    assert load(tmp_path).get("rag/answer").version == 1


def test_a_prompt_that_is_not_utf8_fails_the_load(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", "Antwort aus den Quellen, bitte.".encode("utf-16"))
    with pytest.raises(PromptError, match="not UTF-8"):
        load(tmp_path)


def test_a_version_given_twice_fails() -> None:
    prompt = make_prompt("rag/answer", 1, "one")
    with pytest.raises(PromptError, match="twice"):
        Prompts([prompt, make_prompt("rag/answer", 1, "other")])


def test_every_version_is_found_by_its_hash(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", "one")
    write(tmp_path, "rag/answer/v2.md", "two")
    prompts = load(tmp_path)
    for version in (1, 2):
        prompt = prompts.get("rag/answer", version=version)
        assert prompts.by_hash()[prompt.hash] == prompt


def settings(prompts_dir: Path) -> Settings:
    return Settings.model_validate(
        {
            "s3_bucket": "lotse-test",
            "database_url": "postgresql+asyncpg://app@db.test/lotse",
            "platform_database_url": "postgresql://platform@db.test/lotse",
            "redis_url": "redis://redis.test/0",
            "oidc_issuer": "http://issuer.test/realms/lotse",
            "oidc_jwks_url": "http://issuer.test/jwks",
            "prompts_dir": prompts_dir,
        }
    )


async def test_the_api_does_not_start_without_its_prompts(tmp_path: Path) -> None:
    write(tmp_path, "rag/answer/v1.md", "one")  # but not rag/rewrite
    resources = Resources(settings(tmp_path))
    with pytest.raises(PromptError, match="rag/rewrite"):
        await resources.start()  # fails before any connection: db.test does not exist


async def test_the_api_does_not_start_with_a_broken_reranker(tmp_path: Path) -> None:
    configured = settings(REPO_PROMPTS).model_copy(update={"rerank_model_dir": tmp_path})
    with pytest.raises(RerankError, match="not found"):
        await Resources(configured).start()  # before any connection: db.test does not exist
