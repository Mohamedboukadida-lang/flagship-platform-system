"""The end-to-end tests' model stub speaks what the real client and answer parser expect."""

import threading
from collections.abc import Iterator
from uuid import uuid4

import pytest

from lotse.llm.client import OpenAICompatibleClient
from lotse.modules.documents.service import SearchHit
from lotse.modules.rag.service import (
    ANSWER_SCHEMA,
    Turn,
    answer_messages,
    parse_output,
    rewrite_messages,
    usable_query,
)

from ..stub_models import make_server


@pytest.fixture
def stub() -> Iterator[str]:
    server = make_server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()


def hit(title: str, content: str) -> SearchHit:
    return SearchHit(uuid4(), uuid4(), uuid4(), 1, title, "", content, 1.0, 1, 1)


async def test_embeddings_have_the_column_size_and_are_deterministic(stub: str) -> None:
    async with OpenAICompatibleClient(stub) as client:
        first = await client.embed("nomic-embed-text", ["Flights need approval.", "Trains."])
        again = await client.embed("nomic-embed-text", ["Flights need approval."])
    assert [len(v) for v in first] == [768, 768]
    assert again[0] == first[0]
    assert first[0] != first[1]


async def test_an_answer_cites_the_first_source_with_its_first_sentence(stub: str) -> None:
    hits = [
        hit("Travel policy", "# Travel\n\nFlights need approval. Trains are second class."),
        hit("Canteen", "The canteen opens at 11:30."),
    ]
    messages = answer_messages("Answer from the sources.", "How are flights approved?", hits)
    async with OpenAICompatibleClient(stub) as client:
        completion = await client.complete("qwen2.5:7b", messages, json_schema=ANSWER_SCHEMA)
    output = parse_output(completion.text)
    assert output.answerable
    assert [(s.text, s.citations) for s in output.sentences] == [("Flights need approval.", ["S1"])]


async def test_without_sources_it_declines_and_a_rewrite_returns_the_question(stub: str) -> None:
    history = [Turn("user", "How do I travel?"), Turn("assistant", "By train.")]
    async with OpenAICompatibleClient(stub) as client:
        declined = await client.complete(
            "qwen2.5:7b", answer_messages("p", "q?", []), json_schema=ANSWER_SCHEMA
        )
        rewritten = await client.complete(
            "qwen2.5:3b", rewrite_messages("p", "Which class?", history)
        )
    assert parse_output(declined.text).answerable is False
    assert usable_query(rewritten.text) == "Which class?"
