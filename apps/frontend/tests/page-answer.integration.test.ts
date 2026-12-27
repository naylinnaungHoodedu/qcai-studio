import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { NextRequest } from "next/server";
import { getPathMatch } from "next/dist/shared/lib/router/utils/path-match";

import nextConfig from "../next.config";
import AboutPage from "../src/app/about/page";
import FlashcardsPage from "../src/app/flashcards/[lessonSlug]/page";
import LessonPage from "../src/app/lessons/[slug]/page";
import ModulePage from "../src/app/modules/[slug]/page";
import QuizPage from "../src/app/quiz/[lessonSlug]/page";
import SimulationPage from "../src/app/simulations/[slug]/page";
import AcademySimulationPage from "../src/app/simulations/subjects/[subjectSlug]/[simulationSlug]/page";
import AcademySubjectPage from "../src/app/simulations/subjects/[subjectSlug]/page";
import SyllabusPage from "../src/app/syllabus/page";
import { installPageAnswers, PAGE_HOLD_MS, PageAnswerHold, pageOf, SHELL_HOLD_MS, shownRead } from "../src/lib/page-answer";
import { proxy } from "../src/proxy";

// The status and the cache header of a page's document. A page streams its loading state before its reads of the API are
// done, so an error page and a missing page left with status 200 and could be stored by a shared cache. The tests send
// each page through a real Node.js server that does what Next.js does: the header of next.config.ts first, the page and the
// hold of the root layout side by side, the first bytes when the hold ends, then the rest.

// The status page reads the field budget only for a deployed build, and takes the build id when its module loads.
const BUILD = "a".repeat(40);
process.env.NEXT_PUBLIC_BUILD_SHA = BUILD;
const statusPage: Page = async () => (await import("../src/app/status/page")).default();

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const source = (path: string) => readFileSync(resolve(ROOT, path), "utf8").replace(/\r\n/g, "\n");
const PUBLIC = "public, max-age=0, s-maxage=300, stale-while-revalidate=86400";
const NOT_STORED = "private, no-cache, no-store, max-age=0, must-revalidate";

const LESSON = { slug: "b", title: "T", summary: "S", flashcards: [], quiz_questions: [] };
const MODULE = {
  module: { slug: "b", title: "T", summary: "S", learning_goals: [], source_highlights: [] },
  lessons: [],
};
const COURSE = { title: "T", summary: "S", modules: [], source_assets: [] };
const FULL_LESSON = {
  ...LESSON, module_slug: "m", key_ideas: [], key_notes: [], formulas: [], learner_questions: [], sections: [],
  source_assets: [], video_asset: null, chapters: [], related_lessons: [],
};
const BUDGET = {
  build: BUILD, window_days: 7, required_window_days: 7, days_with_samples: 0, window_complete: false, min_samples: 100,
  provisional: true, cells: [],
};

type Page = () => Promise<unknown>;
type Api = (path: string) => Promise<Response>;
const quiz = (lessonSlug: string): Page => () => QuizPage({ params: Promise.resolve({ lessonSlug }) });
const flashcards = (lessonSlug: string): Page => () => FlashcardsPage({ params: Promise.resolve({ lessonSlug }) });
const modulePage = (slug: string): Page => () => ModulePage({ params: Promise.resolve({ slug }) });
const answers = (status: number, body: unknown = { detail: "No." }): Api => async () => Response.json(body, { status });
const never: Api = () => new Promise(() => undefined);
const wait = (ms: number) => new Promise((done) => setTimeout(done, ms));

// The Cache-Control header that next.config.ts gives a document at `path`, matched as Next.js matches it.
async function configured(path: string): Promise<string | undefined> {
  const rules = ((await nextConfig.headers?.()) ?? []).filter(({ source }) => getPathMatch(source, { strict: true })(path));
  return rules.flatMap(({ headers }) => headers).filter(({ key }) => key === "Cache-Control").at(-1)?.value;
}

installPageAnswers();

type Sent = { status: number; cache: string | null; ms: number };
// `path` gives the header of next.config.ts that the document starts with. `inOneGo` is a page without a loading boundary,
// as a lesson: nothing is sent before the page is rendered.
// `cookies` are set before the page is rendered, as src/proxy.ts does for a new visitor.
type Options = { cookies?: string[]; path?: string; headers?: Record<string, string>; ownStatus?: number; inOneGo?: boolean };

