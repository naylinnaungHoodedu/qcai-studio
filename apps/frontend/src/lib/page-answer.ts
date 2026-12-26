import { AsyncLocalStorage } from "node:async_hooks";
import { subscribe } from "node:diagnostics_channel";
import type { IncomingMessage, ServerResponse } from "node:http";

// The HTTP answer of a page's document. A page streams: its loading state leaves with status 200 and the public cache
// header of next.config.ts before its reads of the API are done. So the status and the cache header are settled here, when
// the headers leave: a missing page is a 404, a failed one a 500, and a document is public only when it is no error and
// every read that its page named has succeeded by then. Only the status and that header change, never the body.
// Requests of the router (header "RSC") keep their own answer: it takes any status but 200 as a reason to load the
// document anew, which would end the loading states and Retry.
type Answer = { status: number; openReads: number; holds: Promise<unknown>[] };

const NOT_STORED = "private, no-cache, no-store, max-age=0, must-revalidate";
// How long the first byte waits for a page whose whole content comes from the API. A slower page streams its loading
// state, as before, with status 200 and not public.
export const PAGE_HOLD_MS = 500;
// The same for a page that shows its hero without the API: enough for an overview that is in the server's cache.
export const SHELL_HOLD_MS = 50;

// Next.js bundles the start-up hook and the pages apart, so the store is shared through globalThis.
const shared = globalThis as typeof globalThis & { __qcaiPageAnswer?: AsyncLocalStorage<Answer | undefined> };
const answers = (shared.__qcaiPageAnswer ??= new AsyncLocalStorage<Answer | undefined>());

function settleHeaders(response: ServerResponse, answer: Answer): void {
  const writeHead = response.writeHead as (...args: unknown[]) => ServerResponse;
  response.writeHead = function (this: ServerResponse, status: number, ...rest: unknown[]) {
    const settled = status === 200 ? answer.status : status;
    // s-maxage is what lets a shared cache store the page.
    if ((settled >= 400 || answer.openReads > 0) && String(this.getHeader("Cache-Control")).includes("s-maxage")) {
      this.setHeader("Cache-Control", NOT_STORED);
    }
    return writeHead.call(this, settled, ...rest);
  } as typeof response.writeHead;
}

// Called once, when the server starts. The channel is Node's own; it speaks before the request is handled.
export function installPageAnswers(): void {
  subscribe("http.server.request.start", (message) => {
    const { request, response } = message as { request: IncomingMessage; response: ServerResponse };
    const answer = request.headers.rsc === undefined ? { status: 200, openReads: 0, holds: [] } : undefined;
    if (answer) {
      settleHeaders(response, answer);
    }
    answers.enterWith(answer);
  });
}

// Names a read that the page shows. The first byte waits for it up to `holdMs`. Gives the same promise back.
export function shownRead<T>(read: Promise<T>, holdMs: number): Promise<T> {
  const answer = answers.getStore();
  if (answer) {
    answer.openReads += 1;
    const done = read.then(
      () => void (answer.openReads -= 1),
      () => undefined, // A failed read stays open: the document is not public.
    );
    let timer: ReturnType<typeof setTimeout>;
    const limit = new Promise((resolve) => (timer = setTimeout(resolve, holdMs)));
    answer.holds.push(Promise.race([done, limit]).finally(() => clearTimeout(timer)));
  }
  return read;
}

// Names the read that the whole page is made of: null is a missing page, a failure is an error page.
export function pageOf<T>(read: Promise<T | null>): Promise<T | null> {
  const answer = answers.getStore();
  if (answer) {
    void read.then(
      (value) => void (value === null && (answer.status = 404)),
      () => void (answer.status = 500),
    );
  }
  return shownRead(read, PAGE_HOLD_MS);
}

// Called before notFound() by a page that knows without a read that it does not exist.
export function answerMissing(): void {
  const answer = answers.getStore();
  if (answer) {
    answer.status = 404;
  }
}

// Called by a page that renders in one go, before its headers leave, when a read that it shows failed or is late.
export function answerNotStored(): void {
  const answer = answers.getStore();
  if (answer) {
    answer.openReads += 1;
  }
}

// Stands beside the page in the root layout, outside every loading boundary, so the first byte waits for it. The page is
// rendered first and names its reads at once; a turn of the event loop later they are all here.
export async function PageAnswerHold(): Promise<null> {
  const answer = answers.getStore();
  if (answer) {
    await new Promise((resolve) => setImmediate(resolve));
    await Promise.all(answer.holds);
  }
  return null;
}
