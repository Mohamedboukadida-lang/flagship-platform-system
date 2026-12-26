import type { ReactNode } from "react";

import { useTenancy } from "../tenancy/context";

/** Shows its children only to users who hold the permission in the chosen tenant. This
 * hides controls; the API still decides (spec section 15). */
export function RequirePermission({
  permission,
  children,
  fallback = null,
}: {
  permission: string;
  children: ReactNode;
  fallback?: ReactNode;
}) {
  const { me } = useTenancy();
  return me.permissions.includes(permission) ? children : fallback;
}
