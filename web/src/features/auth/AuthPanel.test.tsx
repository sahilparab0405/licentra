import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { type AuthSession, CSRF_COOKIE_NAME, CSRF_HEADER_NAME } from "../../api/auth";
import { AuthPanel } from "./AuthPanel";

const SAMPLE_SESSION: AuthSession = {
  user: {
    id: "11111111-1111-1111-1111-111111111111",
    email: "alice@example.com",
    display_name: "Alice Creator",
  },
  active_org_id: null,
  expires_at: "2026-12-29T12:00:00+00:00",
  csrf_token: "fallback-csrf-token",
};

function jsonResponse(body: unknown, status: number, extraHeaders?: Record<string, string>) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/problem+json", ...extraHeaders },
  });
}

function sessionOkResponse(session: AuthSession = SAMPLE_SESSION): Response {
  return new Response(JSON.stringify(session), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

function clearCookies(): void {
  document.cookie = `${CSRF_COOKIE_NAME}=; Max-Age=0; Path=/`;
}

describe("AuthPanel", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    clearCookies();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    clearCookies();
  });

  it("shows the sign-in form after initial /me returns 401", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ code: "unauthenticated" }, 401));
    vi.stubGlobal("fetch", fetchMock);

    render(<AuthPanel />);
    expect(screen.getByRole("status")).toHaveTextContent("Checking session...");

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByLabelText("Email")).toHaveAttribute("autocomplete", "email");
    expect(screen.getByLabelText("Password")).toHaveAttribute("autocomplete", "current-password");
    expect(screen.getByText(/Public registration is disabled in demo mode/i)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/auth/me",
      expect.objectContaining({
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
      }),
    );
  });

  it("logs in successfully, displays user details, and stores nothing in web storage", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ code: "unauthenticated" }, 401))
      .mockResolvedValueOnce(sessionOkResponse());
    vi.stubGlobal("fetch", fetchMock);

    render(<AuthPanel />);
    const emailInput = await screen.findByLabelText("Email");
    const passwordInput = screen.getByLabelText("Password");

    fireEvent.change(emailInput, { target: { value: "alice@example.com" } });
    fireEvent.change(passwordInput, { target: { value: "CorrectHorseBatteryStaple!42" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Signed in" })).toBeInTheDocument();
    expect(screen.getByText("Alice Creator")).toBeInTheDocument();
    expect(screen.getByText("alice@example.com")).toBeInTheDocument();
    expect(screen.getByText(/Organization and workspace switching/i)).toBeInTheDocument();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);

    const loginCall = fetchMock.mock.calls[1];
    expect(loginCall?.[0]).toBe("/api/v1/auth/login");
    expect(loginCall?.[1]).toMatchObject({
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
    });
  });

  it("shows generic error and clears password after failed login", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ code: "unauthenticated" }, 401))
      .mockResolvedValueOnce(
        jsonResponse({ code: "invalid_credentials", title: "Invalid email or password" }, 401),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<AuthPanel />);
    const emailInput = await screen.findByLabelText("Email");
    const passwordInput = screen.getByLabelText("Password") as HTMLInputElement;

    fireEvent.change(emailInput, { target: { value: "alice@example.com" } });
    fireEvent.change(passwordInput, { target: { value: "wrong-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Invalid email or password.");
    expect(passwordInput.value).toBe("");
  });

  it("shows a friendly wait message when login is rate-limited (429)", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ code: "unauthenticated" }, 401))
      .mockResolvedValueOnce(jsonResponse({ code: "rate_limited" }, 429, { "Retry-After": "900" }));
    vi.stubGlobal("fetch", fetchMock);

    render(<AuthPanel />);
    fireEvent.change(await screen.findByLabelText("Email"), {
      target: { value: "alice@example.com" },
    });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "pw" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Too many login attempts.");
    expect(alert).toHaveTextContent("15 minutes");
    expect((screen.getByLabelText("Password") as HTMLInputElement).value).toBe("");
  });

  it("distinguishes structured JSON 503 codes from HTML wake responses", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ code: "unauthenticated" }, 401))
      .mockResolvedValueOnce(jsonResponse({ code: "service_busy" }, 503))
      .mockResolvedValueOnce(jsonResponse({ code: "auth_not_configured" }, 503));
    vi.stubGlobal("fetch", fetchMock);

    render(<AuthPanel />);
    fireEvent.change(await screen.findByLabelText("Email"), {
      target: { value: "alice@example.com" },
    });
    const passwordInput = screen.getByLabelText("Password") as HTMLInputElement;
    fireEvent.change(passwordInput, { target: { value: "pw" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("server is busy");
    expect(screen.queryByRole("heading", { name: "Server unavailable" })).not.toBeInTheDocument();
    expect(passwordInput.value).toBe("");

    fireEvent.change(passwordInput, { target: { value: "pw" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("not configured");
    expect(screen.queryByRole("heading", { name: "Server unavailable" })).not.toBeInTheDocument();
    expect(passwordInput.value).toBe("");
  });

  it("shows unavailable state for HTML 502/503 and network errors and retries on Check again or wakeSignal", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response("<html>Application loading</html>", {
          status: 503,
          headers: { "content-type": "text/html" },
        }),
      )
      .mockResolvedValueOnce(new Response("bad gateway", { status: 502 }))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(jsonResponse({ code: "unauthenticated" }, 401));
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(<AuthPanel wakeSignal={0} />);
    expect(await screen.findByRole("heading", { name: "Server unavailable" })).toBeInTheDocument();
    expect(screen.queryByText(/Invalid email or password/i)).not.toBeInTheDocument();

    // Check again hits 502 -> stays unavailable.
    fireEvent.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("heading", { name: "Server unavailable" })).toBeInTheDocument();

    // Check again hits network error -> stays unavailable.
    fireEvent.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    expect(screen.getByRole("heading", { name: "Server unavailable" })).toBeInTheDocument();

    // wakeSignal increment triggers retry -> transitions to sign-in form.
    rerender(<AuthPanel wakeSignal={1} />);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("logs out using the CSRF cookie and clears authenticated view", async () => {
    document.cookie = `${CSRF_COOKIE_NAME}=cookie-csrf-token; Path=/`;
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(sessionOkResponse())
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);

    render(<AuthPanel />);
    expect(await screen.findByRole("heading", { name: "Signed in" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();

    const logoutInit = fetchMock.mock.calls[1]?.[1];
    const sentHeaders = new Headers(logoutInit?.headers);
    expect(sentHeaders.get(CSRF_HEADER_NAME)).toBe("cookie-csrf-token");
  });

  it("falls back to the in-memory session CSRF token when the CSRF cookie is absent", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(sessionOkResponse())
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);

    render(<AuthPanel />);
    expect(await screen.findByRole("heading", { name: "Signed in" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();

    const logoutInit = fetchMock.mock.calls[1]?.[1];
    const sentHeaders = new Headers(logoutInit?.headers);
    expect(sentHeaders.get(CSRF_HEADER_NAME)).toBe("fallback-csrf-token");
  });

  it("keeps the user signed in and displays an error when logout fails", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(sessionOkResponse())
      .mockResolvedValueOnce(jsonResponse({ code: "csrf_invalid" }, 403));
    vi.stubGlobal("fetch", fetchMock);

    render(<AuthPanel />);
    expect(await screen.findByRole("heading", { name: "Signed in" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Security check failed");
    expect(screen.getByRole("heading", { name: "Signed in" })).toBeInTheDocument();
  });

  it("aborts the initial /me request on unmount", () => {
    let capturedSignal: AbortSignal | undefined;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((_input, init) => {
      capturedSignal = init?.signal ?? undefined;
      return new Promise<Response>(() => {
        // Keep pending until aborted on unmount.
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { unmount } = render(<AuthPanel />);
    expect(capturedSignal).toBeDefined();
    expect(capturedSignal?.aborted).toBe(false);

    unmount();
    expect(capturedSignal?.aborted).toBe(true);
  });

  it("retries /me exactly once when wakeSignal fires while the initial /me request is still pending", async () => {
    let resolveInitialMe: ((res: Response) => void) | undefined;
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementationOnce(
        () =>
          new Promise<Response>((resolve) => {
            resolveInitialMe = resolve;
          }),
      )
      .mockResolvedValueOnce(jsonResponse({ code: "unauthenticated" }, 401));
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(<AuthPanel wakeSignal={0} />);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status")).toHaveTextContent("Checking session...");

    // Server readiness arrives BEFORE the initial /me request settles.
    rerender(<AuthPanel wakeSignal={1} />);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Initial /me now fails with a cold-start HTML 503 -> triggers one deferred retry.
    resolveInitialMe?.(
      new Response("<html>Application loading</html>", {
        status: 503,
        headers: { "content-type": "text/html" },
      }),
    );

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("stops after one deferred wake retry if /me keeps returning unavailable", async () => {
    let resolveInitialMe: ((res: Response) => void) | undefined;
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementationOnce(
        () =>
          new Promise<Response>((resolve) => {
            resolveInitialMe = resolve;
          }),
      )
      .mockResolvedValueOnce(
        new Response("<html>Application loading</html>", {
          status: 503,
          headers: { "content-type": "text/html" },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(<AuthPanel wakeSignal={0} />);
    rerender(<AuthPanel wakeSignal={1} />);
    resolveInitialMe?.(
      new Response("<html>Application loading</html>", {
        status: 503,
        headers: { "content-type": "text/html" },
      }),
    );

    expect(await screen.findByRole("heading", { name: "Server unavailable" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
