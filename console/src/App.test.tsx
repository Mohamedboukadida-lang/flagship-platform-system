import { QueryClient } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, test } from "vitest";

import { ApiError } from "./api/client";
import type { Me, TenantMembership } from "./api/types";
import { AppProviders } from "./App";
import type { Config } from "./config";
import { newQueryClient } from "./queryClient";
import { AppRoutes } from "./routes";
import { fakeManager, user } from "./test/fakeAuth";
import { server } from "./test/server";

const BASE = "http://localhost:3000/api";
const CONFIG: Config = {
  apiBaseUrl: BASE,
  oidcAuthority: "http://keycloak.test/auth/realms/lotse",
  oidcClientId: "lotse-console",
  redirectUri: "http://localhost:3000/",
};
const MEMBER = ["chat:use", "runs:create", "documents:read", "documents:write"];
const ACME: TenantMembership = { id: "t-a", slug: "tenant-a", name: "Acme", role: "admin" };
const GLOBEX: TenantMembership = { id: "t-b", slug: "tenant-b", name: "Globex", role: "member" };

function me(tenant: TenantMembership, permissions = MEMBER): Me {
  return {
    user: { id: "u-1", email: "alice@example.test", display_name: "Alice" },
    tenant: { id: tenant.id, slug: tenant.slug, name: tenant.name },
    role: tenant.role,
    permissions,
    tenants: [tenant],
  };
}

