import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, relative, resolve, sep } from "node:path";
import { Writable } from "node:stream";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { PathnameContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { createElement, Suspense, use } from "react";
import { renderToPipeableStream, renderToStaticMarkup } from "react-dom/server";

import LessonPage, { generateMetadata } from "../src/app/lessons/[slug]/page";
import {
  LESSON_NAVIGATION_LIMIT_MS,
  LESSON_ROUTE_PREFIX,
  armLessonLimit,
  lessonNavigationTarget,
  otherNavigation,
  watchLessonClicks,
} from "../src/components/lesson-navigation-status";
import {
  LESSON_COURSE_OVERVIEW_GRACE_MS,
  LESSON_SLUG_PATTERN,
  coursePathCopy,
  nullIfNotFound,
  settleWithin,
} from "../src/lib/lesson-reads";
import { PageLoadingState } from "../src/components/page-state";
import { RouteLoadingBoundary, routeLoadingKey } from "../src/components/route-loading-boundary";
import { ApiError } from "../src/lib/api-errors";
import { LESSON_SLUGS } from "../src/lib/site";

// Phase 11 slice 11-C, R81-03 (Codex's delta review of 2d0135d; the owner's P2-12-D-47; DI-199): a lesson renders in one
// go. No loading boundary sits above it, so its first response carries its heading (the LCP element), a missing lesson
// answers 404 and an API failure answers 500. Every other page keeps the generic loading state, which app/loading.tsx
// used to give, from a Suspense boundary in the shell keyed by its top-level folder (Codex's D-47 navigation recheck);
// the modules hub keeps its own. A click to a lesson shows a fixed bar and a status line until the path changes. The
// browser lab measures the lesson's LCP; the page tests below call the lesson page with the API stubbed, and the rest
// hold the structure that produces both.

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const APP = resolve(SRC, "app");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8").replace(/\r\n/g, "\n");
const CSS = read("app/globals.css");

function files(dir: string, name: RegExp): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = resolve(dir, entry.name);
    if (entry.isDirectory()) return files(path, name);
    return name.test(entry.name) ? [relative(APP, path).split(sep).join("/")] : [];
  });
}

test("no loading boundary sits on a lesson's path, and the shell gives every other page one keyed by its top-level folder", () => {
  // No route folder has a layout or a template, and the modules hub's loading file is the only one: nothing but the
  // shell's boundary wraps a page, and that one is left out for a lesson.
  assert.deepEqual(files(APP, /^(layout|template)\.(tsx|ts|jsx|js)$/), ["layout.tsx"]);
  assert.deepEqual(files(APP, /^loading\.(tsx|ts|jsx|js)$/), ["modules/loading.tsx"]);
  assert.equal(existsSync(resolve(APP, "loading.tsx")), false);
  assert.equal(LESSON_ROUTE_PREFIX, "/lessons/");
  // Nothing else above a page puts a Suspense boundary around it: that would stream the lesson again.
  for (const path of ["app/layout.tsx", "components/providers.tsx", "components/app-shell.tsx"]) {
    assert.doesNotMatch(read(path), /\bSuspense\b/, path);
  }
  assert.ok(read("app/layout.tsx").includes("<AppShell>{children}</AppShell>"));
  assert.ok(read("components/providers.tsx").includes("<QueryClientProvider client={queryClient}>{children}</QueryClientProvider>"));
  const shell = read("components/app-shell.tsx");
  assert.ok(shell.includes('<main id="main-content">\n        <LessonNavigationStatus />\n        <RouteLoadingBoundary>{children}</RouteLoadingBoundary>\n      </main>'));
  // The boundary returns a lesson's children as they are, and puts any other page in a Suspense boundary keyed by its
  // top-level folder, so a click to another folder mounts a new one, which shows the loading state whether or not the
  // link was prefetched (Codex's D-47 navigation recheck: without the key, or with a loading file per folder, a click
  // from a module page to Flashcards or Quiz showed no loading state).
  const boundary = read("components/route-loading-boundary.tsx");
  assert.match(boundary, /^"use client";/);
  assert.ok(boundary.includes("const key = routeLoadingKey(usePathname());\n  if (key === null) {\n    return children;\n  }"));
  assert.ok(boundary.includes("<Suspense key={key} fallback={<PageLoadingState />}>\n        {children}\n      </Suspense>"));
});

