// The one way the console calls the API (spec section 15). Types come from schema.d.ts.
import createClient from "openapi-fetch";

import type { paths } from "./schema";

/** application/problem+json, as `core/errors.py` writes it. */
export interface Problem {
  type: string;
  title: string;
  status: number;
  detail: string;
  code: string;
  trace_id: string | null;
}

export class ApiError extends Error {
  readonly status: number;
  readonly problem: Problem | null;

  constructor(status: number, problem: Problem | null) {
    super(problem?.detail ?? `The API answered ${String(status)}`);
    this.name = "ApiError";
    this.status = status;
    this.problem = problem;
  }
}

/** What the client needs from the signed-in session; read on every request. */
export interface Session {
  token: () => string | undefined;
  tenant: () => string | undefined;
  /** Renews the access token; false when the session cannot be renewed. */
  refresh: () => Promise<boolean>;
  /** Sends the browser to the login page. */
  signIn: () => void;
}

export type Api = ReturnType<typeof createApi>;

export function createApi(baseUrl: string, session: Session) {
  // Requests that fail together wait for one refresh: a refresh token is good for one use.
  let refreshing: Promise<boolean> | null = null;
  const refreshOnce = () => {
    refreshing ??= session.refresh().finally(() => {
      refreshing = null;
    });
    return refreshing;
  };

  const send = (request: Request) => {
    const headers = new Headers(request.headers);
    const token = session.token();
    if (token) headers.set("Authorization", `Bearer ${token}`);
    const tenant = session.tenant();
    if (tenant) headers.set("X-Tenant", tenant);
    return globalThis.fetch(new Request(request, { headers }));
  };

  // A 401 gets one refresh and one retry; if that fails too, the user logs in again.
  const authorised = async (request: Request): Promise<Response> => {
    const retry = request.clone();
    const first = await send(request);
    if (first.status !== 401) return first;
    if (await refreshOnce()) {
      const second = await send(retry);
      if (second.status !== 401) return second;
    }
    session.signIn();
    return first;
  };

  return createClient<paths>({ baseUrl, fetch: authorised });
}

function isProblem(value: unknown): value is Problem {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as Partial<Problem>).status === "number" &&
    typeof (value as Partial<Problem>).detail === "string"
  );
}

/** The response body, or an ApiError for any status that is not a success. */
export async function call<T>(
  pending: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await pending;
  if (!response.ok) throw new ApiError(response.status, isProblem(error) ? error : null);
  return data as T;
}
