"""Model endpoints: the only module that sends requests to them (enforced by import-linter).

Two calls: embeddings, and chat completions (spec section 9). The endpoint speaks the
OpenAI-compatible API: Ollama locally, any compatible server or hosted model otherwise. Which
model serves which purpose is the gateway's business (M2 slice 3); this module only talks.

Errors never carry input text or response bodies, since either may quote document content.
No streaming: answers are validated JSON before anything is shown (spec section 10).
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Any, Literal, Protocol, Self

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

_TRANSIENT_STATUS = frozenset({408, 429})  # plus every 5xx


class ProviderError(Exception):
    """The model endpoint did not answer usefully. Retrying the same request will not help."""


class TransientProviderError(ProviderError):
    """Timeouts, connection failures, rate limits and server errors: worth a retry later.

    `retry_after` is the endpoint's own `Retry-After`, in seconds, when it sent one.
    """

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class Usage(BaseModel):
    input_tokens: int
    output_tokens: int


class Completion(BaseModel):
    text: str
    model: str  # as requested, so prices and the ledger use the configured name
    usage: Usage
    finish_reason: str  # "stop", "length", "content_filter", ... as the endpoint says


class EmbeddingClient(Protocol):
    async def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]: ...


class ChatClient(Protocol):
    async def complete(
        self,
        model: str,
        messages: Sequence[Message],
        *,
        max_output_tokens: int = 1024,
        temperature: float = 0.0,
        json_schema: Mapping[str, Any] | None = None,
    ) -> Completion: ...


class _Embedding(BaseModel):
    index: int
    embedding: list[float]


class _EmbeddingResponse(BaseModel):
    data: list[_Embedding]


class _ChatMessage(BaseModel):
    content: str | None = None  # null when the model refused or called a tool


class _Choice(BaseModel):
    message: _ChatMessage
    finish_reason: str | None = None


class _ChatUsage(BaseModel):
    prompt_tokens: int
    completion_tokens: int


class _ChatResponse(BaseModel):
    choices: list[_Choice]
    usage: _ChatUsage  # required: the ledger and budgets depend on it


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds from a `Retry-After` header (a number or an HTTP date), or None."""
    value = response.headers.get("retry-after", "").strip()
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class OpenAICompatibleClient:
    """`POST {base_url}/embeddings` and `/chat/completions`. One instance per process; close
    it on shutdown."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: SecretStr | None = None,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key.get_secret_value()}"} if api_key else {}
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            timeout=timeout,  # each of connect, write, read and pool may take this long
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in the order given."""
        response = await self._post(
            "embeddings", {"model": model, "input": list(texts)}, what="embedding", model=model
        )
        try:
            body = _EmbeddingResponse.model_validate_json(response.content)
        except ValidationError:
            # Not chained: a validation error quotes the input it rejected.
            raise ProviderError(f"embedding response from {model} is malformed") from None
        if sorted(item.index for item in body.data) != list(range(len(texts))):
            raise ProviderError(
                f"embedding response from {model} has {len(body.data)} vectors "
                f"for {len(texts)} texts"
            )
        return [item.embedding for item in sorted(body.data, key=lambda item: item.index)]

    async def complete(
        self,
        model: str,
        messages: Sequence[Message],
        *,
        max_output_tokens: int = 1024,
        temperature: float = 0.0,
        json_schema: Mapping[str, Any] | None = None,
    ) -> Completion:
        """One chat completion. With `json_schema`, asks for JSON that fits it; the caller
        still validates the text, since not every endpoint enforces the schema."""
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "max_tokens": max_output_tokens,
            "temperature": temperature,
        }
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "output", "schema": dict(json_schema)},
            }
        response = await self._post("chat/completions", payload, what="chat", model=model)
        try:
            body = _ChatResponse.model_validate_json(response.content)
        except ValidationError:
            # Not chained: a validation error quotes the input it rejected.
            raise ProviderError(f"chat response from {model} is malformed") from None
        if not body.choices:
            raise ProviderError(f"chat response from {model} has no choices")
        choice = body.choices[0]
        return Completion(
            text=choice.message.content or "",
            model=model,
            usage=Usage(
                input_tokens=body.usage.prompt_tokens,
                output_tokens=body.usage.completion_tokens,
            ),
            finish_reason=choice.finish_reason or "unknown",
        )

    async def _post(
        self, path: str, payload: Mapping[str, Any], *, what: str, model: str
    ) -> httpx.Response:
        """The request, with transport failures and error statuses turned into
        ProviderError. Messages name the call and the model, never the payload or body."""
        try:
            response = await self._http.post(path, json=payload)
        except httpx.TimeoutException as exc:
            raise TransientProviderError(f"{what} call to {model} timed out") from exc
        except httpx.TransportError as exc:
            raise TransientProviderError(
                f"{what} endpoint unreachable: {type(exc).__name__}"
            ) from exc

        status = response.status_code
        if status in _TRANSIENT_STATUS or status >= 500:
            raise TransientProviderError(
                f"{what} call to {model} answered {status}", retry_after=_retry_after(response)
            )
        if status != 200:
            raise ProviderError(f"{what} call to {model} answered {status}")
        return response
