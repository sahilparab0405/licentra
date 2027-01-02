import { useCallback, useEffect, useState } from "react";

import type { AuthSession } from "../api/auth";
import { ServerWakeNotice } from "../components/ServerWakeNotice";
import { AuthPanel } from "../features/auth/AuthPanel";
import { ReviewWorkspace } from "../features/review/ReviewWorkspace";
import { RightsInventory } from "../features/rights/RightsInventory";
import { buildHomePath, parseRoute, type AppRoute } from "../lib/routes";

function readCurrentRoute(): AppRoute {
  if (typeof window === "undefined") {
    return { kind: "home" };
  }
  return parseRoute(window.location.pathname, window.location.search);
}

export function App() {
  const [wakeSignal, setWakeSignal] = useState(0);
  const [session, setSession] = useState<AuthSession | null>(null);
  const [route, setRoute] = useState<AppRoute>(() => readCurrentRoute());
  const [routeVersion, setRouteVersion] = useState(0);

  const handleServerReady = useCallback(() => {
    setWakeSignal((previous) => previous + 1);
  }, []);

  const handleSessionChange = useCallback((nextSession: AuthSession | null) => {
    setSession(nextSession);
  }, []);

  const handleUnauthenticated = useCallback(() => {
    setSession(null);
  }, []);

  const navigate = useCallback((path: string) => {
    if (typeof window !== "undefined") {
      window.history.pushState(null, "", path);
      setRoute(parseRoute(window.location.pathname, window.location.search));
      setRouteVersion((version) => version + 1);
    }
  }, []);

  const handleBackHome = useCallback(() => {
    navigate(buildHomePath());
  }, [navigate]);

  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    const handlePopState = () => {
      setRoute(parseRoute(window.location.pathname, window.location.search));
      setRouteVersion((version) => version + 1);
    };
    window.addEventListener("popstate", handlePopState);
    return () => {
      window.removeEventListener("popstate", handlePopState);
    };
  }, []);

  const isWideView =
    (route.kind === "agreement_review" || route.kind === "rights_inventory") && session !== null;

  return (
    <main className={`app-shell${isWideView ? " app-shell-wide" : ""}`}>
      <header className="app-header">
        <h1 className="app-title">Licentra</h1>
        <p className="app-tagline">Creator usage-rights management platform.</p>
      </header>
      <ServerWakeNotice onReady={handleServerReady} />

      {route.kind === "not_found" ? (
        <section className="auth-card" role="alert">
          <h2 className="auth-heading">Page not found</h2>
          <p className="auth-copy">The requested route ({route.pathname}) does not exist.</p>
          <button
            type="button"
            className="auth-button auth-button-secondary"
            onClick={handleBackHome}
          >
            Back home
          </button>
        </section>
      ) : route.kind === "agreement_review" && session !== null ? (
        <ReviewWorkspace
          key={route.agreementId}
          agreementId={route.agreementId}
          urlDocumentId={route.documentId}
          invalidUrlDocumentId={route.invalidDocumentId}
          routeVersion={routeVersion}
          session={session}
          onUnauthenticated={handleUnauthenticated}
          onNavigate={navigate}
          onBackHome={handleBackHome}
        />
      ) : route.kind === "rights_inventory" && session !== null ? (
        <RightsInventory
          initialAgreementId={route.agreementId}
          invalidAgreementId={route.invalidAgreementId}
          initialCategory={route.category}
          routeVersion={routeVersion}
          onUnauthenticated={handleUnauthenticated}
          onNavigate={navigate}
          onBackHome={handleBackHome}
        />
      ) : (
        <AuthPanel wakeSignal={wakeSignal} onSessionChange={handleSessionChange} />
      )}
    </main>
  );
}
