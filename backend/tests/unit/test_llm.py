import json
import math
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from lotse.llm.client import OpenAICompatibleClient, ProviderError, TransientProviderError
from lotse.llm.embeddings import EMBEDDING_DIMENSIONS, Embeddings, open_embeddings
from lotse.llm.fake import FakeEmbeddingClient
from lotse.settings import Settings

SECRET_TEXT = "salary of the chief executive"

Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler, **kwargs: SecretStr) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        "http://models.test/v1/", transport=httpx.MockTransport(handler), **kwargs
    )


def answer(vectors: list[list[float]], order: list[int] | None = None) -> httpx.Response:
    indexes = order or list(range(len(vectors)))
    data = [{"object": "embedding", "index": i, "embedding": vectors[i]} for i in indexes]
    return httpx.Response(200, json={"object": "list", "data": data, "model": "m"})


async def test_embed_posts_the_texts_and_returns_vectors_in_input_order() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer([[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]], order=[2, 0, 1])

    async with client(handler) as c:
        vectors = await c.embed("nomic-embed-text", ["a", "b", "c"])

    assert vectors == [[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]]
    [request] = seen
    assert (request.method, str(request.url)) == ("POST", "http://models.test/v1/embeddings")
    assert json.loads(request.content) == {"model": "nomic-embed-text", "input": ["a", "b", "c"]}
    assert "authorization" not in request.headers


async def test_an_api_key_is_sent_as_a_bearer_token() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer([[1.0]])

    async with client(handler, api_key=SecretStr("test-key")) as c:
        await c.embed("m", ["a"])
    assert seen[0].headers["authorization"] == "Bearer test-key"


def raise_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


def raise_connect(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        raise_timeout,
        raise_connect,
        lambda r: httpx.Response(429),
        lambda r: httpx.Response(408),
        lambda r: httpx.Response(500),
        lambda r: httpx.Response(503),
    ],
    ids=["timeout", "connection-refused", "429", "408", "500", "503"],
)
async def test_outages_and_rate_limits_are_transient(handler: Handler) -> None:
    async with client(handler) as c:
        with pytest.raises(TransientProviderError):
            await c.embed("m", [SECRET_TEXT])


async def test_a_timeout_is_reported_as_one() -> None:
    async with client(raise_timeout) as c:
        with pytest.raises(TransientProviderError, match="timed out"):
            await c.embed("m", ["a"])


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(404, json={"error": f'model not found: "{SECRET_TEXT}"'}),
        lambda r: httpx.Response(400),
        lambda r: httpx.Response(200, text=f"not json {SECRET_TEXT}"),
        lambda r: httpx.Response(200, json={"data": [{"index": 0, "embedding": SECRET_TEXT}]}),
        lambda r: answer([[1.0], [2.0]]),
        lambda r: answer([[1.0], [2.0]], order=[1, 1]),
        lambda r: httpx.Response(200, json={"data": []}),
    ],
    ids=[
        "404",
        "400",
        "not-json",
        "wrong-shape",
        "too-many",
        "duplicate-index",
        "too-few",
    ],
)
async def test_unusable_answers_are_permanent_errors_that_quote_no_content(
    handler: Handler,
) -> None:
    async with client(handler) as c:
        with pytest.raises(ProviderError) as caught:
            await c.embed("m", [SECRET_TEXT])
    assert not isinstance(caught.value, TransientProviderError)
    # Nothing a traceback prints (the cause, or the context unless suppressed) may quote the
    # input or the response body.
    error: BaseException | None = caught.value
    while error is not None:
        assert "chief executive" not in str(error)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)


async def test_documents_are_prefixed_batched_and_kept_in_order() -> None:
    fake = FakeEmbeddingClient(dimensions=8)
    embeddings = Embeddings(
        fake, model="nomic", document_prefix="doc: ", batch_size=32, dimensions=8
    )
    texts = [f"text {i}" for i in range(70)]
    vectors = await embeddings.documents(texts)
    assert fake.calls == [("nomic", 32), ("nomic", 32), ("nomic", 6)]
    assert vectors == [fake.vector(f"doc: text {i}") for i in range(70)]


