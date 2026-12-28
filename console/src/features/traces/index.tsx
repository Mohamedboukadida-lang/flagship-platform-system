import { useParams } from "react-router";

import { TraceFilters } from "./components/TraceFilters";
import { TraceTable } from "./components/TraceTable";
import { TraceView } from "./components/TraceView";

/** Forensics (spec section 13): the tenant's traces, their spans and failures. */
export function TracesPage() {
  const { traceId } = useParams();
  return (
    <>
      <h1>Traces</h1>
      {traceId ? (
        <TraceView key={traceId} traceId={traceId} />
      ) : (
        <>
          <TraceFilters />
          <TraceTable />
        </>
      )}
    </>
  );
}
