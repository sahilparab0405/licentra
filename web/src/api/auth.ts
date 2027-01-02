export type Role = "owner" | "admin" | "rights_reviewer" | "manager" | "viewer";

export type Capability =
  | "manage_members"
  | "edit_catalog_and_assets"
  | "upload_agreements"
  | "confirm_and_publish_rights"
  | "record_approvals_resolve_reviews"
  | "run_checks"
  | "view_audit_log";

export interface OrgSummary {
  id: string;
  name: string;
  timezone: string;
  is_demo: boolean;
  expires_at?: string | null;
}

export interface MembershipSummary {
  org: OrgSummary;
  role: Role;
}

export interface AuthUser {
  id: string;
  email: string;
  display_name: string;
}

export interface AuthSession {
  user: AuthUser;
  active_org_id: string | null;
  expires_at: string;
  csrf_token: string;
  active_org?: OrgSummary | null;
  active_role?: Role | null;
  capabilities?: Capability[];
  memberships?: MembershipSummary[];
}

const VALID_ROLES: ReadonlySet<string> = new Set<Role>([
  "owner",
  "admin",
  "rights_reviewer",
  "manager",
  "viewer",
]);

const VALID_CAPABILITIES: ReadonlySet<string> = new Set<Capability>([
  "manage_members",
  "edit_catalog_and_assets",
  "upload_agreements",
  "confirm_and_publish_rights",
  "record_approvals_resolve_reviews",
  "run_checks",
  "view_audit_log",
]);

export function hasCapability(session: AuthSession | null, capability: Capability): boolean {
  return (
    session !== null &&
    Array.isArray(session.capabilities) &&
    session.capabilities.includes(capability)
  );
}

export type AuthResult<T> =
  | { kind: "ok"; data: T }
  | { kind: "unauthenticated" }
  | { kind: "unavailable" }
  | { kind: "error"; code: string; message: string };

const AUTH_BASE = "/api/v1/auth";
export const CSRF_COOKIE_NAME = "licentra_csrf";
export const CSRF_HEADER_NAME = "X-CSRF-Token";

interface ProblemPayload {
  code?: unknown;
}

function isJsonContentType(contentType: string | null): boolean {
  if (!contentType) {
    return false;
  }
  const lower = contentType.toLowerCase();
  return lower.includes("application/problem+json") || lower.includes("application/json");
}

function isRole(value: unknown): value is Role {
  return typeof value === "string" && VALID_ROLES.has(value);
}

function isCapability(value: unknown): value is Capability {
  return typeof value === "string" && VALID_CAPABILITIES.has(value);
}

function isOrgSummary(value: unknown): value is OrgSummary {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const org = value as Record<string, unknown>;
  return (
    typeof org.id === "string" &&
    typeof org.name === "string" &&
    typeof org.timezone === "string" &&
    typeof org.is_demo === "boolean" &&
    (org.expires_at === undefined || org.expires_at === null || typeof org.expires_at === "string")
  );
}

function isMembershipSummary(value: unknown): value is MembershipSummary {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const entry = value as Record<string, unknown>;
  return isOrgSummary(entry.org) && isRole(entry.role);
}

function isAuthSession(value: unknown): value is AuthSession {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const record = value as Record<string, unknown>;
  const user = record.user;
  if (typeof user !== "object" || user === null) {
    return false;
  }
  const u = user as Record<string, unknown>;
  const baseValid =
    typeof u.id === "string" &&
    typeof u.email === "string" &&
    typeof u.display_name === "string" &&
    (record.active_org_id === null || typeof record.active_org_id === "string") &&
    typeof record.expires_at === "string" &&
    typeof record.csrf_token === "string";
  if (!baseValid) {
    return false;
  }

  if (
    record.active_org !== undefined &&
    record.active_org !== null &&
    !isOrgSummary(record.active_org)
  ) {
    return false;
  }
  if (
    record.active_role !== undefined &&
    record.active_role !== null &&
    !isRole(record.active_role)
  ) {
    return false;
  }
  if (
    record.capabilities !== undefined &&
    (!Array.isArray(record.capabilities) || !record.capabilities.every(isCapability))
  ) {
    return false;
  }
  if (
    record.memberships !== undefined &&
    (!Array.isArray(record.memberships) || !record.memberships.every(isMembershipSummary))
  ) {
    return false;
  }

  return true;
}

function formatRetryWait(retryAfterHeader: string | null): string {
  const seconds = retryAfterHeader ? Number.parseInt(retryAfterHeader, 10) : Number.NaN;
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return "Please wait a few minutes and try again.";
  }
  if (seconds < 60) {
    return `Please wait about ${seconds} seconds and try again.`;
  }
  const minutes = Math.ceil(seconds / 60);
  return `Please wait about ${minutes} ${minutes === 1 ? "minute" : "minutes"} and try again.`;
}

