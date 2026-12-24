"""Optional: the model client against a real Ollama.

Opt in with LOTSE_TEST_OLLAMA_URL=http://localhost:11434/v1 (after `ollama pull
nomic-embed-text`). The chat test also needs LOTSE_TEST_OLLAMA_CHAT_MODEL, a pulled chat
model such as qwen2.5:3b; the answer step runs with it too. CI has no model, so there
these are skipped; unit tests cover the client against a mock transport.
"""

import json
import os
from pathlib import Path

import pytest

from lotse.core.ids import new_id
from lotse.llm.client import Message, OpenAICompatibleClient
from lotse.llm.embeddings import EMBEDDING_DIMENSIONS, Embeddings
from lotse.llm.fake import FakeLedger
from lotse.llm.gateway import CallContext, Gateway
from lotse.llm.prompts import Prompts
from lotse.llm.tiers import TierConfig
from lotse.modules.documents.service import SearchHit
from lotse.modules.rag import service as rag
from lotse.settings import DEFAULT_TIERS, LLMTarget

OLLAMA_URL = os.environ.get("LOTSE_TEST_OLLAMA_URL")
CHAT_MODEL = os.environ.get("LOTSE_TEST_OLLAMA_CHAT_MODEL")
PROMPTS_DIR = Path(__file__).resolve().parents[3] / "prompts"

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


@pytest.mark.skipif(not CHAT_MODEL, reason="opt-in: set LOTSE_TEST_OLLAMA_CHAT_MODEL")
async def test_a_chat_model_answers_in_json_that_fits_the_schema() -> None:
    assert OLLAMA_URL is not None
    assert CHAT_MODEL is not None
    schema = {
        "type": "object",
        "properties": {"days": {"type": "integer"}},
        "required": ["days"],
    }
    async with OpenAICompatibleClient(OLLAMA_URL) as client:
        completion = await client.complete(
            CHAT_MODEL,
            [
                Message(role="system", content="Answer with JSON only."),
                Message(role="user", content="Leave is two days per month. Days per month?"),
            ],
            max_output_tokens=50,
            json_schema=schema,
        )
    assert completion.finish_reason == "stop"
    assert completion.usage.input_tokens > 0
    assert json.loads(completion.text)["days"] == 2


@pytest.mark.skipif(not CHAT_MODEL, reason="opt-in: set LOTSE_TEST_OLLAMA_CHAT_MODEL")
async def test_a_chat_model_answers_from_the_sources_with_valid_citations() -> None:
    # The answer prompt and schema of rag.service.answer, against a real model. Whatever
    # the model writes, the validation must leave only sentences that cite real sources.
    assert OLLAMA_URL is not None
    assert CHAT_MODEL is not None
    hits = [
        SearchHit(new_id(), new_id(), new_id(), 1, "Handbook", "Leave", text, 0.03, 1, 1)
        for text in (
            "Part-time staff get leave pro rata: 15 days a year at three days a week.",
            "The canteen opens at 11:30 on working days.",
        )
    ]
    reranked = rag.Reranked([rag.Ranked(h, 1.0) for h in hits], None)
    tiers = {tier: [LLMTarget(provider="ollama", model=CHAT_MODEL)] for tier in DEFAULT_TIERS}
    async with OpenAICompatibleClient(OLLAMA_URL) as client:
        gateway = Gateway({"ollama": client}, TierConfig(tiers), FakeLedger())
        result = await rag.answer(
            gateway,
            Prompts.load(PROMPTS_DIR),
            CallContext(tenant_id=new_id(), user_id=None),
            "How many leave days do part-time staff get at three days a week?",
            reranked,
        )
    assert result.abstained is None
    assert any("15" in s.text and hits[0] in s.sources for s in result.sentences)
