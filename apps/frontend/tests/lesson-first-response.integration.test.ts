import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, relative, resolve, sep } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { LESSON_NAVIGATION_LIMIT_MS, LESSON_ROUTE_PREFIX, lessonNavigationTarget } from "../src/components/lesson-navigation-status";
import { LESSON_COURSE_OVERVIEW_GRACE_MS, nullIfNotFound, settleWithin } from "../src/lib/api";
import { ApiError } from "../src/lib/api-errors";

// Phase 11 slice 11-C, R81-03 (Codex's delta review of 2d0135d; the owner's P2-12-D-47; DI-199): a lesson renders in one
// go. No loading boundary sits above it, so its first response carries its heading (the LCP element), a missing lesson
// answers 404 and an API failure answers 500. Every other top-level route keeps the generic loading state through its
// own loading.tsx, where app/loading.tsx used to give it (no route folder has a layout, so the fallback sits where it
// did, and Next still prefetches it for a click). A click to a lesson shows a fixed bar and a status line until the path
// changes. The browser lab measures the effect; these tests hold the structure that produces it.

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const APP = resolve(SRC, "app");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8").replace(/\r\n/g, "\n");
const CSS = read("app/globals.css");
const GENERIC_LOADING = 'import { PageLoadingState } from "@/components/page-state";\n\nexport default function Loading() {\n  return <PageLoadingState />;\n}\n';

function files(dir: string, name: RegExp): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = resolve(dir, entry.name);
    if (entry.isDirectory()) return files(path, name);
    return name.test(entry.name) ? [relative(APP, path).split(sep).join("/")] : [];
  });
}

test("every top-level route folder but the lessons has its own loading file, and none sits on the lesson's path", () => {
  // No route folder has a layout or a template, so a folder's loading.tsx wraps exactly what the root one wrapped.
  assert.deepEqual(files(APP, /^(layout|template)\.(tsx|ts|jsx|js)$/), ["layout.tsx"]);
  const routeFolders = readdirSync(APP, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && files(resolve(APP, entry.name), /^page\.(tsx|ts|jsx|js)$/).length > 0)
    .map((entry) => entry.name)
    .sort();
  assert.ok(routeFolders.includes("lessons") && routeFolders.includes("status") && routeFolders.length >= 20, routeFolders.join(" "));
  const loading = files(APP, /^loading\.(tsx|ts|jsx|js)$/).sort();
  assert.deepEqual(loading, routeFolders.filter((name) => name !== "lessons").map((name) => `${name}/loading.tsx`).sort());
  for (const file of loading) {
    if (file === "modules/loading.tsx") continue;
    assert.equal(read(`app/${file}`), GENERIC_LOADING, file);
  }
  assert.equal(existsSync(resolve(APP, "loading.tsx")), false);
  assert.ok(!loading.some((file) => file.startsWith("lessons/")));
  assert.equal(LESSON_ROUTE_PREFIX, "/lessons/");
  const shell = read("components/app-shell.tsx");
  assert.ok(shell.includes('<main id="main-content">\n        <LessonNavigationStatus />\n        {children}\n      </main>'));
});

test("the lesson page waits for its lesson, maps only the API's 404 to a missing lesson and bounds the course overview", () => {
  const page = read("app/lessons/[slug]/page.tsx");
  const body = page.slice(page.indexOf("export default async function LessonPage"));
  assert.doesNotMatch(body, /Promise\.all/);
  const course = body.indexOf("const coursePromise = fetchCourseOverview().catch(() => null);");
  const lesson = body.indexOf("const lesson = await fetchLesson(slug).catch(nullIfNotFound);");
  const missing = body.indexOf("notFound();");
  const settled = body.indexOf("const course = await settleWithin(coursePromise, LESSON_COURSE_OVERVIEW_GRACE_MS);");
  // The overview is started before the lesson is awaited (the two run side by side), and waited for only after it.
  assert.ok(course > 0 && course < lesson && lesson < missing && missing < settled, JSON.stringify({ course, lesson, missing, settled }));
  assert.equal((body.match(/fetchLesson\(/g) ?? []).length, 1);
  assert.equal(LESSON_COURSE_OVERVIEW_GRACE_MS, 200);
});

test("nullIfNotFound turns only the API's 404 into null and throws every other failure on", () => {
  assert.equal(nullIfNotFound(new ApiError(404, "Lesson not found.")), null);
  for (const error of [new ApiError(500, "boom"), new ApiError(503, "busy"), new ApiError(410, "gone"), new TypeError("fetch failed"), "text"]) {
    assert.throws(() => nullIfNotFound(error), (thrown) => thrown === error);
  }
});

test("settleWithin gives the value in time, null after the time, and passes a rejection on", async () => {
  assert.equal(await settleWithin(Promise.resolve("course"), 50), "course");
  assert.equal(await settleWithin(new Promise((done) => setTimeout(() => done("late"), 200)), 20), null);
  assert.equal(await settleWithin(Promise.resolve(null), 50), null);
  await assert.rejects(settleWithin(Promise.reject(new Error("no")), 50), /no/);
  // The deadline's timer is cleared once the promise wins, so nothing is left to hold the process open.
  const started = Date.now();
  await settleWithin(Promise.resolve(1), 10_000);
  assert.ok(Date.now() - started < 1_000);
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
  // The bar belongs to the path it was clicked on, so a change of path clears it without an effect.
  assert.ok(status.includes("const active = pending !== null && pending.from === pathname;"));
});
