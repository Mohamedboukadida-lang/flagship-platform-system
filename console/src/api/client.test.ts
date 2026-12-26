import { http, HttpResponse } from "msw";
import { describe, expect, test, vi } from "vitest";

import { server } from "../test/server";
import { ApiError, call, createApi, type Session } from "./client";

const BASE = "http://console.test/api";

function session(overrides: Partial<Session> = {}) {
  let token = "token-1";
  const s = {
    token: vi.fn(() => token),
    tenant: vi.fn((): string | undefined => "tenant-a"),
    refresh: vi.fn(() => {
      token = "token-2";
      return Promise.resolve(true);
    }),
    signIn: vi.fn(),
    ...overrides,
  };
  return s;
}

const TENANTS = { items: [{ id: "0190", slug: "tenant-a", name: "Tenant A", role: "member" }] };

/** Answers /v1/tenants with the given statuses in turn, recording each request's headers. */
function tenantsAnswering(...statuses: number[]) {
  const seen: Headers[] = [];
  server.use(
    http.get(`${BASE}/v1/tenants`, ({ request }) => {
      seen.push(request.headers);
      const status = statuses[seen.length - 1] ?? 200;
      if (status === 200) return HttpResponse.json(TENANTS);
      return HttpResponse.json(
        { type: "about:blank", title: "Authentication required", status, detail: "Authentication required", code: "unauthorized", trace_id: null },
        { status, headers: { "Content-Type": "application/problem+json" } },
      );
    }),
  );
  return seen;
}

describe("the API client", () => {
  test("sends the session's token and the chosen tenant", async () => {
    const seen = tenantsAnswering(200);
    const api = createApi(BASE, session());
    expect(await call(api.GET("/v1/tenants"))).toEqual(TENANTS);
    expect(seen[0]?.get("Authorization")).toBe("Bearer token-1");
    expect(seen[0]?.get("X-Tenant")).toBe("tenant-a");
  });

  test("sends no tenant header before a tenant is chosen", async () => {
    const seen = tenantsAnswering(200);
    await call(createApi(BASE, session({ tenant: () => undefined })).GET("/v1/tenants"));
    expect(seen[0]?.has("X-Tenant")).toBe(false);
  });

  test("a 401 refreshes once and retries with the new token", async () => {
    const seen = tenantsAnswering(401, 200);
    const s = session();
    expect(await call(createApi(BASE, s).GET("/v1/tenants"))).toEqual(TENANTS);
    expect(s.refresh).toHaveBeenCalledTimes(1);
    expect(seen.map((h) => h.get("Authorization"))).toEqual(["Bearer token-1", "Bearer token-2"]);
    expect(s.signIn).not.toHaveBeenCalled();
  });

  test("a second 401 sends the user to login", async () => {
    const seen = tenantsAnswering(401, 401);
    const s = session();
    const error = await call(createApi(BASE, s).GET("/v1/tenants")).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(401);
    expect(s.refresh).toHaveBeenCalledTimes(1);
    expect(s.signIn).toHaveBeenCalledTimes(1);
    expect(seen).toHaveLength(2);
  });

  test("a refresh that fails sends the user to login without a retry", async () => {
    const seen = tenantsAnswering(401, 200);
    const s = session({ refresh: vi.fn(() => Promise.resolve(false)) });
    await expect(call(createApi(BASE, s).GET("/v1/tenants"))).rejects.toBeInstanceOf(ApiError);
    expect(s.signIn).toHaveBeenCalledTimes(1);
    expect(seen).toHaveLength(1);
  });

  test("requests that fail together share one refresh", async () => {
    let unauthorised = 0;
    server.use(
      http.get(`${BASE}/v1/tenants`, ({ request }) => {
        if (request.headers.get("Authorization") === "Bearer token-2") return HttpResponse.json(TENANTS);
        unauthorised += 1;
        return new HttpResponse(null, { status: 401 });
      }),
    );
    let token = "token-1";
    let release: () => void = () => undefined;
    const refresh = vi.fn(
      () =>
        new Promise<boolean>((resolve) => {
          release = () => {
            token = "token-2";
            resolve(true);
          };
        }),
    );
    const api = createApi(BASE, { ...session(), token: () => token, refresh });
    const both = Promise.all([call(api.GET("/v1/tenants")), call(api.GET("/v1/tenants"))]);
    await vi.waitFor(() => {
      expect(unauthorised).toBe(2);
    });
    release();
    expect(await both).toEqual([TENANTS, TENANTS]);
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  test("a retried request keeps its body", async () => {
    const bodies: unknown[] = [];
    server.use(
      http.post(`${BASE}/v1/collections`, async ({ request }) => {
        bodies.push(await request.json());
        return bodies.length === 1
          ? new HttpResponse(null, { status: 401 })
          : HttpResponse.json({ id: "c1", name: "Handbook", visibility: "tenant", created_at: "2026-12-26T00:00:00Z" }, { status: 201 });
      }),
    );
    await call(createApi(BASE, session()).POST("/v1/collections", { body: { name: "Handbook" } }));
    expect(bodies).toEqual([{ name: "Handbook" }, { name: "Handbook" }]);
  });

  test("an error carries the API's problem details", async () => {
    server.use(
      http.get(`${BASE}/v1/me`, () =>
        HttpResponse.json(
          { type: "https://lotse.example/errors/forbidden", title: "Not allowed", status: 403, detail: "Not allowed", code: "forbidden", trace_id: "abc" },
          { status: 403, headers: { "Content-Type": "application/problem+json" } },
        ),
      ),
    );
    const error = (await call(createApi(BASE, session()).GET("/v1/me")).catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(403);
    expect(error.problem?.code).toBe("forbidden");
    expect(error.message).toBe("Not allowed");
  });

  test("an error without problem details still has its status", async () => {
    server.use(http.get(`${BASE}/v1/me`, () => new HttpResponse("upstream timeout", { status: 504 })));
    const error = (await call(createApi(BASE, session()).GET("/v1/me")).catch((e: unknown) => e)) as ApiError;
    expect(error.status).toBe(504);
    expect(error.problem).toBeNull();
  });
});
