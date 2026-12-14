"""Optional: the embedding client against a real Ollama with nomic-embed-text pulled.

Opt in with LOTSE_TEST_OLLAMA_URL=http://localhost:11434/v1 (after `ollama pull
nomic-embed-text`). CI has no model, so there it is skipped; unit tests cover the client
against a mock transport.
"""

import os

import pytest

from lotse.llm.client import OpenAICompatibleClient
from lotse.llm.embeddings import EMBEDDING_DIMENSIONS, Embeddings

OLLAMA_URL = os.environ.get("LOTSE_TEST_OLLAMA_URL")

pytestmark = pytest.mark.skipif(
    not OLLAMA_URL, reason="opt-in: set LOTSE_TEST_OLLAMA_URL to an Ollama with the model"
)


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (sum(x * x for x in a) ** 0.5 * sum(y * y for y in b) ** 0.5)


async def test_nomic_embed_text_fits_the_index_and_ranks_the_relevant_chunk_first() -> None:
    assert OLLAMA_URL is not None
    async with OpenAICompatibleClient(OLLAMA_URL) as client:
        embeddings = Embeddings(
            client,
            model="nomic-embed-text",
            document_prefix="search_document: ",
            query_prefix="search_query: ",
            batch_size=2,
        )
        leave, pay, parking = await embeddings.documents(
            [
                "Employees accrue two days of paid annual leave for every month worked.",
                "Salaries are paid on the last working day of each month.",
                "Visitors park in the marked bays next to the main entrance.",
            ]
        )
        query = await embeddings.query("How many holidays do I earn per month?")
    assert len(leave) == EMBEDDING_DIMENSIONS
    assert cosine(query, leave) > max(cosine(query, pay), cosine(query, parking))
