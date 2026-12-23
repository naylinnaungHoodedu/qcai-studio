import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import type { TestContext } from "node:test";
import { fileURLToPath } from "node:url";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Children, createElement, isValidElement } from "react";
import type { ReactElement, ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import ArenaPage, { metadata as arenaMetadata } from "../src/app/arena/page";
import PrivacyPage from "../src/app/privacy/page";
import SimulationsPage, { metadata as simulationsMetadata } from "../src/app/simulations/page";
import { AcademySubjectBrowser } from "../src/components/academy-simulation-browser";
import { ArenaPanel } from "../src/components/arena-panel";
import { LearningDashboardView } from "../src/components/learning-dashboard";
import { SimulationStudio } from "../src/components/simulation-studio";
import { ACADEMY_SIMULATION_RECORDS, ACADEMY_SUBJECT_RECORDS } from "../src/lib/academy-simulations";
import { LEARNING_MODES } from "../src/lib/learning-modes";
import { GUEST_MODE_NOTES } from "../src/lib/public-course";
import { EXPANSION_ROADMAP, FEATURE_AVAILABILITY, RECENT_UPDATES } from "../src/lib/public-status";
import {
  SIMULATION_ARCHITECTURE_NOTES,
  SIMULATION_MODULE_ENTRIES,
  SIMULATION_RECORDS,
  SIMULATION_STATUS_NOTE,
} from "../src/lib/simulations";
import type { ArenaLeaderboardEntry, ArenaStatus, LearningPulse } from "../src/lib/types";

// Public texts that name a count, a version, a switch or a date, held to the data and code they describe.
const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const read = (path: string) => readFileSync(resolve(REPO_ROOT, path), "utf8").replace(/\r\n/g, "\n");
const source = (path: string) => read(`apps/frontend/src/${path}`);
// The same on one line, for a search for a phrase that must not be there: a page's text may wrap at any word.
const flatSource = (path: string) => source(path).replace(/(?:\s|\{" "\})+/g, " ");
// The simulation counts in a rendered text, structured data included, in page order.
const shownCounts = (markup: string) =>
  markup.match(/\b\d+ (?:course studios|academy-style labs|academy labs|QC\+AI browser labs)/g) ?? [];
// Every source file of the site, for a claim that no page may make.
const sourceFiles = () =>
  readdirSync(resolve(REPO_ROOT, "apps/frontend/src"), { recursive: true, encoding: "utf8" })
    .map((path) => path.replace(/\\/g, "/"))
    .filter((path) => /\.tsx?$/.test(path));
// A component as the server renders it, with the query cache it would find in the browser.
const render = (element: ReactElement, client = new QueryClient()) =>
  renderToStaticMarkup(createElement(QueryClientProvider, { client }, element));
const visibleText = (markup: string) =>
  markup.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/\s+/g, " ");

const ARENA_COUNTS = { queue_size: 0, active_matches: 0, connected_players: 0 };
const ARENA_PLAYER: ArenaLeaderboardEntry = {
  public_handle: "handle-1",
  display_name: "First Player",
  xp: 120,
  matches_played: 3,
  wins: 2,
  skill_rating: 1010,
  adaptive_level: 2,
  win_rate_percent: 66.7,
  rank_label: "Explorer",
};
const PAGE_READ = { id: "visit-1", at: Date.now() };
const arenaPanel = (initialStatus: ArenaStatus | null, initialLeaderboard: ArenaLeaderboardEntry[] | null = []) =>
  createElement(ArenaPanel, { apiBaseUrl: "http://api.test", initialLeaderboard, initialStatus, pageRead: PAGE_READ });
// The arena page as the server makes it for one visit, with the answers of its two reads.
const arenaVisit = async (
  t: TestContext,
  { leaderboard = () => Response.json([]), status = () => Response.json({ ...ARENA_COUNTS, enabled: false }) }: {
    leaderboard?: () => Response;
    status?: () => Response;
  },
): Promise<ReactElement> => {
  const reads = t.mock.method(globalThis, "fetch", async (input: string) =>
    input.endsWith("/arena/leaderboard") ? leaderboard() : status(),
  );
  try {
    return await ArenaPage();
  } finally {
    reads.mock.restore();
  }
};
const arenaPage = async (t: TestContext, answers: Parameters<typeof arenaVisit>[1], client?: QueryClient) =>
  render(await arenaVisit(t, answers), client);