/** The API: the given memberships; records the headers of every request. */
function apiWith(tenants: TenantMembership[], permissions = MEMBER) {
  const requests: { path: string; tenant: string | null; auth: string | null }[] = [];
  const record = (request: Request) => {
    requests.push({
      path: new URL(request.url).pathname,
      tenant: request.headers.get("X-Tenant"),
      auth: request.headers.get("Authorization"),
    });
  };
  server.use(
    http.get(`${BASE}/v1/tenants`, ({ request }) => {
      record(request);
      return HttpResponse.json({ items: tenants });
    }),
    http.get(`${BASE}/v1/me`, ({ request }) => {
      record(request);
      const tenant = tenants.find((t) => t.slug === request.headers.get("X-Tenant"));
      return tenant
        ? HttpResponse.json(me(tenant, permissions))
        : HttpResponse.json({ status: 403, detail: "Not allowed" }, { status: 403 });
    }),
    // The chat page lists the user's chats.
    http.get(`${BASE}/v1/chat/threads`, () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  return requests;
}

function renderApp(path: string, fake = fakeManager(user("token-1"))) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <AppProviders manager={fake.manager} config={CONFIG} queryClient={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </AppProviders>,
  );
  return fake;
}

beforeEach(() => {
  window.localStorage.clear();
});

describe("signing in", () => {
  test("a signed-out user sees the sign-in page, and the button goes to Keycloak", async () => {
    const fake = renderApp("/", fakeManager());
    await userEvent.click(await screen.findByRole("button", { name: "Sign in" }));
    expect(fake.manager.signinRedirect).toHaveBeenCalledTimes(1);
  });
});

describe("choosing a tenant", () => {
  test("a user with one tenant gets it without asking; every request names it", async () => {
    const requests = apiWith([ACME]);
    renderApp("/");
    expect(await screen.findByRole("heading", { name: "Chat" })).toBeInTheDocument();
    expect(screen.getByText("Acme")).toBeInTheDocument();
    expect(requests).toEqual([
      { path: "/api/v1/tenants", tenant: null, auth: "Bearer token-1" },
      { path: "/api/v1/me", tenant: "tenant-a", auth: "Bearer token-1" },
    ]);
  });

  test("a user with two tenants picks one, and the API hears the one picked", async () => {
    const requests = apiWith([ACME, GLOBEX]);
    renderApp("/documents");
    expect(await screen.findByRole("heading", { name: "Choose a tenant" })).toBeInTheDocument();
    expect(requests.filter((r) => r.path === "/api/v1/me")).toEqual([]);

    await userEvent.click(screen.getByRole("button", { name: /Globex/ }));
    expect(await screen.findByRole("heading", { name: "Documents" })).toBeInTheDocument();
    expect(requests.at(-1)).toMatchObject({ path: "/api/v1/me", tenant: "tenant-b" });
    expect(window.localStorage.getItem("lotse.tenant")).toBe("tenant-b");

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Tenant" }), "tenant-a");
    await waitFor(() => {
      expect(requests.at(-1)).toMatchObject({ path: "/api/v1/me", tenant: "tenant-a" });
    });
    expect(screen.getByRole("combobox", { name: "Tenant" })).toHaveValue("tenant-a");
  });

  test("the remembered tenant is opened directly", async () => {
    window.localStorage.setItem("lotse.tenant", "tenant-b");
    const requests = apiWith([ACME, GLOBEX]);
    renderApp("/chat");
    expect(await screen.findByRole("heading", { name: "Chat" })).toBeInTheDocument();
    expect(requests.filter((r) => r.path === "/api/v1/me").map((r) => r.tenant)).toEqual([
      "tenant-b",
    ]);
  });

  test("a remembered tenant the user has left is not used", async () => {
    window.localStorage.setItem("lotse.tenant", "tenant-gone");
    const requests = apiWith([ACME, GLOBEX]);
    renderApp("/chat");
    expect(await screen.findByRole("heading", { name: "Choose a tenant" })).toBeInTheDocument();
    expect(requests.some((r) => r.tenant === "tenant-gone")).toBe(false);
  });

  test("a user with no tenant is told so", async () => {
    apiWith([]);
    renderApp("/");
    expect(await screen.findByRole("heading", { name: "No tenant yet" })).toBeInTheDocument();
  });

  test("tenants that fail to load can be loaded again", async () => {
    let calls = 0;
    apiWith([ACME]);
    server.use(
      http.get(`${BASE}/v1/tenants`, () =>
        ++calls === 1
          ? HttpResponse.json({ status: 503, detail: "Unavailable" }, { status: 503 })
          : HttpResponse.json({ items: [ACME] }),
      ),
    );
    renderApp("/");
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Chat" })).toBeInTheDocument();
  });
});

describe("permissions and routes", () => {
  test("links and pages the user may not use are hidden", async () => {
    apiWith([ACME], ["chat:use"]);
    renderApp("/documents");
    expect(await screen.findByText(/You do not have access/)).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(nav).toHaveTextContent("Chat");
    expect(nav).not.toHaveTextContent("Documents");
  });

  test("an unknown address says so", async () => {
    apiWith([ACME]);
    renderApp("/nowhere");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });
});

describe("an expired session", () => {
  test("a 401 renews the token once; when the API still refuses, the user signs in again", async () => {
    const requests = apiWith([ACME]);
    server.use(http.get(`${BASE}/v1/me`, ({ request }) => {
      requests.push({ path: "/api/v1/me", tenant: request.headers.get("X-Tenant"), auth: request.headers.get("Authorization") });
      return new HttpResponse(null, { status: 401 });
    }));
    const fake = fakeManager(user("token-1"));
    fake.manager.signinSilent.mockResolvedValue(user("token-2"));
    renderApp("/", fake);
    expect(await screen.findByRole("alert")).toHaveTextContent("Acme could not be opened.");
    expect(fake.manager.signinSilent).toHaveBeenCalledTimes(1);
    expect(fake.manager.signinRedirect).toHaveBeenCalledTimes(1);
    expect(requests.filter((r) => r.path === "/api/v1/me").map((r) => r.auth)).toEqual([
      "Bearer token-1",
      "Bearer token-2",
    ]);
  });
});

describe("the query client", () => {
  test("retries what may recover, and not what will not", () => {
    const retry = newQueryClient().getDefaultOptions().queries?.retry;
    if (typeof retry !== "function") throw new Error("retry is not a function");
    expect(retry(0, new ApiError(503, null))).toBe(true);
    expect(retry(0, new TypeError("fetch failed"))).toBe(true);
    expect(retry(2, new ApiError(503, null))).toBe(false);
    expect(retry(0, new ApiError(404, null))).toBe(false);
    expect(retry(0, new ApiError(401, null))).toBe(false);
  });
});