test("routeLoadingKey leaves out a lesson's path alone and keys every other page by its top-level folder", () => {
  for (const path of ["/lessons/nisq-reality-overview", "/lessons/b/", "/lessons/b%2Fnotes", "/lessons/..%2Fadmin", `${LESSON_ROUTE_PREFIX}b`]) {
    assert.equal(routeLoadingKey(path), null, path);
  }
  const keys: Array<[string, string]> = [
    ["/", "/"],
    ["/modules", "/modules"],
    ["/modules/nisq-hybrid-workflows", "/modules"],
    ["/flashcards/b", "/flashcards"],
    ["/quiz/b", "/quiz"],
    ["/simulations/subjects/a/b", "/simulations"],
    ["/lessons", "/lessons"],
    ["/lessons/", "/lessons"],
    ["/lessons/b/notes", "/lessons"],
    ["/search", "/search"],
  ];
  for (const [path, key] of keys) {
    assert.equal(routeLoadingKey(path), key, path);
  }
  // A click to another folder mounts a new boundary, which shows the loading state; a click within a folder keeps the
  // page until the next is ready, as the root boundary did.
  assert.notEqual(routeLoadingKey("/modules/nisq-hybrid-workflows"), routeLoadingKey("/flashcards/b"));
  assert.notEqual(routeLoadingKey("/flashcards/b"), routeLoadingKey("/quiz/b"));
  assert.notEqual(routeLoadingKey("/"), routeLoadingKey("/modules"));
  assert.equal(routeLoadingKey("/flashcards/b"), routeLoadingKey("/flashcards/c"));
});

test("rendered, the shell's boundary hands a waiting lesson to its caller and shows any other waiting page's loading state", async () => {
  // The boundary under Next's pathname context, around a page that never finishes, streamed until its shell is ready
  // and then cut off by the test (the writer's seventh round: a check of the source alone passed a second Suspense
  // inside the boundary, which would stream the lesson again; the eighth: a server render that fails on a lesson also
  // reaches the caller's boundary, so the only error allowed is the test's own cut). On a lesson's path the page waits
  // for the caller's boundary, here a marker and in the app none, so the lesson renders in one go; on any other path the
  // shell's boundary shows the generic loading state in the page's place.
  const never = new Promise<never>(() => undefined);
  const cut = new Error("the test ends the render");
  const render = (path: string) =>
    new Promise<{ html: string; waited: boolean; errors: unknown[] }>((done, fail) => {
      const errors: unknown[] = [];
      let html = "";
      let waited = false;
      function Waits(): null {
        waited = true;
        use(never);
        return null;
      }
      const sink = new Writable({
        write(chunk, _encoding, next) {
          html += String(chunk);
          next();
        },
        final(next) {
          done({ html, waited, errors });
          next();
        },
      });
      const stream = renderToPipeableStream(
        createElement(
          Suspense,
          { fallback: createElement("i", null, "caller") },
          createElement(PathnameContext.Provider, { value: path }, createElement(RouteLoadingBoundary, null, createElement(Waits))),
        ),
        {
          onShellReady() {
            stream.pipe(sink);
            setImmediate(() => stream.abort(cut));
          },
          onShellError: fail,
          onError(error) {
            errors.push(error);
          },
        },
      );
    });
  const generic = renderToStaticMarkup(createElement(PageLoadingState));
  assert.match(generic, /^<div class="page-stack page-loading page-loading--page"[^>]*role="status"/);
  for (const path of ["/lessons/nisq-reality-overview", "/lessons/b/", `${LESSON_ROUTE_PREFIX}b%2Fnotes`]) {
    const { html, waited, errors } = await render(path);
    assert.ok(waited, path);
    assert.ok(errors.length > 0 && errors.every((error) => error === cut), path);
    assert.ok(html.includes("<i>caller</i>"), path);
    assert.doesNotMatch(html, /loading-shell|role="status"/, path);
  }
  for (const path of ["/", "/modules", "/modules/nisq-hybrid-workflows", "/flashcards/b", "/quiz/b", "/lessons/b/notes"]) {
    const { html, waited, errors } = await render(path);
    assert.ok(waited, path);
    assert.ok(errors.every((error) => error === cut), path);
    assert.ok(html.includes(generic), path);
    assert.ok(!html.includes("<i>caller</i>"), path);
    assert.doesNotMatch(html, /noscript/, path);
  }
  // These three read what they show in the open page. The note stands before the part that streams in and stays hidden.
  for (const path of ["/dashboard", "/projects", "/builder"]) {
    const { html } = await render(path);
    assert.match(html, /^<!--\$--><noscript>.*scripts are turned off\. Turn them on.*<\/noscript><!--\$[?!]-->/, path);
    assert.ok(html.includes(generic), path);
  }
});

