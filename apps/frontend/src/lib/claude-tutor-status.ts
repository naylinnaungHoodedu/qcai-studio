// P2-12-D-18: whether the API reports the grounded Claude tutor, read by the backend proxy before it forwards a tutor
// turn. The API's /health carries "claude_tutor": "grounded" only while a tutor turn may wait for Claude (the mode is
// grounded and not expired); with the mode off the field is absent and /health is what it was before. The report is
// read at most once per CLAUDE_TUTOR_STATUS_TTL_MS, each read bounded by CLAUDE_TUTOR_STATUS_TIMEOUT_MS; a failed read
// keeps the last report, and with none the tutor is taken as not grounded (the proxy's default 8 s, as before).

export const CLAUDE_TUTOR_STATUS_TTL_MS = 60000;
export const CLAUDE_TUTOR_STATUS_TIMEOUT_MS = 2000;

let claudeTutorStatus: { grounded: boolean; checkedAt: number } | null = null;

export async function claudeTutorReportedGrounded(apiBaseUrl: string, now: number = Date.now()): Promise<boolean> {
  if (claudeTutorStatus && now - claudeTutorStatus.checkedAt < CLAUDE_TUTOR_STATUS_TTL_MS) {
    return claudeTutorStatus.grounded;
  }
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), CLAUDE_TUTOR_STATUS_TIMEOUT_MS);
  try {
    const response = await fetch(`${apiBaseUrl.replace(/\/$/, "")}/health`, {
      method: "GET",
      cache: "no-store",
      signal: controller.signal,
    });
    const body = response.ok ? ((await response.json()) as { claude_tutor?: unknown } | null) : null;
    const grounded = body?.claude_tutor === "grounded";
    claudeTutorStatus = { grounded, checkedAt: now };
    return grounded;
  } catch {
    return claudeTutorStatus?.grounded ?? false;
  } finally {
    clearTimeout(timeout);
  }
}

export function resetClaudeTutorStatus(): void {
  claudeTutorStatus = null;
}
