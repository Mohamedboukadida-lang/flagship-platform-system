export interface Config {
  /** Absolute: the API client builds `Request`s, which need a full URL. */
  apiBaseUrl: string;
  oidcAuthority: string;
  oidcClientId: string;
  /** Where Keycloak sends the browser back to; the realm allows `${LOTSE_CONSOLE_URL}/*`. */
  redirectUri: string;
}

// In the cluster the ingress serves the console, the API (/api) and Keycloak (/auth) on one
// origin. Locally the Vite server proxies /api, and Keycloak runs on its own port.
const LOCAL_KEYCLOAK = "http://localhost:8080/auth/realms/lotse";

export function loadConfig(origin = window.location.origin): Config {
  const env = import.meta.env;
  return {
    apiBaseUrl: `${origin}/api`,
    oidcAuthority:
      env.VITE_OIDC_AUTHORITY ?? (env.DEV ? LOCAL_KEYCLOAK : `${origin}/auth/realms/lotse`),
    oidcClientId: env.VITE_OIDC_CLIENT_ID ?? "lotse-console",
    redirectUri: `${origin}/`,
  };
}
