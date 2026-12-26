import assert from "node:assert/strict";
import test from "node:test";

import type { Metadata } from "next";
import type { ReactNode } from "react";

import FlashcardsPage, { generateMetadata as flashcardsMetadata } from "../src/app/flashcards/[lessonSlug]/page";
import { generateMetadata as lessonPageMetadata } from "../src/app/lessons/[slug]/page";
import ModulePage, { generateMetadata as moduleMetadata } from "../src/app/modules/[slug]/page";
import QuizPage, { generateMetadata as quizMetadata } from "../src/app/quiz/[lessonSlug]/page";
import { ApiError } from "../src/lib/api-errors";
import { readBySlug } from "../src/lib/lesson-reads";

// FE-02: the quiz, the flashcards and the module page say "this page does not exist" only when the API says so. An
// outage is thrown on by the page, so the reader gets the error page; its metadata still gives that page a title, without
// the "noindex" of a missing page. A slug that cannot be one of the course's is a missing page without a read.

const LESSON = { slug: "b", title: "The lesson heading", summary: "A lesson summary.", flashcards: [], quiz_questions: [] };
const MODULE = {
  module: { slug: "b", title: "The module heading", summary: "A module summary.", learning_goals: [], source_highlights: [] },
  lessons: [],
};

type StudyPage = {
  name: string;
  path: string;
  answer: unknown;
  heading: string;
  title: string;
  unavailableTitle: string;
  page: (slug: string) => Promise<ReactNode>;
  metadata: (slug: string) => Promise<Metadata>;
};
const PAGES: StudyPage[] = [
  {
    name: "the quiz",
    path: "/content/lessons/b",
    answer: LESSON,
    heading: "The lesson heading",
    title: "The lesson heading Quiz",
    unavailableTitle: "Quiz unavailable",
    page: (lessonSlug) => QuizPage({ params: Promise.resolve({ lessonSlug }) }),
    metadata: (lessonSlug) => quizMetadata({ params: Promise.resolve({ lessonSlug }) }),
  },
  {
    name: "the flashcards",
    path: "/content/lessons/b",
    answer: LESSON,
    heading: "The lesson heading",
    title: "The lesson heading Flashcards",
    unavailableTitle: "Flashcards unavailable",
    page: (lessonSlug) => FlashcardsPage({ params: Promise.resolve({ lessonSlug }) }),
    metadata: (lessonSlug) => flashcardsMetadata({ params: Promise.resolve({ lessonSlug }) }),
  },
  {
    name: "the module page",
    path: "/content/modules/b",
    answer: MODULE,
    heading: "The module heading",
    title: "The module heading",
    unavailableTitle: "Module unavailable",
    page: (slug) => ModulePage({ params: Promise.resolve({ slug }) }),
    metadata: (slug) => moduleMetadata({ params: Promise.resolve({ slug }) }),
  },
];

// Runs body with every API read answered by `answer`; gives the paths read.
async function withApi(answer: () => Promise<Response>, body: () => Promise<void>): Promise<string[]> {
  const paths: string[] = [];
  const original = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    paths.push(new URL(String(input instanceof Request ? input.url : input)).pathname);
    return answer();
  }) as typeof fetch;
  try {
    await body();
  } finally {
    globalThis.fetch = original;
  }
  return paths;
}
const status = (code: number, body: unknown = { detail: "No." }) => async () => Response.json(body, { status: code });
const isNotFound = (error: unknown) => (error as { digest?: string }).digest === "NEXT_HTTP_ERROR_FALLBACK;404";

function texts(node: unknown): string[] {
  if (typeof node === "string" || typeof node === "number") return [String(node)];
  if (Array.isArray(node)) return node.flatMap(texts);
  if (node && typeof node === "object" && "props" in node) return texts((node as { props: { children?: unknown } }).props.children);
  return [];
}

