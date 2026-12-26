// Acceptance (M3 slice 3): the token never reaches localStorage or sessionStorage. Runs the
// real oidc-client-ts with the console's settings against a Keycloak played by MSW.
import { render, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { OidcClient } from "oidc-client-ts";
import { afterEach, beforeEach, expect, test } from "vitest";

import type { Config } from "../config";
import { server } from "../test/server";
import { AuthProvider } from "./AuthProvider";
import { useAuth } from "./context";
import { createUserManager, oidcSettings } from "./userManager";

const ISSUER = "http://keycloak.test/auth/realms/lotse";
const CONFIG: Config = {
  apiBaseUrl: "http://localhost:3000/api",
  oidcAuthority: ISSUER,
  oidcClientId: "lotse-console",
  redirectUri: "http://localhost:3000/",
};
const SECRETS = ["access-1", "refresh-1", "access-2", "refresh-2"];

function jwt(claims: Record<string, unknown>): string {
  const part = (value: object) => btoa(JSON.stringify(value)).replace(/=+$/, "");
  return `${part({ alg: "none" })}.${part(claims)}.`;
}

/** Keycloak's discovery document and token endpoint; records each token request's form. */
function keycloak(nonce: () => string | undefined) {
  const grants: URLSearchParams[] = [];
  server.use(
    http.get(`${ISSUER}/.well-known/openid-configuration`, () =>
      HttpResponse.json({
        issuer: ISSUER,
        authorization_endpoint: `${ISSUER}/protocol/openid-connect/auth`,
        token_endpoint: `${ISSUER}/protocol/openid-connect/token`,
        end_session_endpoint: `${ISSUER}/protocol/openid-connect/logout`,
        jwks_uri: `${ISSUER}/protocol/openid-connect/certs`,
      }),
    ),
    http.post(`${ISSUER}/protocol/openid-connect/token`, async ({ request }) => {
      const form = new URLSearchParams(await request.text());
      grants.push(form);
      const n = grants.length;
      return HttpResponse.json({
        access_token: `access-${String(n)}`,
        refresh_token: `refresh-${String(n)}`,
        id_token: jwt({ iss: ISSUER, aud: "lotse-console", sub: "sub-alice", name: "Alice", nonce: nonce() }),
        token_type: "Bearer",
        expires_in: 300,
      });
    }),
  );
  return grants;
}

function storedValues(): string {
  const values: string[] = [];
  for (const store of [window.localStorage, window.sessionStorage]) {
    for (let i = 0; i < store.length; i++) {
      const key = store.key(i);
      if (key !== null) values.push(key, store.getItem(key) ?? "");
    }
  }
  return values.join("\n");
}

function Probe() {
  const auth = useAuth();
  return (
    <p>
      {auth.status}:{auth.profile?.name ?? "nobody"}
    </p>
  );
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
});
afterEach(() => {
  window.history.replaceState(null, "", "/");
});

test("signing in and renewing keep every token out of web storage", async () => {
  const issued: { nonce?: string } = {};
  const grants = keycloak(() => issued.nonce);

  // What signIn() does before the redirect, with the same settings: store the login state.
  const request = await new OidcClient(oidcSettings(CONFIG)).createSigninRequest({
    request_type: "si:r",
    state: "/documents",
  });
  issued.nonce = request.state.nonce;
  expect(storedValues()).toContain(request.state.id); // the state is in sessionStorage
  expect(window.localStorage.length).toBe(0);

  // Keycloak sends the browser back with a code.
  window.history.replaceState(null, "", `/?code=the-code&state=${request.state.id}`);
  const manager = createUserManager(CONFIG);
  render(
    <AuthProvider manager={manager}>
      <Probe />
    </AuthProvider>,
  );
  expect(await screen.findByText("signedIn:Alice")).toBeInTheDocument();
  expect(window.location.pathname + window.location.search).toBe("/documents");
  expect(grants[0]?.get("grant_type")).toBe("authorization_code");
  expect(grants[0]?.get("code_verifier")).toBeTruthy(); // PKCE

  expect((await manager.getUser())?.access_token).toBe("access-1");
  const afterLogin = storedValues();
  for (const secret of SECRETS) expect(afterLogin).not.toContain(secret);
  expect(afterLogin).not.toContain(request.state.id); // the login state is gone too

  // A silent renewal uses the refresh token, and the new tokens stay in memory as well.
  const renewed = await manager.signinSilent();
  expect(renewed?.access_token).toBe("access-2");
  expect(grants[1]?.get("grant_type")).toBe("refresh_token");
  expect(grants[1]?.get("refresh_token")).toBe("refresh-1");
  const afterRenewal = storedValues();
  for (const secret of SECRETS) expect(afterRenewal).not.toContain(secret);

  // A reload starts with a new manager: nothing was kept, so the user signs in again.
  expect(await createUserManager(CONFIG).getUser()).toBeNull();
});
