import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import AboutPage from "../src/app/about/page";
import FlashcardsPage from "../src/app/flashcards/[lessonSlug]/page";
import LessonPage from "../src/app/lessons/[slug]/page";
import ModulePage from "../src/app/modules/[slug]/page";
import QuizPage from "../src/app/quiz/[lessonSlug]/page";
import SimulationPage from "../src/app/simulations/[slug]/page";
import AcademySimulationPage from "../src/app/simulations/subjects/[subjectSlug]/[simulationSlug]/page";
import AcademySubjectPage from "../src/app/simulations/subjects/[subjectSlug]/page";
import SyllabusPage from "../src/app/syllabus/page";
import { installPageAnswers, PAGE_HOLD_MS, PageAnswerHold, SHELL_HOLD_MS, shownRead } from "../src/lib/page-answer";

// The status and the cache header of a page's document. A page streams its loading state before its reads of the API are
// done, so an error page and a missing page left with status 200 and could be stored by a shared cache. The tests send
// each page through a real Node.js server that does what Next.js does: the public header first, the page and the hold of
// the root layout side by side, the first bytes when the hold ends, then the rest.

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

installPageAnswers();

type Sent = { status: number; cache: string | null; ms: number };
// `inOneGo` is a page without a loading boundary, as a lesson: nothing is sent before the page is rendered.
type Options = { headers?: Record<string, string>; ownStatus?: number; inOneGo?: boolean };

// Serves `page` once with the API answered by `api`; gives what the client sees when the headers arrive.
async function send(page: Page, api: Api, { headers = {}, ownStatus, inOneGo = false }: Options = {}): Promise<Sent> {
  const realFetch = globalThis.fetch;
  const server = http.createServer(async (_request, response) => {
    response.setHeader("Cache-Control", PUBLIC);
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
  assert.deepEqual(seen(await send(SyllabusPage, answers(200, COURSE))), { status: 200, cache: PUBLIC });
  assert.deepEqual(seen(await send(SyllabusPage, answers(503))), { status: 500, cache: NOT_STORED });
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
  assert.deepEqual(seen(await send(statusPage, answers(200, BUDGET))), { status: 200, cache: PUBLIC });
  for (const end of ["/health", "/summary", "/budget"]) {
    assert.deepEqual(seen(await send(statusPage, failing(end))), { status: 200, cache: NOT_STORED }, end);
  }
  const late: Api = (path) => (path.endsWith("/budget") ? never(path) : answers(200, BUDGET)(path));
  assert.deepEqual(seen(await send(statusPage, late)), { status: 200, cache: NOT_STORED });
});

test("the about page keeps status 200, and is stored only when the course overview was read", async () => {
  assert.deepEqual(seen(await send(AboutPage, answers(200, COURSE))), { status: 200, cache: PUBLIC });
  assert.deepEqual(seen(await send(AboutPage, answers(503))), { status: 200, cache: NOT_STORED });
  assert.deepEqual(seen(await send(AboutPage, never)), { status: 200, cache: NOT_STORED });
});

test("a lesson whose course overview failed or is late keeps status 200 and is not stored", async () => {
  const lesson: Page = () => LessonPage({ params: Promise.resolve({ slug: "b" }) });
  const withCourse = (course: Api): Api => (path) => (path.endsWith("/course") ? course(path) : answers(200, FULL_LESSON)(path));
  const sent = async (course: Api) => seen(await send(lesson, withCourse(course), { inOneGo: true }));
  assert.deepEqual(await sent(answers(200, COURSE)), { status: 200, cache: PUBLIC });
  assert.deepEqual(await sent(answers(503)), { status: 200, cache: NOT_STORED });
  assert.deepEqual(await sent(never), { status: 200, cache: NOT_STORED });
});

test("a page whose read is slow sends its loading state after the hold, and that document is not stored", async () => {
  const slow = await send(quiz("b"), never);
  assert.deepEqual(seen(slow), { status: 200, cache: NOT_STORED });
  assert.ok(slow.ms >= PAGE_HOLD_MS - 20 && slow.ms < PAGE_HOLD_MS + 2000, String(slow.ms));
  assert.ok(PAGE_HOLD_MS <= 500 && SHELL_HOLD_MS <= 50, "a good page must not wait long for its first byte");
});

test("the overview and the modules hub are stored only once the course overview is known, and wait for it only briefly", async () => {
  const shell = (api: Api) => send(() => shownRead(api("/"), SHELL_HOLD_MS), api);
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
  for (const ownStatus of [404, 500]) {
    assert.deepEqual(seen(await send(nothing, never, { ownStatus })), { status: ownStatus, cache: NOT_STORED });
  }
  assert.deepEqual(seen(await send(nothing, never)), { status: 200, cache: PUBLIC });
  assert.deepEqual(seen(await send(nothing, never, { ownStatus: 308 })), { status: 308, cache: PUBLIC });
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
  const server = http.createServer(async (request, response) => {
    response.setHeader("Cache-Control", PUBLIC);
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
