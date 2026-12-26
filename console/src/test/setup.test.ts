import { http, HttpResponse } from "msw";
import { expect, test } from "vitest";

import { server } from "./server";

const URL = "http://api.test/v1/tenants";

// Both MSW's refusal and a failed DNS lookup reject with "fetch failed": tell them apart.
async function refusal(): Promise<string> {
  try {
    await fetch(URL);
  } catch (error) {
    return String((error as { cause?: unknown }).cause);
  }
  return "the request was answered";
}

test("a request no handler answers fails instead of reaching the network", async () => {
  expect(await refusal()).toContain("[MSW]");
});

test("a handler a test adds answers, and is gone in the next test", async () => {
  server.use(http.get(URL, () => HttpResponse.json({ items: [] })));
  const response = await fetch(URL);
  expect(await response.json()).toEqual({ items: [] });
});

test("handlers from an earlier test are reset", async () => {
  expect(await refusal()).toContain("[MSW]");
});
