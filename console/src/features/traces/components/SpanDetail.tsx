import type { Span } from "../../../api/types";
import { formatCost, formatDuration } from "../../../lib/format";

function Value({ value }: { value: string | number | boolean }) {
  return <>{typeof value === "boolean" ? (value ? "true" : "false") : String(value)}</>;
}

/** One span's stored fields: ids, counts, names and codes, never content (ADR 0017). */
export function SpanDetail({ span }: { span: Span }) {
  const attributes = Object.entries(span.attributes).sort(([a], [b]) => a.localeCompare(b));
  return (
    <section aria-labelledby="span-name" className="span-detail">
      <h3 id="span-name">{span.name}</h3>
      <dl>
        <dt>Kind</dt>
        <dd>{span.kind}</dd>
        <dt>Status</dt>
        <dd>{span.status}</dd>
        {span.failure_code ? (
          <>
            <dt>Error code</dt>
            <dd>{span.failure_code}</dd>
          </>
        ) : null}
        <dt>Starts after</dt>
        <dd>{formatDuration(span.offset_ms)}</dd>
        <dt>Duration</dt>
        <dd>{formatDuration(span.duration_ms)}</dd>
        {span.input_tokens !== null || span.output_tokens !== null ? (
          <>
            <dt>Tokens</dt>
            <dd>
              {span.input_tokens ?? 0} in, {span.output_tokens ?? 0} out
            </dd>
          </>
        ) : null}
        {span.cost_usd !== null ? (
          <>
            <dt>Cost</dt>
            <dd>{formatCost(span.cost_usd)}</dd>
          </>
        ) : null}
      </dl>
      {attributes.length > 0 ? (
        <table>
          <caption>Attributes</caption>
          <tbody>
            {attributes.map(([name, value]) => (
              <tr key={name}>
                <th scope="row">{name}</th>
                <td>
                  <Value value={value} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p>No attributes stored.</p>
      )}
      {span.events.length > 0 ? (
        <>
          <h4>Events</h4>
          <ul>
            {span.events.map((event, index) => (
              <li key={`${event.name}-${String(index)}`}>
                {event.name} after {formatDuration(event.offset_ms)}
                {Object.keys(event.attributes).length > 0
                  ? `: ${Object.entries(event.attributes).map(([k, v]) => `${k}=${String(v)}`).join(", ")}`
                  : ""}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </section>
  );
}
