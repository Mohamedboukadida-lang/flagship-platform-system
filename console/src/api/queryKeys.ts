// Everything a tenant owns is keyed under its slug, so switching tenants never shows
// another tenant's cached data.
export const queryKeys = {
  tenants: ["tenants"] as const,
  me: (tenant: string) => ["tenant", tenant, "me"] as const,
  collections: (tenant: string) => ["tenant", tenant, "collections"] as const,
  documents: (tenant: string, collection: string) =>
    ["tenant", tenant, "collections", collection, "documents"] as const,
  threads: (tenant: string) => ["tenant", tenant, "threads"] as const,
  messages: (tenant: string, thread: string) =>
    ["tenant", tenant, "threads", thread, "messages"] as const,
  passage: (tenant: string, chunk: string) => ["tenant", tenant, "passages", chunk] as const,
  traces: (tenant: string, filters: Record<string, string>) =>
    ["tenant", tenant, "traces", filters] as const,
  trace: (tenant: string, trace: string) => ["tenant", tenant, "trace", trace] as const,
};