// Serves `page` once with the API answered by `api`; gives what the client sees when the headers arrive.
async function send(page: Page, api: Api, { path = "/modules/b", headers = {}, ownStatus, inOneGo = false, cookies }: Options = {}): Promise<Sent> {
  const cacheControl = await configured(path);
  assert.ok(cacheControl, path);
  const realFetch = globalThis.fetch;
  const server = http.createServer(async (_request, response) => {
    response.setHeader("Cache-Control", cacheControl);
    if (cookies) {
      response.setHeader("Set-Cookie", cookies);
    }
    const rendered = page().catch(() => undefined);
    await Promise.all([PageAnswerHold(), inOneGo ? rendered : undefined]);
    if (ownStatus) {
      response.statusCode = ownStatus;
    }
    response.write("the loading state");
    response.end();
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    api(new URL(String(input instanceof Request ? input.url : input)).pathname)) as typeof fetch;
  try {
    const started = Date.now();
    return await new Promise<Sent>((done, fail) => {
      http
        .get({ host: "127.0.0.1", port: (server.address() as AddressInfo).port, agent: false, headers, timeout: 5000 }, (response) => {
          response.resume();
          done({ status: response.statusCode ?? 0, cache: response.headers["cache-control"] ?? null, ms: Date.now() - started });
        })
        .on("timeout", () => fail(new Error("no answer within 5 seconds")))
        .on("error", fail);
    });
  } finally {
    globalThis.fetch = realFetch;
    server.closeAllConnections();
    server.close();
  }
}
const seen = ({ status, cache }: Sent) => ({ status, cache });

for (const [name, page, answer] of [
  ["the module page", modulePage, MODULE],
  ["the quiz", quiz, LESSON],
  ["the flashcards", flashcards, LESSON],
] as const) {
  test(`${name}: 200 and public when the read succeeds, 404 for a missing one, 500 for a failure`, async () => {
    const good = await send(page("b"), answers(200, answer));
    assert.deepEqual(seen(good), { status: 200, cache: PUBLIC });
    assert.ok(good.ms < PAGE_HOLD_MS - 50, `the first byte leaves once the read is done: ${good.ms}`);
    assert.deepEqual(seen(await send(page("b"), answers(404))), { status: 404, cache: NOT_STORED });
    assert.deepEqual(seen(await send(page("b%2Fnotes"), answers(200, answer))), { status: 404, cache: NOT_STORED });
    for (const code of [500, 503, 429]) {
      assert.deepEqual(seen(await send(page("b"), answers(code))), { status: 500, cache: NOT_STORED }, String(code));
    }
    const network: Api = () => Promise.reject(new TypeError("fetch failed"));
    assert.deepEqual(seen(await send(page("b"), network)), { status: 500, cache: NOT_STORED });
  });
}

test("the syllabus is a 500 when the course cannot be read, though the page itself shows the message", async () => {
  assert.deepEqual(seen(await send(SyllabusPage, answers(200, COURSE), { path: "/syllabus" })), { status: 200, cache: PUBLIC });
  assert.deepEqual(seen(await send(SyllabusPage, answers(503), { path: "/syllabus" })), { status: 500, cache: NOT_STORED });
});

test("a simulation or a subject that does not exist is a 404 without a read", async () => {
  const pages: Page[] = [
    () => SimulationPage({ params: Promise.resolve({ slug: "nope" }) }),
    () => AcademySubjectPage({ params: Promise.resolve({ subjectSlug: "nope" }) }),
    () => AcademySimulationPage({ params: Promise.resolve({ subjectSlug: "nope", simulationSlug: "nope" }) }),
  ];
  for (const page of pages) {
    assert.deepEqual(seen(await send(page, never)), { status: 404, cache: NOT_STORED });
  }
});

test("the status page keeps status 200, and is stored only when all three of its reads succeeded", async () => {
  await statusPage().catch(() => undefined); // Loads the module, so that no case below is timed with it.
  const failing = (end: string): Api => async (path) => Response.json(BUDGET, { status: path.endsWith(end) ? 503 : 200 });
  assert.deepEqual(seen(await send(statusPage, answers(200, BUDGET), { path: "/status" })), { status: 200, cache: PUBLIC });
  for (const end of ["/health", "/summary", "/budget"]) {
    assert.deepEqual(seen(await send(statusPage, failing(end), { path: "/status" })), { status: 200, cache: NOT_STORED }, end);
  }
  const late: Api = (path) => (path.endsWith("/budget") ? never(path) : answers(200, BUDGET)(path));
  assert.deepEqual(seen(await send(statusPage, late, { path: "/status" })), { status: 200, cache: NOT_STORED });
});

test("the about page keeps status 200, and is stored only when the course overview was read", async () => {
  assert.deepEqual(seen(await send(AboutPage, answers(200, COURSE), { path: "/about" })), { status: 200, cache: PUBLIC });
  assert.deepEqual(seen(await send(AboutPage, answers(503), { path: "/about" })), { status: 200, cache: NOT_STORED });
  assert.deepEqual(seen(await send(AboutPage, never, { path: "/about" })), { status: 200, cache: NOT_STORED });
});

test("a lesson whose course overview failed or is late keeps status 200 and is not stored", async () => {
  const lesson: Page = () => LessonPage({ params: Promise.resolve({ slug: "b" }) });
  const withCourse = (course: Api): Api => (path) => (path.endsWith("/course") ? course(path) : answers(200, FULL_LESSON)(path));
  const sent = async (course: Api) => seen(await send(lesson, withCourse(course), { path: "/lessons/b", inOneGo: true }));
  assert.deepEqual(await sent(answers(200, COURSE)), { status: 200, cache: PUBLIC });
  assert.deepEqual(await sent(answers(503)), { status: 200, cache: NOT_STORED });
  assert.deepEqual(await sent(never), { status: 200, cache: NOT_STORED });
});

// src/proxy.ts gives a new visitor of a lesson a guest identity. A shared cache could give a stored one to every visitor.
test("a document that sets a cookie is not stored; the same document without one is public", async () => {
  const lesson: Page = () => LessonPage({ params: Promise.resolve({ slug: "b" }) });
  const api: Api = (path) => answers(200, path.endsWith("/course") ? COURSE : FULL_LESSON)(path);
  const nothing: Page = async () => undefined;
  const guest = ["qcai_guest_token=t; Path=/; HttpOnly", "qcai_guest_csrf=c; Path=/"];
  for (const [page, path] of [[lesson, "/lessons/b"], [nothing, "/terms"]] as const) {
    const sent = async (cookies?: string[]) => seen(await send(page, api, { path, inOneGo: true, cookies }));
    assert.deepEqual(await sent(guest), { status: 200, cache: NOT_STORED }, path);
    assert.deepEqual(await sent(guest.slice(1)), { status: 200, cache: NOT_STORED }, path);
    assert.deepEqual(await sent(), { status: 200, cache: PUBLIC }, path);
  }
});

test("the first visit to a public page brings the guest cookie in a document that is not stored, and the next one brings none and is public", async () => {
  for (const path of ["/", "/terms", "/lessons/b", "/modules/b"]) {
    const visit = async (cookie = "") => {
      const answer = await proxy(new NextRequest(`https://qantumlearn.academy${path}`, { headers: { accept: "text/html", cookie } }));
      const cookies = answer.headers.getSetCookie();
      const document = await send(() => shownRead(Promise.resolve(), SHELL_HOLD_MS), answers(200), { path, cookies: cookies.length ? cookies : undefined });
      return { cookies, document: seen(document) };
    };
    const first = await visit();
    assert.deepEqual(first.cookies.map((item) => item.split("=")[0]).sort(), ["qcai_guest_csrf", "qcai_guest_token"], path);
    assert.deepEqual(first.document, { status: 200, cache: NOT_STORED }, path);
    const next = await visit(first.cookies.map((item) => item.split(";")[0]).join("; "));
    assert.deepEqual(next, { cookies: [], document: { status: 200, cache: PUBLIC } }, path);
  }
});

test("a page whose read is slow sends its loading state after the hold, and that document is not stored", async () => {
  const slow = await send(quiz("b"), never);
  assert.deepEqual(seen(slow), { status: 200, cache: NOT_STORED });
  assert.ok(slow.ms >= PAGE_HOLD_MS - 20 && slow.ms < PAGE_HOLD_MS + 2000, String(slow.ms));
  assert.ok(PAGE_HOLD_MS <= 500 && SHELL_HOLD_MS <= 50, "a good page must not wait long for its first byte");
});

test("the overview and the modules hub are stored only once the course overview is known, and wait for it only briefly", async () => {
  const shell = (api: Api) => send(() => shownRead(api("/"), SHELL_HOLD_MS), api, { path: "/" });
  assert.deepEqual(seen(await shell(answers(200))), { status: 200, cache: PUBLIC });
  assert.deepEqual(seen(await shell(() => Promise.reject(new Error("down")))), { status: 200, cache: NOT_STORED });
  const slow = await shell(never);
  assert.deepEqual(seen(slow), { status: 200, cache: NOT_STORED });
  assert.ok(slow.ms < SHELL_HOLD_MS + 400, String(slow.ms));
  // These two pages read inside Suspense boundaries of their own, so their source is checked.
  for (const path of ["src/app/page.tsx", "src/app/modules/page.tsx"]) {
    assert.ok(source(path).includes("cache(() => shownRead(fetchCourseOverview(), SHELL_HOLD_MS).catch(() => null));"), path);
  }
});

test("an error status that Next.js sets itself, as for a lesson, is kept and never stored", async () => {
  const nothing: Page = async () => undefined;
  const path = "/terms"; // A page without a read.
  for (const ownStatus of [404, 500]) {
    assert.deepEqual(seen(await send(nothing, never, { path, ownStatus })), { status: ownStatus, cache: NOT_STORED });
  }
  assert.deepEqual(seen(await send(nothing, never, { path })), { status: 200, cache: PUBLIC });
  assert.deepEqual(seen(await send(nothing, never, { path, ownStatus: 308 })), { status: 308, cache: PUBLIC });
});

// The router loads the whole document anew when its own request is not a 200, which would end Retry and the loading states.
test("a request of the router keeps status 200 and is not held", async () => {
  for (const [slug, api] of [["b", answers(404)], ["b", answers(503)], ["b", never]] as const) {
    const sent = await send(quiz(slug), api, { headers: { rsc: "1" } });
    assert.equal(sent.status, 200);
    assert.ok(sent.ms < PAGE_HOLD_MS - 50, String(sent.ms));
  }
});

test("requests served at the same time do not share their answers", async () => {
  const cases: Array<[Page, number]> = [[quiz("b"), 200], [quiz("gone"), 404], [quiz("err"), 500], [modulePage("-b"), 404]];
  const api: Api = async (path) => {
    await new Promise((done) => setTimeout(done, 20));
    return path.endsWith("/gone") ? answers(404)(path) : path.endsWith("/err") ? answers(503)(path) : answers(200, LESSON)(path);
  };
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => api(new URL(String(input)).pathname)) as typeof fetch;
  const agent = new http.Agent({ keepAlive: true, maxSockets: 3 });
  const waiting = await configured("/modules/b");
  assert.ok(waiting);
  const server = http.createServer(async (request, response) => {
    response.setHeader("Cache-Control", waiting);
    void cases[Number(request.url?.slice(1))][0]().catch(() => undefined);
    await PageAnswerHold();
    response.end("x");
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  const { port } = server.address() as AddressInfo;
  try {
    await Promise.all(
      Array.from({ length: 24 }, (_, index) => index % cases.length).map(async (index) => {
        const [status, cache] = await new Promise<[number | undefined, string | undefined]>((done, fail) => {
          http
            .get({ agent, host: "127.0.0.1", port, path: `/${index}` }, (response) => {
              response.resume();
              response.on("end", () => done([response.statusCode, response.headers["cache-control"]]));
            })
            .on("error", fail);
        });
        assert.deepEqual([status, cache], [cases[index][1], cases[index][1] === 200 ? PUBLIC : NOT_STORED], String(index));
      }),
    );
  } finally {
    globalThis.fetch = realFetch;
    agent.destroy();
    server.close();
  }
});

// A page that names its read only after the first byte has left was sent with status 200 and the public header, also when
// the read then found nothing. The built Next.js 16.4.5 did that for the module page once its params were delayed.
test("a page that names its read too late, or never, is not stored", async () => {
  const lateBy = (ms: number, read: () => Promise<unknown>): Page => () => wait(ms).then(() => pageOf(read()));
  const reads = [async () => MODULE, async () => null, async () => Promise.reject(new Error("down"))];
  for (const path of ["/", "/about", "/modules", "/modules/b", "/lessons/b", "/syllabus", "/status"]) {
    for (const read of reads) {
      assert.deepEqual(seen(await send(lateBy(60, read), never, { path })), { status: 200, cache: NOT_STORED }, path);
    }
    assert.deepEqual(seen(await send(async () => undefined, never, { path })), { status: 200, cache: NOT_STORED }, path);
  }
  assert.deepEqual(seen(await send(lateBy(0, reads[0]), never, { inOneGo: true })), { status: 200, cache: PUBLIC });
});

test("a redirect of a page that waits for its reads is not stored", async () => {
  const sent = await send(() => pageOf(Promise.resolve(MODULE)), never, { ownStatus: 308 });
  assert.deepEqual(seen(sent), { status: 308, cache: NOT_STORED });
});

test("next.config.ts gives the public header only to pages without a read; the others wait for theirs", async () => {
  const pages = readdirSync(resolve(ROOT, "src/app"), { recursive: true, encoding: "utf8" })
    .map((file) => file.replaceAll("\\", "/"))
    .filter((file) => file === "page.tsx" || file.endsWith("/page.tsx"));
  const sorted: Record<string, string[]> = { public: [], waiting: [] };
  for (const file of pages) {
    const path = `/${file.replace(/\/?page\.tsx$/, "")}`;
    const cacheControl = await configured(path.replace(/\[\w+\]/g, "b"));
    if (cacheControl) {
      const text = source(`src/app/${file}`);
      const reads = /\bfetch(?:\(|[A-Z])/.test(text);
      assert.equal(cacheControl === PUBLIC, !reads, path);
      assert.equal(/\b(?:pageOf|shownRead|answerReads)\(/.test(text), reads, `${path} names its reads`);
      assert.ok(reads ? cacheControl.includes("no-store") : true, path);
      sorted[reads ? "waiting" : "public"].push(path);
    }
  }
  assert.deepEqual(sorted.waiting.sort(), ["/", "/about", "/lessons/[slug]", "/modules", "/modules/[slug]", "/status", "/syllabus"]);
  assert.deepEqual(sorted.public.sort(), [
    "/accessibility", "/attribution", "/privacy", "/simulations", "/support", "/terms", "/whats-new",
  ]);
});

// Next.js 16.4.5 sets its headers before writeHead and gives it none, but headers given there win over those set before.
test("a header given to writeHead does not make an error, an open read, a cookie or a page that named no read storable", async () => {
  const waiting = await configured("/modules/b");
  assert.ok(waiting);
  type Case = { set?: string; read?: Promise<unknown>; status: number; cache: string };
  const failed = () => Promise.reject(new Error("down"));
  const cases: Array<() => Case> = [
    () => ({ set: PUBLIC, status: 500, cache: NOT_STORED }),
    () => ({ status: 500, cache: NOT_STORED }),
    () => ({ set: PUBLIC, read: failed(), status: 200, cache: NOT_STORED }),
    () => ({ read: failed(), status: 200, cache: NOT_STORED }),
    () => ({ set: waiting, status: 200, cache: NOT_STORED }),
    () => ({ set: waiting, read: Promise.resolve(1), status: 200, cache: PUBLIC }),
    () => ({ set: PUBLIC, status: 200, cache: PUBLIC }),
    () => ({ set: "max-age=120", status: 404, cache: NOT_STORED }),
    () => ({ status: 200, cache: PUBLIC }),
  ];
  const cookies = ["a=1", "b=2"];
  // Each form without and with cookies; an answer that sets one is never public.
  const forms: Record<string, (value: string, cookies: string[]) => unknown[]> = {
    object: (value, set) => [{ "cache-control": value, "X-Kept": "yes", ...(set.length ? { "Set-Cookie": set } : {}) }],
    "object after a message": (value, set) => [
      "Text", { "Cache-Control": value, "X-Kept": "yes", ...(set.length ? { "set-cookie": set } : {}) },
    ],
    "flat array": (value, set) => [[...(set.length ? ["Set-Cookie", set] : []), "Cache-Control", value, "X-Kept", "yes"]],
    pairs: (value, set) => [[["CACHE-CONTROL", value], ["X-Kept", "yes"], ...set.map((cookie) => ["Set-Cookie", cookie])]],
  };
  for (const [name, form] of Object.entries(forms)) {
    for (const [value, set] of [[PUBLIC, []], ["public, max-age=60", []], ["max-age=300", []], [PUBLIC, cookies], ["max-age=120", cookies]] as const) {
      for (const [index, make] of cases.entries()) {
        const expected = make();
        expected.read?.catch(() => undefined);
        const server = http.createServer(async (_request, response) => {
          if (expected.set) {
            response.setHeader("Cache-Control", expected.set);
          }
          if (expected.read) {
            await shownRead(expected.read, 1000).catch(() => undefined);
            await wait(1);
          }
          (response.writeHead as (...args: unknown[]) => void)(expected.status, ...form(value, [...set]));
          response.end("x");
        });
        await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
        try {
          const answer = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}`);
          const label = `${name}, ${value}, ${set.length} cookies, case ${index}`;
          assert.equal(answer.status, expected.status, label);
          assert.equal(answer.headers.get("cache-control"), expected.cache === PUBLIC && !set.length ? value : NOT_STORED, label);
          assert.equal(answer.headers.get("x-kept"), "yes", label);
          assert.deepEqual(answer.headers.getSetCookie(), [...set], label);
        } finally {
          server.closeAllConnections();
          server.close();
        }
      }
    }
  }
});

// A cache may store an answer that has no Cache-Control header, or one with only max-age, by rules of its own.
test("a document that may not be stored says no-store, whatever its header was", async () => {
  const cookie = { "Set-Cookie": "a=1" };
  const STRONGER = "private, no-store, no-transform";
  type Row = [set: string | undefined, status: number, given: Record<string, string> | undefined, cache: string | null];
  const rows: Row[] = [
    ["max-age=120", 200, cookie, NOT_STORED],
    [undefined, 404, { "Cache-Control": "max-age=300" }, NOT_STORED],
    ["max-age=300", 404, undefined, NOT_STORED],
    ["private, no-cache", 500, undefined, NOT_STORED],
    [undefined, 404, undefined, NOT_STORED],
    [undefined, 200, cookie, NOT_STORED],
    // Neither of these is the directive no-store: another name, and a quoted text.
    ["max-age=120, x-no-store", 200, cookie, NOT_STORED],
    ['max-age=120, x-note="no-store"', 200, cookie, NOT_STORED],
    ['max-age=120, x-note="a, no-store, \\", no-store"', 404, undefined, NOT_STORED],
    [undefined, 404, { "Cache-Control": 'private="a, no-store"' }, NOT_STORED],
    ["no-store, public", 404, undefined, NOT_STORED],
    ["no-store, s-maxage=60", 404, undefined, NOT_STORED],
    ['Private, No-Store, x-note="public"', 404, undefined, 'Private, No-Store, x-note="public"'],
    // An answer that already says more keeps its words.
    [STRONGER, 404, undefined, STRONGER],
    ["no-store", 200, cookie, "no-store"],
    [undefined, 500, { "Cache-Control": STRONGER }, STRONGER],
    // An answer that may be stored keeps its own header, or none.
    ["max-age=120", 200, undefined, "max-age=120"],
    [undefined, 200, undefined, null],
  ];
  for (const [set, status, given, cache] of rows) {
    const server = http.createServer((_request, response) => {
      if (set) {
        response.setHeader("Cache-Control", set);
      }
      response.writeHead(status, given);
      response.end("x");
    });
    await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
    try {
      const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
      const label = JSON.stringify([set, status, given]);
      assert.equal((await fetch(url)).headers.get("cache-control"), cache, label);
      // A request of the router keeps its own answer.
      const own = (await fetch(url, { headers: { rsc: "1" } })).headers.get("cache-control");
      assert.equal(own, given?.["Cache-Control"] ?? set ?? null, label);
    } finally {
      server.closeAllConnections();
      server.close();
    }
  }
});

test("the root layout holds the first byte beside the page, and pages without a request answer as before", async () => {
  assert.ok(source("src/app/layout.tsx").includes("<AppShell>{children}</AppShell>\n          <PageAnswerHold />"));
  assert.equal(await PageAnswerHold(), null);
  assert.equal(await shownRead(Promise.resolve("read"), 0), "read");
});

test("the production server installs the answers when it starts", () => {
  const instrumentation = pathToFileURL(resolve(ROOT, "src/instrumentation.ts")).href;
  const script = [
    `import http from "node:http";`,
    `const loaded = await import(${JSON.stringify(instrumentation)});`,
    `await (loaded.register ?? loaded.default.register)();`,
    `const server = http.createServer((_request, response) => {`,
    `  response.setHeader("Cache-Control", ${JSON.stringify(PUBLIC)}); response.statusCode = 500; response.end("x"); });`,
    `await new Promise((done) => server.listen(0, "127.0.0.1", done));`,
    `const answer = await fetch("http://127.0.0.1:" + server.address().port);`,
    `process.stdout.write("cache=" + answer.headers.get("cache-control"));`,
    `process.exit(0);`,
  ].join("\n");
  const run = spawnSync(process.execPath, ["--import", "tsx", "--input-type=module", "-e", script], {
    cwd: ROOT,
    encoding: "utf8",
    env: { ...process.env, NODE_ENV: "production", NEXT_RUNTIME: "nodejs" },
    timeout: 60000,
  });
  assert.equal(run.status, 0, run.stderr);
  assert.ok(run.stdout.includes(`cache=${NOT_STORED}`), run.stdout);
});
