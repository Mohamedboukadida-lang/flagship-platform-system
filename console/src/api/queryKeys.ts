// Everything a tenant owns is keyed under its slug, so switching tenants never shows
// another tenant's cached data.
export const queryKeys = {
  tenants: ["tenants"] as const,
  me: (tenant: string) => ["tenant", tenant, "me"] as const,
};
