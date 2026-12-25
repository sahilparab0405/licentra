import { ServerWakeNotice } from "../components/ServerWakeNotice";

export function App() {
  return (
    <main className="app-shell">
      <h1>Licentra</h1>
      <p>Creator usage-rights management platform.</p>
      <ServerWakeNotice />
    </main>
  );
}
