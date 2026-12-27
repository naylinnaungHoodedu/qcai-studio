import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import test from "node:test";
import type { TestContext } from "node:test";
import { fileURLToPath } from "node:url";

import ts from "typescript";

import { chatWithTeachingAssistant, fetchCourseOverview, fetchCourseProgress, fetchMe, fetchModule, submitSupportRequest } from "../src/lib/api";
import * as apiErrors from "../src/lib/api-errors";
import * as unanswered from "../src/lib/unanswered";
import * as assistantChat from "../src/lib/assistant-chat";
import * as auth from "../src/lib/auth";
import * as tutorSubmission from "../src/lib/tutor-submission";

// A read of the API lasts at most ANSWER_LIMIT_MS, on the server and in the browser (lib/api.ts). The clock is the test's.

const LIMIT_MS = 15_000;
const isTimeOut = (error: unknown) =>
  error instanceof TypeError && error instanceof unanswered.TimedOutError && error.message === "The API did not answer within 15 seconds, so the request timed out.";

type Call = { url: string; init: RequestInit };

// Stubs fetch and the clock for one test. `answer` may never settle, as with a stalled API.
function stubApi(t: TestContext, answer: (init: RequestInit) => Promise<Response>): Call[] {
  const calls: Call[] = [];
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(globalThis, "fetch", (input: RequestInfo | URL, init: RequestInit = {}) => {
    calls.push({ url: String(input), init });
    return answer(init);
  });
  return calls;
}

const stalled = () => new Promise<Response>(() => {});
const turn = () => new Promise<void>((done) => setImmediate(done));

// The state of a read once the pending work of this turn is done, without waiting for the read itself.
function watch(read: Promise<unknown>) {
  const seen: { state: "pending" | "resolved" | "rejected"; value?: unknown } = { state: "pending" };
  read.then(
    (value) => Object.assign(seen, { state: "resolved", value }),
    (value) => Object.assign(seen, { state: "rejected", value }),
  );
  return seen;
}

async function untilSent(calls: Call[], count = 1) {
  for (let turns = 0; calls.length < count && turns < 10_000; turns += 1) await turn();
  assert.equal(calls.length, count);
  await turn();
}

for (const [name, read] of [["public", fetchCourseOverview], ["private", fetchCourseProgress]] as const) {
  test(`a stalled ${name} read on the server fails at the limit, as a network failure does`, async (t) => {
    const calls = stubApi(t, stalled);
    const seen = watch(read());
    await untilSent(calls);
    t.mock.timers.tick(LIMIT_MS - 1);
    await turn();
    assert.equal(seen.state, "pending", "an API that is starting still has time to answer");
    t.mock.timers.tick(1);
    await turn();
    assert.equal(seen.state, "rejected");
    assert.ok(isTimeOut(seen.value), String(seen.value));
  });
}

test("the limit also covers an answer whose body stalls", async (t) => {
  const calls = stubApi(t, async () => new Response(new ReadableStream(), { status: 200 }));
  const seen = watch(fetchCourseOverview());
  await untilSent(calls);
  t.mock.timers.tick(LIMIT_MS);
  await turn();
  assert.equal(seen.state, "rejected");
  assert.ok(isTimeOut(seen.value), String(seen.value));
});

test("a server read passes no signal, so Next.js still shares and caches it", async (t) => {
  // Next.js runs a read with a signal once per caller instead of once per render (next/dist/server/lib/dedupe-fetch.js).
  const calls = stubApi(t, async () => Response.json({}));
  await fetchModule("module-1");
  await fetchCourseProgress();
  assert.deepEqual(calls.map(({ init }) => init.signal ?? null), [null, null]);
  assert.deepEqual(calls[0].init.next, { revalidate: 300 });
  assert.equal(calls[0].init.cache, undefined);
  assert.equal(calls[1].init.cache, "no-store");
});

test("an answer in time is returned, an error in time is kept, and neither leaves a timer behind", async (t) => {
  let next: () => Promise<Response> = async () => Response.json({ id: "course" });
  stubApi(t, () => next());
  const cleared = t.mock.method(globalThis, "clearTimeout");
  assert.deepEqual(await fetchCourseOverview(), { id: "course" });
  assert.equal(cleared.mock.callCount(), 1);
  next = async () => Response.json({ detail: "Module not found." }, { status: 404 });
  await assert.rejects(fetchModule("none"), (error: unknown) =>
    error instanceof apiErrors.ApiError && error.status === 404 && error.message === "Module not found.");
  assert.equal(cleared.mock.callCount(), 2);
  const failure = new TypeError("fetch failed");
  next = async () => { throw failure; };
  await assert.rejects(fetchCourseOverview(), (error: unknown) => error === failure);
  assert.equal(cleared.mock.callCount(), 3);
});

