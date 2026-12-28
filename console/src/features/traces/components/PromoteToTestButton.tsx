import { useId, useState } from "react";

import { ApiError } from "../../../api/client";
import type { FailureCode } from "../../../api/types";
import { sentence } from "../../../lib/format";
import { usePromote } from "../hooks";

/** Turns a failed trace into a candidate golden case (spec section 13). The candidate stays
 * in the database; `python -m lotse.evals.candidates export` makes it a dataset line. */
export function PromoteToTestButton({ traceId, failures }: { traceId: string; failures: FailureCode[] }) {
  const promote = usePromote(traceId);
  // Unset, the API takes the trace's first failure.
  const [failure, setFailure] = useState<FailureCode | undefined>(failures[0]);
  const [note, setNote] = useState("");
  const id = useId();
  const error =
    promote.error instanceof ApiError && promote.error.problem
      ? sentence(promote.error.problem.detail)
      : "The trace could not be promoted.";
  return (
    <form
      aria-label="Promote to test case"
      className="promote"
      onSubmit={(event) => {
        event.preventDefault();
        promote.mutate({ failure, note: note.trim() });
      }}
    >
      <h3>Promote to test case</h3>
      {failures.length > 1 ? (
        <label>
          Failure{" "}
          <select value={failure ?? ""} onChange={(event) => { setFailure(event.target.value as FailureCode); }}>
            {failures.map((code) => (
              <option key={code} value={code}>
                {code}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      <label htmlFor={`${id}-note`}>Note for the reviewer (optional)</label>
      <textarea id={`${id}-note`} maxLength={2000} rows={2} value={note} onChange={(event) => { setNote(event.target.value); }} />
      <button type="submit" disabled={promote.isPending || promote.isSuccess}>
        Promote to test case
      </button>
      <p aria-live="polite">
        {promote.isSuccess
          ? promote.data.created
            ? `Promoted as a candidate test case (${promote.data.candidate.failure}).`
            : "This trace was promoted before; that candidate is unchanged."
          : ""}
      </p>
      {promote.isError ? <p role="alert">{error}</p> : null}
    </form>
  );
}
