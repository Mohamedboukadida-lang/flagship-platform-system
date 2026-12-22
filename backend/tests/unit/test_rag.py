"""Query rewrite and its fallbacks, and the checks retrieval makes before any work."""

import asyncio
import logging
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core.auth import Principal
from lotse.core.errors import Forbidden
from lotse.core.ids import new_id
from lotse.llm.client import Completion, Message, ProviderError, TransientProviderError
from lotse.llm.embeddings import Embeddings
from lotse.llm.fake import FakeChatClient, FakeEmbeddingClient, FakeLedger
from lotse.llm.gateway import CallContext, Gateway
from lotse.llm.prompts import Prompts
from lotse.llm.tiers import TierConfig
from lotse.modules.documents import service as documents
from lotse.modules.rag import service
from lotse.modules.rag.service import Turn
from lotse.settings import DEFAULT_TIERS

PROMPTS = Prompts.load(Path(__file__).resolve().parents[3] / "prompts")
CTX = CallContext(tenant_id=new_id(), user_id=new_id())
QUESTION = "And for part-time staff?"
HISTORY = [
    Turn("user", "How many days of leave do full-time staff get?"),
    Turn("assistant", "Full-time staff get 28 days of leave a year."),
]


async def no_sleep(seconds: float) -> None:
    return None


class Rig:
    def __init__(self, chat: object) -> None:
        self.chat = chat
        self.ledger = FakeLedger()
        self.gateway = Gateway(
            {"ollama": chat},
            TierConfig(DEFAULT_TIERS),
            self.ledger,
            sleep=no_sleep,
        )

    async def rewrite(self, history: list[Turn] = HISTORY, **kwargs: object) -> service.Rewrite:
        return await service.rewrite(self.gateway, PROMPTS, CTX, QUESTION, history, **kwargs)


async def test_without_history_the_question_is_searched_as_asked() -> None:
    chat = FakeChatClient()
    result = await Rig(chat).rewrite(history=[])
    assert result == service.Rewrite(QUESTION, "no_history")
    assert chat.calls == []


async def test_zero_turns_means_no_rewrite() -> None:
    chat = FakeChatClient()
    result = await Rig(chat).rewrite(turns=0)
    assert result.fallback == "no_history"
    assert chat.calls == []


async def test_the_rewrite_replaces_the_question() -> None:
    chat = FakeChatClient(replies=["leave days for part-time staff"])
    rig = Rig(chat)
    result = await rig.rewrite()
    assert result == service.Rewrite("leave days for part-time staff", None)
    [entry] = rig.ledger.entries
    prompt = PROMPTS.get("rag/rewrite")
    assert (entry.purpose, entry.tier, entry.prompt_hash) == ("rag.rewrite", "cheap", prompt.hash)


async def test_the_model_sees_the_prompt_the_last_turns_and_the_question() -> None:
    chat = FakeChatClient(replies=["query"])
    history = [Turn("user", f"turn {i}") for i in range(6)]
    await Rig(chat).rewrite(history=history, turns=4)
    [call] = chat.calls
    system, user = call.messages
    assert system == Message(role="system", content=PROMPTS.get("rag/rewrite").text)
    assert user.role == "user"
    assert user.content == (
        "<conversation>\nuser: turn 2\nuser: turn 3\nuser: turn 4\nuser: turn 5\n"
        "</conversation>\n\n<question>\nAnd for part-time staff?\n</question>"
    )
    assert call.max_output_tokens == 128
    assert call.temperature == 0.0


def test_long_turns_are_clipped() -> None:
    messages = service.rewrite_messages("p", "q", [Turn("assistant", "x" * 5000)])
    assert "x" * 1000 + " [...]\n</conversation>" in messages[1].content
    assert "x" * 1001 not in messages[1].content


@pytest.mark.parametrize(
    ("reply", "query"),
    [
        ('"leave days part-time"', "leave days part-time"),
        ("  „Urlaubstage Teilzeit“ \n", "Urlaubstage Teilzeit"),
        ("'parental leave'", "parental leave"),
    ],
)
async def test_quotes_and_whitespace_are_removed(reply: str, query: str) -> None:
    assert (await Rig(FakeChatClient(replies=[reply])).rewrite()).query == query


@pytest.mark.parametrize(
    "reply",
    ["", "  \n ", '""', "leave days\nThe answer is 20 days.", "word " * 101],
)
async def test_an_unusable_reply_falls_back_to_the_question(reply: str) -> None:
    result = await Rig(FakeChatClient(replies=[reply])).rewrite()
    assert result == service.Rewrite(QUESTION, "unusable")


def test_a_reply_at_the_length_limit_is_usable() -> None:
    assert service.usable_query("a" * 500) == "a" * 500
    assert service.usable_query("a" * 501) is None


async def test_a_provider_error_falls_back_to_the_question() -> None:
    chat = FakeChatClient(replies=[ProviderError("chat call answered 400")])
    assert await Rig(chat).rewrite() == service.Rewrite(QUESTION, "provider")


async def test_no_model_answering_falls_back_to_the_question() -> None:
    chat = FakeChatClient(replies=[TransientProviderError("down")] * 3)
    rig = Rig(chat)
    assert await rig.rewrite() == service.Rewrite(QUESTION, "provider")
    assert rig.ledger.entries == []


async def test_a_slow_model_falls_back_to_the_question() -> None:
    class Slow:
        async def complete(self, *args: object, **kwargs: object) -> Completion:
            await asyncio.sleep(10)
            raise AssertionError("too late")

    rig = Rig(Slow())
    result = await rig.rewrite(budget_seconds=0.05)
    assert result == service.Rewrite(QUESTION, "timeout")
    assert rig.gateway.breaker("ollama").state == "closed"


async def test_fallback_logs_carry_no_text(caplog: pytest.LogCaptureFixture) -> None:
    chat = FakeChatClient(replies=["line one\nline two secret"])
    with caplog.at_level(logging.INFO, logger="lotse.modules.rag.service"):
        await Rig(chat).rewrite()
    [record] = caplog.records
    assert record.getMessage() == "query rewrite fell back"
    assert record.__dict__["reason"] == "unusable"
    assert record.__dict__["turns"] == 2
    assert "secret" not in str(record.__dict__)
    assert "part-time" not in str(record.__dict__)


async def test_retrieve_checks_permission_before_embedding() -> None:
    client = FakeEmbeddingClient()
    nobody = Principal(new_id(), new_id(), "custom", frozenset())
    with pytest.raises(Forbidden):
        await service.retrieve(
            cast(AsyncSession, None), nobody, Embeddings(client, model="m"), "leave"
        )
    assert client.calls == []


READER = Principal(new_id(), new_id(), "member", frozenset({"documents:read"}))


async def test_search_needs_a_vector_outside_keyword_mode() -> None:
    session = cast(AsyncSession, None)
    for mode in ("vector", "hybrid"):
        with pytest.raises(ValueError, match="needs a vector"):
            await documents.search(session, READER, "leave", None, mode=mode)


async def test_search_rejects_an_unknown_mode() -> None:
    with pytest.raises(ValueError, match="unknown search mode"):
        await documents.search(cast(AsyncSession, None), READER, "leave", None, mode="semantic")
