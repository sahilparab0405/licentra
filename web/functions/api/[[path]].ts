import type { PagesFunction } from "@cloudflare/workers-types";

export interface Env {
  API_UPSTREAM_URL?: string;
  PROXY_SHARED_SECRET?: string;
}

const STATIC_HOP_BY_HOP_HEADERS = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "host",
  "content-length",
]);

const STRIPPED_REQUEST_HEADERS = new Set([
  "x-proxy-secret",
  "x-client-ip",
  "x-forwarded-for",
  "x-real-ip",
  "forwarded",
]);

const LOCAL_HTTP_HOSTS = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);
const NULL_BODY_STATUSES = new Set([204, 205, 304]);

function jsonError(status: number, error: string): Response {
  return new Response(JSON.stringify({ error }), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function parseApiUpstreamUrl(rawUrl: string): URL | null {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return null;
  }

  if (parsed.username || parsed.password) {
    return null;
  }
  if ((parsed.pathname && parsed.pathname !== "/") || parsed.search || parsed.hash) {
    return null;
  }

  if (parsed.protocol === "https:") {
    return parsed;
  }
  if (parsed.protocol === "http:" && LOCAL_HTTP_HOSTS.has(parsed.hostname.toLowerCase())) {
    return parsed;
  }
  return null;
}

function collectDynamicHopByHopHeaders(headers: Headers): Set<string> {
  const dynamic = new Set<string>();
  const connection = headers.get("connection");
  if (!connection) {
    return dynamic;
  }
  for (const token of connection.split(",")) {
    const normalized = token.trim().toLowerCase();
    if (normalized) {
      dynamic.add(normalized);
    }
  }
  return dynamic;
}

function buildUpstreamRequestHeaders(incoming: Headers, proxySecret: string): Headers {
  const dynamicHopByHop = collectDynamicHopByHopHeaders(incoming);
  const outgoing = new Headers();

  incoming.forEach((value, name) => {
    const lower = name.toLowerCase();
    if (
      STATIC_HOP_BY_HOP_HEADERS.has(lower) ||
      dynamicHopByHop.has(lower) ||
      STRIPPED_REQUEST_HEADERS.has(lower)
    ) {
      return;
    }
    outgoing.append(name, value);
  });

  outgoing.set("x-proxy-secret", proxySecret);

  const cfClientIp = incoming.get("cf-connecting-ip")?.trim();
  if (cfClientIp) {
    outgoing.set("x-client-ip", cfClientIp);
  }

  return outgoing;
}

function buildClientResponseHeaders(upstream: Headers): Headers {
  if (typeof upstream.getSetCookie !== "function") {
    throw new TypeError("Headers.prototype.getSetCookie() is required to preserve Set-Cookie headers.");
  }

  const dynamicHopByHop = collectDynamicHopByHopHeaders(upstream);
  const outgoing = new Headers();

  upstream.forEach((value, name) => {
    const lower = name.toLowerCase();
    if (
      lower === "set-cookie" ||
      lower === "x-proxy-secret" ||
      STATIC_HOP_BY_HOP_HEADERS.has(lower) ||
      dynamicHopByHop.has(lower)
    ) {
      return;
    }
    outgoing.append(name, value);
  });

  for (const cookie of upstream.getSetCookie()) {
    outgoing.append("set-cookie", cookie);
  }

  return outgoing;
}

export const onRequest: PagesFunction<Env> = async (context) => {
  const rawUpstream = context.env.API_UPSTREAM_URL?.trim() ?? "";
  const proxySecret = context.env.PROXY_SHARED_SECRET?.trim() ?? "";

  if (!rawUpstream || !proxySecret) {
    return jsonError(500, "proxy_misconfigured");
  }

  const parsedOrigin = parseApiUpstreamUrl(rawUpstream);
  if (!parsedOrigin) {
    return jsonError(500, "proxy_misconfigured");
  }

  const incomingUrl = new URL(context.request.url);
  if (!incomingUrl.pathname.startsWith("/api/")) {
    return jsonError(400, "invalid_request");
  }
  const targetUrl = new URL(`${incomingUrl.pathname}${incomingUrl.search}`, parsedOrigin.origin);
  if (targetUrl.origin !== parsedOrigin.origin) {
    return jsonError(400, "invalid_request");
  }

  const method = context.request.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD";
  const upstreamHeaders = buildUpstreamRequestHeaders(context.request.headers, proxySecret);

  let upstreamResponse: Response;
  try {
    upstreamResponse = await fetch(targetUrl.toString(), {
      method,
      headers: upstreamHeaders,
      body: hasBody ? context.request.body : undefined,
      redirect: "manual",
    });
  } catch {
    return jsonError(502, "upstream_unavailable");
  }

  const responseHeaders = buildClientResponseHeaders(upstreamResponse.headers);
  const responseBody = NULL_BODY_STATUSES.has(upstreamResponse.status)
    ? null
    : upstreamResponse.body;

  return new Response(responseBody, {
    status: upstreamResponse.status,
    statusText: upstreamResponse.statusText,
    headers: responseHeaders,
  });
};
