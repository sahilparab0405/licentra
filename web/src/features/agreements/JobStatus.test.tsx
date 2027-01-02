import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  getNextPollDelayMs,
  MAX_AUTO_POLLS,
  MAX_POLL_MS,
  type DocumentResponse,
  type JobResponse,
} from "../../api/documents";
import { JobStatus } from "./JobStatus";

const ORG_ID = "11111111-1111-1111-1111-111111111111";
const USER_ID = "22222222-2222-2222-2222-222222222222";
const AGREEMENT_ID = "33333333-3333-3333-3333-333333333333";
const DOCUMENT_ID = "44444444-4444-4444-4444-444444444444";
const JOB_ID = "55555555-5555-5555-5555-555555555555";
const JOB_ID_2 = "66666666-6666-6666-6666-666666666666";
const NOW = "2027-01-02T00:00:00Z";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function problemRes(code: string, status: number): Response {
  return new Response(JSON.stringify({ type: "about:blank", title: code, status, code }), {
    status,
    headers: { "content-type": "application/problem+json" },
  });
}

function makeDoc(status: DocumentResponse["processing_status"]): DocumentResponse {
  return {
    id: DOCUMENT_ID,
    org_id: ORG_ID,
    agreement_id: AGREEMENT_ID,
    kind: "base",
    version_no: 1,
    sha256: "b".repeat(64),
    page_count: 2,
    processing_status: status,
    created_at: NOW,
    created_by: USER_ID,
  };
}

function makeJob(overrides: Partial<JobResponse> = {}): JobResponse {
  return {
    id: JOB_ID,
    org_id: ORG_ID,
    type: "process_document",
    status: "queued",
    stage: null,
    attempts: 0,
    max_attempts: 4,
    run_after: NOW,
    last_error_code: null,
    started_at: null,
    finished_at: null,
    created_at: NOW,
    ...overrides,
  };
}

