import type { Span } from "../../../api/types";
import { formatCost, formatDuration } from "../../../lib/format";
import { treeOrder } from "../spans";
import { FailureBadge } from "./FailureBadge";

const WIDTH = 1000; // the bars' coordinate space; the SVG stretches it to the column
const MAX_DEPTH = 8; // deeper spans are indented as this one (styles.css)

function tokens(span: Span): string {
  if (span.input_tokens === null && span.output_tokens === null) return "–";
  return `${String(span.input_tokens ?? 0)} in, ${String(span.output_tokens ?? 0)} out`;
}

export function SpanWaterfall({
  spans,
  total,
  firstFailure,
  selected,
  onSelect,
}: {
  spans: Span[];
  /** The trace's duration: the bars' full width. */
  total: number;
  /** The span where the first failure is marked. */
  firstFailure: string | null;
  selected: string | null;
  onSelect: (spanId: string) => void;
}) {
  const scale = WIDTH / Math.max(total, 1);
  return (
    <table className="waterfall">
      <caption className="visually-hidden">Spans in call order, with their timing</caption>
      <thead>
        <tr>
          <th scope="col">Span</th>
          <th scope="col">Timeline</th>
          <th scope="col">Duration</th>
          <th scope="col">Tokens</th>
          <th scope="col">Cost</th>
          <th scope="col">Failures</th>
        </tr>
      </thead>
      <tbody>
        {treeOrder(spans).map(({ span, depth }) => {
          const first = span.span_id === firstFailure;
          const failed = span.status === "error" || span.failures.length > 0;
          return (
            <tr key={span.span_id} className={first ? "first-failure" : undefined}>
              <th scope="row" data-depth={Math.min(depth, MAX_DEPTH)}>
                <button
                  type="button"
                  className="link"
                  aria-pressed={selected === span.span_id}
                  onClick={() => { onSelect(span.span_id); }}
                >
                  {span.name}
                </button>
                {first ? <span className="badge badge-failed">First failure</span> : null}
              </th>
              <td>
                <svg
                  className="bar"
                  viewBox={`0 0 ${String(WIDTH)} 10`}
                  preserveAspectRatio="none"
                  role="img"
                  aria-label={`Starts at ${formatDuration(span.offset_ms)}`}
                >
                  <rect
                    className={failed ? "bar-failed" : undefined}
                    x={Math.min(span.offset_ms * scale, WIDTH - 2)}
                    width={Math.max(span.duration_ms * scale, 2)}
                    height={10}
                  />
                </svg>
              </td>
              <td>{formatDuration(span.duration_ms)}</td>
              <td>{tokens(span)}</td>
              <td>{span.cost_usd === null ? "–" : formatCost(span.cost_usd)}</td>
              <td>
                {span.failures.map((code) => (
                  <FailureBadge key={code} code={code} />
                ))}
                {span.failure_code && span.failures.length === 0 ? (
                  <span className="reason">{span.failure_code}</span>
                ) : null}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
