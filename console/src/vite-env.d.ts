/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** The OIDC issuer. Default: Keycloak on the console's own origin, under /auth. */
  readonly VITE_OIDC_AUTHORITY?: string;
  readonly VITE_OIDC_CLIENT_ID?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
