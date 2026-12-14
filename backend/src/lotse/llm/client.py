"""Model endpoints: the only module that sends requests to them (enforced by import-linter).

M1 needs embeddings only. `complete` and `stream` join this interface with the gateway in M2
(spec section 9). The endpoint speaks the OpenAI-compatible API: Ollama locally and on the
demo node, any compatible server later.

Errors never carry input text or response bodies, since either may quote document content.
"""

from collections.abc import Sequence
from types import TracebackType
from typing import Protocol, Self

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

_TRANSIENT_STATUS = frozenset({408, 429})  # plus every 5xx


class ProviderError(Exception):
    """The model endpoint did not answer usefully. Retrying the same request will not help."""


class TransientProviderError(ProviderError):
    """Timeouts, connection failures, rate limits and server errors: worth a retry later."""


class EmbeddingClient(Protocol):
    async def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]: ...


class _Embedding(BaseModel):
    index: int
    embedding: list[float]


class _EmbeddingResponse(BaseModel):
    data: list[_Embedding]


class OpenAICompatibleClient:
    """`POST {base_url}/embeddings`. One instance per process; close it on shutdown."""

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
        try:
            response = await self._http.post(
                "embeddings", json={"model": model, "input": list(texts)}
            )
        except httpx.TimeoutException as exc:
            raise TransientProviderError(f"embedding call to {model} timed out") from exc
        except httpx.TransportError as exc:
            raise TransientProviderError(
                f"embedding endpoint unreachable: {type(exc).__name__}"
            ) from exc

        status = response.status_code
        if status in _TRANSIENT_STATUS or status >= 500:
            raise TransientProviderError(f"embedding call to {model} answered {status}")
        if status != 200:
            raise ProviderError(f"embedding call to {model} answered {status}")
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
