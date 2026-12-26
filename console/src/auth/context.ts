import { createContext, useContext } from "react";

export interface Profile {
  name: string;
  email: string | undefined;
}

export type AuthStatus = "loading" | "signedOut" | "signedIn";

export interface Auth {
  status: AuthStatus;
  profile: Profile | null;
  /** Set when the last login attempt failed; shown on the sign-in page. */
  error: string | null;
  /** The current access token. A function: the API client reads it on every request. */
  accessToken: () => string | undefined;
  signIn: () => void;
  signOut: () => void;
  /** Renews the access token; false when the session is gone. */
  refresh: () => Promise<boolean>;
}

export const AuthContext = createContext<Auth | null>(null);

export function useAuth(): Auth {
  const auth = useContext(AuthContext);
  if (!auth) throw new Error("useAuth outside AuthProvider");
  return auth;
}
