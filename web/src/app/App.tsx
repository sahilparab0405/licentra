import { useCallback, useState } from "react";

import { ServerWakeNotice } from "../components/ServerWakeNotice";
import { AuthPanel } from "../features/auth/AuthPanel";

export function App() {
  const [wakeSignal, setWakeSignal] = useState(0);

  const handleServerReady = useCallback(() => {
    setWakeSignal((previous) => previous + 1);
  }, []);

  return (
    <main className="app-shell">
      <header className="app-header">
        <h1 className="app-title">Licentra</h1>
        <p className="app-tagline">Creator usage-rights management platform.</p>
      </header>
      <ServerWakeNotice onReady={handleServerReady} />
      <AuthPanel wakeSignal={wakeSignal} />
    </main>
  );
}
