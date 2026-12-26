import type { AnyHandler } from "msw";

// API mocks shared by the component tests. A test adds its own with server.use(...).
export const handlers: AnyHandler[] = [];
