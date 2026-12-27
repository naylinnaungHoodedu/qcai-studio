import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import test from "node:test";
import type { TestContext } from "node:test";
import { fileURLToPath } from "node:url";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Children, cloneElement, createElement, isValidElement } from "react";
import type { ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

import ArenaPage from "../src/app/arena/page";
import BuilderPage from "../src/app/builder/page";
import DashboardPage from "../src/app/dashboard/page";
import ProjectsPage from "../src/app/projects/page";
import { BuilderFeed } from "../src/components/builder-studio";
import { readList } from "../src/lib/attempts";
import { firstShownAt, newPageRead, type PageRead } from "../src/lib/page-read";
import { newDocument, siteModule } from "./new-document";

// The first response of a page holds only what is the same for everybody, and what belongs to the learner is read in the open
// page. A query that starts from the server's own read (initialData) shows that read on every visit, although the query cache
// outlives the visit and never replaces an answer that it holds (lib/page-read.ts). The arena page's two reads, with their
// three states, are in public-facts.integration.test.ts.

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8").replace(/\r\n/g, "\n");
const SOURCES = readdirSync(SRC, { recursive: true, encoding: "utf8" })
  .map((path) => path.replace(/\\/g, "/"))
  .filter((path) => /\.tsx?$/.test(path))
  .map((path) => ({ path, text: read(path) }));

// The API's answers to the pages' reads, each marked with the visit's number.
const progress = (visit: number) => ({
  user_id: "learner", total_lessons: 12, visited_lessons: 0, completed_lessons: 0, progress_percent: 0, modules: [], lessons: [],
  recent_notes: [{ id: 1, lesson_slug: "lesson", body: `Note of visit ${visit}`, created_at: "2026-12-01T12:00:00Z" }], recent_quiz_attempts: [],
});
const scenario = (visit: number) => ({
  slug: "scenario", title: `Scenario of visit ${visit}`, domain: "Routing", summary: "", unlock_order: 1, points_reward: 100,
  nodes: [], slots: [], connections: [], unlocked: true, completed: false, best_completion_percent: 0,
});
const ANSWERS: Record<string, (visit: number) => unknown> = {
  "/content/course": () => ({ id: "course", title: "Course", summary: "", modules: [], source_assets: [] }),
  "/content/progress": progress,
  "/insights/dashboard": (visit) => ({
    profile: { user_id: "learner", target_role: "Engineer", weekly_goal_hours: 4, preferred_pace: "balanced", self_ratings: {} },
    metrics: {
      progress_percent: 0, motivation_score: 60 + visit, focus_score: 58, momentum_score: 0, consistency_score: 0, active_streak_days: 0,
      weekly_goal_hours: 4, weekly_goal_progress_percent: 0, completed_lessons: 0, projects_submitted: 0, peer_reviews_completed: 0,
    },
    activity: [], heatmap: [], pulses: [], module_insights: [], recommendations: [],
    coach_feedback: { summary: "", signal: "stabilize", confidence_label: "medium", recommended_actions: [], suggested_resources: [] },
  }),
  "/insights/path": (visit) => ({ target_role: "Engineer", pace_mode: "balanced", adaptation_summary: `Path of visit ${visit}.`, steps: [] }),
  "/insights/skill-gap": (visit) => ({
    target_role: "Engineer", role_summary: `Gap of visit ${visit}.`, readiness_percent: 0, strengths: [], gaps: [], recommendations: [],
  }),
  "/projects/catalog": (visit) => [{
    slug: "project", title: `Brief of visit ${visit}`, summary: "", difficulty: "core", estimated_hours: 4, deliverable: "", linked_lessons: [],
    rubric: [], submitted_count: 0, peer_reviews_received: 0,
  }],
  "/projects/my-submissions": (visit) => [{
    id: 1, project_slug: "project", project_title: "Project", title: `Submission of visit ${visit}`, solution_summary: "", implementation_notes: "",
    confidence_level: 3, status: "submitted", ai_feedback_summary: null, ai_recommendations: [], average_peer_score: null, review_count: 0,
    created_at: "2026-12-01T12:00:00Z",
  }],
  "/projects/review-queue": (visit) => [{
    submission_id: 2, project_slug: "project", project_title: "Project", title: `Review of visit ${visit}`, author_handle: "handle-1",
    solution_summary: "", implementation_notes: "", rubric: [],
  }],
  "/builder/scenarios": (visit) => [scenario(visit)],
  "/builder/profile": (visit) => ({
    user_id: "learner", total_points: 9000 + visit, current_streak: 1, completion_percent: 0, completed_scenarios: 0, unlocked_scenarios: 1,
    badges: [`Badge of visit ${visit}`], next_challenge_slug: null,
  }),
  "/builder/feed": (visit) => [{
    id: 1, public_handle: "handle-1", scenario_slug: "scenario", scenario_title: `Map of visit ${visit}`, caption: "", completion_percent: 100,
    created_at: "2026-12-01T12:00:00Z",
  }],
  "/arena/leaderboard": () => [],
  "/arena/status": () => ({ queue_size: 0, active_matches: 0, connected_players: 0, enabled: false }),
};

// Each page's queries, with what a learner sees of each one's answer: those that start from the page's own read, and those
// that only the open page reads. No answer of the second kind may be in a response.
type Queries = Record<string, [path: string, shown: (visit: number) => string]>;
const PAGES: Array<{ name: string; page: () => ReactNode | Promise<ReactNode>; reads: string[]; shared: Queries; personal: Queries }> = [
  {
    name: "the dashboard",
    page: DashboardPage,
    reads: ["/content/course"],
    shared: {},
    personal: {
      "course-progress": ["/content/progress", (visit) => `Note of visit ${visit}`],
      "learning-dashboard": ["/insights/dashboard", (visit) => `Motivation ${60 + visit} / 100`],
      "adaptive-path": ["/insights/path", (visit) => `Path of visit ${visit}.`],
      "skill-gap": ["/insights/skill-gap", (visit) => `Gap of visit ${visit}.`],
    },
  },
  {
    name: "the project studio",
    page: ProjectsPage,
    reads: ["/projects/catalog"],
    shared: { "project-catalog": ["/projects/catalog", (visit) => `Brief of visit ${visit}`] },
    personal: {
      "project-submissions": ["/projects/my-submissions", (visit) => `Submission of visit ${visit}`],
      "project-review-queue": ["/projects/review-queue", (visit) => `Review of visit ${visit}`],
    },
  },
  {
    name: "the builder",
    page: BuilderPage,
    reads: ["/builder/feed"],
    shared: { "builder-feed": ["/builder/feed", (visit) => `Map of visit ${visit}`] },
    personal: {
      "builder-scenarios": ["/builder/scenarios", (visit) => `Scenario of visit ${visit}`],
      "builder-profile": ["/builder/profile", (visit) => `Badge of visit ${visit}`],
    },
  },
];

// Every page that starts queries from its own read, with their names.
const READS = [
  ...PAGES.map(({ name, page, shared }) => ({ name, page, keys: Object.keys(shared) })).filter(({ keys }) => keys.length),
  { name: "the arena", page: ArenaPage, keys: ["arena-status", "arena-leaderboard"] },
];

// What each mutation (and the arena's socket) reads again, in the source's order. The entries of a page's read have the
// read's id in their key, so only the name alone finds them: with `exact`, or with a further part, a call finds none.
// The notes and the questions have one entry per lesson instead.
const byName = (...names: string[]) => names.map((name) => `queryClient.invalidateQueries({ queryKey: ["${name}"] })`);
const byLesson = (name: string) => [`queryClient.invalidateQueries({ queryKey: ["${name}", lessonSlug] })`];
const READ_AGAIN: Record<string, string[]> = {
  "arena-panel.tsx: socket.onmessage": byName("arena-leaderboard", "arena-profile", "arena-status"),
  "arena-panel.tsx: socket.onclose": byName("arena-status"),
  "builder-studio.tsx: submitMutation.onSuccess": byName("builder-scenarios", "builder-profile"),
  "builder-studio.tsx: shareMutation.onSuccess": byName("builder-feed", "builder-profile"),
  "learning-dashboard.tsx: saveProfileMutation.onSuccess": byName("learning-dashboard", "adaptive-path", "skill-gap"),
  "learning-dashboard.tsx: checkInMutation.onSuccess": byName("learning-dashboard", "adaptive-path"),
  "notes-panel.tsx: mutation.onSuccess": byLesson("notes"),
  "projects-studio.tsx: submitMutation.onSuccess": byName("project-catalog", "project-submissions", "project-review-queue"),
  // After a lost answer the list shows what has arrived. A read from before that is stopped first.
  "projects-studio.tsx: submitMutation.onError": [`queryClient.cancelQueries({ queryKey: ["project-submissions"] })`, ...byName("project-submissions")],
  "projects-studio.tsx: reviewMutation.onError": [`queryClient.cancelQueries({ queryKey: ["project-review-queue"] })`, ...byName("project-review-queue")],
  "projects-studio.tsx: reviewMutation.onSuccess": byName("project-submissions", "project-review-queue", "project-catalog"),
  "projects-studio.tsx: retractMutation.onError": byName("project-submissions"),
  "projects-studio.tsx: retractMutation.onSuccess": byName("project-submissions", "project-review-queue", "project-catalog"),
  "qa-panel.tsx: submit": byLesson("qa-history"),
};

const CHANGES_CACHE = /^(?:(?:invalidate|refetch|remove|reset|cancel)Queries|setQuer(?:y|ies)Data)$/;
// Every call in the source that changes the query cache, by the mutation, handler or function that makes it, and the
// name of every mutation.
function cacheChanges() {
  const changes: Record<string, string[]> = {};
  const mutations: string[] = [];
  for (const { path, text } of SOURCES) {
    const file = path.split("/").at(-1);
    const visit = (node: ts.Node, owner: string) => {
      let name = owner;
      if (ts.isVariableDeclaration(node) && node.initializer && /^useMutation\b/.test(node.initializer.getText())) {
        name = `${file}: ${node.name.getText()}`;
        mutations.push(name);
      } else if (ts.isPropertyAssignment(node) && mutations.includes(owner)) {
        name = `${owner}.${node.name.getText()}`;
      } else if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
        name = `${file}: ${node.left.getText()}`;
      } else if (ts.isFunctionDeclaration(node) && node.name) {
        name = `${file}: ${node.name.text}`;
      }
      // Any other use of these names, such as a method handed on to a helper, is listed too and so fails the comparison.
      if (ts.isIdentifier(node) && CHANGES_CACHE.test(node.text)) {
        const call = node.parent.parent;
        (changes[name] ??= []).push((ts.isCallExpression(call) ? call : node.parent).getText());
      }
      ts.forEachChild(node, (child) => visit(child, name));
    };
    visit(ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true), `${file}`);
  }
  return { changes, mutations };
}

