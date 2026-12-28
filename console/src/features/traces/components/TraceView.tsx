import { useState } from "react";
import { Link, useSearchParams } from "react-router";

import { ApiError } from "../../../api/client";
import { RequirePermission } from "../../../auth/RequirePermission";
import { ErrorState, Loading } from "../../../components/states";
import { formatCost, formatDateTime, formatDuration } from "../../../lib/format";
import { useTrace } from "../hooks";
import { FailureBadge } from "./FailureBadge";
import { PromoteToTestButton } from "./PromoteToTestButton";
import { SpanDetail } from "./SpanDetail";
import { SpanWaterfall } from "./SpanWaterfall";

export function TraceView({ traceId }: { traceId: string }) {
  const trace = useTrace(traceId);
  const [params] = useSearchParams();
  const firstFailure = trace.data?.first_failure?.span_id ?? null;
  // The first failing span is open until another is chosen.
  const [chosen, setChosen] = useState<string | null>(null);
  const back = (
    <Link to={{ pathname: "/traces", search: params.toString() }}>All traces</Link>
  );

  if (trace.isPending) return <Loading label="Loading the trace…" />;
  if (trace.isError) {
    if (trace.error instanceof ApiError && trace.error.status === 404)
      return (
        <>
          <p role="alert">This trace does not exist or is no longer stored. Traces are kept for 7 days.</p>
          {back}
        </>
      );
    return <ErrorState message="The trace could not be loaded." onRetry={() => void trace.refetch()} />;
  }
  const t = trace.data;
  const selected = chosen ?? firstFailure;
  const span = t.spans.find((s) => s.span_id === selected);
  const first = t.spans.find((s) => s.span_id === firstFailure);
  const codes = [...new Set(t.failures.map((f) => f.code))];
  return (
    <article aria-labelledby="trace-name">
      {back}
      <h2 id="trace-name">{t.name}</h2>
      <dl className="trace-summary">
        <dt>Started</dt>
        <dd>{formatDateTime(t.started_at)}</dd>
        <dt>Duration</dt>
        <dd>{formatDuration(t.duration_ms)}</dd>
        <dt>Spans</dt>
        <dd>{t.span_count}</dd>
        <dt>Tokens</dt>
        <dd>
          {t.input_tokens} in, {t.output_tokens} out
        </dd>
        <dt>Cost</dt>
        <dd>{formatCost(t.cost_usd)}</dd>
        <dt>Failures</dt>
        <dd>{codes.length === 0 ? "None" : codes.map((code) => <FailureBadge key={code} code={code} />)}</dd>
      </dl>
      {t.first_failure && first ? (
        <p>
          Look first at <strong>{first.name}</strong>: it is where {t.first_failure.code} happened first.
        </p>
      ) : null}
      {t.truncated ? (
        <p>Only the first {t.spans.length} spans are shown; the totals above count them all.</p>
      ) : null}
      <SpanWaterfall
        spans={t.spans}
        total={t.duration_ms}
        firstFailure={firstFailure}
        selected={selected}
        onSelect={setChosen}
      />
      {span ? <SpanDetail span={span} /> : <p>Choose a span to see its details.</p>}
      {codes.length > 0 ? (
        <RequirePermission permission="traces:promote">
          <PromoteToTestButton traceId={t.trace_id} failures={codes} />
        </RequirePermission>
      ) : null}
    </article>
  );
}
