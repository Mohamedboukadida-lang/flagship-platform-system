"""Spans around blocks of work, and trace context across processes (spec section 13).

The spans made here carry ids, counts, model names and codes, never content: no prompt,
question, answer, chunk text or exception message. `span()` enforces the last part by
recording an exception as its type name only. Attribute names are in `core/tracing.py`.

The FastAPI instrumentation's own request spans are not ours: they hold the full URL with
its query string, the user agent and the client address. Whatever stores spans keeps an
allowlist of attributes (M4 slice 2).
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from opentelemetry import context, trace
from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.util.types import AttributeValue

from lotse.core.errors import AppError
from lotse.core.tracing import FAILURE_CODE

Attributes = Mapping[str, AttributeValue | None]  # None values are left out

tracer = trace.get_tracer("lotse")  # resolves to the process's provider once it is set

_propagator = TraceContextTextMapPropagator()


@contextmanager
def span(
    name: str,
    attributes: Attributes | None = None,
    *,
    parent: context.Context | None = None,
) -> Iterator[Span]:
    """A span around a block, current inside it. An exception that leaves the block is
    recorded by `record_error`: never its message, which can quote content. Attributes that
    are None are left out."""
    with tracer.start_as_current_span(
        name, context=parent, record_exception=False, set_status_on_exception=False
    ) as current:
        set_attributes(current, attributes or {})
        try:
            yield current
        except Exception as exc:
            record_error(current, exc)
            raise


def record_error(target: Span, exc: BaseException) -> None:
    """An AppError as its code (`app.failure.code`), anything else as its type name."""
    if isinstance(exc, AppError):
        fail(target, exc.code)
    else:
        target.set_status(Status(StatusCode.ERROR, type(exc).__name__))


def set_attributes(target: Span, attributes: Attributes) -> None:
    target.set_attributes({k: v for k, v in attributes.items() if v is not None})


def fail(target: Span, code: str) -> None:
    """Mark a span failed with an AppError code, for a failure handled without raising."""
    target.set_attribute(FAILURE_CODE, code)
    target.set_status(Status(StatusCode.ERROR, code))


def traceparent() -> str | None:
    """The current span as a W3C `traceparent`, to continue its trace elsewhere."""
    carrier: dict[str, str] = {}
    _propagator.inject(carrier)
    return carrier.get("traceparent")


def parent_from(value: str | None) -> context.Context | None:
    """The context a `traceparent` names, or None (a new trace) when it is missing or
    malformed."""
    if not value:
        return None
    extracted = _propagator.extract({"traceparent": value})
    return extracted if trace.get_current_span(extracted).get_span_context().is_valid else None
