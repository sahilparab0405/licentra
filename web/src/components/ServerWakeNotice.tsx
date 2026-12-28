import { useEffect, useRef, useState } from "react";

import {
  MAX_ATTEMPTS,
  MAX_CYCLE_DURATION_MS,
  REQUEST_TIMEOUT_MS,
  WAKE_NOTICE_DELAY_MS,
  checkHealth,
  getRetryDelayMs,
} from "../api/health";

type WakeStatus = "checking" | "ready" | "exhausted";

interface ServerWakeNoticeProps {
  onReady?: () => void;
}

export function ServerWakeNotice({ onReady }: ServerWakeNoticeProps = {}) {
  const [cycle, setCycle] = useState(0);
  const [status, setStatus] = useState<WakeStatus>("checking");
  const [showNotice, setShowNotice] = useState(false);
  const [attempt, setAttempt] = useState(1);

  const onReadyRef = useRef(onReady);
  const hasNotifiedReadyRef = useRef(false);

  useEffect(() => {
    onReadyRef.current = onReady;
  }, [onReady]);

  useEffect(() => {
    let cancelled = false;
    let activeController: AbortController | null = null;
    let slowTimer: ReturnType<typeof setTimeout> | null = null;
    let attemptTimer: ReturnType<typeof setTimeout> | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;

    const startedAt = Date.now();
    let currentAttempt = 0;

    const clearTimers = () => {
      if (slowTimer !== null) {
        clearTimeout(slowTimer);
        slowTimer = null;
      }
      if (attemptTimer !== null) {
        clearTimeout(attemptTimer);
        attemptTimer = null;
      }
      if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
    };

    const markExhausted = () => {
      clearTimers();
      if (!cancelled) {
        setShowNotice(true);
        setStatus("exhausted");
      }
    };

    const runAttempt = async () => {
      if (cancelled) {
        return;
      }

      const elapsedBefore = Date.now() - startedAt;
      const remainingMs = MAX_CYCLE_DURATION_MS - elapsedBefore;
      if (remainingMs <= 0 || currentAttempt >= MAX_ATTEMPTS) {
        markExhausted();
        return;
      }

      currentAttempt += 1;
      setAttempt(currentAttempt);

      const controller = new AbortController();
      activeController = controller;
      const timeoutMs = Math.min(REQUEST_TIMEOUT_MS, remainingMs);
      attemptTimer = setTimeout(() => {
        controller.abort();
      }, timeoutMs);

      const ok = await checkHealth(controller.signal);

      if (attemptTimer !== null) {
        clearTimeout(attemptTimer);
        attemptTimer = null;
      }
      if (activeController === controller) {
        activeController = null;
      }
      if (cancelled) {
        return;
      }

      if (ok) {
        clearTimers();
        setShowNotice(false);
        setStatus("ready");
        if (!hasNotifiedReadyRef.current) {
          hasNotifiedReadyRef.current = true;
          onReadyRef.current?.();
        }
        return;
      }

      const elapsedAfter = Date.now() - startedAt;
      const delayMs = getRetryDelayMs(currentAttempt);
      if (currentAttempt >= MAX_ATTEMPTS || elapsedAfter + delayMs > MAX_CYCLE_DURATION_MS) {
        markExhausted();
        return;
      }

      retryTimer = setTimeout(() => {
        retryTimer = null;
        void runAttempt();
      }, delayMs);
    };

    slowTimer = setTimeout(() => {
      slowTimer = null;
      if (!cancelled) {
        setShowNotice(true);
      }
    }, WAKE_NOTICE_DELAY_MS);

    void runAttempt();

    return () => {
      cancelled = true;
      clearTimers();
      if (activeController !== null) {
        activeController.abort();
        activeController = null;
      }
    };
  }, [cycle]);

  const handleRetry = () => {
    setStatus("checking");
    setShowNotice(false);
    setAttempt(1);
    setCycle((previous) => previous + 1);
  };

  if (status === "ready" || (status === "checking" && !showNotice)) {
    return null;
  }

  if (status === "exhausted") {
    return (
      <section className="wake-notice wake-notice-error" role="status" aria-live="polite">
        <p className="wake-notice-title">Status: Unable to reach the server</p>
        <p className="wake-notice-detail">
          The server did not respond after retrying. Select Retry to check again.
        </p>
        <button type="button" className="wake-notice-button" onClick={handleRetry}>
          Retry
        </button>
      </section>
    );
  }

  return (
    <section className="wake-notice" role="status" aria-live="polite">
      <p className="wake-notice-title">Status: Waking the demo server, about a minute</p>
      <p className="wake-notice-detail">
        The server may be waking up from idle. Retrying automatically (attempt {attempt} of{" "}
        {MAX_ATTEMPTS}).
      </p>
      <button type="button" className="wake-notice-button" onClick={handleRetry}>
        Retry
      </button>
    </section>
  );
}
