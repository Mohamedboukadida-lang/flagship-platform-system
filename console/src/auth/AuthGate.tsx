import type { ReactNode } from "react";

import { Loading } from "../components/states";
import { useAuth } from "./context";

/** Renders the app only for a signed-in user; otherwise the sign-in page. */
export function AuthGate({ children }: { children: ReactNode }) {
  const { status, error, signIn } = useAuth();
  if (status === "loading") return <Loading label="Signing in…" />;
  if (status === "signedOut")
    return (
      <main>
        <h1>Lotse</h1>
        {error && <p role="alert">{error}</p>}
        <button type="button" onClick={signIn}>
          Sign in
        </button>
      </main>
    );
  return children;
}
