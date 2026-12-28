import type { FailureCode } from "../../../api/types";
import { MEANINGS } from "../failures";

export function FailureBadge({ code }: { code: FailureCode }) {
  return (
    <span className="badge badge-failed" title={MEANINGS[code]}>
      {code}
    </span>
  );
}
