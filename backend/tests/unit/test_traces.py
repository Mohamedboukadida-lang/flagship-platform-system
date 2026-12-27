"""The trace store's buffer: which spans become rows, and what a row may hold."""

from datetime import UTC, datetime

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from lotse.core import spans, traces, tracing
from lotse.core.errors import ProviderError
from lotse.core.ids import new_id

TENANT = new_id()
CANARY = "Secretcanary"


def finished(exported: InMemorySpanExporter, name: str) -> ReadableSpan:
    [span] = [s for s in exported.get_finished_spans() if s.name == name]
    return span


def test_a_row_keeps_ids_counts_and_codes_and_drops_everything_else(
    exported_spans: InMemorySpanExporter,
) -> None:
    http = {
        "http.method": "GET",
        "http.route": "/v1/collections",
        "http.status_code": 200,
        "http.url": "http://api/v1/collections?q=Secretcanary",
        "http.user_agent": "Mozilla canary",
        "net.peer.ip": "203.0.113.9",
        "http.target": "/v1/collections?q=Secretcanary",
    }
    tracer = trace.get_tracer("test")
    with tracer.start_as_current_span("GET /v1/collections", kind=SpanKind.SERVER) as server:
        server.set_attributes({tracing.TENANT_ID: str(TENANT), **http})
        server.set_attribute(tracing.RAG_FALLBACK, "x" * 500)
        server.add_event("llm.target_failed", {"error.type": "Timeout", "detail": "canary"})
        spans.fail(server, ProviderError.code)
    row = traces.to_row(finished(exported_spans, "GET /v1/collections"))
    assert row is not None
    assert row.tenant_id == TENANT
    assert (row.kind, row.status, row.failure_code) == ("server", "error", "provider_error")
    assert row.parent_span_id is None
    assert len(row.trace_id) == 32
    assert len(row.span_id) == 16
    assert row.attributes == {
        "http.method": "GET",
        "http.route": "/v1/collections",
        "http.status_code": 200,
        tracing.RAG_FALLBACK: "x" * 200,  # strings are clipped
        tracing.FAILURE_CODE: "provider_error",
    }
    assert [(e["name"], e["attributes"]) for e in row.events] == [
        ("llm.target_failed", {"error.type": "Timeout"})
    ]
    assert row.started_at.tzinfo == UTC
    assert row.started_at <= datetime.now(UTC)
    assert row.duration_ms >= 0
    assert "canary" not in repr(row).lower()


def test_a_span_without_a_tenant_is_not_stored(exported_spans: InMemorySpanExporter) -> None:
    with spans.span("anonymous"):
        pass
    with spans.span("bad tenant", {tracing.TENANT_ID: "not-a-uuid"}):
        pass
    assert traces.to_row(finished(exported_spans, "anonymous")) is None
    assert traces.to_row(finished(exported_spans, "bad tenant")) is None


def test_a_child_takes_its_parents_tenant_but_not_a_remote_one() -> None:
    exported = InMemorySpanExporter()
    provider = TracerProvider()
    buffer = traces.SpanBuffer()
    buffer.install(provider)
    buffer.install(provider)  # once only
    provider.add_span_processor(SimpleSpanProcessor(exported))
    tracer = provider.get_tracer("test")
    with (
        tracer.start_as_current_span("parent", attributes={tracing.TENANT_ID: str(TENANT)}),
        tracer.start_as_current_span("child"),
    ):
        value = spans.traceparent()
    with tracer.start_as_current_span("remote child", context=spans.parent_from(value)):
        pass
    stored = buffer.take(10)
    assert sorted(r.name for r in stored) == ["child", "parent"]  # each exactly once
    assert {r.tenant_id for r in stored} == {TENANT}
    remote = [s for s in exported.get_finished_spans() if s.name == "remote child"]
    assert tracing.TENANT_ID not in (remote[0].attributes or {})


def test_a_full_buffer_drops_the_oldest_and_counts_them() -> None:
    provider = TracerProvider()
    buffer = traces.SpanBuffer(capacity=2)
    buffer.install(provider)
    tracer = provider.get_tracer("test")
    for name in ("first", "second", "third"):
        with tracer.start_as_current_span(name, attributes={tracing.TENANT_ID: str(TENANT)}):
            pass
    assert buffer.dropped == 1
    assert [r.name for r in buffer.take(10)] == ["second", "third"]
    assert len(buffer) == 0


def test_a_broken_span_is_counted_and_never_fails_its_caller(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(span: ReadableSpan) -> None:
        raise ValueError(CANARY)

    provider = TracerProvider()
    buffer = traces.SpanBuffer()
    buffer.install(provider)
    monkeypatch.setattr(traces, "to_row", broken)
    with provider.get_tracer("test").start_as_current_span("work"):
        pass  # ending the span raises nothing
    assert (buffer.broken, len(buffer)) == (1, 0)
    [line] = [r for r in caplog.records if r.getMessage() == "span not buffered"]
    assert line.__dict__["error"] == "ValueError"
    assert CANARY not in caplog.text
