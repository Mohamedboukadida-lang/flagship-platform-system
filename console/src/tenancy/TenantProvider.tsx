import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useCallback, useMemo, useState } from "react";

import { call, createApi } from "../api/client";
import { ApiContext } from "../api/context";
import { queryKeys } from "../api/queryKeys";
import type { TenantMembership } from "../api/types";
import { useAuth } from "../auth/context";
import { ErrorState, Loading } from "../components/states";
import { type Tenancy, TenantContext } from "./context";

// The chosen tenant's slug: not a secret, and it saves a choice on every reload.
const CHOICE = "lotse.tenant";

function TenantPicker({
  tenants,
  onChoose,
}: {
  tenants: TenantMembership[];
  onChoose: (slug: string) => void;
}) {
  return (
    <main>
      <h1>Choose a tenant</h1>
      <ul>
        {tenants.map((t) => (
          <li key={t.id}>
            <button
              type="button"
              onClick={() => {
                onChoose(t.slug);
              }}
            >
              {t.name} <span>({t.role})</span>
            </button>
          </li>
        ))}
      </ul>
    </main>
  );
}

/** Lists the user's tenants, keeps the choice, and gives the rest of the app an API client
 * that sends it as X-Tenant. Renders the picker until a tenant is chosen. */
export function TenantProvider({ baseUrl, children }: { baseUrl: string; children: ReactNode }) {
  const { accessToken, refresh, signIn, signOut } = useAuth();
  const [chosen, setChosen] = useState(() => window.localStorage.getItem(CHOICE));

  // Before a tenant is chosen: only GET /v1/tenants, which reads the token alone.
  const directory = useMemo(
    () => createApi(baseUrl, { token: accessToken, tenant: () => undefined, refresh, signIn }),
    [baseUrl, accessToken, refresh, signIn],
  );
  const tenants = useQuery({
    queryKey: queryKeys.tenants,
    queryFn: () => call(directory.GET("/v1/tenants")),
  });

  const list = tenants.data?.items;
  const tenant = list?.find((t) => t.slug === chosen) ?? (list?.length === 1 ? list[0] : undefined);
  const slug = tenant?.slug;

  // A new client per tenant: no request can carry a stale X-Tenant.
  const api = useMemo(
    () => createApi(baseUrl, { token: accessToken, tenant: () => slug, refresh, signIn }),
    [baseUrl, accessToken, refresh, signIn, slug],
  );
  const me = useQuery({
    queryKey: queryKeys.me(slug ?? ""),
    queryFn: () => call(api.GET("/v1/me")),
    enabled: slug !== undefined,
  });

  const choose = useCallback((next: string) => {
    window.localStorage.setItem(CHOICE, next);
    setChosen(next);
  }, []);

  const value = useMemo<Tenancy | null>(
    () => (tenant && me.data ? { tenants: list ?? [], tenant, me: me.data, choose } : null),
    [list, tenant, me.data, choose],
  );

  if (tenants.isPending) return <Loading label="Loading your tenants…" />;
  if (tenants.isError)
    return (
      <ErrorState
        message="Your tenants could not be loaded."
        onRetry={() => void tenants.refetch()}
      />
    );
  if (!list?.length)
    return (
      <main>
        <h1>No tenant yet</h1>
        <p>You are not a member of any tenant. Ask a tenant admin to add you.</p>
        <button type="button" onClick={signOut}>
          Sign out
        </button>
      </main>
    );
  if (!tenant) return <TenantPicker tenants={list} onChoose={choose} />;
  if (me.isError)
    return (
      <ErrorState
        message={`${tenant.name} could not be opened.`}
        onRetry={() => void me.refetch()}
      />
    );
  if (!value) return <Loading label={`Opening ${tenant.name}…`} />;
  return (
    <TenantContext value={value}>
      <ApiContext value={api}>{children}</ApiContext>
    </TenantContext>
  );
}
