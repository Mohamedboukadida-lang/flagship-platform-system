import {
  InMemoryWebStorage,
  type UserManagerSettings,
  UserManager,
  WebStorageStateStore,
} from "oidc-client-ts";

import type { Config } from "../config";

/**
 * Code flow with PKCE against Keycloak (spec section 6). Tokens stay in memory: a reload
 * signs in again through Keycloak's own session, so no token is ever in web storage.
 * Only the login request's state (PKCE verifier, nonce) is in sessionStorage, because it
 * has to survive the redirect; oidc-client-ts deletes it when the callback is processed.
 */
export function oidcSettings(config: Config): UserManagerSettings {
  return {
    authority: config.oidcAuthority,
    client_id: config.oidcClientId,
    redirect_uri: config.redirectUri,
    post_logout_redirect_uri: config.redirectUri,
    response_type: "code",
    scope: "openid profile email",
    // The library's defaults are sessionStorage for the user and localStorage for state.
    userStore: new WebStorageStateStore({ store: new InMemoryWebStorage() }),
    stateStore: new WebStorageStateStore({ store: window.sessionStorage }),
    // Renews shortly before the access token expires, with the refresh token. Keycloak
    // rotates it (revokeRefreshToken), so each one is used once.
    automaticSilentRenew: true,
    monitorSession: false,
  };
}

export function createUserManager(config: Config): UserManager {
  return new UserManager(oidcSettings(config));
}