test("the lesson page waits for its lesson, maps only the API's 404 to a missing lesson and bounds the course overview", () => {
  const page = read("app/lessons/[slug]/page.tsx");
  const body = page.slice(page.indexOf("export default async function LessonPage"));
  assert.doesNotMatch(body, /Promise\.all/);
  const crafted = body.indexOf("if (!LESSON_SLUG_PATTERN.test(slug)) {\n    notFound();\n  }");
  const course = body.indexOf("const coursePromise = fetchCourseOverview().catch(() => null);");
  const lesson = body.indexOf("const lesson = await fetchLesson(slug).catch(nullIfNotFound);");
  const missing = body.indexOf("if (!lesson) {\n    notFound();\n  }");
  const settled = body.indexOf("const course = await settleWithin(coursePromise, LESSON_COURSE_OVERVIEW_GRACE_MS);");
  // A slug that cannot be a lesson's is refused before either read; the overview is started before the lesson is
  // awaited (the two run side by side), and waited for only after it.
  assert.ok(crafted > 0 && crafted < course && course < lesson && lesson < missing && missing < settled, JSON.stringify({ crafted, course, lesson, missing, settled }));
  assert.equal((body.match(/fetchLesson\(/g) ?? []).length, 1);
  assert.equal(LESSON_COURSE_OVERVIEW_GRACE_MS, 200);
});

type Route = () => Promise<Response>;
const json = (status: number, body: unknown) => async () =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const LESSON = {
  slug: "b",
  module_slug: "m",
  title: "The lesson heading",
  summary: "A lesson summary.",
  key_ideas: [],
  key_notes: [],
  formulas: [],
  learner_questions: [],
  sections: [],
  source_assets: [],
  video_asset: null,
  chapters: [],
  flashcards: [],
  quiz_questions: [],
  related_lessons: [],
};
const COURSE = {
  id: "course",
  title: "Course",
  summary: "A course.",
  source_assets: [],
  modules: [{ slug: "m", title: "Module M", summary: "", learning_goals: [], lesson_slugs: ["a", "b", "c"], source_highlights: [] }],
};

// Runs body with fetch answering each API path the routes name (by the path's end) and 404 for any other; gives the
// URLs read.
async function withApi(routes: Record<string, Route>, body: () => Promise<void>): Promise<string[]> {
  const calls: string[] = [];
  const original = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input instanceof Request ? input.url : input);
    calls.push(url);
    const path = new URL(url).pathname;
    const route = Object.entries(routes).find(([end]) => path.endsWith(end));
    return route ? route[1]() : json(404, { detail: "Not found." })();
  }) as typeof fetch;
  try {
    await body();
  } finally {
    globalThis.fetch = original;
  }
  return calls;
}

