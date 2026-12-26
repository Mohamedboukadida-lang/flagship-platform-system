import { act, render, screen } from "@testing-library/react";
import { StrictMode, useEffect } from "react";
import { afterEach, describe, expect, test } from "vitest";

import { fakeManager, user } from "../test/fakeAuth";
import { AuthProvider } from "./AuthProvider";
import { type Auth, useAuth } from "./context";

let auth: Auth | undefined;

function Probe() {
  const current = useAuth();
  useEffect(() => {
    auth = current;
  });
  return (
    <p>
      {current.status}|{current.profile?.name ?? "-"}|{current.error ?? "-"}
    </p>
  );
}

function renderWith(manager: ReturnType<typeof fakeManager>["manager"]) {
  return render(
    <StrictMode>
      <AuthProvider manager={manager}>
        <Probe />
      </AuthProvider>
    </StrictMode>,
  );
}

afterEach(() => {
  window.history.replaceState(null, "", "/");
  auth = undefined;
});

describe("AuthProvider", () => {
  test("without a session it is signed out, and signing in remembers where the user was", async () => {
    window.history.replaceState(null, "", "/documents?collection=c1");
    const { manager } = fakeManager();
    renderWith(manager);
    expect(await screen.findByText("signedOut|-|-")).toBeInTheDocument();
    act(() => {
      auth?.signIn();
    });
    expect(manager.signinRedirect).toHaveBeenCalledWith({ state: "/documents?collection=c1" });
  });

  test("the login callback is redeemed once, and the browser returns to where it was", async () => {
    window.history.replaceState(null, "", "/?code=abc&state=xyz");
    const { manager } = fakeManager();
    manager.signinCallback.mockResolvedValue(user("token-1", { state: "/documents" }));
    renderWith(manager);
    expect(await screen.findByText("signedIn|Alice|-")).toBeInTheDocument();
    expect(manager.signinCallback).toHaveBeenCalledTimes(1); // even under StrictMode
    expect(window.location.pathname + window.location.search).toBe("/documents");
    expect(auth?.accessToken()).toBe("token-1");
  });

  test.each(["https://elsewhere.test/", "//elsewhere.test/x", "/\\elsewhere.test/x"])(
    "a return path that is not on this site (%s) is ignored",
    async (state) => {
      window.history.replaceState(null, "", "/?code=abc&state=xyz");
      const { manager } = fakeManager();
      manager.signinCallback.mockResolvedValue(user("token-1", { state }));
      renderWith(manager);
      await screen.findByText("signedIn|Alice|-");
      expect(window.location.href).toBe("http://localhost:3000/");
    },
  );

  test("a failed callback signs out with a message and drops the code from the URL", async () => {
    window.history.replaceState(null, "", "/?error=access_denied&state=xyz");
    const { manager } = fakeManager();
    manager.signinCallback.mockRejectedValue(new Error("access_denied"));
    renderWith(manager);
    expect(await screen.findByText("signedOut|-|Login failed. Please try again.")).toBeInTheDocument();
    expect(window.location.search).toBe("");
  });

  test("an expired session counts as signed out", async () => {
    const { manager } = fakeManager(user("old", { expiresIn: -10 }));
    renderWith(manager);
    expect(await screen.findByText("signedOut|-|-")).toBeInTheDocument();
  });

  test("refresh renews the token, and says so when it cannot", async () => {
    const { manager } = fakeManager(user("token-1"));
    renderWith(manager);
    await screen.findByText("signedIn|Alice|-");

    manager.signinSilent.mockResolvedValue(user("token-2"));
    let renewed = false;
    await act(async () => {
      renewed = (await auth?.refresh()) ?? false;
    });
    expect(renewed).toBe(true);
    expect(auth?.accessToken()).toBe("token-2");

    manager.signinSilent.mockRejectedValue(new Error("invalid_grant"));
    await act(async () => {
      renewed = (await auth?.refresh()) ?? true;
    });
    expect(renewed).toBe(false);
  });

  test("a renewal in the background is used at once; a removed user signs out", async () => {
    const fake = fakeManager(user("token-1"));
    renderWith(fake.manager);
    await screen.findByText("signedIn|Alice|-");
    act(() => {
      fake.fireLoaded(user("token-3", { name: "Alice B" }));
    });
    expect(auth?.accessToken()).toBe("token-3");
    expect(screen.getByText("signedIn|Alice B|-")).toBeInTheDocument();
    act(() => {
      fake.fireUnloaded();
    });
    expect(screen.getByText("signedOut|-|-")).toBeInTheDocument();
    expect(auth?.accessToken()).toBeUndefined();
  });

  test("signing out goes through Keycloak", async () => {
    const { manager } = fakeManager(user("token-1"));
    renderWith(manager);
    await screen.findByText("signedIn|Alice|-");
    act(() => {
      auth?.signOut();
    });
    expect(manager.signoutRedirect).toHaveBeenCalledTimes(1);
  });
});
