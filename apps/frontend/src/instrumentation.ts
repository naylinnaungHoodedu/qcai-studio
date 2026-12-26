// Runs once when a Next.js server starts, before it serves a request (plan Phase 1, item I). On the
// production Node.js server, console output becomes one JSON line per call (src/lib/server-log.ts), so the
// platform keeps each entry whole and reads its severity. Development keeps Next.js's readable output.
// The same server settles the status and the cache header of each page's document (src/lib/page-answer.ts).
export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME === "nodejs" && process.env.NODE_ENV === "production") {
    const { installJsonConsole } = await import("./lib/server-log");
    installJsonConsole();
    const { installPageAnswers } = await import("./lib/page-answer");
    installPageAnswers();
  }
}
