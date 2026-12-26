import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";

import { createApi } from "../api/client";
import { ApiContext } from "../api/context";
import type { Me, TenantMembership } from "../api/types";
import { TenantContext } from "../tenancy/context";

export const BASE = "http://localhost:3000/api";
export const ACME: TenantMembership = { id: "t-a", slug: "acme", name: "Acme", role: "member" };
export const MEMBER = ["chat:use", "runs:create", "documents:read", "documents:write"];

/** A page inside a chosen tenant, with a signed-in API client and no retries. */
export function renderWithTenant(
  ui: ReactNode,
  { path = "/", permissions = MEMBER }: { path?: string; permissions?: string[] } = {},
) {
  const me: Me = {
    user: { id: "u-1", email: "carol@example.test", display_name: "Carol" },
    tenant: { id: ACME.id, slug: ACME.slug, name: ACME.name },
    role: ACME.role,
    permissions,
    tenants: [ACME],
  };
  const api = createApi(BASE, {
    token: () => "token-1",
    tenant: () => ACME.slug,
    refresh: () => Promise.resolve(false),
    signIn: () => undefined,
  });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <TenantContext value={{ tenants: [ACME], tenant: ACME, me, choose: () => undefined }}>
        <ApiContext value={api}>
          <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
        </ApiContext>
      </TenantContext>
    </QueryClientProvider>,
  );
}
