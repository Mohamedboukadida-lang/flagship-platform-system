import { createContext, useContext } from "react";

import type { Me, TenantMembership } from "../api/types";

export interface Tenancy {
  tenants: TenantMembership[];
  tenant: TenantMembership;
  /** The user, role and permissions in the chosen tenant (GET /v1/me). */
  me: Me;
  choose: (slug: string) => void;
}

export const TenantContext = createContext<Tenancy | null>(null);

export function useTenancy(): Tenancy {
  const tenancy = useContext(TenantContext);
  if (!tenancy) throw new Error("useTenancy outside TenantProvider");
  return tenancy;
}
