import { useCallback, useEffect, useRef, useState } from "react";

import {
  getDocument,
  getJob,
  getNextPollDelayMs,
  MAX_AUTO_POLLS,
  requestDocumentExtraction,
  type DocumentProcessingStatus,
  type JobResponse,
  type JobStatusValue,
} from "../../api/documents";
import "../review/ReviewWorkspace.css";

const TERMINAL_JOB_STATUSES: ReadonlySet<JobStatusValue> = new Set<JobStatusValue>([
  "succeeded",
  "failed",
  "cancelled",
]);

export interface JobStatusProps {
  readonly documentId: string;
  readonly jobId: string | null;
  readonly canRetry: boolean;
  readonly csrfTokenFallback?: string | null;
  readonly onUnauthenticated: () => void;
  readonly onOpenDocument: (documentId: string) => void;
  readonly onRetryQueued?: (nextJobId: string) => void;
}

function statusBadgeClass(status: string): string {
  switch (status) {
    case "succeeded":
    case "ready_for_review":
      return "review-badge review-badge-ok";
    case "failed":
    case "cancelled":
      return "review-badge review-badge-danger";
    case "running":
    case "processing":
      return "review-badge review-badge-info";
    default:
      return "review-badge review-badge-warn";
  }
}

export function JobStatus({
  documentId,
  jobId,
  canRetry,
  csrfTokenFallback,
  onUnauthenticated,
  onOpenDocument,
  onRetryQueued,
}: JobStatusProps) {
  const contextKey = `${documentId}|${jobId ?? ""}`;
  const [prevContextKey, setPrevContextKey] = useState(contextKey);
  const [job, setJob] = useState<JobResponse | null>(null);
  const [docStatus, setDocStatus] = useState<DocumentProcessingStatus | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pollCount, setPollCount] = useState(0);
  const [pollingPaused, setPollingPaused] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [refreshNonce, setRefreshNonce] = useState(0);

  if (contextKey !== prevContextKey) {
    setPrevContextKey(contextKey);
    setJob(null);
    setDocStatus(null);
    setChecking(false);
    setError(null);
    setPollCount(0);
    setPollingPaused(false);
    setRetrying(false);
  }

  const requestSeqRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const activeControllerRef = useRef<AbortController | null>(null);
  const retryingRef = useRef(false);
  const unauthNotifiedRef = useRef(false);
  const onUnauthenticatedRef = useRef(onUnauthenticated);

  useEffect(() => {
    onUnauthenticatedRef.current = onUnauthenticated;
  }, [onUnauthenticated]);

  const notifyUnauthenticated = useCallback(() => {
    if (!unauthNotifiedRef.current) {
      unauthNotifiedRef.current = true;
      onUnauthenticatedRef.current();
    }
  }, []);

  useEffect(() => {
    let active = true;
    let completedPolls = 0;

    const clearScheduledTimer = () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };

    const runPoll = async (): Promise<void> => {
      clearScheduledTimer();
      activeControllerRef.current?.abort();
      const seq = ++requestSeqRef.current;
      const controller = new AbortController();
      activeControllerRef.current = controller;

      setChecking(true);
      setError(null);

      try {
        const [jobRes, docRes] = await Promise.all([
          jobId ? getJob(jobId, controller.signal) : Promise.resolve(null),
          getDocument(documentId, controller.signal),
        ]);
        if (!active || seq !== requestSeqRef.current) {
          return;
        }

        if (jobRes?.kind === "unauthenticated" || docRes.kind === "unauthenticated") {
          notifyUnauthenticated();
          return;
        }

        let latestJob: JobResponse | null = null;
        let latestDocStatus: DocumentProcessingStatus | null = null;
        let firstError: string | null = null;

        if (jobRes) {
          if (jobRes.kind === "ok") {
            latestJob = jobRes.data;
            setJob(jobRes.data);
          } else if (jobRes.kind === "unavailable") {
            firstError = "The server is temporarily unavailable. Please retry.";
          } else {
            firstError = jobRes.message;
          }
        }

        if (docRes.kind === "ok") {
          latestDocStatus = docRes.data.processing_status;
          setDocStatus(docRes.data.processing_status);
        } else if (docRes.kind === "unavailable") {
          firstError = firstError ?? "The server is temporarily unavailable. Please retry.";
        } else {
          firstError = firstError ?? docRes.message;
        }

        if (firstError) {
          setError(firstError);
        }

        completedPolls += 1;
        setPollCount(completedPolls);
        setChecking(false);

        // Option B-2: stop polling immediately if document status is reconciled to failed or ready.
        const docTerminal =
          latestDocStatus === "failed" || latestDocStatus === "ready_for_review";
        const jobTerminal = latestJob !== null && TERMINAL_JOB_STATUSES.has(latestJob.status);
        const shouldStop =
          docTerminal ||
          jobTerminal ||
          (jobId === null && docRes.kind !== "unavailable" && docRes.kind !== "ok");

        if (shouldStop) {
          setPollingPaused(false);
          return;
        }

        // Stop automatic polling on hard 404 errors (missing/cross-tenant job or document).
        if (
          (jobRes?.kind === "error" && jobRes.status === 404) ||
          (docRes.kind === "error" && docRes.status === 404)
        ) {
          setPollingPaused(true);
          return;
        }

        if (completedPolls >= MAX_AUTO_POLLS) {
          setPollingPaused(true);
          return;
        }

        const delayMs = getNextPollDelayMs(completedPolls);
        timerRef.current = setTimeout(() => {
          void runPoll();
        }, delayMs);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        if (active && seq === requestSeqRef.current) {
          setError("Unable to check document processing status.");
          setChecking(false);
          setPollingPaused(true);
        }
      } finally {
        if (activeControllerRef.current === controller) {
          activeControllerRef.current = null;
        }
      }
    };

    void runPoll();

    return () => {
      active = false;
      requestSeqRef.current += 1;
      clearScheduledTimer();
      activeControllerRef.current?.abort();
      activeControllerRef.current = null;
    };
  }, [documentId, jobId, refreshNonce, notifyUnauthenticated]);

  const handleManualCheck = () => {
    setPollingPaused(false);
    setRefreshNonce((n) => n + 1);
  };

  const handleRetryExtraction = async () => {
    if (!canRetry || retryingRef.current) {
      return;
    }
    retryingRef.current = true;
    setRetrying(true);
    setError(null);
    try {
      const res = await requestDocumentExtraction(documentId, { csrfTokenFallback });
      if (res.kind === "unauthenticated") {
        onUnauthenticated();
        return;
      }
      if (res.kind === "unavailable") {
        setError("The server is temporarily unavailable. Please retry.");
        return;
      }
      if (res.kind === "error") {
        setError(res.message);
        return;
      }
      onRetryQueued?.(res.data.job_id);
      if (res.data.job_id === jobId) {
        setPollingPaused(false);
        setRefreshNonce((n) => n + 1);
      }
    } finally {
      retryingRef.current = false;
      setRetrying(false);
    }
  };

  // Option B-2: a document reconciled to 'failed' overrides a stale job status.
  const effectiveStatus: string =
    docStatus === "failed"
      ? "failed"
      : job?.status ?? (docStatus === "ready_for_review" ? "succeeded" : docStatus ?? "queued");

  const canOpenDocument =
    effectiveStatus !== "failed" &&
    (docStatus === "ready_for_review" || job?.status === "succeeded");
  const showRetryButton =
    canRetry && (effectiveStatus === "failed" || effectiveStatus === "cancelled");

  return (
    <section
      className="review-card"
      aria-label="Document processing status"
      data-testid="job-status-card"
    >
      <div className="review-card-header">
        <h3 className="review-card-title">Processing status</h3>
        <span className={statusBadgeClass(effectiveStatus)} data-testid="job-effective-status">
          {effectiveStatus}
        </span>
      </div>

      <div className="review-version-meta">
        <span>Document ID: {documentId}</span>
        {jobId && <span>Job ID: {jobId}</span>}
        {docStatus && (
          <span data-testid="document-processing-status">Document status: {docStatus}</span>
        )}
        {job && (
          <>
            <span>Stage: {job.stage ?? "pending"}</span>
            <span>
              Attempts: {job.attempts}/{job.max_attempts}
            </span>
            <span>Next run / run_after: {job.run_after}</span>
            {job.last_error_code && (
              <span data-testid="job-error-code">Last error: {job.last_error_code}</span>
            )}
          </>
        )}
        <span className="review-meta">Checks completed: {pollCount}</span>
      </div>

      {docStatus === "failed" && job !== null && job.status !== "failed" && (
        <p className="review-banner review-banner-error" role="alert" data-testid="doc-failed-reconciled">
          Document processing failed (reconciled from latest job state).
        </p>
      )}

      {pollingPaused && (
        <p className="review-banner review-banner-warning" role="status" data-testid="polling-paused">
          {pollCount >= MAX_AUTO_POLLS
            ? `Automatic polling paused after ${MAX_AUTO_POLLS} checks.`
            : "Automatic polling stopped."}{" "}
          Use Check now to refresh status.
        </p>
      )}

      {error && (
        <div className="review-banner review-banner-error" role="alert" data-testid="job-status-error">
          <span>{error}</span>
        </div>
      )}

      <div className="review-row">
        <button
          type="button"
          className="review-btn review-btn-sm"
          disabled={checking}
          onClick={handleManualCheck}
        >
          {checking ? "Checking…" : pollingPaused ? "Refresh status" : "Check now"}
        </button>

        {showRetryButton && (
          <button
            type="button"
            className="review-btn review-btn-sm"
            disabled={retrying}
            onClick={() => void handleRetryExtraction()}
          >
            {retrying ? "Retrying…" : "Retry extraction"}
          </button>
        )}

        {canOpenDocument && (
          <button
            type="button"
            className="review-btn review-btn-sm review-btn-primary"
            onClick={() => onOpenDocument(documentId)}
          >
            Open document
          </button>
        )}
      </div>
    </section>
  );
}
