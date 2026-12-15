"""Parse and chunk a file in a child process.

A malformed file can make a parser spin or eat memory. A thread cannot be stopped, a
process can: the child gets the file on stdin, a memory cap and an empty environment (it
needs no secrets), and is killed when the caller is cancelled, such as by the parse timeout
in pipeline.py. It answers with one JSON object on stdout: {"chunks": [...]} or
{"unsupported": "<reason for the uploader>"}.

Run as `python -m lotse.modules.ingestion.runner <mime>`.
"""

import asyncio
import json
import resource
import sys
from collections.abc import Sequence

from lotse.modules.ingestion.chunk import Chunk, chunk_document
from lotse.modules.ingestion.parse import UnsupportedFile, parse

MEMORY_LIMIT_BYTES = 2 * 1024**3


async def parse_and_chunk(
    data: bytes,
    mime: str,
    *,
    command: Sequence[str] | None = None,
) -> list[Chunk]:
    """Chunks of the file, or UnsupportedFile when it cannot be ingested (also when the
    parser crashes: the same file would crash it again)."""
    argv = command or (sys.executable, "-m", "lotse.modules.ingestion.runner", mime)
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,  # tracebacks may quote content
        env={},
    )
    try:
        stdout, _ = await process.communicate(data)
    finally:
        # On cancellation (parse or job timeout, lost lease): never leave a parser behind.
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode != 0:
        raise UnsupportedFile("the file could not be read")
    try:
        answer = json.loads(stdout)
    except ValueError:
        raise UnsupportedFile("the file could not be read") from None
    if "unsupported" in answer:
        raise UnsupportedFile(str(answer["unsupported"]))
    return [
        Chunk(
            ordinal=c["ordinal"],
            heading_path=c["heading_path"],
            content=c["content"],
            token_count=c["token_count"],
            content_hash=bytes.fromhex(c["content_hash"]),
        )
        for c in answer["chunks"]
    ]


def main() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
    mime = sys.argv[1]
    data = sys.stdin.buffer.read()
    try:
        chunks = chunk_document(parse(data, mime))
    except UnsupportedFile as exc:
        answer: dict[str, object] = {"unsupported": str(exc)}
    else:
        answer = {
            "chunks": [
                {
                    "ordinal": c.ordinal,
                    "heading_path": c.heading_path,
                    "content": c.content,
                    "token_count": c.token_count,
                    "content_hash": c.content_hash.hex(),
                }
                for c in chunks
            ]
        }
    sys.stdout.buffer.write(json.dumps(answer).encode())  # ASCII: json escapes the rest


if __name__ == "__main__":
    main()