test("a request that changes data is not cut, on the server either", async (t) => {
  const calls = stubApi(t, stalled);
  const seen = watch(submitSupportRequest({ name: "A", email: "a@example.test", request_type: "product", message: "Hello" }));
  await untilSent(calls);
  t.mock.timers.tick(LIMIT_MS * 10);
  await turn();
  assert.equal(seen.state, "pending");
});

for (const [name, read, path, state, answer] of [
  ["read", fetchCourseProgress, "/content/progress", "rejected", stalled],
  ["read whose body stalls", fetchCourseProgress, "/content/progress", "rejected", async () => new Response(new ReadableStream(), { status: 200 })],
  ["read of the session", fetchMe, "/auth/me", "rejected", stalled],
  ["save", () => submitSupportRequest({ name: "A", email: "a@example.test", request_type: "product", message: "Hello" }), "/support/requests", "pending", stalled],
  ["question to the tutor", () => chatWithTeachingAssistant({ message: "Hello" }), "/assistant/chat", "pending", stalled],
] as const) test(`a ${name} in the browser has ${state === "pending" ? "no limit" : "the same limit"}`, async (t) => {
  const page = globalThis as unknown as { window?: unknown; document?: unknown };
  page.window = Object.assign(new EventTarget(), { location: { pathname: "/account" } });
  page.document = { cookie: "" };
  t.after(() => {
    delete page.window;
    delete page.document;
  });
  const calls = stubApi(t, answer);
  const seen = watch(read());
  await untilSent(calls);
  assert.equal(calls[0].url, `/api/backend${path}`);
  assert.equal(calls[0].init.signal, undefined);
  t.mock.timers.tick(LIMIT_MS - 1);
  await turn();
  assert.equal(seen.state, "pending");
  t.mock.timers.tick(LIMIT_MS * 10);
  await turn();
  assert.equal(seen.state, state);
});

// No exported read takes a signal yet and lib/api.ts keeps its export list, so this runs the module's own apiFetch.
type ApiFetch = (path: string, options: RequestInit & { cacheMode?: "public" | "private" }) => Promise<unknown>;
function loadApiFetch(): ApiFetch {
  const file = resolve(dirname(fileURLToPath(import.meta.url)), "../src/lib/api.ts");
  const modules: Record<string, unknown> = {
    "./tutor-submission": tutorSubmission,
    "@/lib/assistant-chat": assistantChat,
    "@/lib/api-errors": apiErrors,
    "@/lib/unanswered": unanswered,
    "@/lib/auth": auth,
  };
  const nodeRequire = createRequire(file);
  const { outputText } = ts.transpileModule(`${readFileSync(file, "utf8")}\nexport { apiFetch };\n`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exported: { apiFetch?: ApiFetch } = {};
  new Function("require", "exports", outputText)((id: string) => modules[id] ?? nodeRequire(id), exported);
  assert.ok(exported.apiFetch);
  return exported.apiFetch;
}

test("a caller's own signal still ends a server read, and the limit holds beside it", async (t) => {
  const apiFetch = loadApiFetch();
  const caller = new AbortController();
  const calls = stubApi(t, (init) => new Promise((_answer, reject) => {
    init.signal?.addEventListener("abort", () => reject(init.signal?.reason));
  }));
  const stopped = watch(apiFetch("/content/course", { cacheMode: "public", signal: caller.signal }));
  await untilSent(calls);
  assert.equal(calls[0].init.signal, caller.signal);
  const reason = new Error("The caller stopped.");
  caller.abort(reason);
  await turn();
  assert.deepEqual(stopped, { state: "rejected", value: reason });

  const limited = watch(apiFetch("/content/course", { cacheMode: "public", signal: new AbortController().signal }));
  await untilSent(calls, 2);
  t.mock.timers.tick(LIMIT_MS);
  await turn();
  assert.equal(limited.state, "rejected");
  assert.ok(isTimeOut(limited.value), String(limited.value));
});
