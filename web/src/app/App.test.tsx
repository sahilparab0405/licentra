import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";

describe("App", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders the Licentra header, wake notice integration, and sign-in form", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      if (input === "/api/v1/healthz") {
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (input === "/api/v1/auth/me") {
        return new Response(JSON.stringify({ code: "unauthenticated" }), {
          status: 401,
          headers: { "content-type": "application/problem+json" },
        });
      }
      throw new Error(`Unexpected fetch URL: ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    expect(screen.getByRole("heading", { name: "Licentra" })).toBeInTheDocument();
    expect(screen.getByText("Creator usage-rights management platform.")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith("/api/v1/healthz", expect.anything());
      expect(fetchMock).toHaveBeenCalledWith("/api/v1/auth/me", expect.anything());
    });
  });

  it("triggers one-shot server readiness retry when /me initially hits a cold-start 503", async () => {
    let meCalls = 0;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      if (input === "/api/v1/healthz") {
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (input === "/api/v1/auth/me") {
        meCalls += 1;
        if (meCalls === 1) {
          return new Response("<html>Application loading</html>", {
            status: 503,
            headers: { "content-type": "text/html" },
          });
        }
        return new Response(JSON.stringify({ code: "unauthenticated" }), {
          status: 401,
          headers: { "content-type": "application/problem+json" },
        });
      }
      throw new Error(`Unexpected fetch URL: ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(meCalls).toBe(2);
  });
});