const unavailable = () => new Response("{}", { status: 503 });
const unreachable = () => {
  throw new TypeError("fetch failed");
};
// What a rendered panel does next in a browser: whether it asks for the profile, and how often it reads again.
const arenaReads = (client: QueryClient) => {
  const options = (key: string) =>
    client.getQueryCache().find({ queryKey: [key], exact: false })?.options as { enabled?: unknown; refetchInterval?: unknown } | undefined;
  return {
    profile: options("arena-profile")?.enabled,
    status: options("arena-status")?.refetchInterval,
    leaderboard: options("arena-leaderboard")?.refetchInterval,
  };
};
type ButtonProps = { children?: ReactNode; onClick?: () => void };
const findButton = (node: ReactNode, label: string): ReactElement<ButtonProps> | undefined => {
  for (const child of Children.toArray(node)) {
    if (!isValidElement<ButtonProps>(child)) continue;
    if (child.type === "button" && child.props.children === label) return child;
    const found = findButton(child.props.children, label);
    if (found) return found;
  }
  return undefined;
};
// Presses a start button once while the panel renders, then runs `next`. React renders a component again when it sets
// its own state during a render, so the markup shows the panel after the press, without a browser.
const pressStart = async (t: TestContext, status: ArenaStatus | null, label: string, next = (client: QueryClient) => void client) => {
  const requests: string[] = [];
  const fetched = t.mock.method(globalThis, "fetch", async (input: string) => {
    requests.push(input);
    return unavailable();
  });
  // The panel takes the player's name from the browser's storage and starts nothing without a name.
  const storage = { getItem: () => "First Player", setItem: () => undefined, removeItem: () => undefined };
  Object.defineProperty(globalThis, "window", { configurable: true, value: { localStorage: storage } });
  const client = new QueryClient();
  const panel = arenaPanel(status);
  const press = { done: false };
  const Pressed = () => {
    const tree = ArenaPanel(panel.props);
    if (!press.done) {
      press.done = true;
      const button = findButton(tree, label);
      assert.ok(button?.props.onClick, label);
      button.props.onClick();
      next(client);
    }
    return tree;
  };
  try {
    const markup = render(createElement(Pressed), client);
    await new Promise((done) => setImmediate(done));
    return { requests, text: visibleText(markup) };
  } finally {
    fetched.mock.restore();
    Reflect.deleteProperty(globalThis, "window");
  }
};
// The start buttons of a rendered arena page, each with whether it is disabled.
const arenaStarts = (markup: string) =>
  [...markup.matchAll(/<button([^>]*)>(Join ranked|Practice vs bot|Start ranked play)<\/button>/g)].map((match) => [
    match[2],
    / disabled=""/.test(match[1]),
  ]);
const ARENA_INVITATIONS = /Enter real-time ranked|Pick a mode and enter the arena|Join ranked play/;
// Runs a later read of a query that fails, as the page's polling would.
const failRead = (client: QueryClient, queryKey: string[]) =>
  client
    .fetchQuery({ queryKey, queryFn: () => Promise.reject(new Error("read failed")), retry: false })
    .catch(() => undefined);