// The options of the site's own provider: an answer counts as new for 30 seconds, so nothing is read again below.
const STALE_TIME = 30_000;
const browserCache = () => new QueryClient({ defaultOptions: { queries: { staleTime: STALE_TIME } } });

// Resolves the page's async server components, which only Next's own server renderer can run.
type Props = Record<string, ReactNode>;
async function serverTree(node: ReactNode): Promise<ReactNode> {
  if (Array.isArray(node)) {
    return Promise.all(node.map(serverTree));
  }
  if (!isValidElement<Props>(node)) {
    return node;
  }
  if (typeof node.type === "function" && node.type.constructor.name === "AsyncFunction") {
    return serverTree(await (node.type as (props: unknown) => Promise<ReactNode>)(node.props));
  }
  const { children, ...others } = node.props;
  const parts: Props = {};
  for (const [name, value] of Object.entries(others)) if (isValidElement(value)) parts[name] = await serverTree(value);
  return cloneElement(node, parts, ...(children === undefined ? [] : Children.toArray(await serverTree(children))));
}

// The page as the server makes it for one visit. `failing` names the paths whose read fails.
async function visitPage(t: TestContext, page: () => ReactNode | Promise<ReactNode>, visit: number, failing: string[] = [], own: (path: string) => unknown = () => undefined): Promise<ReactNode> {
  const unknown: string[] = [];
  const reads = t.mock.method(globalThis, "fetch", async (input: string) => {
    const { pathname } = new URL(input);
    const path = Object.keys(ANSWERS).find((item) => pathname.endsWith(item));
    if (!path) unknown.push(pathname);
    return !path || failing.includes(path) ? new Response("{}", { status: 503 }) : Response.json(own(path) ?? ANSWERS[path](visit));
  });
  try {
    return await serverTree(await page());
  } finally {
    reads.mock.restore();
    assert.deepEqual(unknown, [], "every path that the page reads has an answer here");
  }
}