const page = (slug: string) => LessonPage({ params: Promise.resolve({ slug }) });
const notFoundError = (error: unknown) => (error as { digest?: string }).digest === "NEXT_HTTP_ERROR_FALLBACK;404";

function texts(node: unknown): string[] {
  if (typeof node === "string" || typeof node === "number") return [String(node)];
  if (Array.isArray(node)) return node.flatMap(texts);
  if (node && typeof node === "object" && "props" in node) return texts((node as { props: { children?: unknown } }).props.children);
  return [];
}

test("the lesson page answers 404 for a missing lesson or a crafted slug and throws any other API failure on", async () => {
  const missing = await withApi({ "/content/course": json(200, COURSE) }, async () => {
    await assert.rejects(page("no-such-lesson"), notFoundError);
  });
  assert.ok(missing.some((url) => url.endsWith("/content/lessons/no-such-lesson")), missing.join(" "));
  // Next decodes the segment and hands the page its encodeURIComponent form (the sixth round, RT-4): an encoded "/"
  // arrives as %2F, which the API would decode into another of its routes, and a dot or dash first arrives as it is.
  // None of them reaches the API. (Next resolves an encoded ".." alone as a dot segment, so it never reaches the page.)
  for (const slug of ["b%2Fnotes", "b%2F", "..%2Fadmin", "..", ".hidden", "-b", "b%20c"]) {
    const crafted = await withApi({ "/content/lessons/b": json(200, LESSON), "/content/course": json(200, COURSE) }, async () => {
      await assert.rejects(page(slug), notFoundError);
      const metadata = await generateMetadata({ params: Promise.resolve({ slug }) });
      assert.equal(metadata.title, "Lesson unavailable", slug);
    });
    assert.deepEqual(crafted, [], slug);
  }
  for (const status of [500, 503, 401, 410]) {
    await withApi({ "/content/lessons/b": json(status, { detail: "No." }), "/content/course": json(200, COURSE) }, async () => {
      await assert.rejects(page("b"), (error) => error instanceof ApiError && error.status === status && !notFoundError(error));
    });
  }
  // Every lesson the site lists is one the pattern lets through (the sixth round, TS-2).
  assert.equal(LESSON_SLUGS.length, 12);
  for (const slug of LESSON_SLUGS) {
    assert.ok(LESSON_SLUG_PATTERN.test(slug), slug);
  }
});

test("the lesson page renders its heading past a slow course overview without claiming its place in the course", async () => {
  await withApi({ "/content/lessons/b": json(200, LESSON), "/content/course": () => new Promise<Response>(() => undefined) }, async () => {
    const started = Date.now();
    const tree = await page("b");
    const elapsed = Date.now() - started;
    assert.ok(elapsed >= LESSON_COURSE_OVERVIEW_GRACE_MS - 20 && elapsed < 5_000, String(elapsed));
    const shown = texts(tree);
    assert.ok(shown.includes("The lesson heading"));
    assert.ok(shown.includes("The course path is not available just now"));
    assert.ok(!shown.some((text) => /start of the sequence|end of the current sequence/.test(text)), shown.join(" | "));
  });
  await withApi({ "/content/lessons/b": json(200, LESSON), "/content/course": json(200, COURSE) }, async () => {
    const shown = texts(await page("b"));
    assert.ok(shown.includes("Return to the previous lesson") && shown.includes("Advance to the next lesson"), shown.join(" | "));
    assert.ok(shown.includes("Module M"));
  });
});

test("the course path cards claim the start or the end of the sequence only where the lesson's place is known", () => {
  const unknown = coursePathCopy(-1, 3);
  assert.equal(unknown.previous.heading, "The course path is not available just now");
  assert.equal(unknown.next.heading, "Choose where to go next");
  assert.equal(coursePathCopy(-1, 0).previous.heading, unknown.previous.heading);
  assert.equal(coursePathCopy(0, 3).previous.heading, "You are at the start of the sequence");
  assert.equal(coursePathCopy(0, 3).next.heading, "Advance to the next lesson");
  assert.equal(coursePathCopy(1, 3).previous.heading, "Return to the previous lesson");
  assert.equal(coursePathCopy(1, 3).next.heading, "Advance to the next lesson");
  assert.equal(coursePathCopy(2, 3).next.heading, "You reached the end of the current sequence");
  assert.equal(coursePathCopy(0, 1).previous.heading, "You are at the start of the sequence");
  assert.equal(coursePathCopy(0, 1).next.heading, "You reached the end of the current sequence");
});

