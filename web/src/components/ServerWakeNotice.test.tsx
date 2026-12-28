import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  MAX_ATTEMPTS,
  MAX_CYCLE_DURATION_MS,
  RETRY_DELAYS_MS,
  WAKE_NOTICE_DELAY_MS,
} from "../api/health";
import { ServerWakeNotice } from "./ServerWakeNotice";

function okResponse(): Response {
  return new Response(JSON.stringify({ status: "ok" }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

function html200Response(): Response {
  return new Response("<!doctype html><html></html>", {
    status: 200,
    headers: { "content-type": "text/html" },
  });
}

async function flushMicrotasks(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("ServerWakeNotice", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("keeps the notice hidden before 2.5 seconds and shows it once the threshold passes", async () => {
    let resolveHealth: ((res: Response) => void) | undefined;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(
      () =>
        new Promise<Response>((resolve) => {
          resolveHealth = resolve;
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<ServerWakeNotice />);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/healthz");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(WAKE_NOTICE_DELAY_MS - 1);
    });
    expect(screen.queryByRole("status")).not.toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(1);
    });
    const notice = screen.getByRole("status");
    expect(notice).toHaveTextContent("Waking the demo server, about a minute");
    expect(notice).toHaveAttribute("aria-live", "polite");

    await act(async () => {
      resolveHealth?.(okResponse());
    });
    await flushMicrotasks();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("stops retrying immediately and hides the notice on HTTP 200 ok response", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("bad gateway", { status: 502 }))
      .mockResolvedValueOnce(okResponse());
    vi.stubGlobal("fetch", fetchMock);

    render(<ServerWakeNotice />);
    await flushMicrotasks();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();

    // Advance past the first retry delay (2s) -> second attempt succeeds.
    await act(async () => {
      vi.advanceTimersByTime(RETRY_DELAYS_MS[0]);
    });
    await flushMicrotasks();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();

    // Ensure no keep-alive or further polling occurs.
    await act(async () => {
      vi.advanceTimersByTime(MAX_CYCLE_DURATION_MS);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("follows retry delays 2, 4, 6, 8, and 10 seconds in order", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementation(async () => new Response("unavailable", { status: 503 }));
    vi.stubGlobal("fetch", fetchMock);

    render(<ServerWakeNotice />);
    await flushMicrotasks();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    for (let i = 0; i < RETRY_DELAYS_MS.length; i += 1) {
      const delay = RETRY_DELAYS_MS[i]!;
      await act(async () => {
        vi.advanceTimersByTime(delay - 1);
      });
      expect(fetchMock).toHaveBeenCalledTimes(i + 1);

      await act(async () => {
        vi.advanceTimersByTime(1);
      });
      await flushMicrotasks();
      expect(fetchMock).toHaveBeenCalledTimes(i + 2);
    }

    // Notice must be visible well after 2.5s.
    expect(screen.getByRole("status")).toHaveTextContent("Waking the demo server, about a minute");
  });

  it("respects the maximum 10 attempts bound and stops automatic retries", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementation(async () => new Response("gateway timeout", { status: 504 }));
    vi.stubGlobal("fetch", fetchMock);

    render(<ServerWakeNotice />);
    await flushMicrotasks();

    // Sum of 9 retry delays = 2+4+6+8+10+10+10+10+10 = 70s (< 90s).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_CYCLE_DURATION_MS + 30_000);
    });

    expect(fetchMock).toHaveBeenCalledTimes(MAX_ATTEMPTS);
    expect(screen.getByRole("status")).toHaveTextContent("Unable to reach the server");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("stops retrying at the 90-second cycle bound for slow failing attempts", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(
      (_input, init) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<ServerWakeNotice />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_CYCLE_DURATION_MS + 30_000);
    });

    // Each attempt times out after 10s, so 90s ceiling stops before 10 attempts.
    expect(fetchMock.mock.calls.length).toBeLessThan(MAX_ATTEMPTS);
    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole("status")).toHaveTextContent("Unable to reach the server");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("starts a fresh bounded retry cycle when manual Retry is clicked", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementation(async () => new Response("error", { status: 502 }));
    vi.stubGlobal("fetch", fetchMock);

    render(<ServerWakeNotice />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_CYCLE_DURATION_MS);
    });
    expect(fetchMock).toHaveBeenCalledTimes(MAX_ATTEMPTS);
    expect(screen.getByRole("status")).toHaveTextContent("Unable to reach the server");

    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(okResponse());

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await flushMicrotasks();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("aborts in-flight requests and clears scheduled timers on unmount", async () => {
    let capturedSignal: AbortSignal | undefined;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation((_input, init) => {
      capturedSignal = init?.signal ?? undefined;
      return new Promise<Response>(() => {
        // Stay pending until aborted on unmount.
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { unmount } = render(<ServerWakeNotice />);
    expect(capturedSignal).toBeDefined();
    expect(capturedSignal?.aborted).toBe(false);

    unmount();
    expect(capturedSignal?.aborted).toBe(true);

    // Advance far past delays; no extra requests should fire.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_CYCLE_DURATION_MS);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("does not treat network errors, non-200 responses, or non-ok 200 HTML as healthy", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(new Response("error", { status: 503 }))
      .mockResolvedValueOnce(html200Response())
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: "starting" }), { status: 200 }))
      .mockResolvedValueOnce(okResponse());
    vi.stubGlobal("fetch", fetchMock);

    render(<ServerWakeNotice />);
    await flushMicrotasks();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Wait through 2s, 4s, 6s, 8s retries.
    for (const delay of [2_000, 4_000, 6_000, 8_000]) {
      await act(async () => {
        vi.advanceTimersByTime(delay);
      });
      await flushMicrotasks();
    }

    expect(fetchMock).toHaveBeenCalledTimes(5);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("invokes onReady once when initial health check succeeds and never repeats", async () => {
    const onReady = vi.fn();
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(okResponse());
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(<ServerWakeNotice onReady={onReady} />);
    await flushMicrotasks();

    expect(onReady).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const nextOnReady = vi.fn();
    rerender(<ServerWakeNotice onReady={nextOnReady} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_CYCLE_DURATION_MS);
    });

    expect(onReady).toHaveBeenCalledTimes(1);
    expect(nextOnReady).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("invokes onReady once after a manual Retry recovers from an exhausted cycle", async () => {
    const onReady = vi.fn();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementation(async () => new Response("error", { status: 503 }));
    vi.stubGlobal("fetch", fetchMock);

    render(<ServerWakeNotice onReady={onReady} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_CYCLE_DURATION_MS);
    });
    expect(onReady).not.toHaveBeenCalled();

    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(okResponse());
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await flushMicrotasks();

    expect(onReady).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_CYCLE_DURATION_MS);
    });
    expect(onReady).toHaveBeenCalledTimes(1);
  });
});
