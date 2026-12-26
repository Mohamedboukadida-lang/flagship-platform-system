// The browser's half of an upload (spec section 8): hash, register, PUT to the store, complete.
import { ApiError, type Api, call } from "../../api/client";
import { sentence } from "../../lib/format";

export const MAX_BYTES = 25 * 1024 * 1024; // documents/schemas.py MAX_FILE_BYTES

type Mime = "application/pdf" | "text/markdown" | "text/plain";

const BY_EXTENSION: Record<string, Mime> = {
  pdf: "application/pdf",
  md: "text/markdown",
  markdown: "text/markdown",
  txt: "text/plain",
};
const ACCEPTED = new Set<string>(Object.values(BY_EXTENSION));

/** For the file input's `accept`: the same types the API takes. */
export const ACCEPT = ".pdf,.md,.markdown,.txt,application/pdf,text/markdown,text/plain";

/** A file the console refuses before sending anything. */
export class UploadRejected extends Error {
  override name = "UploadRejected";
}

function extension(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
}

/** Browsers give Markdown no type or another one (text/x-markdown), so when the type is not
 * one the API takes, the extension decides. */
export function mimeOf(file: File): Mime {
  const mime = ACCEPTED.has(file.type) ? (file.type as Mime) : BY_EXTENSION[extension(file.name)];
  if (!mime) throw new UploadRejected("Only PDF, Markdown and plain text files can be uploaded.");
  return mime;
}

export function titleOf(name: string): string {
  const dot = name.lastIndexOf(".");
  const base = (dot > 0 ? name.slice(0, dot) : name).trim();
  return (base || name).slice(0, 300);
}

export async function sha256Base64(bytes: ArrayBuffer): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  let binary = "";
  for (const byte of digest) binary += String.fromCharCode(byte);
  return btoa(binary);
}

export type Stage = "checking" | "uploading" | "starting";
export type Outcome = "done" | "duplicate";

/** Uploads one file. Resolves "duplicate" when the collection already has this exact file. */
export async function uploadFile(
  api: Api,
  collectionId: string,
  file: File,
  onStage: (stage: Stage) => void,
): Promise<Outcome> {
  if (file.size === 0) throw new UploadRejected("The file is empty.");
  if (file.size > MAX_BYTES) throw new UploadRejected("Files can be at most 25 MB.");
  const mime = mimeOf(file);

  onStage("checking");
  // The same bytes are hashed and sent, so the signed checksum always matches.
  const bytes = await file.arrayBuffer();
  const registered = await call(
    api.POST("/v1/collections/{collection_id}/documents", {
      params: { path: { collection_id: collectionId } },
      body: { title: titleOf(file.name), mime, bytes: file.size, sha256: await sha256Base64(bytes) },
    }),
  );
  if (!registered.upload) return "duplicate";

  onStage("uploading");
  // Straight to the store with the signed headers. Not through the API client: the store
  // must never see the user's access token.
  const { url, method, headers } = registered.upload;
  const stored = await fetch(url, { method, headers, body: bytes });
  if (!stored.ok) {
    throw new Error(`The file could not be stored (HTTP ${String(stored.status)}). Try again.`);
  }

  onStage("starting");
  await call(
    api.POST("/v1/documents/{document_id}/complete", {
      params: { path: { document_id: registered.document.id } },
    }),
  );
  return "done";
}

/** What to tell the user when an upload fails. */
export function uploadError(error: unknown): string {
  if (error instanceof UploadRejected) return error.message;
  if (error instanceof ApiError) {
    if (error.status === 403) return "You can read this collection but not add to it.";
    if (error.status === 404) return "This collection no longer exists.";
    if (error.problem) return sentence(error.problem.detail);
  }
  if (error instanceof TypeError) return "The file could not be sent. Check the connection and try again.";
  return error instanceof Error ? error.message : "The upload failed.";
}