function messageForProblemCode(
  code: string,
  status: number,
  retryAfterHeader: string | null,
): string {
  switch (code) {
    case "invalid_credentials":
      return "Invalid email or password.";
    case "rate_limited":
      return `Too many login attempts. ${formatRetryWait(retryAfterHeader)}`;
    case "origin_not_allowed":
    case "csrf_invalid":
      return "Security check failed. Please refresh the page and try again.";
    case "validation_error":
      return "Please enter a valid email address and password.";
    case "service_busy":
      return "The server is busy handling requests. Please try again in a moment.";
    case "auth_not_configured":
      return "Authentication is not configured on this server.";
    case "database_unavailable":
      return "The database is temporarily unavailable. Please try again shortly.";
    default:
      if (status === 429) {
        return `Too many requests. ${formatRetryWait(retryAfterHeader)}`;
      }
      return "Unable to complete your request right now. Please try again.";
  }
}

export function readCsrfCookie(cookieHeader?: string): string | null {
  const source = cookieHeader ?? (typeof document !== "undefined" ? document.cookie : "");
  if (!source) {
    return null;
  }
  const prefix = `${CSRF_COOKIE_NAME}=`;
  for (const part of source.split(";")) {
    const trimmed = part.trim();
    if (!trimmed.startsWith(prefix)) {
      continue;
    }
    const rawValue = trimmed.slice(prefix.length).trim();
    if (!rawValue) {
      return null;
    }
    try {
      const decoded = decodeURIComponent(rawValue);
      return decoded || null;
    } catch {
      return null;
    }
  }
  return null;
}

async function parseErrorResponse<T>(
  response: Response,
  { treat401AsUnauthenticated }: { treat401AsUnauthenticated: boolean },
): Promise<AuthResult<T>> {
  const jsonResponse = isJsonContentType(response.headers.get("content-type"));

  // HTML 502/503 responses (e.g., Render cold-start wake page or gateway errors) map to unavailable.
  if (response.status === 502 || (response.status === 503 && !jsonResponse)) {
    return { kind: "unavailable" };
  }

  let code = "";
  if (jsonResponse) {
    try {
      const payload = (await response.json()) as ProblemPayload;
      if (typeof payload.code === "string") {
        code = payload.code;
      }
    } catch {
      if (response.status === 503) {
        return { kind: "unavailable" };
      }
    }
  }

  // Distinguish structured JSON 503 problem codes from generic cold-start responses.
  if (response.status === 503 && !code) {
    return { kind: "unavailable" };
  }

  if (treat401AsUnauthenticated && response.status === 401) {
    return { kind: "unauthenticated" };
  }

  const resolvedCode = code || `http_${response.status}`;
  return {
    kind: "error",
    code: resolvedCode,
    message: messageForProblemCode(
      resolvedCode,
      response.status,
      response.headers.get("retry-after"),
    ),
  };
}

export async function fetchCurrentSession(signal?: AbortSignal): Promise<AuthResult<AuthSession>> {
  let response: Response;
  try {
    response = await fetch(`${AUTH_BASE}/me`, {
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    return { kind: "unavailable" };
  }

  if (!response.ok) {
    return parseErrorResponse<AuthSession>(response, { treat401AsUnauthenticated: true });
  }

  if (!isJsonContentType(response.headers.get("content-type"))) {
    return { kind: "unavailable" };
  }

  try {
    const payload: unknown = await response.json();
    if (!isAuthSession(payload)) {
      return { kind: "unavailable" };
    }
    return { kind: "ok", data: payload };
  } catch {
    return { kind: "unavailable" };
  }
}

export async function login(email: string, password: string): Promise<AuthResult<AuthSession>> {
  let response: Response;
  try {
    response = await fetch(`${AUTH_BASE}/login`, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
  } catch {
    return { kind: "unavailable" };
  }

  if (!response.ok) {
    return parseErrorResponse<AuthSession>(response, { treat401AsUnauthenticated: false });
  }

  if (!isJsonContentType(response.headers.get("content-type"))) {
    return { kind: "unavailable" };
  }

  try {
    const payload: unknown = await response.json();
    if (!isAuthSession(payload)) {
      return {
        kind: "error",
        code: "invalid_response",
        message: "Received an unexpected response from the server. Please try again.",
      };
    }
    return { kind: "ok", data: payload };
  } catch {
    return {
      kind: "error",
      code: "invalid_response",
      message: "Received an unexpected response from the server. Please try again.",
    };
  }
}

export async function logout(csrfTokenFallback?: string | null): Promise<AuthResult<null>> {
  const csrfToken = readCsrfCookie() ?? (csrfTokenFallback?.trim() || null);
  const headers = new Headers();
  if (csrfToken) {
    headers.set(CSRF_HEADER_NAME, csrfToken);
  }

  let response: Response;
  try {
    response = await fetch(`${AUTH_BASE}/logout`, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers,
    });
  } catch {
    return { kind: "unavailable" };
  }

  if (response.status === 204 || response.ok) {
    return { kind: "ok", data: null };
  }

  return parseErrorResponse<null>(response, { treat401AsUnauthenticated: true });
}
