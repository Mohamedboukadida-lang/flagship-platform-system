import { Link, useSearchParams } from "react-router";

import { ErrorState, Loading } from "../../../components/states";
import { formatCost, formatDateTime, formatDuration } from "../../../lib/format";
import { readFilters, useTraces } from "../hooks";
import { FailureBadge } from "./FailureBadge";

export function TraceTable() {
  const [params] = useSearchParams();
  const filters = readFilters(params);
  const traces = useTraces(filters);
  if (traces.isPending) return <Loading label="Loading traces…" />;
  if (traces.isError)
    return <ErrorState message="The traces could not be loaded." onRetry={() => void traces.refetch()} />;
  const rows = traces.data.pages.flatMap((page) => page.items);
  const filtered = Object.values(filters).some(Boolean);
  const more = traces.hasNextPage ? (
    <button type="button" disabled={traces.isFetchingNextPage} onClick={() => void traces.fetchNextPage()}>
      {rows.length === 0 ? "Search older traces" : "Load more"}
    </button>
  ) : null;
  const refresh = (
    <button type="button" disabled={traces.isFetching} onClick={() => void traces.refetch()}>
      Refresh
    </button>
  );
  if (rows.length === 0)
    return (
      <>
        {/* A failure filter looks at a bounded number of traces per request, so an empty
            page with a cursor means "none so far", not "none". */}
        <p>
          {traces.hasNextPage
            ? "No matching traces among the most recent ones."
            : filtered
              ? "No traces match these filters."
              : "No traces yet. Traces of chat turns and uploads appear here within seconds."}
        </p>
        {refresh} {more}
      </>
    );
  return (
    <>
      {refresh}
      <table>
        <caption className="visually-hidden">Traces, newest first</caption>
        <thead>
          <tr>
            <th scope="col">Started</th>
            <th scope="col">Trace</th>
            <th scope="col">Duration</th>
            <th scope="col">Spans</th>
            <th scope="col">Tokens</th>
            <th scope="col">Cost</th>
            <th scope="col">Failures</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((t) => (
            <tr key={t.trace_id}>
              <td>{formatDateTime(t.started_at)}</td>
              <td>
                <Link to={{ pathname: `/traces/${t.trace_id}`, search: params.toString() }}>{t.name}</Link>
                {t.purposes.length > 0 ? <span className="reason">{t.purposes.join(", ")}</span> : null}
              </td>
              <td>{formatDuration(t.duration_ms)}</td>
              <td>{t.span_count}</td>
              <td>{t.input_tokens + t.output_tokens}</td>
              <td>{formatCost(t.cost_usd)}</td>
              <td>
                {t.failures.length === 0
                  ? "None"
                  : [...new Set(t.failures.map((f) => f.code))].map((code) => (
                      <FailureBadge key={code} code={code} />
                    ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {more}
    </>
  );
}
