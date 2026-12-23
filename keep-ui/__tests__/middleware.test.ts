/**
 * @jest-environment node
 *
 * Regression tests for the Auth.js fail-open fix (GHSA-8fpg-xm3f-6cx3).
 *
 * On a server configuration error, Auth.js v5 (<= beta.27) used to surface
 * a truthy error object as request.auth instead of failing. The middleware
 * used to gate routes on the mere existence of request.auth, which turned
 * a configuration error into an open door. The middleware must now require
 * request.auth.user, so an error object is treated as unauthenticated and
 * the request is redirected to the signin page.
 */
import { NextRequest } from "next/server";

// The middleware module wires itself at import time:
//   const { auth } = NextAuth(authConfig);
//   export const middleware = auth(handler);
// The mock emulates Auth.js v5 semantics: `auth(handler)` wraps the
// middleware handler and attaches request.auth, while `auth()` (no args)
// resolves the session.
let mockSessionValue: unknown = { state: "unset" };

jest.mock("next-auth", () => ({
  __esModule: true,
  default: jest.fn(() => ({
    auth: jest.fn((handler?: unknown) => {
      if (typeof handler === "function") {
        return async (request: NextRequest) => {
          (request as NextRequest & { auth?: unknown }).auth = mockSessionValue;
          return handler(request);
        };
      }
      return mockSessionValue;
    }),
  })),
}));

jest.mock("@/auth.config", () => ({
  config: {},
}));

import { middleware } from "@/middleware";

// NextRequest from next/server needs the Fetch API globals that a node
// jest environment provides; a structural stub is enough for the handler,
// which only reads nextUrl/url/headers.
const makeRequest = (path: string) =>
  new NextRequest(`http://localhost${path}`);

describe("middleware auth fail-closed", () => {
  it("redirects to signin when request.auth is a truthy error object without a user", async () => {
    // What Auth.js used to produce on a configuration error (the bug):
    // truthy, but no session user inside.
    mockSessionValue = { error: "Configuration" } as unknown;

    const response = await middleware(makeRequest("/settings"));

    expect(response.status).toBe(307);
    expect(response.headers.get("location")).toContain("/signin");
  });

  it("lets an authenticated request through when request.auth.user exists", async () => {
    mockSessionValue = {
      user: { email: "admin@example.com" },
      userRole: "admin",
    } as unknown;

    const response = await middleware(makeRequest("/settings"));

    expect(response.status).toBe(200);
  });

  it("redirects to signin when request.auth is missing entirely", async () => {
    mockSessionValue = null as unknown;

    const response = await middleware(makeRequest("/settings"));

    expect(response.status).toBe(307);
    expect(response.headers.get("location")).toContain("/signin");
  });

  it("preserves the complete original URL in the sign-in callback", async () => {
    mockSessionValue = null as unknown;
    const request = new NextRequest(
      "http://localhost/alerts/feed?preset=foo&view=all",
      {}
    );

    const response = await middleware(
      request,
      {} as Parameters<typeof middleware>[1]
    );
    if (!response) {
      throw new Error("Expected middleware to return a redirect response");
    }
    const location = response.headers.get("location");

    expect(location).not.toBeNull();
    expect(new URL(location as string).searchParams.get("callbackUrl")).toBe(
      "http://localhost/alerts/feed?preset=foo&view=all"
    );
  });
});
