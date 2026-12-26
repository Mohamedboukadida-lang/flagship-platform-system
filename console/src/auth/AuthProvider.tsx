import type { User, UserManager } from "oidc-client-ts";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { type Auth, AuthContext, type AuthStatus, type Profile } from "./context";

/** The part of oidc-client-ts's UserManager the provider uses, so tests can pass a fake. */
export type AuthManager = Pick<
  UserManager,
  "getUser" | "signinRedirect" | "signinCallback" | "signinSilent" | "signoutRedirect"
> & { events: Pick<UserManager["events"], "addUserLoaded" | "addUserUnloaded"> };

function isCallback(url: URL): boolean {
  const params = url.searchParams;
  return (params.has("code") || params.has("error")) && params.has("state");
}

function profileOf(user: User): Profile {
  const claims = user.profile;
  return {
    name: claims.name ?? claims.preferred_username ?? claims.email ?? claims.sub,
    email: claims.email,
  };
}

/** The path to come back to after login, kept in the login request's state; this site only. */
function returnTo(user: User | undefined): string {
  if (typeof user?.state !== "string") return "/";
  const target = new URL(user.state, window.location.origin);
  return target.origin === window.location.origin ? target.pathname + target.search : "/";
}

export function AuthProvider({ manager, children }: { manager: AuthManager; children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<User | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Read by the API client on each request, so a renewed token is used at once.
  const current = useRef<User | null>(null);
  const started = useRef(false);

  const accept = useCallback((next: User | null) => {
    current.current = next;
    setUser(next);
    setStatus(next ? "signedIn" : "signedOut");
  }, []);

  useEffect(() => {
    // StrictMode runs effects twice; a login code can be redeemed only once.
    if (started.current) return;
    started.current = true;
    const url = new URL(window.location.href);
    if (isCallback(url)) {
      manager.signinCallback().then(
        (signedIn) => {
          window.history.replaceState(null, "", returnTo(signedIn));
          accept(signedIn ?? null);
        },
        () => {
          window.history.replaceState(null, "", url.pathname);
          setError("Login failed. Please try again.");
          accept(null);
        },
      );
    } else {
      manager.getUser().then(
        (loaded) => {
          accept(loaded && !loaded.expired ? loaded : null);
        },
        () => {
          accept(null);
        },
      );
    }
  }, [manager, accept]);

  useEffect(() => {
    const removeLoaded = manager.events.addUserLoaded(accept);
    const removeUnloaded = manager.events.addUserUnloaded(() => {
      accept(null);
    });
    return () => {
      removeLoaded();
      removeUnloaded();
    };
  }, [manager, accept]);

  const signIn = useCallback(() => {
    const here = window.location.pathname + window.location.search;
    manager.signinRedirect({ state: here }).catch(() => {
      setError("The login page could not be reached. Please try again.");
    });
  }, [manager]);

  const signOut = useCallback(() => {
    manager.signoutRedirect().catch(() => {
      accept(null);
    });
  }, [manager, accept]);

  const refresh = useCallback(async () => {
    try {
      const renewed = await manager.signinSilent();
      accept(renewed);
      return renewed !== null;
    } catch {
      return false; // the caller sends the user to login
    }
  }, [manager, accept]);

  const accessToken = useCallback(() => current.current?.access_token, []);

  const value = useMemo<Auth>(
    () => ({
      status,
      profile: user ? profileOf(user) : null,
      error,
      accessToken,
      signIn,
      signOut,
      refresh,
    }),
    [status, user, error, accessToken, signIn, signOut, refresh],
  );
  return <AuthContext value={value}>{children}</AuthContext>;
}
