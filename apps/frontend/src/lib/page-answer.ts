import { AsyncLocalStorage } from "node:async_hooks";
import { subscribe } from "node:diagnostics_channel";
import type { IncomingMessage, ServerResponse } from "node:http";

import { PUBLIC_PAGE, WAITING_PAGE } from "./page-cache";

// The HTTP answer of a page's document. A page streams: its loading state can leave with status 200 before its reads of
// the API are done. So the status and the cache header are settled here, when the headers leave: a page known by then to
// be missing is a 404, a failed one a 500. A page that shows a read starts as not stored (next.config.ts). It becomes
// public only when it is a 200, has named its reads and all of them have succeeded by then, so a page names all its reads
// at the same time. An answer that sets a cookie is never public: a shared cache could give one visitor's guest identity
// (src/proxy.ts) to all later ones. An answer that may not be stored always says no-store: without that word a cache may
// keep it, also when the header is absent or gives only an age. Only the status and that header change, never the body.
// Requests of the router (header "RSC") keep their own answer: it takes any status but 200 as a reason to load the
// document anew, which would end the loading states and Retry.
type Answer = { status: number; named: boolean; openReads: number; holds: Promise<unknown>[] };

const NOT_STORED = "private, no-cache, no-store, max-age=0, must-revalidate";
// How long the first byte waits for a page whose whole content comes from the API. A slower page streams its loading
// state, as before, with status 200 and not public. The lesson page is the exception: it has no loading state, so its first
// byte waits for the lesson itself, without this limit, and always carries its true status.
export const PAGE_HOLD_MS = 500;
// The same for a page that shows its hero without the API: enough for an overview that is in the server's cache.
export const SHELL_HOLD_MS = 50;

// Next.js bundles the start-up hook and the pages apart, so the store is shared through globalThis.
const shared = globalThis as typeof globalThis & { __qcaiPageAnswer?: AsyncLocalStorage<Answer | undefined> };
const answers = (shared.__qcaiPageAnswer ??= new AsyncLocalStorage<Answer | undefined>());

// Changes values among the headers given to writeHead: an object, a flat array or an array of pairs. `change` gets each
// name in lower case. Pairs become a flat array: Node.js takes pairs only when no header was set before.
function changeHeaders(headers: object, change: (name: string, value: unknown) => unknown): object {
  const changed = (name: unknown, value: unknown) => change(String(name).toLowerCase(), value);
  if (!Array.isArray(headers)) {
    return Object.fromEntries(Object.entries(headers).map(([name, value]) => [name, changed(name, value)]));
  }
  const flat = Array.isArray(headers[0]) ? headers.flat() : headers;
  return flat.map((item, index) => (index % 2 === 1 ? changed(flat[index - 1], item) : item));
}

// Whether a Cache-Control value itself forbids storing: "no-store" as a directive of its own, not as a part of another
// name or inside a quoted text, and nothing beside it that invites a shared cache.
function saysNoStore(value: string): boolean {
  const directives = value.replace(/"(?:\\.|[^"\\])*"?/g, '""').toLowerCase().split(",").map((directive) => directive.trim());
  return directives.includes("no-store") && !directives.some((directive) => /^(?:public|s-maxage)\b/.test(directive));
}

function settleHeaders(response: ServerResponse, answer: Answer): void {
  const writeHead = response.writeHead as (...args: unknown[]) => ServerResponse;
  response.writeHead = function (this: ServerResponse, status: number, ...rest: unknown[]) {
    const settled = status === 200 ? answer.status : status;
    const before = this.getHeader("Cache-Control");
    const waiting = before === WAITING_PAGE;
    const changeGiven = (change: (name: string, value: unknown) => unknown) =>
      rest.map((item) => (item && typeof item === "object" ? changeHeaders(item, change) : item));
    let setsCookie = this.hasHeader("Set-Cookie");
    changeGiven((name) => void (setsCookie ||= name === "set-cookie"));
    const mayBeStored =
      settled < 400 && !setsCookie && answer.openReads === 0 && (!waiting || (settled === 200 && answer.named));
    // A value that already says no-store keeps its own words: they can ask for more.
    const change = (value: string) => (mayBeStored || saysNoStore(value) ? value : NOT_STORED);
    if (before !== undefined || !mayBeStored) {
      this.setHeader("Cache-Control", change(waiting ? PUBLIC_PAGE : String(before)));
    }
    // Headers given to writeHead win over those set before, so they are held to the same rule.
    const given = changeGiven((name, value) => (name === "cache-control" ? change(String(value)) : value));
    return writeHead.call(this, settled, ...given);
  } as typeof response.writeHead;
}

// Called once, when the server starts. The channel is Node's own; it speaks before the request is handled.
export function installPageAnswers(): void {
  subscribe("http.server.request.start", (message) => {
    const { request, response } = message as { request: IncomingMessage; response: ServerResponse };
    const answer = request.headers.rsc === undefined ? { status: 200, named: false, openReads: 0, holds: [] } : undefined;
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
    answer.named = true;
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

// Called by a page that renders in one go, before its headers leave: whether every read that it shows succeeded in time.
export function answerReads(succeeded: boolean): void {
  const answer = answers.getStore();
  if (answer) {
    answer.named = true;
    answer.openReads += succeeded ? 0 : 1;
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