test("nullIfNotFound turns only the API's 404 into null and throws every other failure on", () => {
  assert.equal(nullIfNotFound(new ApiError(404, "Lesson not found.")), null);
  const notAnApiError = Object.assign(new Error("not found"), { status: 404 });
  for (const error of [new ApiError(500, "boom"), new ApiError(503, "busy"), new ApiError(410, "gone"), new TypeError("fetch failed"), "text", notAnApiError]) {
    assert.throws(() => nullIfNotFound(error), (thrown) => thrown === error);
  }
});

test("settleWithin gives the value in time, null after the time, and passes a rejection on", async () => {
  assert.equal(await settleWithin(Promise.resolve("course"), 50), "course");
  assert.equal(await settleWithin(new Promise((done) => setTimeout(() => done("late"), 200)), 20), null);
  assert.equal(await settleWithin(Promise.resolve(null), 50), null);
  await assert.rejects(settleWithin(Promise.reject(new Error("no")), 50), /no/);
  // The deadline's timer is cleared once the promise wins, so nothing is left to hold the process open.
  const timers = () => process.getActiveResourcesInfo().filter((kind) => kind === "Timeout").length;
  const before = timers();
  const started = Date.now();
  assert.equal(await settleWithin(Promise.resolve(1), 10_000), 1);
  assert.ok(Date.now() - started < 1_000);
  assert.equal(timers(), before);
});

const ORIGIN = "https://qantumlearn.academy";
const plain = { button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false };
const anchor = (href: string, target = "", download = false) => ({ href, target, hasAttribute: (name: string) => name === "download" && download });