for (const { name, path, answer, heading, title, unavailableTitle, page, metadata } of PAGES) {
  test(`${name} shows what the API answers, and may be indexed`, async () => {
    const paths = await withApi(status(200, answer), async () => {
      assert.ok(texts(await page("b")).includes(heading));
      const found = await metadata("b");
      assert.equal(found.title, title);
      assert.equal(found.robots, undefined);
    });
    assert.ok(paths.length > 0 && paths.every((read) => read.endsWith(path)), paths.join(" "));
  });

  test(`${name} is a missing page, not indexed, when the API answers 404`, async () => {
    await withApi(status(404), async () => {
      await assert.rejects(page("b"), isNotFound);
      const missing = await metadata("b");
      assert.equal(missing.title, unavailableTitle);
      assert.deepEqual(missing.robots, { index: false, follow: false, googleBot: { index: false, follow: false } });
    });
  });

  test(`${name} throws an API failure on, with a title and no noindex`, async () => {
    const assertUnavailable = (shown: Metadata, label: string) => {
      assert.equal(shown.title, unavailableTitle, label);
      assert.equal(shown.robots, undefined, label);
    };
    for (const code of [500, 502, 503, 429, 410]) {
      const sameFailure = (error: unknown) => error instanceof ApiError && error.status === code;
      await withApi(status(code), async () => {
        await assert.rejects(page("b"), sameFailure, `page, ${code}`);
        assertUnavailable(await metadata("b"), `metadata, ${code}`);
      });
    }
    for (const failure of [new TypeError("fetch failed"), new DOMException("The operation timed out.", "TimeoutError")]) {
      await withApi(() => Promise.reject(failure), async () => {
        await assert.rejects(page("b"), (error) => error === failure, `page, ${failure.name}`);
        assertUnavailable(await metadata("b"), `metadata, ${failure.name}`);
      });
    }
  });

  test(`${name} answers a malformed slug as a missing page without reading the API`, async () => {
    for (const slug of ["b%2Fnotes", "..%2Fadmin", "..", ".hidden", "-b", "b%20c", "b%3Fx", "", "b".repeat(129)]) {
      const paths = await withApi(status(200, answer), async () => {
        await assert.rejects(page(slug), isNotFound, slug);
        assert.equal((await metadata(slug)).title, unavailableTitle, slug);
      });
      assert.deepEqual(paths, [], slug);
    }
  });
}

test("readBySlug hands a well-formed slug to the read and keeps its answer", async () => {
  assert.equal(await readBySlug("nisq-reality-overview", async (slug) => `read ${slug}`), "read nisq-reality-overview");
});

// The lesson page's body has its own rules and tests (R81-03); its metadata follows the three outcomes above.
const lessonMetadata = (slug: string) => lessonPageMetadata({ params: Promise.resolve({ slug }) });
const NOINDEX = { index: false, follow: false, googleBot: { index: false, follow: false } };

test("the lesson page's metadata names the lesson, which may be indexed", async () => {
  await withApi(status(200, LESSON), async () => {
    const found = await lessonMetadata("b");
    assert.equal(found.title, "The lesson heading");
    assert.equal(found.robots, undefined);
  });
});

test("the lesson page's metadata says noindex for a missing lesson, and reads nothing for a malformed slug", async () => {
  for (const [slug, reads] of [["b", 1], ["b%2Fnotes", 0]] as const) {
    const paths = await withApi(status(404), async () => {
      const missing = await lessonMetadata(slug);
      assert.equal(missing.title, "Lesson unavailable", slug);
      assert.deepEqual(missing.robots, NOINDEX, slug);
    });
    assert.equal(paths.length, reads, slug);
  }
});

test("the lesson page's metadata has no noindex when the read of the lesson fails", async () => {
  const failures: [string, () => Promise<Response>][] = [
    ...[500, 502, 503, 429].map((code): [string, () => Promise<Response>] => [String(code), status(code)]),
    ["network", () => Promise.reject(new TypeError("fetch failed"))],
    ["time-out", () => Promise.reject(new DOMException("The operation timed out.", "TimeoutError"))],
  ];
  for (const [label, answer] of failures) {
    await withApi(answer, async () => {
      const failed = await lessonMetadata("b");
      assert.equal(failed.title, "Lesson unavailable", label);
      assert.equal(failed.robots, undefined, label);
    });
  }
});
