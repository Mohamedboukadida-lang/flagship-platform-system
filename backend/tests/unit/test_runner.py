import asyncio
import os
import sys
from pathlib import Path

import pytest

from lotse.modules.ingestion.parse import UnsupportedFile
from lotse.modules.ingestion.runner import parse_and_chunk


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


async def test_the_child_parses_and_chunks_markdown() -> None:
    chunks = await parse_and_chunk(b"# Leave\n\nTwo days a month.\n", "text/markdown")
    assert [(c.ordinal, c.heading_path, c.content, c.token_count) for c in chunks] == [
        (0, "Leave", "Two days a month.", 5)
    ]
    assert len(chunks[0].content_hash) == 32


async def test_an_unsupported_file_is_reported_with_the_parsers_reason() -> None:
    with pytest.raises(UnsupportedFile, match="the file is not text"):
        await parse_and_chunk(b"%PDF-1.4 renamed", "text/plain")


async def test_the_child_gets_no_environment() -> None:
    os.environ["LOTSE_TEST_SECRET"] = "must-not-leak"
    try:
        code = "import json, os; print(json.dumps({'unsupported': repr(sorted(os.environ))}))"
        with pytest.raises(UnsupportedFile) as caught:
            await parse_and_chunk(b"x", "text/plain", command=python(code))
    finally:
        del os.environ["LOTSE_TEST_SECRET"]
    assert "LOTSE_TEST_SECRET" not in str(caught.value)


@pytest.mark.parametrize(
    "code",
    [
        "import sys; sys.exit(3)",
        "raise MemoryError",
        "print('not json')",
        "import os; os.kill(os.getpid(), 9)",
        "import sys; print('{\"chunks\": []}'); sys.exit(1)",
    ],
    ids=["exit-code", "crash", "garbage", "killed", "answer-then-error"],
)
async def test_a_child_that_crashes_or_answers_garbage_means_unreadable(code: str) -> None:
    with pytest.raises(UnsupportedFile, match="could not be read"):
        await parse_and_chunk(b"x", "text/plain", command=python(code))


async def test_cancelling_kills_the_child(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    task = asyncio.create_task(parse_and_chunk(b"", "text/plain", command=python(code)))
    pid = 0
    for _ in range(200):
        pid = await asyncio.to_thread(_read_pid, pid_file)
        if pid:
            break
        await asyncio.sleep(0.05)
    assert pid, "the child never started"
    assert await asyncio.to_thread(os.path.exists, f"/proc/{pid}")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Killed and reaped: no process, not even a zombie, is left behind.
    assert not await asyncio.to_thread(os.path.exists, f"/proc/{pid}")


def _read_pid(path: Path) -> int:
    try:
        return int(path.read_text() or 0)
    except FileNotFoundError:
        return 0
