import { sentence } from "../../../lib/format";

const LABELS: Record<string, string> = {
  pending: "Waiting for upload",
  processing: "Processing",
  ready: "Ready",
  failed: "Failed",
};

export function IngestStatusBadge({ status, reason }: { status: string; reason?: string | null }) {
  return (
    <>
      <span className={`badge badge-${status}`}>{LABELS[status] ?? status}</span>
      {status === "failed" && reason ? <span className="reason">{sentence(reason)}</span> : null}
    </>
  );
}
