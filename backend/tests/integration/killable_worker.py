"""A real worker process for test_ingest.py, configured from LOTSE_* variables.

Its embedding endpoint answers the first call and then hangs, so the test can kill the
process with SIGKILL in the middle of an ingestion.
"""

import asyncio
from collections.abc import Sequence

from lotse.core import storage
from lotse.llm.embeddings import Embeddings
from lotse.llm.fake import FakeEmbeddingClient
from lotse.modules.ingestion import pipeline
from lotse.settings import Settings
from lotse.worker import serve


class HangsAfterFirstCall(FakeEmbeddingClient):
    async def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]:
        if self.calls:
            await asyncio.Event().wait()
        return await super().embed(model, texts)


async def main() -> None:
    settings = Settings(_env_file=None)
    objects = storage.ObjectStore(storage.create_client(settings), settings.s3_bucket)
    embeddings = Embeddings(
        HangsAfterFirstCall(), model="fake", document_prefix="search_document: "
    )
    await serve(settings, {pipeline.INGEST_JOB: pipeline.handler(objects, embeddings)})


if __name__ == "__main__":
    asyncio.run(main())