const render = (node: ReactNode, client: QueryClient) =>
  renderToStaticMarkup(createElement(QueryClientProvider, { client }, node))
    .replace(/<[^>]+>/g, " ")
    .replace(/&#x27;/g, "'")
    .replace(/\s+/g, " ");

// lib/page-read.ts tells a browser from the server by its window. The arena takes the player's name from the storage.
const inBrowser = (show: () => void) => {
  const localStorage = { getItem: () => "First Player", setItem: () => undefined, removeItem: () => undefined };
  Object.defineProperty(globalThis, "window", { configurable: true, value: { localStorage } });
  try {
    show();
  } finally {
    Reflect.deleteProperty(globalThis, "window");
  }
};

const entries = (client: QueryClient, name: string) => client.getQueryCache().findAll({ queryKey: [name] });

test("a return to the dashboard, the project studio or the builder shows the page's own new read, and never an older answer of the learner", async (t) => {
  assert.match(read("components/providers.tsx"), /staleTime: 30_000,/);
  for (const { name, page, shared, personal } of PAGES) {
    const kept = browserCache();
    for (const visit of [1, 2, 3]) {
      const tree = await visitPage(t, page, visit);
      const text = render(tree, kept);
      for (const [key, [, shown]] of Object.entries(shared)) assert.ok(text.includes(shown(visit)), `${name}, visit ${visit}: ${key} shows ${shown(visit)}`);
      const shows = { ...shared, ...personal };
      for (const [key, [, shown]] of Object.entries(shows)) {
        for (const other of [1, 2, 3].filter((item) => item !== visit)) {
          assert.ok(!text.includes(shown(other)), `${name}, visit ${visit}: ${key} shows no answer of visit ${other}`);
        }
      }
      // The open page has read them.
      for (const [key, [path]] of Object.entries(personal)) {
        const entry = entries(kept, key).filter((item) => item.state.data === undefined);
        assert.equal(entry.length, 1, `${name}: ${key} is one read of this visit, whoever shows it`);
        const answer = ANSWERS[path](visit);
        const projectList = key === "project-submissions" || key === "project-review-queue";
        if (projectList) {
          assert.ok(Array.isArray(answer));
          kept.setQueryData(entry[0].queryKey, await readList(async () => answer));
        } else {
          kept.setQueryData(entry[0].queryKey, answer);
        }
      }
      const later = render(tree, kept);
      for (const [key, [, shown]] of Object.entries(personal)) assert.ok(later.includes(shown(visit)), `${name}: ${key}`);
    }
  }
});

test("the first response of a page is the same for two learners and holds nothing of either, also not in what it gives to the scripts", async (t) => {
  for (const { name, page, reads, personal } of PAGES) {
    const asked: string[] = [];
    const visit = async (who: number) => {
      const tree = await visitPage(t, page, 1, [], (path) => {
        asked.push(path);
        return Object.values(personal).some(([own]) => own === path) ? ANSWERS[path](who) : undefined;
      });
      // The name of the visit is all that differs.
      return { html: render(tree, browserCache()), props: JSON.stringify(tree).replace(/"id":"[0-9a-f-]{36}","readAt":\d+/g, "") };
    };
    const [anna, ben] = [await visit(7), await visit(8)];
    assert.deepEqual(asked, [...reads, ...reads], name);
    assert.deepEqual(anna, ben, name);
    for (const [, shown] of Object.values(personal)) {
      for (const who of [7, 8]) assert.ok(!`${anna.html} ${anna.props}`.includes(shown(who)), `${name}: ${shown(who)}`);
    }
    assert.doesNotMatch(anna.props, /unlocked|best_completion_percent|user_id/, name);
  }
});

test("no server read of any page carries anything of the visitor or a demo user", async (t) => {
  // A page request with everything that a visitor can bring.
  const SECRET = "secret-of-the-visitor";
  const nextHeaders = createRequire(import.meta.url)("next/headers") as Record<"headers" | "cookies", () => Promise<unknown>>;
  const earlier = { ...nextHeaders };
  const cookies = { qcai_auth_token: SECRET, qcai_auth_csrf: SECRET, qcai_guest_token: SECRET, qcai_guest_csrf: SECRET };
  const cookie = Object.entries(cookies).map((item) => item.join("=")).join("; ");
  nextHeaders.headers = async () => new Headers({ cookie, authorization: `Bearer ${SECRET}`, "x-csrf-token": SECRET, "x-demo-user": SECRET, "x-demo-role": SECRET });
  nextHeaders.cookies = async () => ({
    get: (name: string) => (name in cookies ? { name, value: SECRET } : undefined), getAll: () => Object.entries(cookies).map(([name, value]) => ({ name, value })), has: (name: string) => name in cookies, toString: () => cookie,
  });
  const demo = process.env.ENABLE_DEMO_AUTH;
  t.after(() => {
    Object.assign(nextHeaders, earlier);
    if (demo === undefined) delete process.env.ENABLE_DEMO_AUTH;
    else process.env.ENABLE_DEMO_AUTH = demo;
    newDocument();
  });
  const pages = SOURCES.map(({ path }) => path).filter((path) => /^app\/(?:.*\/)?page\.tsx$/.test(path));
  for (const enabled of ["true", "false"]) {
    process.env.ENABLE_DEMO_AUTH = enabled;
    newDocument();
    const sent: Array<{ path: string; headers: Headers }> = [];
    const fetched = t.mock.method(globalThis, "fetch", async (input: string, init: RequestInit = {}) => {
      const path = new URL(input).pathname;
      sent.push({ path: Object.keys(ANSWERS).find((item) => path.endsWith(item)) ?? path, headers: new Headers(init.headers) });
      return new Response("{}", { status: 503 });
    });
    for (const path of pages) {
      const found = siteModule<Record<string, (props: object) => Promise<ReactNode>>>(path.replace(/\.tsx$/, ""));
      const props = { params: Promise.resolve({ slug: "s", lessonSlug: "s" }), searchParams: Promise.resolve({}) };
      // Without an answer some pages end in their error page. Only what they ask for counts here.
      await found.generateMetadata?.(props).catch(() => undefined);
      await (async () => serverTree(await found.default(props)))().catch(() => undefined);
    }
    fetched.mock.restore();
    const paths = new Set(sent.map(({ path }) => path));
    for (const path of ["/content/course", "/projects/catalog", "/builder/feed", "/arena/leaderboard", "/arena/status"]) assert.ok(paths.has(path), path);
    for (const own of PAGES.flatMap(({ personal }) => Object.values(personal).map(([path]) => path))) assert.ok(!paths.has(own), `${own} is read in the open page`);
    for (const { path, headers } of sent) {
      assert.deepEqual([...headers.keys()].filter((name) => /cookie|authorization|csrf|demo/.test(name)), [], `${path}, demo ${enabled}`);
      assert.ok(![...headers.values()].join().includes(SECRET), path);
    }
  }
});

test("a read counts as new from when this browser first shows it, by the browser's own clock", async (t) => {
  const server = Date.parse("2026-12-01T12:00:00Z");
  t.mock.timers.enable({ apis: ["Date"], now: server });
  // The learner's clock agrees with the server's, is ahead of it, or is behind it.
  for (const difference of [0, 40_000, -600_000]) {
    for (const { name, page, keys } of READS) {
      t.mock.timers.setTime(server);
      const tree = await visitPage(t, page, 1);
      render(tree, browserCache()); // the server's own render, which sets no time for the browser
      const first = server + difference;
      const client = browserCache();
      const show = (time: number, stale: boolean) => {
        t.mock.timers.setTime(time);
        inBrowser(() => render(tree, client));
        for (const key of keys) {
          const found = entries(client, key);
          assert.ok(found.length >= 1, `${name}: ${key} has its entry`);
          for (const entry of found) {
            assert.equal(entry.state.dataUpdatedAt, first, `${name}, clock ${difference} ms: ${key}`);
            assert.equal(entry.isStaleByTime(STALE_TIME), stale, `${name}, clock ${difference} ms: ${key} is read again: ${stale}`);
          }
        }
      };
      show(first, false);
      // The browser shows the same page again from its history, after the cache has dropped the entries.
      client.clear();
      show(first + STALE_TIME, true);
    }
  }
});

test("a tab that stays open keeps the times of its last reads only, and an older read counts as old", (t) => {
  const server = Date.parse("2026-12-02T12:00:00Z");
  t.mock.timers.enable({ apis: ["Date"], now: server });
  const shownAt = (pageRead: PageRead) => {
    let time = Number.NaN;
    inBrowser(() => (time = firstShownAt(pageRead)));
    return time;
  };
  // The learner's clock is ten minutes behind the server's, so the two must never be compared with each other.
  const visits = Array.from({ length: 1_000 }, (_, visit) => {
    t.mock.timers.setTime(server + visit * 1_000);
    const pageRead = newPageRead();
    const time = server + visit * 1_000 - 600_000;
    t.mock.timers.setTime(time);
    assert.equal(shownAt(pageRead), time, `visit ${visit} is new`);
    return { pageRead, time };
  });
  // Shown again from the history, the oldest page first. A read that was dropped stays dropped, and drops no other.
  for (const pass of [1, 2]) {
    const times = visits.map(({ pageRead }) => shownAt(pageRead));
    assert.deepEqual(times, visits.map(({ time }, visit) => (visit < 900 ? 0 : time)), `pass ${pass}`);
  }
  const client = browserCache();
  const show = ({ pageRead }: { pageRead: PageRead }) =>
    inBrowser(() => render(createElement(BuilderFeed, { initialFeed: [], pageRead }), client));
  for (const [visit, stale] of [[0, true], [999, false]] as const) {
    show(visits[visit]);
    const entry = client.getQueryCache().find({ queryKey: ["builder-feed", visits[visit].pageRead.id] });
    assert.equal(entry?.isStaleByTime(STALE_TIME), stale, `visit ${visit} is read again: ${stale}`);
  }
});

test("each mutation reads again what it changed, in the entries of the visit that is open", async (t) => {
  const { changes, mutations } = cacheChanges();
  assert.deepEqual(changes, READ_AGAIN);
  // These two ask for feedback on a text; nothing that a query holds changes.
  assert.deepEqual(
    mutations.filter((name) => !(`${name}.onSuccess` in READ_AGAIN)),
    ["learning-dashboard.tsx: coachMutation", "projects-studio.tsx: liveFeedbackMutation"],
  );
  const client = browserCache();
  for (const page of [...PAGES.map((item) => item.page), ArenaPage]) {
    render(await visitPage(t, page, 1), client);
  }
  const names = Object.values(READ_AGAIN).flat().map((call) => call.match(/\["([a-z-]+)"\]/)?.[1]);
  for (const name of [...READS.flatMap(({ keys }) => keys), ...PAGES.flatMap(({ personal }) => Object.keys(personal))]) {
    // Nothing on the dashboard changes the lessons, the notes or the quizzes.
    assert.equal(names.includes(name), name !== "course-progress", `a mutation invalidates ${name}`);
    const [entry, ...more] = entries(client, name);
    assert.ok(entry && more.length === 0, `${name} has its entry`);
    assert.equal(entry.state.isInvalidated, false, name);
    await client.invalidateQueries({ queryKey: [name] });
    assert.equal(entry.state.isInvalidated, true, name);
  }
});

test("a failed server read of the shared maps is no answer, so the browser reads again at once", async (t) => {
  const client = browserCache();
  const text = render(await visitPage(t, BuilderPage, 1, ["/builder/feed"]), client);
  for (const label of ["Loading scenarios...", "Loading badges...", "Loading shared maps..."]) {
    assert.ok(text.includes(label), label);
  }
  assert.doesNotMatch(text, /No shared maps yet/);
  assert.deepEqual(entries(client, "builder-feed").map((entry) => entry.state.data), [undefined]);
  // A confirmed empty feed still says so.
  assert.match(render(await visitPage(t, BuilderPage, 1, [], () => []), browserCache()), /No shared maps yet/);
});

test("while the builder's scenarios load, the page says only that they load", async (t) => {
  const none = /No scenario available|Refresh the page to retry|All concepts have been placed/;
  const page = await visitPage(t, BuilderPage, 1);
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: STALE_TIME, retry: false, retryOnMount: false } } });
  const loading = render(page, client);
  assert.match(loading, /Loading scenarios\.\.\..*Loading the workbench\.\.\./);
  assert.doesNotMatch(loading, none);
  // Once the browser's read has failed, the page says that, not that there is no scenario, and offers a new try.
  const [{ queryKey }] = entries(client, "builder-scenarios");
  await client.prefetchQuery({ queryKey, queryFn: () => Promise.reject(new Error("unavailable")) });
  const failed = render(page, client);
  assert.match(failed, /The scenarios could not be loaded\. Try again .*Scenarios not loaded .*Try again/);
  assert.doesNotMatch(failed, none);
  assert.doesNotMatch(failed, /Loading scenarios|Loading the workbench|All concepts have been placed/);
  // The shared maps came with the page.
  assert.match(failed, /Map of visit 1/);
  // A scenario whose concepts are all on the graph (this one has none) still says so.
  client.setQueryData(queryKey, [scenario(1)]);
  assert.match(render(page, client), /All concepts have been placed on the graph\./);
});