test("public texts agree with the simulation data", () => {
  const studios = SIMULATION_RECORDS.length;
  const labs = ACADEMY_SIMULATION_RECORDS.length;
  const total = studios + labs;
  assert.equal(new Set([...SIMULATION_RECORDS, ...ACADEMY_SIMULATION_RECORDS].map((record) => record.href)).size, total);

  // The page heading is also the audit's expected heading, so both stay written out: change them with this number.
  assert.equal(total, 34);
  assert.match(source("app/simulations/page.tsx"), /<h1>Thirty-four QC\+AI simulations, /);
  assert.match(read("apps/frontend/scripts/a11y-routes.mjs"), /"Thirty-four QC\+AI simulations, /);
  assert.match(read("README.md"), new RegExp(`\\b${total} simulations\\b`));

  assert.match(String(simulationsMetadata.description), new RegExp(`\\b${studios} curriculum-aligned studios plus ${labs} academy-style`));
  assert.match(SIMULATION_STATUS_NOTE, new RegExp(`^The ${studios} course studios `));
  // Structured data, hero text, status note and module browser; then the sidebars of a studio and of a subject.
  assert.deepEqual(shownCounts(renderToStaticMarkup(createElement(SimulationsPage))), [
    `${total} QC+AI browser labs`,
    `${studios} course studios`,
    `${labs} academy-style labs`,
    `${studios} course studios`,
    `${studios} course studios`,
  ]);
  const studio = createElement(SimulationStudio, { modules: SIMULATION_MODULE_ENTRIES, simulation: SIMULATION_RECORDS[0] });
  assert.deepEqual(shownCounts(renderToStaticMarkup(studio)), [`${studios} course studios`]);
  const [subject] = ACADEMY_SUBJECT_RECORDS;
  const subjectPage = createElement(AcademySubjectBrowser, {
    subject,
    subjects: ACADEMY_SUBJECT_RECORDS,
    subjectSimulations: ACADEMY_SIMULATION_RECORDS.filter((record) => record.subjectSlug === subject.slug),
  });
  assert.deepEqual(shownCounts(renderToStaticMarkup(subjectPage)), [`${labs} academy labs`]);
  for (const path of [
    "app/simulations/page.tsx",
    "components/academy-simulation-browser.tsx",
    "components/simulation-browser.tsx",
    "components/simulation-studio.tsx",
    "lib/simulations.ts",
  ]) {
    assert.doesNotMatch(source(path), /\b(sixteen|eighteen)\b/i, path);
  }
});

test("public texts name no framework version", () => {
  const texts = [flatSource("app/about/page.tsx"), JSON.stringify(SIMULATION_ARCHITECTURE_NOTES)];
  for (const text of texts) {
    assert.match(text, /Next\.js/);
    assert.doesNotMatch(text, /(Next\.js|React) v?\d/);
  }
});

test("public texts say the arena is offline while the API refuses it outside development", () => {
  assert.match(read("apps/api/app/core/config.py"), /ARENA_ENABLED is not permitted outside development/);

  const practice = FEATURE_AVAILABILITY.find((item) => item.title === "Practice surfaces");
  assert.match(practice?.detail ?? "", /^Dashboard, projects, and builder are usable .* The arena is offline for now/);
  const arena = LEARNING_MODES.find((mode) => mode.surface === "Arena");
  assert.match(arena?.what ?? "", /Offline for now\.$/);
  assert.match(arena?.when ?? "", /^No match can start/);
  assert.doesNotMatch(arena?.cta ?? "enter", /enter|join|play/i);
  assert.match(source("components/learning-modes-guide.tsx"), /The arena is offline for now/);
  // The sentences above the availability cards name the same states as the cards.
  assert.match(source("app/page.tsx"), /what is available immediately, what runs in guest mode, and what is offline for now\./);
  assert.match(source("app/whats-new/page.tsx"), /<h2>What is available, in guest mode, or offline<\/h2>/);
});

test("the arena page offers play only when the API says that the arena is on", async (t) => {
  const names = ["Join ranked", "Practice vs bot", "Start ranked play"];
  // In every state the page reads the status and the leaderboard again by itself. Only "on" asks for the profile.
  const reads = (profile: boolean) => ({ profile, status: 5_000, leaderboard: 15_000 });
  const onClient = new QueryClient();
  const on = render(arenaPanel({ ...ARENA_COUNTS, enabled: true }), onClient);
  assert.deepEqual(arenaReads(onClient), reads(true));
  assert.deepEqual(arenaStarts(on), names.map((name) => [name, false]));
  assert.match(on, /Enter real-time ranked/);
  assert.match(on, /Pick a mode and enter the arena/);
  assert.match(on, /Join ranked play/);
  assert.doesNotMatch(on, /offline|not known right now/);

  const offClient = new QueryClient();
  const off = render(arenaPanel({ ...ARENA_COUNTS, enabled: false }), offClient);
  assert.deepEqual(arenaReads(offClient), reads(false));
  assert.deepEqual(arenaStarts(off), names.map((name) => [name, true]));
  assert.doesNotMatch(off, ARENA_INVITATIONS);
  assert.match(off, /role="status">The arena is offline for now\. The leaderboard remains available to view below\.<\/p>/);

  // Unknown: a failed read by the page, an answer without the flag, and a failed read after an answer of on or off.
  const unknown: Array<[string, string, QueryClient]> = [];
  const failures: Array<[string, () => Response]> = [["a refused status read", unavailable], ["no connection", unreachable]];
  for (const [name, status] of failures) {
    const client = new QueryClient();
    unknown.push([name, await arenaPage(t, { status }, client), client]);
  }
  const answers: Array<[string, ArenaStatus | null]> = [
    ["no answer", null],
    ["no flag", ARENA_COUNTS],
    ["an empty answer", {} as ArenaStatus],
    ["a flag that is not a boolean", { ...ARENA_COUNTS, enabled: "true" } as unknown as ArenaStatus],
  ];
  for (const [name, answer] of answers) {
    const client = new QueryClient();
    unknown.push([name, render(arenaPanel(answer), client), client]);
  }
  for (const enabled of [true, false]) {
    const client = new QueryClient();
    client.setQueryData(["arena-status", PAGE_READ.id], { ...ARENA_COUNTS, enabled });
    await failRead(client, ["arena-status", PAGE_READ.id]);
    unknown.push([`a failed read after ${enabled}`, render(arenaPanel({ ...ARENA_COUNTS, enabled }), client), client]);
  }
  for (const [name, markup, client] of unknown) {
    assert.deepEqual(arenaReads(client), reads(false), name);
    assert.deepEqual(arenaStarts(markup), names.map((start) => [start, true]), name);
    assert.doesNotMatch(markup, ARENA_INVITATIONS, name);
    assert.doesNotMatch(markup, /offline/i, name);
    assert.match(visibleText(markup), /The arena's status is not known right now, so the start buttons are disabled\./, name);
    assert.match(markup, /The arena profile is loaded only when the arena is known to be on\./, name);
  }
  // Counts that no answer gave are not shown as zero.
  assert.match(visibleText(unknown[0][1]), /Queue unknown Live matches unknown Connected unknown/);
  assert.match(visibleText(off), /Queue 0 Live matches 0 Connected 0/);

  // The page's description is the same in every state, so it names no state.
  assert.match(String(arenaMetadata.description), /A match can start only while the arena is switched on\.$/);
  assert.doesNotMatch(String(arenaMetadata.description), /offline/i);
});

test("a start button asks for a match only while the arena is on, and a failed status read keeps a started match", async (t) => {
  for (const label of ["Join ranked", "Practice vs bot", "Start ranked play"]) {
    const on = await pressStart(t, { ...ARENA_COUNTS, enabled: true }, label);
    assert.deepEqual(on.requests, ["/api/backend/arena/ticket"], label);
    assert.match(on.text, /Status: Connecting ?\./, label);
    // The handler refuses by itself too, beside the button's disabled attribute.
    for (const status of [{ ...ARENA_COUNTS, enabled: false }, ARENA_COUNTS, null]) {
      const refused = await pressStart(t, status, label);
      assert.deepEqual(refused.requests, [], label);
      assert.match(refused.text, /Status: Idle ?\./, label);
    }
  }
  const started = await pressStart(t, { ...ARENA_COUNTS, enabled: true }, "Practice vs bot", (client) => {
    client.getQueryCache().find({ queryKey: ["arena-status", PAGE_READ.id] })?.setState({ status: "error", error: new Error("read failed") });
  });
  assert.match(started.text, /The arena's status is not known right now/);
  assert.match(started.text, /Status: Connecting ?\. Mode bot ?\. Launching an adaptive bot match\.\.\./);
});

test("a failed leaderboard read is not shown as an empty leaderboard", async (t) => {
  const failed = /The leaderboard could not be loaded/;
  const empty = /No ranked results yet|still empty/;
  // The server render, through the page and its two reads.
  const emptyPage = await arenaPage(t, {});
  assert.match(emptyPage, empty);
  assert.doesNotMatch(emptyPage, failed);
  for (const leaderboard of [unavailable, unreachable]) {
    const markup = await arenaPage(t, { leaderboard });
    assert.match(markup, failed);
    assert.doesNotMatch(markup, empty);
    assert.doesNotMatch(markup, /remains available to view/);
  }

  // A later read that fails: after an empty list, and after a list with a place in it.
  const later = async (entries: ArenaLeaderboardEntry[]) => {
    const client = new QueryClient();
    client.setQueryData(["arena-leaderboard", PAGE_READ.id], entries);
    await failRead(client, ["arena-leaderboard", PAGE_READ.id]);
    return render(arenaPanel({ ...ARENA_COUNTS, enabled: false }, entries), client);
  };
  const afterEmpty = await later([]);
  assert.match(afterEmpty, failed);
  assert.doesNotMatch(afterEmpty, empty);
  assert.doesNotMatch(afterEmpty, /last successful read/);
  const afterEntries = await later([ARENA_PLAYER]);
  assert.match(afterEntries, failed);
  assert.match(afterEntries, /The places below are from the last successful read\./);
  assert.match(afterEntries, /First Player/);
});

test("a return to the arena shows the page's own new read, not an older answer that the browser kept", async (t) => {
  const answers = (enabled: boolean, entries: ArenaLeaderboardEntry[]) => ({
    status: () => Response.json({ ...ARENA_COUNTS, enabled }),
    leaderboard: () => Response.json(entries),
  });
  type Visit = [answers: Parameters<typeof arenaVisit>[1], starts: boolean, shown: RegExp[], absent: RegExp[]];
  const on: Visit = [answers(true, []), true, [/Pick a mode and enter/, /No ranked results yet/], [/First Player/, /not known|offline/]];
  const off: Visit = [answers(false, [ARENA_PLAYER]), false, [/offline for now/, /First Player/], [/No ranked results yet|not known/]];
  const failed: Visit = [
    { status: unavailable, leaderboard: unavailable },
    false,
    [/status is not known right now/, /The leaderboard could not be loaded/],
    [/offline/, /First Player|No ranked results yet/],
  ];
  const show = ([, starts, shown, absent]: Visit, markup: string, name: string) => {
    const buttons = arenaStarts(markup);
    assert.ok(buttons.length >= 2 && buttons.every(([, disabled]) => disabled === !starts), name);
    for (const text of shown) assert.match(visibleText(markup), text, name);
    for (const text of absent) assert.doesNotMatch(visibleText(markup), text, name);
  };
  // One client for all visits, with the options of the site's own provider: an answer counts as new for 30 seconds.
  assert.match(source("components/providers.tsx"), /staleTime: 30_000,/);
  const kept = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000 } } });
  for (const [number, visit] of [on, failed, off, on, off, failed, on].entries()) {
    show(visit, await arenaPage(t, visit[0], kept), `visit ${number + 1}`);
  }

  // After a failed read the panel's next read, if it succeeds, shows its answer; the next visit is again its own.
  const element = await arenaVisit(t, failed[0]);
  show(failed, render(element, kept), "a failed read");
  const { pageRead } = element.props as { pageRead: typeof PAGE_READ };
  await kept.fetchQuery({ queryKey: ["arena-status", pageRead.id], queryFn: () => ({ ...ARENA_COUNTS, enabled: false }) });
  await kept.fetchQuery({ queryKey: ["arena-leaderboard", pageRead.id], queryFn: () => [ARENA_PLAYER] });
  show(off, render(element, kept), "a later read that succeeds");
  show(on, await arenaPage(t, on[0], kept), "the visit after it");
  // A page that the browser shows again from its history keeps the age of its read, so an old one is read again at once.
  const old = new QueryClient();
  render(createElement(ArenaPanel, { ...arenaPanel(null).props, initialStatus: ARENA_COUNTS, pageRead: { id: "old", at: 1 } }), old);
  for (const key of ["arena-status", "arena-leaderboard"]) {
    assert.equal(old.getQueryState([key, "old"])?.dataUpdatedAt, 1, key);
  }
});