async def test_a_query_gets_the_query_prefix() -> None:
    fake = FakeEmbeddingClient(dimensions=8)
    embeddings = Embeddings(
        fake, model="m", document_prefix="doc: ", query_prefix="q: ", dimensions=8
    )
    assert await embeddings.query("leave") == fake.vector("q: leave")


async def test_no_texts_means_no_call() -> None:
    fake = FakeEmbeddingClient()
    assert await Embeddings(fake, model="m").documents([]) == []
    assert fake.calls == []


class Fixed:
    """An endpoint that answers every call with the same vectors."""

    def __init__(self, vectors: list[list[float]]) -> None:
        self.vectors = vectors

    async def embed(self, model: str, texts: object) -> list[list[float]]:
        return self.vectors


@pytest.mark.parametrize(
    "vectors",
    [
        [[1.0] * 767],
        [[1.0] * 769],
        [[1.0] * 768, [1.0] * 768],
        [],
        [[math.nan] + [1.0] * 767],
        [[math.inf] + [1.0] * 767],
        [[0.0] * 768],
    ],
    ids=["767-dims", "769-dims", "too-many", "none", "nan", "inf", "zero"],
)
async def test_vectors_that_do_not_fit_the_index_are_refused(vectors: list[list[float]]) -> None:
    embeddings = Embeddings(Fixed(vectors), model="m")
    with pytest.raises(ProviderError):
        await embeddings.documents(["one text"])


async def test_the_fake_is_deterministic_unit_length_and_ranks_shared_words_first() -> None:
    fake = FakeEmbeddingClient()
    leave, pay = fake.vector("Annual leave accrues monthly"), fake.vector("Salary is paid")
    query = fake.vector("How does annual leave accrue?")
    assert leave == fake.vector("annual LEAVE accrues monthly")
    assert len(leave) == EMBEDDING_DIMENSIONS
    assert math.isclose(sum(v * v for v in leave), 1.0)
    assert sum(q * a for q, a in zip(query, leave, strict=True)) > sum(
        q * b for q, b in zip(query, pay, strict=True)
    )
    assert fake.vector("") == fake.vector("!!!") != [0.0] * EMBEDDING_DIMENSIONS


async def test_the_fake_raises_queued_failures_first() -> None:
    fake = FakeEmbeddingClient(failures=[TransientProviderError("down")])
    with pytest.raises(TransientProviderError):
        await fake.embed("m", ["a"])
    assert len(await fake.embed("m", ["a"])) == 1


async def test_open_embeddings_uses_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer([[0.5] * EMBEDDING_DIMENSIONS])

    real_init = OpenAICompatibleClient.__init__

    def with_mock_transport(
        self: OpenAICompatibleClient,
        base_url: str,
        *,
        api_key: SecretStr | None = None,
        timeout: float = 60.0,
    ) -> None:
        assert timeout == 7.5
        real_init(
            self, base_url, api_key=api_key, timeout=timeout, transport=httpx.MockTransport(handler)
        )

    monkeypatch.setattr(OpenAICompatibleClient, "__init__", with_mock_transport)
    settings = Settings.model_validate(
        {
            "database_url": "unused",
            "platform_database_url": "unused",
            "redis_url": "unused",
            "oidc_issuer": "unused",
            "oidc_jwks_url": "unused",
            "s3_bucket": "unused",
            "embed_base_url": "http://ollama.test:11434/v1",
            "embed_timeout_seconds": 7.5,
        }
    )
    async with open_embeddings(settings) as embeddings:
        await embeddings.query("leave")
    [request] = seen
    assert str(request.url) == "http://ollama.test:11434/v1/embeddings"
    assert json.loads(request.content) == {
        "model": "nomic-embed-text",
        "input": ["search_query: leave"],
    }
