import { User } from "oidc-client-ts";
import { vi } from "vitest";

import type { AuthManager } from "../auth/AuthProvider";

export function user(token: string, extra: { name?: string; state?: string; expiresIn?: number } = {}) {
  return new User({
    access_token: token,
    token_type: "Bearer",
    profile: {
      sub: "sub-alice",
      iss: "http://keycloak.test",
      aud: "lotse-console",
      exp: 0,
      iat: 0,
      name: extra.name ?? "Alice",
      email: "alice@example.test",
    },
    expires_at: Math.floor(Date.now() / 1000) + (extra.expiresIn ?? 300),
    userState: extra.state,
  });
}

/** A UserManager stand-in: no network, no redirects; the events can be fired by hand. */
export function fakeManager(initial: User | null = null) {
  const loaded: ((u: User) => void)[] = [];
  const unloaded: (() => void)[] = [];
  const manager = {
    getUser: vi.fn(() => Promise.resolve(initial)),
    signinRedirect: vi.fn(() => Promise.resolve()),
    signinCallback: vi.fn((): Promise<User | undefined> => Promise.resolve(undefined)),
    signinSilent: vi.fn((): Promise<User | null> => Promise.resolve(null)),
    signoutRedirect: vi.fn(() => Promise.resolve()),
    events: {
      addUserLoaded: (cb: (u: User) => void) => {
        loaded.push(cb);
        return () => loaded.splice(loaded.indexOf(cb), 1);
      },
      addUserUnloaded: (cb: () => void) => {
        unloaded.push(cb);
        return () => unloaded.splice(unloaded.indexOf(cb), 1);
      },
    },
  };
  return {
    manager: manager as typeof manager & AuthManager,
    fireLoaded: (u: User) => {
      for (const cb of loaded) cb(u);
    },
    fireUnloaded: () => {
      for (const cb of unloaded) cb();
    },
  };
}
