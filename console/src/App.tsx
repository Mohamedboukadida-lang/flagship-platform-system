import { type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { BrowserRouter } from "react-router";

import { AuthGate } from "./auth/AuthGate";
import { type AuthManager, AuthProvider } from "./auth/AuthProvider";
import type { Config } from "./config";
import { newQueryClient } from "./queryClient";
import { AppRoutes } from "./routes";
import { TenantProvider } from "./tenancy/TenantProvider";

/** Everything but the router, so tests can use a MemoryRouter. */
export function AppProviders({
  manager,
  config,
  queryClient,
  children,
}: {
  manager: AuthManager;
  config: Config;
  queryClient: QueryClient;
  children: ReactNode;
}) {
  return (
    <AuthProvider manager={manager}>
      <QueryClientProvider client={queryClient}>
        <AuthGate>
          <TenantProvider baseUrl={config.apiBaseUrl}>{children}</TenantProvider>
        </AuthGate>
      </QueryClientProvider>
    </AuthProvider>
  );
}

export function App({ manager, config }: { manager: AuthManager; config: Config }) {
  const [queryClient] = useState(newQueryClient);
  return (
    <AppProviders manager={manager} config={config} queryClient={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </AppProviders>
  );
}
