import { ErrorState, Loading } from "../../../components/states";
import { formatDateTime } from "../../../lib/format";
import { useDocuments } from "../hooks";
import { IngestStatusBadge } from "./IngestStatusBadge";

export function DocumentTable({ collectionId }: { collectionId: string }) {
  const documents = useDocuments(collectionId);
  if (documents.isPending) return <Loading label="Loading documents…" />;
  if (documents.isError)
    return (
      <ErrorState
        message="The documents could not be loaded."
        onRetry={() => void documents.refetch()}
      />
    );
  const rows = documents.data.pages.flatMap((page) => page.items);
  if (rows.length === 0) return <p>No documents in this collection yet.</p>;
  const processing = rows.filter((d) => d.status === "processing").length;
  return (
    <>
      <p aria-live="polite" className="summary">
        {processing > 0
          ? `${String(processing)} ${processing === 1 ? "document is" : "documents are"} being processed.`
          : ""}
      </p>
      <table>
        <thead>
          <tr>
            <th scope="col">Title</th>
            <th scope="col">Status</th>
            <th scope="col">Version</th>
            <th scope="col">Added</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((d) => (
            <tr key={d.id}>
              <td>{d.title}</td>
              <td>
                <IngestStatusBadge status={d.status} reason={d.failure_reason} />
              </td>
              <td>{d.current_version > 0 ? d.current_version : "–"}</td>
              <td>{formatDateTime(d.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {documents.hasNextPage ? (
        <button
          type="button"
          disabled={documents.isFetchingNextPage}
          onClick={() => void documents.fetchNextPage()}
        >
          Load more
        </button>
      ) : null}
    </>
  );
}