test("a plain click on a same-origin link to another lesson is the only click the lesson bar takes", () => {
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/lessons/b`), ORIGIN, "/lessons/a"), "/lessons/b");
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/lessons/b`), ORIGIN, "/modules/m"), "/lessons/b");
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/lessons/b?x=1#part`), ORIGIN, "/modules"), "/lessons/b");
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/lessons/b`, "_self"), ORIGIN, "/"), "/lessons/b");
  // Not a lesson, the lesson shown, another site, another tab, a download, a modified or non-primary click, no link.
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/quiz/b`), ORIGIN, "/lessons/b"), null);
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/lessons`), ORIGIN, "/"), null);
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/lessons/b#part`), ORIGIN, "/lessons/b"), null);
  assert.equal(lessonNavigationTarget(plain, anchor("https://example.org/lessons/b"), ORIGIN, "/"), null);
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/lessons/b`, "_blank"), ORIGIN, "/"), null);
  assert.equal(lessonNavigationTarget(plain, anchor(`${ORIGIN}/lessons/b`, "", true), ORIGIN, "/"), null);
  for (const key of ["metaKey", "ctrlKey", "shiftKey", "altKey"] as const) {
    assert.equal(lessonNavigationTarget({ ...plain, [key]: true }, anchor(`${ORIGIN}/lessons/b`), ORIGIN, "/"), null, key);
  }
  assert.equal(lessonNavigationTarget({ ...plain, button: 1 }, anchor(`${ORIGIN}/lessons/b`), ORIGIN, "/"), null);
  assert.equal(lessonNavigationTarget(plain, null, ORIGIN, "/"), null);
  assert.equal(LESSON_NAVIGATION_LIMIT_MS, 15_000);
});

test("a click Next routes to anything but another lesson, the page shown and its fragments included, ends a lesson load; a link it does not route does not", () => {
  // Next's Link cancels the default of the clicks it routes, and Next drops a navigation still under way when another
  // one starts, the page shown and a fragment of it included.
  const routed = { ...plain, defaultPrevented: true };
  assert.equal(otherNavigation(routed, anchor(`${ORIGIN}/modules`), ORIGIN, "/modules"), true);
  assert.equal(otherNavigation(routed, anchor(`${ORIGIN}/`), ORIGIN, "/modules"), true);
  assert.equal(otherNavigation(routed, anchor(`${ORIGIN}/lessons/b`), ORIGIN, "/lessons/b"), true);
  assert.equal(otherNavigation(routed, anchor(`${ORIGIN}/quiz/b#top`), ORIGIN, "/lessons/b"), true);
  assert.equal(otherNavigation(routed, anchor(`${ORIGIN}/modules#main-content`), ORIGIN, "/modules"), true);
  // A link Next does not route keeps its default (RT-1, RT-2): a fragment the browser scrolls to, a source document it
  // downloads or a page it loads leaves Next's lesson load running or ends it with the document.
  assert.equal(otherNavigation({ ...plain, defaultPrevented: false }, anchor(`${ORIGIN}/modules#main-content`), ORIGIN, "/modules"), false);
  assert.equal(otherNavigation({ ...plain, defaultPrevented: false }, anchor(`${ORIGIN}/api/backend/source-assets/by-id/1`), ORIGIN, "/lessons/a"), false);
  assert.equal(otherNavigation({ ...plain, defaultPrevented: false }, anchor(`${ORIGIN}/modules`), ORIGIN, "/lessons/a"), false);
  // Another lesson (the bar's own), another site, tab or download, a modified click, no link.
  assert.equal(otherNavigation(routed, anchor(`${ORIGIN}/lessons/c`), ORIGIN, "/modules"), false);
  assert.equal(otherNavigation(routed, anchor("https://example.org/modules"), ORIGIN, "/modules"), false);
  assert.equal(otherNavigation(routed, anchor(`${ORIGIN}/modules`, "_blank"), ORIGIN, "/"), false);
  assert.equal(otherNavigation(routed, anchor(`${ORIGIN}/modules`, "", true), ORIGIN, "/"), false);
  assert.equal(otherNavigation({ ...routed, ctrlKey: true }, anchor(`${ORIGIN}/modules`), ORIGIN, "/"), false);
  assert.equal(otherNavigation(routed, null, ORIGIN, "/"), false);
});

test("the lesson bar's listeners take the clicks inside a link, cancelled ones too, the history steps Next handles and a page shown again from the cache, and are removed with the same functions", () => {
  type Kind = "click" | "popstate" | "pageshow";
  const added: [Kind, (event: Event) => void][] = [];
  const removed: [Kind, (event: Event) => void][] = [];
  const source = {
    addEventListener: (type: Kind, listener: (event: Event) => void) => added.push([type, listener]),
    removeEventListener: (type: Kind, listener: (event: Event) => void) => removed.push([type, listener]),
  };
  const taken: string[] = [];
  let cleared = 0;
  const stop = watchLessonClicks(source, ORIGIN, "/modules", (to) => taken.push(to), () => (cleared += 1));
  assert.deepEqual(added.map(([type]) => type), ["click", "popstate", "pageshow"]);
  const [listener, history, shown] = added.map(([, handler]) => handler);
  const inside = (href: string | null) => ({ closest: (selector: string) => (selector === "a[href]" && href ? anchor(href) : null) });
  const click = (target: unknown, extra = {}) => listener({ ...plain, defaultPrevented: true, target, ...extra } as unknown as Event);
  click(inside(`${ORIGIN}/lessons/b`));
  click(inside(null));
  click(null);
  click({});
  click(inside(`${ORIGIN}/lessons/c`), { ctrlKey: true });
  click(inside(`${ORIGIN}/modules#main-content`), { defaultPrevented: false });
  click(inside(`${ORIGIN}/api/backend/source-assets/by-id/1`), { defaultPrevented: false });
  assert.equal(cleared, 0);
  click(inside(`${ORIGIN}/lessons/c`));
  assert.deepEqual(taken, ["/lessons/b", "/lessons/c"]);
  click(inside(`${ORIGIN}/quiz`));
  click(inside(`${ORIGIN}/modules`));
  click(inside(`${ORIGIN}/modules#main-content`));
  assert.equal(cleared, 3);
  // A history step with no state (a fragment, or history moved outside Next) leaves the load; one Next handles ends it.
  history({ state: null } as unknown as Event);
  assert.equal(cleared, 3);
  history({ state: { __NA: true } } as unknown as Event);
  assert.equal(cleared, 4);
  // A page shown again from the back/forward cache loads nothing; a first show is not one.
  shown({ persisted: false } as unknown as Event);
  assert.equal(cleared, 4);
  shown({ persisted: true } as unknown as Event);
  assert.equal(cleared, 5);
  // Removing the listeners (the path moved on) also ends any lesson load of this page, so the bar never comes back
  // when the path returns to it.
  stop();
  assert.deepEqual(removed, added);
  assert.equal(cleared, 6);
  assert.deepEqual(taken, ["/lessons/b", "/lessons/c"]);
});

