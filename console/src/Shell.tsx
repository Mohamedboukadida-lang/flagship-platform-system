import { NavLink, Outlet } from "react-router";

import { useAuth } from "./auth/context";
import { RequirePermission } from "./auth/RequirePermission";
import { useTenancy } from "./tenancy/context";

export function Shell() {
  const { profile, signOut } = useAuth();
  const { tenants, tenant, choose } = useTenancy();
  return (
    <>
      <header>
        <strong>Lotse</strong>
        <nav aria-label="Main">
          <RequirePermission permission="chat:use">
            <NavLink to="/chat">Chat</NavLink>
          </RequirePermission>
          <RequirePermission permission="documents:read">
            <NavLink to="/documents">Documents</NavLink>
          </RequirePermission>
          <RequirePermission permission="traces:read">
            <NavLink to="/traces">Traces</NavLink>
          </RequirePermission>
        </nav>
        {tenants.length > 1 ? (
          <label>
            Tenant{" "}
            <select
              value={tenant.slug}
              onChange={(event) => {
                choose(event.target.value);
              }}
            >
              {tenants.map((t) => (
                <option key={t.id} value={t.slug}>
                  {t.name}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <span>{tenant.name}</span>
        )}
        <span>{profile?.name}</span>
        <button type="button" onClick={signOut}>
          Sign out
        </button>
      </header>
      <main>
        <Outlet />
      </main>
    </>
  );
}
