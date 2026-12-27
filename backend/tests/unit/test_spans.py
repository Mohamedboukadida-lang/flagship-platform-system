"""The span helpers: failure codes, no exception messages, and trace context across processes."""

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from lotse.core import spans, tracing
from lotse.core.errors import ValidationFailed


def test_a_span_keeps_set_attributes_and_drops_none(exported_spans: InMemorySpanExporter) -> None:
    with spans.span("work", {tracing.RAG_HITS: 3, tracing.RAG_FALLBACK: None}):
        pass
    [done] = exported_spans.get_finished_spans()
    assert done.name == "work"
    assert dict(done.attributes or {}) == {tracing.RAG_HITS: 3}
    assert done.status.status_code == StatusCode.UNSET


def test_an_app_error_sets_its_code_and_never_its_message(
    exported_spans: InMemorySpanExporter,
) -> None:
    with pytest.raises(ValidationFailed), spans.span("work"):
        raise ValidationFailed("the model said: secret-canary")
    [done] = exported_spans.get_finished_spans()
    assert done.attributes is not None
    assert done.attributes[tracing.FAILURE_CODE] == "model_output_invalid"
    assert done.status.status_code == StatusCode.ERROR
    assert done.status.description == "model_output_invalid"
    assert done.events == ()  # no exception event, which would carry the message


def test_any_other_error_is_recorded_by_its_type_name_only(
    exported_spans: InMemorySpanExporter,
) -> None:
    with pytest.raises(RuntimeError), spans.span("work"):
        raise RuntimeError("password=secret-canary")
    [done] = exported_spans.get_finished_spans()
    assert tracing.FAILURE_CODE not in (done.attributes or {})
    assert done.status.description == "RuntimeError"
    assert done.events == ()


def test_fail_marks_a_handled_failure(exported_spans: InMemorySpanExporter) -> None:
    with spans.span("turn") as current:
        spans.fail(current, "turn_timeout")
    [done] = exported_spans.get_finished_spans()
    assert done.attributes is not None
    assert done.attributes[tracing.FAILURE_CODE] == "turn_timeout"
    assert done.status.status_code == StatusCode.ERROR


def test_a_traceparent_continues_the_trace_as_a_child(
    exported_spans: InMemorySpanExporter,
) -> None:
    with spans.span("request") as request:
        value = spans.traceparent()
    with spans.span("job", parent=spans.parent_from(value)):
        pass
    request_context = request.get_span_context()
    [_, job] = exported_spans.get_finished_spans()
    ids = f"{request_context.trace_id:032x}-{request_context.span_id:016x}"
    assert value == f"00-{ids}-{request_context.trace_flags:02x}"
    assert job.context.trace_id == request_context.trace_id
    assert job.parent is not None
    assert job.parent.span_id == request_context.span_id


def test_no_current_span_gives_no_traceparent() -> None:
    assert not trace.get_current_span().get_span_context().is_valid
    assert spans.traceparent() is None


@pytest.mark.parametrize("value", [None, "", "garbage", "00-" + "0" * 32 + "-" + "0" * 16 + "-01"])
def test_a_missing_or_malformed_traceparent_starts_a_new_trace(value: str | None) -> None:
    assert spans.parent_from(value) is None