async function flushMicrotasks(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("JobStatus", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("uses adaptive polling capped at 10s", () => {
    expect(getNextPollDelayMs(1)).toBe(2000);
    expect(getNextPollDelayMs(2)).toBe(3000);
    expect(getNextPollDelayMs(3)).toBe(4500);
    expect(getNextPollDelayMs(10)).toBe(MAX_POLL_MS);
  });

  it("polls queued -> running -> succeeded, stops polling on terminal state, and opens document", async () => {
    vi.useFakeTimers();
    let jobCalls = 0;
    const onOpenDocument = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (input) => {
        const url = String(input);
        if (url === `/api/v1/jobs/${JOB_ID}`) {
          jobCalls += 1;
          if (jobCalls === 1) return jsonRes(makeJob({ status: "queued", attempts: 0 }));
          if (jobCalls === 2) return jsonRes(makeJob({ status: "running", stage: "text", attempts: 1 }));
          return jsonRes(makeJob({ status: "succeeded", stage: "segment", attempts: 1 }));
        }
        if (url === `/api/v1/documents/${DOCUMENT_ID}`) {
          if (jobCalls <= 1) return jsonRes(makeDoc("uploaded"));
          if (jobCalls === 2) return jsonRes(makeDoc("processing"));
          return jsonRes(makeDoc("ready_for_review"));
        }
        throw new Error(`Unexpected URL: ${url}`);
      }),
    );

    render(
      <JobStatus
        documentId={DOCUMENT_ID}
        jobId={JOB_ID}
        canRetry={true}
        onUnauthenticated={vi.fn()}
        onOpenDocument={onOpenDocument}
      />,
    );

    await flushMicrotasks();
    expect(screen.getByTestId("job-effective-status")).toHaveTextContent("queued");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(screen.getByTestId("job-effective-status")).toHaveTextContent("running");
    expect(screen.getByText("Stage: text")).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(screen.getByTestId("job-effective-status")).toHaveTextContent("succeeded");
    expect(jobCalls).toBe(3);

    // No further polling after terminal state.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(jobCalls).toBe(3);

    fireEvent.click(screen.getByRole("button", { name: "Open document" }));
    expect(onOpenDocument).toHaveBeenCalledWith(DOCUMENT_ID);
  });

  it("stops polling at 30 checks, exposes Refresh status, and cleans up timers/controllers on unmount", async () => {
    vi.useFakeTimers();
    let jobCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (input) => {
        const url = String(input);
        if (url === `/api/v1/jobs/${JOB_ID}`) {
          jobCalls += 1;
          return jsonRes(makeJob({ status: "queued", attempts: 0 }));
        }
        return jsonRes(makeDoc("uploaded"));
      }),
    );

    const { unmount } = render(
      <JobStatus
        documentId={DOCUMENT_ID}
        jobId={JOB_ID}
        canRetry={false}
        onUnauthenticated={vi.fn()}
        onOpenDocument={vi.fn()}
      />,
    );

    await flushMicrotasks();
    for (let i = 1; i < MAX_AUTO_POLLS; i += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(getNextPollDelayMs(i));
      });
    }

    expect(jobCalls).toBe(MAX_AUTO_POLLS);
    expect(screen.getByTestId("polling-paused")).toHaveTextContent(`after ${MAX_AUTO_POLLS} checks`);

    // Advances do not trigger extra automatic polls.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(jobCalls).toBe(MAX_AUTO_POLLS);

    // Manual Refresh status starts a check again.
    fireEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    await flushMicrotasks();
    expect(jobCalls).toBe(MAX_AUTO_POLLS + 1);

    // Unmount while a manual check is in flight -> aborts active controller and cancels timer.
    let hangSignal: AbortSignal | null = null;
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
        if (init?.signal) hangSignal = init.signal;
        return new Promise<Response>(() => {
          // Intentionally unresolved until unmount aborts.
        });
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Check now" }));
    expect(hangSignal).not.toBeNull();
    unmount();
    expect(hangSignal!.aborted).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(jobCalls).toBe(MAX_AUTO_POLLS + 1);
  });

  it("reconciles Option B-2 failed document over stale job status and supports manual retry extraction without auto-retry", async () => {
    const onRetryQueued = vi.fn();
    let extractCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url === `/api/v1/jobs/${JOB_ID}`) {
          return jsonRes(makeJob({ status: "running", stage: "text", attempts: 4 }));
        }
        if (url === `/api/v1/documents/${DOCUMENT_ID}` && method === "GET") {
          return jsonRes(makeDoc("failed"));
        }
        if (url === `/api/v1/documents/${DOCUMENT_ID}/extract` && method === "POST") {
          extractCalls += 1;
          return jsonRes({ document_id: DOCUMENT_ID, job_id: JOB_ID_2, created: true }, 202);
        }
        throw new Error(`Unexpected URL: ${url}`);
      }),
    );

    render(
      <JobStatus
        documentId={DOCUMENT_ID}
        jobId={JOB_ID}
        canRetry={true}
        csrfTokenFallback="csrf-retry"
        onUnauthenticated={vi.fn()}
        onOpenDocument={vi.fn()}
        onRetryQueued={onRetryQueued}
      />,
    );

    expect(await screen.findByTestId("doc-failed-reconciled")).toBeInTheDocument();
    expect(screen.getByTestId("job-effective-status")).toHaveTextContent("failed");
    expect(screen.queryByRole("button", { name: "Open document" })).not.toBeInTheDocument();
    expect(extractCalls).toBe(0);

    fireEvent.click(screen.getByRole("button", { name: "Retry extraction" }));
    await flushMicrotasks();
    expect(extractCalls).toBe(1);
    expect(onRetryQueued).toHaveBeenCalledWith(JOB_ID_2);
  });

  it("handles cancelled terminal state, 404 stop-polling, 503 error, and 401 unauthenticated", async () => {
    const onUnauthenticated = vi.fn();
    let mode: "cancelled" | "404" | "503" | "401" = "cancelled";

    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (input) => {
        const url = String(input);
        if (mode === "cancelled") {
          if (url.startsWith("/api/v1/jobs/")) {
            return jsonRes(makeJob({ status: "cancelled", last_error_code: "cancelled_by_user" }));
          }
          return jsonRes(makeDoc("uploaded"));
        }
        if (mode === "404") return problemRes("job_not_found", 404);
        if (mode === "503") {
          return new Response("<html>waking</html>", {
            status: 503,
            headers: { "content-type": "text/html" },
          });
        }
        return problemRes("unauthenticated", 401);
      }),
    );

    const { rerender } = render(
      <JobStatus
        documentId={DOCUMENT_ID}
        jobId={JOB_ID}
        canRetry={false}
        onUnauthenticated={onUnauthenticated}
        onOpenDocument={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("job-effective-status")).toHaveTextContent("cancelled");
    });
    expect(screen.getByTestId("job-error-code")).toHaveTextContent("cancelled_by_user");
    expect(screen.queryByRole("button", { name: "Retry extraction" })).not.toBeInTheDocument();

    mode = "404";
    rerender(
      <JobStatus
        documentId={DOCUMENT_ID}
        jobId={JOB_ID_2}
        canRetry={false}
        onUnauthenticated={onUnauthenticated}
        onOpenDocument={vi.fn()}
      />,
    );
    expect(await screen.findByTestId("polling-paused")).toBeInTheDocument();

    mode = "503";
    fireEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    expect(await screen.findByTestId("job-status-error")).toHaveTextContent(
      /temporarily unavailable/i,
    );

    mode = "401";
    fireEvent.click(screen.getByRole("button", { name: "Check now" }));
    await flushMicrotasks();
    expect(onUnauthenticated).toHaveBeenCalledTimes(1);
  });
});