test("no page says that every past arena result stays visible", () => {
  // The API gives the top 12 by default, and the page asks for no other number.
  assert.match(read("apps/api/app/api/routes/arena.py"), /def read_arena_leaderboard\(limit: int = Query\(default=12, /);
  assert.match(source("lib/api.ts"), /apiFetch<ArenaLeaderboardEntry\[\]>\("\/arena\/leaderboard"\)/);
  const panel = visibleText(render(arenaPanel({ ...ARENA_COUNTS, enabled: false }, [ARENA_PLAYER])));
  assert.match(panel, /This list shows the top places by XP, not every result\./);
  const practice = FEATURE_AVAILABILITY.find((item) => item.title === "Practice surfaces");
  const arena = LEARNING_MODES.find((mode) => mode.surface === "Arena");
  for (const text of [practice?.detail ?? "", arena?.when ?? "", panel]) {
    assert.match(text, /The leaderboard remains available to view/);
  }
  for (const path of sourceFiles()) {
    assert.doesNotMatch(flatSource(path), /past results|results? (stays?|remains?) (visible|on the leaderboard)/i, path);
  }
});

test("public texts say an email account works without an external provider", () => {
  const identity = FEATURE_AVAILABILITY.find((item) => item.title === "Persistent identity");
  assert.equal(identity?.status, "Available");
  assert.match(source("components/account-console.tsx"), /Create account with email/);
  assert.match(read("apps/api/app/api/routes/auth.py"), /@router\.post\("\/register", response_model=AuthSessionRead, status_code=status\.HTTP_201_CREATED\)/);
  for (const text of [identity?.detail ?? "", GUEST_MODE_NOTES[1]]) {
    assert.match(text, /create an account with email on the Account page/);
  }
  // No text around the availability and guest lists may say that accounts still wait for a configuration.
  for (const path of ["app/page.tsx", "app/modules/page.tsx", "app/whats-new/page.tsx"]) {
    assert.doesNotMatch(flatSource(path), /identity is configured|external identity|\bgated\b/i, path);
  }
});

test("the pages promise no AI feedback on projects while rules write it", () => {
  for (const service of ["project_studio", "learning_intelligence"]) {
    assert.doesNotMatch(read(`apps/api/app/services/${service}.py`), /anthropic|openai|gateway/i, service);
  }
  assert.match(source("app/page.tsx"), /get automatic draft feedback/);
  assert.match(source("components/projects-studio.tsx"), /get automatic feedback while drafting/);
  for (const path of ["app/page.tsx", "app/projects/page.tsx", "components/projects-studio.tsx"]) {
    assert.doesNotMatch(flatSource(path), /\bAI (draft )?(feedback|coach|review)|\bAI:/i, path);
  }
});

test("the dashboard says that rules write its feedback, and no page names an AI for a rule-based feature", () => {
  const feedback = {
    summary: "The draft is still too thin.",
    signal: "stabilize",
    confidence_label: "medium",
    recommended_actions: ["Name the classical baseline."],
    suggested_resources: [],
  };
  const pulse: LearningPulse = {
    id: 1, motivation_level: 4, focus_level: 3, energy_level: 3, session_minutes: 30, created_at: "2026-12-01T12:00:00Z",
  };
  const dashboard = (motivation: number, pulses: LearningPulse[]) => render(
    createElement(LearningDashboardView, {
      course: { id: "course", title: "Course", summary: "", modules: [], source_assets: [] },
      progress: {
        user_id: "private-learner", total_lessons: 12, visited_lessons: 0, completed_lessons: 0, progress_percent: 0,
        modules: [], lessons: [], recent_notes: [], recent_quiz_attempts: [],
      },
      initialDashboard: {
        profile: { user_id: "private-learner", target_role: "Quantum ML Engineer", weekly_goal_hours: 4, preferred_pace: "balanced", self_ratings: {} },
        metrics: {
          progress_percent: 0, motivation_score: motivation, focus_score: 58, momentum_score: 0, consistency_score: 0, active_streak_days: 0,
          weekly_goal_hours: 4, weekly_goal_progress_percent: 0, completed_lessons: 0, projects_submitted: 0, peer_reviews_completed: 0,
        },
        activity: [], heatmap: [], pulses, module_insights: [], recommendations: [], coach_feedback: feedback,
      },
      initialPath: { target_role: "Quantum ML Engineer", pace_mode: "balanced", adaptation_summary: "", steps: [] },
      initialGapReport: { target_role: "Quantum ML Engineer", role_summary: "", readiness_percent: 0, strengths: [], gaps: [], recommendations: [] },
    }),
  );
  const markup = dashboard(62, []);
  assert.match(markup, /aria-label="Describe your study question"/);
  assert.match(markup, />Get feedback<\/button>/);
  const text = visibleText(markup);
  assert.match(text, /Fixed rules work out your progress, motivation, focus, pacing, skill gaps, and study feedback/);
  assert.match(text, /Fixed rules write this feedback\. No AI model reads your text here\./);
  assert.match(text, /stabilize Suggested next steps The draft is still too thin\./);
  // The markup holds the accessible names too.
  assert.doesNotMatch(markup, /\bcoach|AI[- ]personali[sz]ed|\bconfidence\b/i);
  // Nothing measures a confidence: the API's label follows the text's length or the skill gap.
  const service = read("apps/api/app/services/learning_intelligence.py");
  // Before the first check-in both scores are fixed defaults, so the card may not name check-ins as their source.
  assert.match(service, /if focus_values else 58$/m);
  assert.match(service, /if motivation_values else 62$/m);
  assert.match(text, /Motivation 62 \/ 100 A default value until your first check-in\./);
  assert.doesNotMatch(text, /Worked out from your recent check-ins/);
  assert.match(visibleText(dashboard(80, [pulse])), /Motivation 80 \/ 100 Worked out from your recent check-ins\./);
  assert.match(service, /confidence_label="medium" if signal == "stabilize" else "high"/);
  assert.match(service, /confidence_label="high" if top_gap\.gap <= 1\.0 else "medium"/);
  for (const path of sourceFiles()) {
    assert.doesNotMatch(flatSource(path), /confidence_label\} confidence/, path);
    assert.doesNotMatch(flatSource(path), /\bAI[- ](coach(ing)?|personali[sz]ed|rival|(assisted )?router(?! runs in this lab))\b/i, path);
  }
  assert.match(source("components/simulation-gallery.tsx"), /No AI router runs in this lab\./);
});

test("the public texts link guest activity to the browser and name both kinds of source of an AI answer", () => {
  const practice = FEATURE_AVAILABILITY.find((item) => item.title === "Practice surfaces")?.detail ?? "";
  for (const text of [practice, GUEST_MODE_NOTES[1]]) {
    assert.match(text, /Guest activity is linked to this browser\./);
  }
  // The guest cookie outlives the browser session, so no text may name the session as the limit.
  assert.match(source("lib/guest-session.ts"), /60 \* 60 \* 24 \* 365/);
  for (const text of [practice, ...GUEST_MODE_NOTES]) {
    assert.doesNotMatch(text, /browser (guest )?session/i);
  }
  // The tutor may select a course reading beside the lesson texts.
  assert.match(read("apps/api/app/services/teaching_assistant.py"), /authored_reading=lesson\.title\.startswith\(tutor_passages\.READING_PREFIX\)/);
  const answers = FEATURE_AVAILABILITY.find((item) => item.title === "Search and Q&A")?.detail ?? "";
  for (const text of [answers, GUEST_MODE_NOTES[2], flatSource("app/about/page.tsx")]) {
    assert.match(text, /course lessons and short readings/);
    assert.doesNotMatch(text, /lesson text/);
  }
});

test("recent updates are dated newest first, in plain words", () => {
  const days = RECENT_UPDATES.map((item) => Date.parse(`${item.date} UTC`));
  assert.ok(days.every((day) => Number.isFinite(day)));
  assert.deepEqual(days, [...days].sort((left, right) => right - left));
  assert.equal(new Set(RECENT_UPDATES.map((item) => `${item.date}-${item.title}`)).size, RECENT_UPDATES.length);
  for (const item of RECENT_UPDATES) {
    assert.doesNotMatch(`${item.title} ${item.detail}`, /\b(phase|slice|gate|exit)\b|\b[A-Z]{1,3}\d?-\d+|#\d/i, item.title);
  }
});

test("the roadmap does not list finished work as open", () => {
  const roadmap = EXPANSION_ROADMAP.map((item) => item.detail).join(" ");
  assert.doesNotMatch(roadmap, /Lighthouse/);
  assert.doesNotMatch(flatSource("app/whats-new/page.tsx"), /first interactive simulator build/);
});

test("the README and the privacy page say hybrid retrieval is off whatever keys are set", () => {
  assert.match(read("apps/api/app/core/config.py"), /^ {4}semantic_retrieval_enabled: bool = False$/m);
  // The gateway names a reason to give no embedder in every case, and refuses a learner's query by itself.
  const embeddings = read("apps/api/app/gateway/embeddings.py");
  const problem = embeddings.match(/\ndef embedding_problem\([\s\S]*?(?=\n\n\ndef )/)?.[0] ?? "";
  assert.match(problem, /\n {4}return "learner_text"$/);
  assert.doesNotMatch(problem, /return None/);
  assert.match(embeddings, /if embedding_problem\(.*\) is not None:\n {8}return None\n/);
  assert.match(read("apps/api/app/gateway/policy.py"), /if purpose == "query":\n {12}raise PayloadViolation\("learner_text"\)/);
  const line = read("README.md").split("\n").find((text) => text.includes("Pinecone-backed"));
  assert.match(line ?? "", /cannot run, whatever keys are set/);
  assert.match(line ?? "", /`SEMANTIC_RETRIEVAL_ENABLED` is off by default/);
  assert.match(line ?? "", /`openai-embeddings` in `MODEL_EGRESS_PROVIDERS`/);
  // The submission summary still names an OpenAI option, so it opens as a dated snapshot that corrects it.
  assert.match(
    read("PROJECT_SUMMARY.md"),
    /^# QC\+AI Studio\n\n> \*\*Dated snapshot of 2026-03-30\.\*\* .* the product cannot use OpenAI for search or answers, whatever keys are set\./,
  );

  // The privacy page: OpenAI and Pinecone in the one sentence that says they get nothing; sign-in and tutor apart.
  const markup = renderToStaticMarkup(createElement(PrivacyPage));
  const paragraphs = [...markup.matchAll(/<p[^>]*>([\s\S]*?)<\/p>/g)].map((match) => visibleText(match[1]).trim());
  const naming = (name: RegExp) => paragraphs.filter((text) => name.test(text));
  assert.deepEqual(naming(/OpenAI|Pinecone/), [
    "OpenAI and Pinecone do not receive your questions or search text: the search code that could use them is inactive, and its present rules refuse to send that text, whatever keys are set.",
  ]);
  assert.equal(visibleText(markup).match(/OpenAI|Pinecone/g)?.length, 2);
  const [auth0] = naming(/Auth0/);
  assert.equal(auth0, "Auth0 is used only for the optional external sign-in, and only on a deployment that configures it. It does not receive your questions.");
  assert.ok(naming(/Anthropic \(the Claude API\)/).every((text) => !/Auth0|OpenAI|Pinecone/.test(text)));
  assert.equal(naming(/Anthropic \(the Claude API\)/).length, 1);
});
