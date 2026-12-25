export const HEALTH_ENDPOINT = "/api/v1/healthz";
export const WAKE_NOTICE_DELAY_MS = 2_500;
export const REQUEST_TIMEOUT_MS = 10_000;
export const RETRY_DELAYS_MS = [2_000, 4_000, 6_000, 8_000, 10_000] as const;
export const MAX_ATTEMPTS = 10;
export const MAX_CYCLE_DURATION_MS = 90_000;

export function getRetryDelayMs(failedAttempt: number): number {
  const index = Math.min(Math.max(failedAttempt - 1, 0), RETRY_DELAYS_MS.length - 1);
  return RETRY_DELAYS_MS[index];
}

export async function checkHealth(signal?: AbortSignal): Promise<boolean> {
  try {
    const response = await fetch(HEALTH_ENDPOINT, {
      method: "GET",
      cache: "no-store",
      signal,
    });
    if (response.status !== 200) {
      return false;
    }
    const payload: unknown = await response.json();
    return (
      typeof payload === "object" &&
      payload !== null &&
      (payload as { status?: unknown }).status === "ok"
    );
  } catch {
    return false;
  }
}
