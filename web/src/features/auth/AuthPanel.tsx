import { type FormEvent, useEffect, useRef, useState } from "react";

import { type AuthSession, fetchCurrentSession, login, logout } from "../../api/auth";

type AuthState = "checking" | "unauthenticated" | "authenticated" | "unavailable";

interface AuthPanelProps {
  wakeSignal?: number;
  onSessionChange?: (session: AuthSession | null) => void;
}

function formatExpiry(isoTimestamp: string): string {
  const parsed = new Date(isoTimestamp);
  if (Number.isNaN(parsed.getTime())) {
    return isoTimestamp;
  }
  return parsed.toLocaleString();
}

export function AuthPanel({ wakeSignal = 0, onSessionChange }: AuthPanelProps) {
  const [checkTrigger, setCheckTrigger] = useState(0);
  const [status, setStatus] = useState<AuthState>("checking");
  const [session, setSession] = useState<AuthSession | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const mountedRef = useRef(true);
  const statusRef = useRef<AuthState>("checking");
  const activeCheckRef = useRef<AbortController | null>(null);
  const lastWakeSignalRef = useRef(wakeSignal);
  const pendingWakeRetryRef = useRef(false);
  const submittingRef = useRef(false);
  const onSessionChangeRef = useRef(onSessionChange);

  useEffect(() => {
    onSessionChangeRef.current = onSessionChange;
  }, [onSessionChange]);

  useEffect(() => {
    statusRef.current = status;
  }, [status]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      activeCheckRef.current?.abort();
      activeCheckRef.current = null;
    };
  }, []);

  // Check /me on mount, on manual retry, and once when server readiness is confirmed while unavailable.
  useEffect(() => {
    const isWakeRetry = wakeSignal > lastWakeSignalRef.current;
    if (isWakeRetry) {
      lastWakeSignalRef.current = wakeSignal;
      if (statusRef.current === "checking") {
        // Do not consume a one-shot wake notification while /me is still pending.
        pendingWakeRetryRef.current = true;
        return;
      }
      if (statusRef.current !== "unavailable") {
        return;
      }
      pendingWakeRetryRef.current = false;
    }

    activeCheckRef.current?.abort();
    const controller = new AbortController();
    activeCheckRef.current = controller;

    const handleUnavailable = () => {
      if (pendingWakeRetryRef.current) {
        pendingWakeRetryRef.current = false;
        activeCheckRef.current = null;
        statusRef.current = "checking";
        setStatus("checking");
        setCheckTrigger((count) => count + 1);
        return;
      }
      setSession(null);
      onSessionChangeRef.current?.(null);
      statusRef.current = "unavailable";
      setStatus("unavailable");
    };

    const checkSession = async () => {
      try {
        const result = await fetchCurrentSession(controller.signal);
        if (!mountedRef.current || activeCheckRef.current !== controller) {
          return;
        }

        if (result.kind === "ok") {
          pendingWakeRetryRef.current = false;
          setSession(result.data);
          onSessionChangeRef.current?.(result.data);
          statusRef.current = "authenticated";
          setStatus("authenticated");
        } else if (result.kind === "unauthenticated") {
          pendingWakeRetryRef.current = false;
          setSession(null);
          onSessionChangeRef.current?.(null);
          statusRef.current = "unauthenticated";
          setStatus("unauthenticated");
        } else if (result.kind === "unavailable") {
          handleUnavailable();
        } else {
          pendingWakeRetryRef.current = false;
          setSession(null);
          onSessionChangeRef.current?.(null);
          setErrorMessage(result.message);
          statusRef.current = "unauthenticated";
          setStatus("unauthenticated");
        }
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        if (!mountedRef.current || activeCheckRef.current !== controller) {
          return;
        }
        handleUnavailable();
      } finally {
        if (activeCheckRef.current === controller) {
          activeCheckRef.current = null;
        }
      }
    };

    void checkSession();
  }, [checkTrigger, wakeSignal]);

  const handleCheckAgain = () => {
    pendingWakeRetryRef.current = false;
    statusRef.current = "checking";
    setStatus("checking");
    setErrorMessage(null);
    setCheckTrigger((count) => count + 1);
  };

  const handleLoginSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current || submitting) {
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    setErrorMessage(null);

    const submittedPassword = password;
    let result: Awaited<ReturnType<typeof login>>;
    try {
      result = await login(email.trim(), submittedPassword);
    } finally {
      submittingRef.current = false;
    }

    if (!mountedRef.current) {
      return;
    }

    setPassword("");
    setSubmitting(false);

    if (result.kind === "ok") {
      setSession(result.data);
      onSessionChangeRef.current?.(result.data);
      setEmail("");
      setErrorMessage(null);
      statusRef.current = "authenticated";
      setStatus("authenticated");
    } else if (result.kind === "unavailable") {
      setErrorMessage(null);
      statusRef.current = "unavailable";
      setStatus("unavailable");
    } else if (result.kind === "error") {
      setErrorMessage(result.message);
    } else {
      setErrorMessage("Invalid email or password.");
    }
  };

  const handleLogout = async () => {
    if (submittingRef.current || submitting || session === null) {
      return;
    }

    submittingRef.current = true;
    setSubmitting(true);
    setErrorMessage(null);

    let result: Awaited<ReturnType<typeof logout>>;
    try {
      result = await logout(session.csrf_token);
    } finally {
      submittingRef.current = false;
    }

    if (!mountedRef.current) {
      return;
    }

    setSubmitting(false);

    if (result.kind === "ok" || result.kind === "unauthenticated") {
      setSession(null);
      onSessionChangeRef.current?.(null);
      setPassword("");
      setErrorMessage(null);
      statusRef.current = "unauthenticated";
      setStatus("unauthenticated");
    } else if (result.kind === "unavailable") {
      setErrorMessage("Unable to reach the server to sign out. You are still signed in.");
    } else {
      setErrorMessage(result.message);
    }
  };

  if (status === "checking") {
    return (
      <section className="auth-card" role="status" aria-live="polite">
        <p className="auth-status-text">Status: Checking session...</p>
      </section>
    );
  }

  if (status === "unavailable") {
    return (
      <section className="auth-card auth-card-notice" role="status" aria-live="polite">
        <h2 className="auth-heading">Server unavailable</h2>
        <p className="auth-copy">
          Status: Waiting for the server to respond. If it is waking up from idle, this usually
          takes about a minute.
        </p>
        <button
          type="button"
          className="auth-button auth-button-secondary"
          onClick={handleCheckAgain}
        >
          Check again
        </button>
      </section>
    );
  }

  if (status === "authenticated" && session !== null) {
    return (
      <section className="auth-card" aria-labelledby="auth-account-heading">
        <h2 id="auth-account-heading" className="auth-heading">
          Signed in
        </h2>
        <dl className="auth-details">
          <div>
            <dt>Name</dt>
            <dd>{session.user.display_name}</dd>
          </div>
          <div>
            <dt>Email</dt>
            <dd>{session.user.email}</dd>
          </div>
          <div>
            <dt>Session expires</dt>
            <dd>{formatExpiry(session.expires_at)}</dd>
          </div>
        </dl>
        <p className="auth-note">
          Organization and workspace switching will be available in a future update.
        </p>
        {errorMessage !== null && (
          <p className="auth-error" role="alert">
            Error: {errorMessage}
          </p>
        )}
        <button
          type="button"
          className="auth-button auth-button-secondary"
          onClick={() => void handleLogout()}
          disabled={submitting}
        >
          {submitting ? "Signing out..." : "Sign out"}
        </button>
      </section>
    );
  }

  return (
    <section className="auth-card" aria-labelledby="auth-signin-heading">
      <h2 id="auth-signin-heading" className="auth-heading">
        Sign in
      </h2>
      <p className="auth-note">Public registration is disabled in demo mode.</p>
      {errorMessage !== null && (
        <p className="auth-error" role="alert">
          Error: {errorMessage}
        </p>
      )}
      <form className="auth-form" onSubmit={(event) => void handleLoginSubmit(event)}>
        <div className="auth-field">
          <label htmlFor="auth-email" className="auth-label">
            Email
          </label>
          <input
            id="auth-email"
            name="email"
            type="email"
            className="auth-input"
            autoComplete="email"
            maxLength={254}
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            disabled={submitting}
          />
        </div>
        <div className="auth-field">
          <label htmlFor="auth-password" className="auth-label">
            Password
          </label>
          <input
            id="auth-password"
            name="password"
            type="password"
            className="auth-input"
            autoComplete="current-password"
            maxLength={128}
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            disabled={submitting}
          />
        </div>
        <button type="submit" className="auth-button auth-button-primary" disabled={submitting}>
          {submitting ? "Signing in..." : "Sign in"}
        </button>
      </form>
    </section>
  );
}
