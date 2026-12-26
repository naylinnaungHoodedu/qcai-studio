import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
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
import { BuilderMetrics, BuilderStudio } from "../src/components/builder-studio";
import { firstShownAt, newPageRead, type PageRead } from "../src/lib/page-read";

// A page that starts its queries from the server's own read (initialData) shows that read on every visit, although the
// query cache outlives the visit and never replaces an answer that it holds (lib/page-read.ts). The arena page's two
// reads, with their three states, are in public-facts.integration.test.ts.

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8").replace(/\r\n/g, "\n");
const SOURCES = readdirSync(SRC, { recursive: true, encoding: "utf8" })
  .map((path) => path.replace(/\\/g, "/"))
  .filter((path) => /\.tsx?$/.test(path))
  .map((path) => ({ path, text: read(path) }));

// The API's answers to the pages' reads, each marked with the visit's number.
const PROGRESS = {
  user_id: "learner", total_lessons: 12, visited_lessons: 0, completed_lessons: 0, progress_percent: 0,
  modules: [], lessons: [], recent_notes: [], recent_quiz_attempts: [],
};
const scenario = (visit: number) => ({
  slug: "scenario", title: `Scenario of visit ${visit}`, domain: "Routing", summary: "", unlock_order: 1, points_reward: 100,
  nodes: [], slots: [], connections: [], unlocked: true, completed: false, best_completion_percent: 0,
});
const ANSWERS: Record<string, (visit: number) => unknown> = {
  "/content/course": () => ({ id: "course", title: "Course", summary: "", modules: [], source_assets: [] }),
  "/content/progress": () => PROGRESS,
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

// Each page's queries, with what a learner sees of each one's answer.
const PAGES: Array<{ name: string; page: () => ReactNode | Promise<ReactNode>; queries: Record<string, (visit: number) => string> }> = [
  {
    name: "the dashboard",
    page: DashboardPage,
    queries: {
      "learning-dashboard": (visit) => `Motivation ${60 + visit} / 100`,
      "adaptive-path": (visit) => `Path of visit ${visit}.`,
      "skill-gap": (visit) => `Gap of visit ${visit}.`,
    },
  },
  {
    name: "the project studio",
    page: ProjectsPage,
    queries: {
      "project-catalog": (visit) => `Brief of visit ${visit}`,
      "project-submissions": (visit) => `Submission of visit ${visit}`,
      "project-review-queue": (visit) => `Review of visit ${visit}`,
    },
  },
  {
    name: "the builder",
    page: BuilderPage,
    queries: {
      "builder-scenarios": (visit) => `Scenario of visit ${visit}`,
      "builder-profile": (visit) => `Badge of visit ${visit}`,
      "builder-feed": (visit) => `Map of visit ${visit}`,
    },
  },
];

// Every page that starts queries from its own read, with their names.
const READS = [
  ...PAGES.map(({ name, page, queries }) => ({ name, page, keys: Object.keys(queries) })),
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
  "projects-studio.tsx: reviewMutation.onSuccess": byName("project-submissions", "project-review-queue", "project-catalog"),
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
async function serverTree(node: ReactNode): Promise<ReactNode> {
  if (Array.isArray(node)) {
    return Promise.all(node.map(serverTree));
  }
  if (!isValidElement<{ children?: ReactNode }>(node)) {
    return node;
  }
  if (typeof node.type === "function" && node.type.constructor.name === "AsyncFunction") {
    return serverTree(await (node.type as (props: unknown) => Promise<ReactNode>)(node.props));
  }
  const { children } = node.props;
  return children === undefined ? node : cloneElement(node, {}, ...Children.toArray(await serverTree(children)));
}

// The page as the server makes it for one visit. `failing` names the paths whose read fails.
async function visitPage(t: TestContext, page: () => ReactNode | Promise<ReactNode>, visit: number, failing: string[] = []): Promise<ReactNode> {
  const unknown: string[] = [];
  const reads = t.mock.method(globalThis, "fetch", async (input: string) => {
    const { pathname } = new URL(input);
    const path = Object.keys(ANSWERS).find((item) => pathname.endsWith(item));
    if (!path) unknown.push(pathname);
    return !path || failing.includes(path) ? new Response("{}", { status: 503 }) : Response.json(ANSWERS[path](visit));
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

test("a return to the dashboard, the project studio or the builder shows the page's own new read, not an older answer", async (t) => {
  assert.match(read("components/providers.tsx"), /staleTime: 30_000,/);
  for (const { name, page, queries } of PAGES) {
    const kept = browserCache();
    for (const visit of [1, 2, 3]) {
      const text = render(await visitPage(t, page, visit), kept);
      for (const [key, shown] of Object.entries(queries)) {
        assert.ok(text.includes(shown(visit)), `${name}, visit ${visit}: ${key} shows ${shown(visit)}`);
        for (const other of [1, 2, 3].filter((item) => item !== visit)) {
          assert.ok(!text.includes(shown(other)), `${name}, visit ${visit}: ${key} shows no answer of visit ${other}`);
        }
      }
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
    inBrowser(() => render(createElement(BuilderMetrics, { initialProfile: null, initialScenarios: [scenario(1)], pageRead }), client));
  for (const [visit, stale] of [[0, true], [999, false]] as const) {
    show(visits[visit]);
    const entry = client.getQueryCache().find({ queryKey: ["builder-scenarios", visits[visit].pageRead.id] });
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
  for (const { page } of READS) {
    render(await visitPage(t, page, 1), client);
  }
  const names = Object.values(READ_AGAIN).flat().map((call) => call.match(/\["([a-z-]+)"\]/)?.[1]);
  for (const name of READS.flatMap(({ keys }) => keys)) {
    assert.ok(names.includes(name), `a mutation invalidates ${name}`);
    const [entry, ...more] = entries(client, name);
    // The builder's two parts read the page's data once each here: React shares a cached read only in a server render.
    assert.ok(entry && (more.length === 0 || name.startsWith("builder-")), `${name} has its entry`);
    assert.equal(entry.state.isInvalidated, false, name);
    await client.invalidateQueries({ queryKey: [name] });
    for (const item of [entry, ...more]) assert.equal(item.state.isInvalidated, true, name);
  }
});

test("a failed read of the builder's page is no answer, so the browser reads again at once", async (t) => {
  const client = browserCache();
  const text = render(await visitPage(t, BuilderPage, 1, ["/builder/scenarios", "/builder/profile", "/builder/feed"]), client);
  for (const label of ["Loading scenarios...", "Loading badges...", "Loading shared maps..."]) {
    assert.ok(text.includes(label), label);
  }
  assert.doesNotMatch(text, /No shared maps yet/);
  for (const name of ["builder-scenarios", "builder-profile", "builder-feed"]) {
    assert.ok(entries(client, name).length >= 1 && entries(client, name).every((entry) => entry.state.data === undefined), name);
  }
  // A confirmed empty feed still says so.
  const empty = t.mock.method(globalThis, "fetch", async (input: string) =>
    Response.json(input.endsWith("/builder/feed") ? [] : ANSWERS[new URL(input).pathname.replace(/^.*(\/builder\/)/, "$1")](1)));
  try {
    assert.match(render(await serverTree(BuilderPage()), browserCache()), /No shared maps yet/);
  } finally {
    empty.mock.restore();
  }
});

test("while the builder's scenarios load, the page says only that they load", async (t) => {
  const none = /No scenario available|Refresh the page to retry|All concepts have been placed/;
  const page = await visitPage(t, BuilderPage, 1, ["/builder/scenarios"]);
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: STALE_TIME, retry: false, retryOnMount: false } } });
  const loading = render(page, client);
  assert.match(loading, /Loading scenarios\.\.\..*Loading the workbench\.\.\./);
  assert.doesNotMatch(loading, none);
  // Once the browser's own read has failed too, the page says that, not that there is no scenario, and offers a new try.
  for (const { queryKey } of entries(client, "builder-scenarios")) {
    await client.prefetchQuery({ queryKey, queryFn: () => Promise.reject(new Error("unavailable")) });
  }
  const failed = render(page, client);
  assert.match(failed, /The scenarios could not be loaded\. Try again .*Scenarios not loaded .*Try again/);
  assert.doesNotMatch(failed, none);
  assert.doesNotMatch(failed, /Loading scenarios|Loading the workbench|All concepts have been placed/);
  // A scenario whose concepts are all on the graph (this one has none) still says so.
  assert.match(render(await visitPage(t, BuilderPage, 1), browserCache()), /All concepts have been placed on the graph\./);
});

test("the builder's hero cards and its studio use one read and one entry per query", () => {
  const page = read("app/builder/page.tsx");
  assert.match(page, /const loadBuilderData = cache\(async \(\) => \{/);
  assert.equal(page.match(/pageRead: newPageRead\(\)/g)?.length, 1);
  for (const part of ["BuilderMetricsData", "BuilderStudioData"]) {
    const body = page.match(new RegExp(`async function ${part}\\(\\) \\{[\\s\\S]*?\\n\\}\\n`))?.[0] ?? "";
    assert.match(body, /pageRead \} = await loadBuilderData\(\);/, part);
    assert.match(body, /pageRead=\{pageRead\}/, part);
  }
  const client = browserCache();
  const pageRead = newPageRead();
  const initialScenarios = [scenario(1)];
  const text = render(
    [
      createElement(BuilderMetrics, { key: "metrics", initialProfile: null, initialScenarios, pageRead }),
      createElement(BuilderStudio, { key: "studio", initialProfile: null, initialScenarios, initialFeed: [], pageRead }),
    ],
    client,
  );
  assert.match(text, /Scenario of visit 1/);
  assert.deepEqual(client.getQueryCache().getAll().map((entry) => entry.queryKey).sort(), [
    ["builder-feed", pageRead.id],
    ["builder-profile", pageRead.id],
    ["builder-scenarios", pageRead.id],
  ]);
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
  assert.equal(found.length, 13);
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
