// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Env, onRequest } from "../functions/api/[[path]]";
import routesConfig from "../public/_routes.json" with { type: "json" };

type TestContext = Parameters<typeof onRequest>[0];

function makeContext(request: Request, env: Env): TestContext {
  return {
    request,
    env,
    functionPath: "/api/[[path]]",
    params: {},
    data: {},
    next: () => Promise.resolve(new Response("unused", { status: 404 })),
    waitUntil: () => {},
    passThroughOnException: () => {},
  } as unknown as TestContext;
}

const VALID_ENV: Env = {
  API_UPSTREAM_URL: "https://api.example.com",
  PROXY_SHARED_SECRET: "server-only-proxy-secret",
};

describe("Cloudflare Pages /api/* proxy", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("forwards method, path, query, body, legitimate headers, and injects trusted headers", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      expect(input).toBe("https://api.example.com/api/v1/assets/123/checks?dry_run=1&v=2");
      expect(init?.method).toBe("POST");
      expect(init?.redirect).toBe("manual");

      const sentHeaders = new Headers(init?.headers);
      expect(sentHeaders.get("content-type")).toBe("application/json");
      expect(sentHeaders.get("authorization")).toBe("Bearer test-token");
      expect(sentHeaders.get("cookie")).toBe("session=abc");
      expect(sentHeaders.get("x-custom-keep")).toBe("yes");
      expect(sentHeaders.get("x-proxy-secret")).toBe("server-only-proxy-secret");
      expect(sentHeaders.get("x-client-ip")).toBe("198.51.100.42");

      // Spoofed and hop-by-hop headers must be stripped.
      expect(sentHeaders.get("x-forwarded-for")).toBeNull();
      expect(sentHeaders.get("x-real-ip")).toBeNull();
      expect(sentHeaders.get("forwarded")).toBeNull();
      expect(sentHeaders.get("connection")).toBeNull();
      expect(sentHeaders.get("keep-alive")).toBeNull();
      expect(sentHeaders.get("x-hop-one")).toBeNull();
      expect(sentHeaders.get("x-hop-two")).toBeNull();
      expect(sentHeaders.get("host")).toBeNull();

      const forwardedBody = await new Response(init?.body as BodyInit | null).text();
      expect(forwardedBody).toBe('{"usage":"paid"}');

      return new Response('{"ok":true}', {
        status: 201,
        statusText: "Created",
        headers: { "content-type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/assets/123/checks?dry_run=1&v=2", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        authorization: "Bearer test-token",
        cookie: "session=abc",
        "x-custom-keep": "yes",
        "cf-connecting-ip": "198.51.100.42",
        "x-proxy-secret": "spoofed-secret",
        "x-client-ip": "203.0.113.9",
        "x-forwarded-for": "203.0.113.10",
        "x-real-ip": "203.0.113.11",
        forwarded: "for=203.0.113.12",
        connection: "X-Hop-One, x-hop-two",
        "keep-alive": "timeout=5",
        "x-hop-one": "drop-me",
        "x-hop-two": "drop-me-too",
      },
      body: '{"usage":"paid"}',
    });

    const res = await onRequest(makeContext(req, VALID_ENV));
    expect(res.status).toBe(201);
    expect(res.statusText).toBe("Created");
    expect(await res.text()).toBe('{"ok":true}');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each(["GET", "HEAD"])("does not forward a request body for %s", async (method) => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
      expect(init?.method).toBe(method);
      expect(init?.body).toBeUndefined();
      return new Response(null, { status: 204 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/healthz", { method });
    const res = await onRequest(makeContext(req, VALID_ENV));
    expect(res.status).toBe(204);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("handles trailing-slash upstream URL without double slashes", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response('{"status":"ok"}', { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/healthz?check=1");
    const res = await onRequest(
      makeContext(req, {
        API_UPSTREAM_URL: "https://api.example.com/",
        PROXY_SHARED_SECRET: "server-only-proxy-secret",
      }),
    );
    expect(res.status).toBe(200);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("https://api.example.com/api/v1/healthz?check=1");
  });

  it("preserves 302 Location header without following redirects", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
      expect(init?.redirect).toBe("manual");
      return new Response(null, {
        status: 302,
        statusText: "Found",
        headers: { location: "https://licentra.pages.dev/login" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/auth/redirect");
    const res = await onRequest(makeContext(req, VALID_ENV));
    expect(res.status).toBe(302);
    expect(res.statusText).toBe("Found");
    expect(res.headers.get("location")).toBe("https://licentra.pages.dev/login");
  });

  it("handles 204 No Content response cleanly with null body", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(null, {
        status: 204,
        statusText: "No Content",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/items/1", { method: "DELETE" });
    const res = await onRequest(makeContext(req, VALID_ENV));
    expect(res.status).toBe(204);
    expect(res.body).toBeNull();
  });

  it("omits X-Client-IP when CF-Connecting-IP is absent without falling back", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
      const sentHeaders = new Headers(init?.headers);
      expect(sentHeaders.get("x-client-ip")).toBeNull();
      expect(sentHeaders.get("x-forwarded-for")).toBeNull();
      expect(sentHeaders.get("x-real-ip")).toBeNull();
      expect(sentHeaders.get("forwarded")).toBeNull();
      return new Response('{"status":"ok"}', { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/healthz", {
      headers: {
        "x-client-ip": "203.0.113.1",
        "x-forwarded-for": "203.0.113.2",
        "x-real-ip": "203.0.113.3",
        forwarded: "for=203.0.113.4",
      },
    });
    const res = await onRequest(makeContext(req, VALID_ENV));
    expect(res.status).toBe(200);
  });

  it("preserves multiple Set-Cookie headers individually and strips upstream secrets/hop headers", async () => {
    const upstreamHeaders = new Headers({
      "content-type": "application/json",
      connection: "x-upstream-hop",
      "x-upstream-hop": "should-be-dropped",
      "x-proxy-secret": "should-never-leak",
      "x-visible": "keep-me",
    });
    upstreamHeaders.append("set-cookie", "session=s1; Path=/; HttpOnly; SameSite=Lax");
    upstreamHeaders.append("set-cookie", "csrf=c1; Path=/; SameSite=Lax");

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response('{"authenticated":true}', {
        status: 200,
        statusText: "OK",
        headers: upstreamHeaders,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/auth/me");
    const res = await onRequest(makeContext(req, VALID_ENV));

    expect(res.status).toBe(200);
    expect(res.headers.get("x-visible")).toBe("keep-me");
    expect(res.headers.get("x-proxy-secret")).toBeNull();
    expect(res.headers.get("x-upstream-hop")).toBeNull();
    expect(res.headers.get("connection")).toBeNull();
    expect(res.headers.getSetCookie()).toEqual([
      "session=s1; Path=/; HttpOnly; SameSite=Lax",
      "csrf=c1; Path=/; SameSite=Lax",
    ]);
  });

  it("fails visibly if runtime lacks Headers.prototype.getSetCookie()", async () => {
    const fakeResponse = {
      status: 200,
      statusText: "OK",
      body: null,
      headers: {
        forEach: () => {},
        get: () => null,
      },
    } as unknown as Response;
    vi.stubGlobal("fetch", vi.fn<typeof fetch>().mockResolvedValue(fakeResponse));

    const req = new Request("https://licentra.pages.dev/api/v1/auth/me");
    await expect(onRequest(makeContext(req, VALID_ENV))).rejects.toThrow(TypeError);
  });

  it.each([
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://[::1]:8000",
  ])("allows http:// for localhost testing origin %s", async (origin) => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response('{"status":"ok"}', { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("http://localhost:5173/api/v1/healthz");
    const res = await onRequest(
      makeContext(req, {
        API_UPSTREAM_URL: origin,
        PROXY_SHARED_SECRET: "local-secret",
      }),
    );
    expect(res.status).toBe(200);
    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${origin}/api/v1/healthz`);
  });

  it.each([
    {},
    { API_UPSTREAM_URL: "   ", PROXY_SHARED_SECRET: "secret" },
    { API_UPSTREAM_URL: "https://api.example.com", PROXY_SHARED_SECRET: "   " },
    { API_UPSTREAM_URL: "https://api.example.com" },
    { PROXY_SHARED_SECRET: "secret" },
    { API_UPSTREAM_URL: "http://api.example.com", PROXY_SHARED_SECRET: "secret" },
    { API_UPSTREAM_URL: "https://user:pass@api.example.com", PROXY_SHARED_SECRET: "secret" },
    { API_UPSTREAM_URL: "https://api.example.com/subpath", PROXY_SHARED_SECRET: "secret" },
    { API_UPSTREAM_URL: "not-a-url", PROXY_SHARED_SECRET: "secret" },
  ])("returns generic 500 for invalid or missing config: %j", async (env) => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/healthz");
    const res = await onRequest(makeContext(req, env));
    const text = await res.text();

    expect(res.status).toBe(500);
    expect(JSON.parse(text)).toEqual({ error: "proxy_misconfigured" });
    expect(text).not.toContain("secret");
    expect(text).not.toContain("pass");
    expect(text).not.toContain("example.com");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects non-/api/ request pathnames with generic 400", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/not-api/secret");
    const res = await onRequest(makeContext(req, VALID_ENV));
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({ error: "invalid_request" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("returns generic 502 when upstream fetch fails without leaking details", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockRejectedValue(new Error("connect ECONNREFUSED secret"));
    vi.stubGlobal("fetch", fetchMock);

    const req = new Request("https://licentra.pages.dev/api/v1/readyz");
    const res = await onRequest(makeContext(req, VALID_ENV));
    const text = await res.text();

    expect(res.status).toBe(502);
    expect(JSON.parse(text)).toEqual({ error: "upstream_unavailable" });
    expect(text).not.toContain("server-only-proxy-secret");
    expect(text).not.toContain("api.example.com");
    expect(text).not.toContain("ECONNREFUSED");
  });

  it("restricts _routes.json strictly to /api/* routes", () => {
    expect(routesConfig).toEqual({
      version: 1,
      include: ["/api/*"],
      exclude: [],
    });
  });
});