test("every query that starts from a page's read has the read's id in its key and the time of its first showing", () => {
  const found = SOURCES.flatMap(({ path, text }) =>
    [...text.matchAll(/\buseQuery(?:<[^(]*>)?\(\{([\s\S]*?)\n  \}\);/g)].filter((match) => /initialData\b/.test(match[1])).map((match) => ({ path, options: match[1] })),
  );
  for (const { path, options } of found) {
    assert.match(options, /queryKey: \["[a-z-]+", pageRead\.id\],/, `${path}: ${options.trim().split("\n")[0]}`);
    assert.match(options, /initialData: initial\w+(?: \?\? undefined)?,\n\s+initialDataUpdatedAt: firstShownAt\(pageRead\),/, `${path}: ${options.trim().split("\n")[0]}`);
  }
  // Nothing in the source gives initial data outside those queries, so none can be missed above.
  assert.equal(found.length, SOURCES.flatMap(({ text }) => text.match(/\binitialData\s*:/g) ?? []).length);
  assert.equal(found.length, 4);
  assert.deepEqual(found.map(({ options }) => options.match(/\["([a-z-]+)"/)?.[1]).sort(), READS.flatMap(({ keys }) => keys).sort());
  // The id is made on the server, once per render of the page: two visits never share one.
  assert.notEqual(newPageRead().id, newPageRead().id);
  assert.deepEqual(SOURCES.filter(({ text }) => /\bnewPageRead\(\)/.test(text)).map(({ path }) => path).sort(), [
    "app/arena/page.tsx",
    "app/builder/page.tsx",
    "app/dashboard/page.tsx",
    "app/projects/page.tsx",
    "lib/page-read.ts",
  ]);
});