test("the lesson bar's limit is armed only while the bar shows, ends it after 15 s and is cancelled with the effect", () => {
  const set: [() => void, number][] = [];
  const cleared: number[] = [];
  const timers = {
    setTimeout: (handler: () => void, ms: number) => set.push([handler, ms]),
    clearTimeout: (id: number) => cleared.push(id),
  };
  let ended = 0;
  assert.equal(armLessonLimit(false, timers, () => (ended += 1)), undefined);
  assert.equal(set.length, 0);
  const cancel = armLessonLimit(true, timers, () => (ended += 1));
  assert.equal(set.length, 1);
  assert.equal(set[0][1], LESSON_NAVIGATION_LIMIT_MS);
  set[0][0]();
  assert.equal(ended, 1);
  assert.ok(cancel);
  cancel();
  assert.deepEqual(cleared, [1]);
});

test("the lesson bar is fixed, takes no pointer, still under reduced motion, and its status line is the screen reader's", () => {
  const blocks = [...CSS.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((match) => ({ selector: match[1].trim(), body: match[2] }));
  const rule = (selector: string) => blocks.filter((block) => block.selector.endsWith(selector)).map((block) => block.body).join("\n");
  assert.match(rule(".navigation-progress"), /position:\s*fixed;/);
  assert.match(rule(".navigation-progress"), /pointer-events:\s*none;/);
  assert.match(rule(".navigation-progress"), /opacity:\s*0;/);
  assert.match(rule(".navigation-progress.is-active"), /opacity:\s*1;/);
  assert.match(CSS, /@media \(prefers-reduced-motion: reduce\) \{\n  \.navigation-progress\.is-active \{\n    animation: none;/);
  const status = read("components/lesson-navigation-status.tsx");
  assert.match(status, /^"use client";/);
  assert.ok(status.includes('<div aria-hidden="true" className={active ? "navigation-progress is-active" : "navigation-progress"} />'));
  assert.ok(status.includes('<p className="sr-only" role="status">\n        {active ? "Loading the lesson." : ""}\n      </p>'));
  // The bar belongs to the path it was clicked on and is cleared when the listeners of that path are removed; the
  // window's listeners are the ones watchLessonClicks adds and removes, and the limit's timer is cleared with the effect.
  assert.ok(status.includes("const active = pending !== null && pending.from === pathname;"));
  assert.ok(
    status.includes(
      "watchLessonClicks(\n        window,\n        window.location.origin,\n        pathname,\n        (to) => setPending({ from: pathname, to }),\n        () => setPending(null),\n      ),\n    [pathname],",
    ),
  );
  // The limit is armed again with each lesson click (a new pending) and while the bar shows (the sixth round, TS-1).
  assert.ok(status.includes("useEffect(() => armLessonLimit(active, window, () => setPending(null)), [active, pending]);"));
});
