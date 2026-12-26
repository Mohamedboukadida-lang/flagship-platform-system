import { type DragEvent, useState } from "react";

import { useApi } from "../../../api/context";
import { useRefreshDocuments } from "../hooks";
import { ACCEPT, type Stage, uploadError, uploadFile } from "../upload";

interface Row {
  key: string;
  name: string;
  state: Stage | "done" | "duplicate" | "failed";
  error?: string;
}

const SAYS: Record<Row["state"], string> = {
  checking: "Checking…",
  uploading: "Uploading…",
  starting: "Starting processing…",
  done: "Uploaded",
  duplicate: "Already in this collection",
  failed: "Failed",
};

export function UploadDropzone({ collectionId }: { collectionId: string }) {
  const api = useApi();
  const refresh = useRefreshDocuments(collectionId);
  const [rows, setRows] = useState<Row[]>([]);
  const [dragging, setDragging] = useState(false);

  const update = (key: string, change: Partial<Row>) => {
    setRows((current) => current.map((r) => (r.key === key ? { ...r, ...change } : r)));
  };

  // One file at a time: each upload is a few requests, and the store limits are per file.
  const start = async (files: File[]) => {
    const batch = files.map((file) => ({ file, key: crypto.randomUUID() }));
    setRows((current) => [
      ...batch.map(({ file, key }) => ({ key, name: file.name, state: "checking" as const })),
      ...current,
    ]);
    for (const { file, key } of batch) {
      try {
        const outcome = await uploadFile(api, collectionId, file, (stage) => {
          update(key, { state: stage });
        });
        update(key, { state: outcome });
      } catch (error) {
        update(key, { state: "failed", error: uploadError(error) });
      }
      await refresh();
    }
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    void start(Array.from(event.dataTransfer.files));
  };

  return (
    <section aria-label="Upload" className="upload">
      <div
        className={dragging ? "dropzone dragging" : "dropzone"}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => {
          setDragging(false);
        }}
        onDrop={onDrop}
      >
        <label>
          Add files{" "}
          <input
            type="file"
            multiple
            accept={ACCEPT}
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              event.target.value = ""; // the same file can be chosen again after a failure
              void start(files);
            }}
          />
        </label>
        <p className="hint">Or drop them here. PDF, Markdown or text, up to 25 MB.</p>
      </div>
      {rows.length > 0 ? (
        <ul aria-label="Uploads" aria-live="polite" className="uploads">
          {rows.map((r) => (
            <li key={r.key} className={`upload-${r.state}`}>
              {r.name}: {SAYS[r.state]}
              {r.error ? ` ${r.error}` : ""}
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
