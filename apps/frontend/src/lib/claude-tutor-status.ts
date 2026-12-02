// P2-12-D-18: whether the API reports the grounded Claude tutor, read by the backend proxy before it forwards a tutor
// turn. The API's /health carries "claude_tutor": "grounded" only while a tutor turn may wait for Claude (the mode is
// grounded and not expired); with the mode off the field is absent and /health is what it was before. The report is
// read at most once per CLAUDE_TUTOR_STATUS_TTL_MS, each read bounded by CLAUDE_TUTOR_STATUS_TIMEOUT_MS, whether it
// succeeds or fails: a failed read (unreachable, slow, not JSON) keeps the last report, or with none takes the tutor as
// not grounded (the proxy's default 8 s, as before), and is cached for the same TTL, so while /health is degraded at
// most one tutor turn a minute waits for a status read and the rest are forwarded at once.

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
    const grounded = claudeTutorStatus?.grounded ?? false;
    claudeTutorStatus = { grounded, checkedAt: now };
    return grounded;
  } finally {
    clearTimeout(timeout);
  }
}

export function resetClaudeTutorStatus(): void {
  claudeTutorStatus = null;
}
