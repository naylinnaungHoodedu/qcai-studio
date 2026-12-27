import assert from "node:assert/strict";
import { setTimeout as pause } from "node:timers/promises";
import test from "node:test";
import type { TestContext } from "node:test";

import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AppRouterContext } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { act, createElement } from "react";
import type { ComponentProps, ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";

import { LearningDashboardView } from "../src/components/learning-dashboard";
import { ignoreHeldKey } from "../src/components/live-status";
import { NotesPanel } from "../src/components/notes-panel";
import { ProjectsStudio } from "../src/components/projects-studio";
import { QAPanel } from "../src/components/qa-panel";
import { QuizPanel } from "../src/components/quiz-panel";
import { newDocument, siteModule } from "./new-document";

// What the dashboard, the project studio, the lesson notes and the account page say while they load, save and fail. The
// real components run with their effects, queries and mutations on the installed React. No browser DOM library is
// installed, so the few DOM operations that React needs are below. As in Chrome, focus falls back to the body when the
// focused control is disabled or leaves the page.

class FakeNode {
  parentNode: FakeNode | null = null;
  childNodes: FakeNode[] = [];
  attributes: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty() {} };
  namespaceURI = "http://www.w3.org/1999/xhtml";
  nodeValue: string | null = null;
  ownerDocument: { focused: FakeNode | null; jumped: boolean } | null = null;
  constructor(readonly nodeType: number, readonly nodeName: string) {}
  get tagName() { return this.nodeName; }
  get options() { return this.all().filter((node) => node.nodeName === "OPTION"); }
  get firstChild(): FakeNode | null { return this.childNodes[0] ?? null; }
  get lastChild(): FakeNode | null { return this.childNodes.at(-1) ?? null; }
  get nextSibling(): FakeNode | null {
    return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] ?? null;
  }
  get isConnected(): boolean { return this.nodeName === "HTML" || (this.parentNode?.isConnected ?? false); }
  get textContent(): string { return this.nodeValue ?? this.childNodes.map((child) => child.textContent).join(""); }
  set textContent(text: string) {
    this.childNodes = [];
    if (text) {
      const child = new FakeNode(3, "#text");
      child.nodeValue = text;
      this.appendChild(child);
    }
  }
  insertBefore(child: FakeNode, before: FakeNode | null) {
    child.parentNode?.removeChild(child);
    this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, child);
    child.parentNode = this;
    return child;
  }
  appendChild(child: FakeNode) { return this.insertBefore(child, null); }
  removeChild(child: FakeNode) {
    this.childNodes = this.childNodes.filter((other) => other !== child);
    child.parentNode = null;
    return child;
  }
  setAttribute(name: string, value: string) { this.attributes[name.toLowerCase()] = String(value); }
  removeAttribute(name: string) { delete this.attributes[name.toLowerCase()]; }
  addEventListener() {}
  removeEventListener() {}
  contains(other: FakeNode | null): boolean { return other === this || (other !== null && this.contains(other.parentNode)); }
  // Nothing here has a height.
  getBoundingClientRect() { return { top: 0, bottom: 1 }; }
  closest(selector: string): FakeNode | null {
    return this.nodeName === selector.toUpperCase() ? this : (this.parentNode?.closest(selector) ?? null);
  }
  focus(options?: { preventScroll?: boolean }) {
    const focusable = /^(?:A|BUTTON|INPUT|TEXTAREA|SELECT)$/.test(this.nodeName) || "tabindex" in this.attributes;
    if (this.ownerDocument && focusable && !("disabled" in this.attributes)) {
      this.ownerDocument.focused = this;
      this.ownerDocument.jumped ||= !options?.preventScroll;
    }
  }
  all(): FakeNode[] { return [this, ...this.childNodes.flatMap((child) => child.all())]; }
}

function fakeDocument() {
  const create = (type: number, name: string) => Object.assign(new FakeNode(type, name), { ownerDocument: document });
  const document = {
    nodeType: 9, nodeName: "#document", cookie: "", focused: null as FakeNode | null, jumped: false, defaultView: globalThis,
    addEventListener() {},
    removeEventListener() {},
    createElement: (name: string) => create(1, name.toUpperCase()),
    createElementNS: (_: string, name: string) => create(1, name),
    createTextNode: (text: string) => Object.assign(create(3, "#text"), { nodeValue: text }),
    documentElement: null as FakeNode | null,
    body: null as FakeNode | null,
    get activeElement() {
      if (!this.focused?.isConnected || "disabled" in this.focused.attributes) this.focused = this.body;
      return this.focused;
    },
  };
  const container = create(1, "DIV");
  document.documentElement = create(1, "HTML");
  document.body = create(1, "BODY");
  document.documentElement.appendChild(document.body);
  document.body.appendChild(container);
  return { document, container };
}

type Request = { method: string; path: string; body: Record<string, unknown> };
type Answer = Response | Promise<Response>;

async function open(t: TestContext, page: ReactNode | (() => ReactNode), api: (request: Request) => Answer, pathname = "/", first?: (request: Request) => Answer) {
  const { document, container } = fakeDocument();
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  const events = new EventTarget();
  const globals = {
    window: globalThis, self: globalThis, document, HTMLIFrameElement: class {}, IS_REACT_ACT_ENVIRONMENT: true,
    localStorage: storage, sessionStorage: storage,
    addEventListener: events.addEventListener.bind(events), removeEventListener: events.removeEventListener.bind(events), dispatchEvent: events.dispatchEvent.bind(events),
    location: { href: "http://localhost/", origin: "http://localhost", protocol: "http:", pathname },
    // An open channel to other tabs would keep the test's process alive.
    navigator: { onLine: true }, BroadcastChannel: undefined,
  };
  const earlier = Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)] as const);
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const sent: Request[] = [];
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.replace("/api/backend", "");
    // A later read asks as well who that is. The account page's tests give their own answer.
    if (path === "/auth/me" && pathname === "/") return json({ user_id: "learner" });
    const request = { method: options.method ?? "GET", path, body: options.body ? JSON.parse(String(options.body)) : {} };
    sent.push(request);
    return (first ?? api)(request);
  });
  // The site repeats a failed read three times first; here the first failure counts.
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, gcTime: Infinity, retry: false } } });
  const root = createRoot(container as unknown as Element);
  const router = {} as unknown as ComponentProps<typeof AppRouterContext.Provider>["value"];
  const settle = () => act(async () => { for (let turn = 0; turn < 6; turn += 1) await pause(1); });
  const isLive = ({ attributes }: FakeNode) =>
    attributes["aria-live"] === "polite" && (attributes["aria-atomic"] === "true" || attributes.role === "status");
  // The live regions of the first paint: a screen reader announces only a text that arrives in a region it knows.
  await act(async () => {
    root.render(createElement(AppRouterContext.Provider, { value: router }, createElement(QueryClientProvider, { client }, typeof page === "function" ? page() : page)));
  });
  if (first) {
    // The page has its first answers before the test begins.
    await settle();
    first = undefined;
    sent.length = 0;
  }
  const known = container.all().filter(isLive);
  const places = known.map((node) => node.attributes.class);
  const saidAtFirst = known.map((node) => node.textContent).join("");
  t.after(async () => {
    await act(async () => root.unmount());
    // Their timers would keep the test's process alive.
    for (const mutation of client.getMutationCache().getAll()) mutation.destroy();
    client.clear();
    for (const [name, descriptor] of earlier) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
  });

  const find = (what: string | RegExp, tag?: string) => {
    const node = container.all().find((item) => item.nodeType === 1 && (tag === undefined || item.nodeName === tag)
      && (typeof what === "string" ? item.textContent === what || item.attributes["aria-label"] === what : what.test(item.textContent)));
    assert.ok(node, `${what} is on the page`);
    return node;
  };
  const propsOf = (node: FakeNode) => {
    const key = Object.keys(node).find((name) => name.startsWith("__reactProps$"));
    return key ? (node as unknown as Record<string, Record<string, (event: object) => void>>)[key] : {};
  };
  const change = (node: FakeNode, value: string) =>
    act(async () => {
      propsOf(node).onChange({ target: { value } });
      for (let up = node.parentNode; up?.parentNode; up = up.parentNode) propsOf(up).onChange?.({ target: { value } });
    });
  // The keyboard's way: focus the button, press it. A button of a form submits the form, as Enter in a field also does; a
  // disabled one does neither.
  const press = async (button: FakeNode, times = 1) => {
    // A button that stays focused while it is busy must refuse the repeats of a held Enter key, or each answer sends again.
    if ("aria-disabled" in button.attributes) {
      let refused = false;
      const held = { key: "Enter", repeat: true, target: button, preventDefault: () => (refused = true) };
      for (let up: FakeNode | null = button; up?.parentNode; up = up.parentNode) propsOf(up).onKeyDown?.(held);
      assert.ok(refused, `"${button.textContent}" refuses a held Enter key`);
    }
    for (let time = 0; time < times; time += 1) {
      await act(async () => {
        if (time === 0) button.focus({ preventScroll: true });
        const form = button.attributes.type === "button" ? null : button.closest("form");
        if ("disabled" in button.attributes) return;
        if (form) propsOf(form).onSubmit({ preventDefault() {} });
        else propsOf(button).onClick({ currentTarget: button });
        // The second press comes at once, before React has drawn the running state; the later ones after it.
        if (time === 0 && times > 1) {
          if (form) propsOf(form).onSubmit({ preventDefault() {} });
          else propsOf(button).onClick({ currentTarget: button });
        }
      });
      await act(async () => { await pause(5); });
    }
  };
  let shownKey: string | undefined;
  const render = (shown: ReactNode, key = shownKey) => act(async () => {
    shownKey = key;
    root.render(createElement(AppRouterContext.Provider, { key, value: router }, createElement(QueryClientProvider, { client }, shown)));
  });
  // The page again, as from the browser's history after a long time: the same props, and of the cache only what has no limit.
  const showAgain = async (view = page as ReactNode) => {
    await render(null, "none");
    client.getQueryCache().clear();
    for (const mutation of client.getMutationCache().getAll()) {
      if (mutation.options.gcTime !== Infinity && mutation.state.status !== "pending") client.getMutationCache().remove(mutation);
    }
    await render(view, "again");
  };
  // A link to the page that is already open: the server reads the page again, and the components stay.
  const openSamePage = (view: ReactNode) => render(view);
  return {
    change, client, find, openSamePage, press, sent, settle, saidAtFirst, showAgain,
    has: (text: string) => container.all().some((node) => node.nodeType === 1 && node.textContent === text),
    text: () => container.textContent,
    value: (node: FakeNode) => String((propsOf(node) as Record<string, unknown>).value),
    said: () => {
      // A region that leaves or joins the layout switches off the browser's scroll anchoring, and the page jumps.
      assert.deepEqual(known.map((node) => node.attributes.class), places);
      const texts = known.filter((node) => node.isConnected).map((node) => node.textContent).filter(Boolean);
      const shown = container.all().filter((node) => node.attributes["aria-hidden"] === "true").map((node) => node.textContent);
      for (const text of texts) assert.ok(shown.includes(text), `"${text}" is also visible`);
      return texts;
    },
    hasFocus: (node: FakeNode) => {
      assert.ok(!document.jumped, "a focus that the page moves does not scroll the page under the reader");
      return document.activeElement === node;
    },
  };
}

test("only the repeats of a held Enter key are refused, and never a line break", () => {
  const refuses = (key: string, repeat: boolean, tagName: string) => {
    let refused = false;
    ignoreHeldKey({ key, repeat, target: { tagName }, preventDefault: () => (refused = true) } as unknown as Parameters<typeof ignoreHeldKey>[0]);
    return refused;
  };
  assert.ok(refuses("Enter", true, "BUTTON") && refuses("Enter", true, "INPUT"));
  assert.ok(!refuses("Enter", false, "BUTTON"), "a new press counts");
  assert.ok(!refuses("Enter", true, "TEXTAREA"), "held Enter writes line breaks");
  assert.ok(!refuses("Tab", true, "BUTTON") && !refuses("a", true, "INPUT"));
});

const json = (value: unknown, status = 200) => Response.json(value, { status });
const down = () => json({ error: "upstream_unavailable", detail: "The frontend proxy could not reach the API upstream." }, 502);
const gate = () => {
  let release: (answer: Response) => void = () => undefined;
  const answer = new Promise<Response>((resolve) => (release = resolve));
  return { answer, release: (value: Response) => release(value) };
};
const newRead = () => ({ id: crypto.randomUUID(), readAt: 0 });
const isBusy = (button: FakeNode) => button.attributes["aria-disabled"] === "true";

// ---------------------------------------------------------------------------------------------------------- dashboard

const PROFILE = { user_id: "learner", target_role: "Quantum ML Engineer", weekly_goal_hours: 4, preferred_pace: "balanced", self_ratings: { optimization: 3 } };
const DASHBOARD = {
  profile: PROFILE,
  metrics: {
    progress_percent: 41, motivation_score: 60, focus_score: 58, momentum_score: 0, consistency_score: 0, active_streak_days: 1,
    weekly_goal_hours: 4, weekly_goal_progress_percent: 0, completed_lessons: 5, projects_submitted: 0, peer_reviews_completed: 0,
  },
  activity: [], pulses: [], module_insights: [], recommendations: [],
  heatmap: Array.from({ length: 90 }, (_, day) => ({
    date: new Date(Date.UTC(2026, 8, 1 + day)).toISOString().slice(0, 10), events: day % 3, intensity: day % 3, goal_minutes: day === 4 ? 25 : null,
  })),
  coach_feedback: { summary: "", signal: "stabilize", confidence_label: "medium", recommended_actions: [], suggested_resources: [] },
};
const PROGRESS = {
  user_id: "learner", total_lessons: 12, visited_lessons: 1, completed_lessons: 1, progress_percent: 8, lessons: [],
  modules: [{ module_slug: "m1", status: "in_progress", progress_percent: 50 }],
  recent_notes: [{ id: 1, lesson_slug: "lesson", body: "A kept note.", created_at: "2026-12-01T12:00:00Z" }],
  recent_quiz_attempts: [{ id: 1, lesson_slug: "lesson", score: 2, created_at: "2026-12-01T12:00:00Z" }],
};
const PATH = { target_role: "", pace_mode: "balanced", adaptation_summary: "The kept path.", steps: [] };
const GAP = { target_role: "", role_summary: "The kept report.", readiness_percent: 37, strengths: [], gaps: [], recommendations: [] };
const dashboardPage = () =>
  createElement(LearningDashboardView, {
    course: { id: "course", title: "", summary: "", modules: [{ slug: "m1", title: "First module", summary: "", lessons: [] }], source_assets: [] } as unknown as ComponentProps<typeof LearningDashboardView>["course"],
    pageRead: newRead(),
  });
const dashboardReads = ({ path }: Request) =>
  json(path.endsWith("/dashboard") ? DASHBOARD : path.endsWith("/path") ? PATH : path.endsWith("/progress") ? PROGRESS : GAP);
// The dashboard once its first reads are answered. From then on api answers.
const openDashboard = (t: TestContext, api: (request: Request) => Answer) => open(t, dashboardPage(), api, "/", dashboardReads);

test("each day of the study heat map has its text, and no day is a tab stop", () => {
  const client = new QueryClient();
  const page = dashboardPage();
  client.setQueryData(["learning-dashboard", page.props.pageRead.id], DASHBOARD);
  const html = renderToStaticMarkup(createElement(QueryClientProvider, { client }, page));
  const grid = html.slice(html.indexOf('class="heatmap-grid"'));
  const cells = grid.match(/<div class="heatmap-cell[^>]*>.*?<\/div>/g) ?? [];
  assert.equal(cells.length, 90);
  const texts = cells.map((cell) => cell.replace(/<[^>]+>/g, ""));
  assert.deepEqual(texts.slice(0, 5), [
    "2026-09-01: 0 learning events", "2026-09-02: 1 learning event", "2026-09-03: 2 learning events", "2026-09-04: 0 learning events",
    "2026-09-05: 1 learning event, 25 focus minutes",
  ]);
  assert.ok(texts.every(Boolean));
  for (const cell of cells) assert.doesNotMatch(cell, /tabindex|<button|<a /i);
  assert.match(html, /<div aria-label="Learning events for each day" class="heatmap-grid" role="list">/);
});

for (const [name, path, button, saved, unsure, field] of [
  ["check-in", "/insights/check-ins", "Save check-in", "Check-in saved.", "It is not known if your check-in was saved. You can try again.", "Current blocker"],
  ["profile", "/insights/profile", "Save profile", "Profile saved.", "It is not known if your profile was saved. You can try again.", ""],
] as const) {
  test(`the ${name} says that it is saved or not, in a live region that is there before, and focus stays on its button`, async (t) => {
    let answer = gate();
    const page = await openDashboard(t, (request) => (request.method === "GET" ? dashboardReads(request) : answer.answer));
    assert.equal(page.saidAtFirst, "", "nothing is announced on the first load");
    const save = page.find(button, "BUTTON");
    const writes = () => page.sent.filter(({ method }) => method !== "GET");

    await page.press(save, 3);
    assert.equal(writes().length, 1, "a second submit while the first one runs sends nothing");
    assert.ok(writes()[0].path.startsWith(path.slice(0, 9)));
    assert.ok(page.hasFocus(save));
    assert.ok(isBusy(save));
    answer.release(down());
    await page.settle();
    assert.deepEqual(page.said(), [unsure]);
    assert.ok(page.hasFocus(save), "a failed save leaves the focus on its button");
    assert.ok(!isBusy(save));

    answer = gate();
    await page.press(save);
    assert.deepEqual(page.said(), [], "the old text goes away first, so the same text is announced again");
    answer.release(json({ detail: "Choose at least one goal." }, 422));
    await page.settle();
    assert.deepEqual(page.said(), ["Choose at least one goal."]);

    answer = gate();
    await page.press(save);
    answer.release(json(PROFILE));
    await page.settle();
    assert.deepEqual(page.said(), [saved]);
    assert.ok(page.hasFocus(save));
    await page.change(field ? page.find(field, "TEXTAREA") : page.find(/^Weekly goal hours/, "LABEL").childNodes[1], "7");
    assert.deepEqual(page.said(), [], "an entry changed after the save is not called saved");
  });
}

test("study feedback says that it is ready or not, and a failure keeps the shown feedback", async (t) => {
  const slow = gate();
  let answer: () => Answer = () => slow.answer;
  const page = await openDashboard(t, () => answer());
  await page.change(page.find("Describe your study question", "TEXTAREA"), "What is a QUBO?");
  const ask = page.find("Get feedback", "BUTTON");
  await page.press(ask, 3);
  assert.equal(page.sent.length, 1);
  assert.ok(page.hasFocus(ask));
  slow.release(json({ ...DASHBOARD.coach_feedback, summary: "Start with the baseline." }));
  await page.settle();
  assert.deepEqual(page.said(), ["Your feedback is ready below."]);
  answer = () => Promise.reject(new TypeError("Failed to fetch"));
  await page.press(ask);
  await page.settle();
  assert.deepEqual(page.said(), ["Feedback could not be loaded. You can try again."]);
  assert.match(page.text(), /Start with the baseline\./);
  assert.ok(page.hasFocus(ask));
});

test("a check-in entry changed during the save stays, and is not called saved", async (t) => {
  const answer = gate();
  const page = await openDashboard(t, (request) => (request.method === "GET" ? dashboardReads(request) : answer.answer));
  const goal = page.find("Most important outcome for this session", "TEXTAREA");
  const blocker = page.find("Current blocker", "TEXTAREA");
  await page.change(goal, "Read the proof.");
  await page.press(page.find("Save check-in", "BUTTON"));
  await page.change(blocker, "The notation.");
  answer.release(json({}));
  await page.settle();
  assert.deepEqual([goal, blocker].map(page.value), ["", "The notation."]);
  assert.deepEqual(page.said(), ["Your check-in was saved as you sent it. The entries that you changed since then are not saved yet."]);
});

test("a profile entry changed during the save stays, and the others take the saved values", async (t) => {
  const answer = gate();
  const page = await openDashboard(t, (request) => (request.method === "GET" ? dashboardReads(request) : answer.answer));
  const role = page.find(/^Target role/, "LABEL").childNodes[1];
  const hours = page.find(/^Weekly goal hours/, "LABEL").childNodes[1];
  const rating = page.find(/^Optimization/, "LABEL").all().find((node) => node.nodeName === "INPUT") as FakeNode;
  await page.press(page.find("Save profile", "BUTTON"));
  await page.change(role, "Quantum Optimization Analyst");
  await page.change(rating, "5");
  answer.release(json({ ...PROFILE, weekly_goal_hours: 6 }));
  await page.settle();
  assert.deepEqual([role, hours, rating].map(page.value), ["Quantum Optimization Analyst", "6", "5"]);
  assert.deepEqual(page.said(), ["Your profile was saved as you sent it. The entries that you changed since then are not saved yet."]);
});

test("study feedback says when it is not about the newer text, and the text stays", async (t) => {
  const answer = gate();
  const page = await openDashboard(t, () => answer.answer);
  const field = page.find("Describe your study question", "TEXTAREA");
  await page.change(field, "What is a QUBO?");
  await page.press(page.find("Get feedback", "BUTTON"));
  await page.change(field, "What is an ansatz?");
  answer.release(json({ ...DASHBOARD.coach_feedback, summary: "Start with the baseline." }));
  await page.settle();
  assert.equal(page.value(field), "What is an ansatz?");
  assert.deepEqual(page.said(), ["The feedback on the text that you sent is ready below. It is not about your newer text."]);
});

test("the dashboard keeps its numbers when a new read fails, says so, and offers Try again", async (t) => {
  let answer: (request: Request) => Answer = down;
  const page = await openDashboard(t, (request) => answer(request));
  await act(async () => { await page.client.invalidateQueries({ queryKey: ["skill-gap"] }); });
  await page.settle();
  assert.deepEqual(page.said(), ["This report could not be refreshed. The last one is shown."]);
  await act(async () => { await page.client.invalidateQueries(); });
  await page.settle();
  assert.deepEqual(page.said(), [
    "Your progress could not be refreshed. The last known numbers are shown.",
    "Your next steps could not be refreshed. The last ones are shown.",
    "This report could not be refreshed. The last one is shown.",
    "Your module states, notes and quiz history could not be refreshed. The last known ones are shown.",
  ]);
  assert.match(page.text(), /A kept note\./);
  assert.match(page.text(), /41%5 lessons completed/);
  assert.match(page.text(), /The kept path\./);
  assert.match(page.text(), /37% ready/);
  assert.match(page.text(), /This list could not be refreshed\. Your newest check-in may be missing\./);

  const retry = page.find("Try again", "BUTTON");
  const slow = gate();
  answer = () => slow.answer;
  const before = page.sent.length;
  await page.press(retry, 3);
  assert.equal(page.sent.length, before + 1, "one new read, however often the button is pressed");
  assert.match(page.text(), /41%5 lessons completed/);
  slow.release(down());
  await page.settle();
  assert.ok(page.hasFocus(retry), "a failed Try again keeps the focus");
  answer = dashboardReads;
  await page.press(retry);
  await page.settle();
  assert.equal(page.said().length, 3, "the note of the answered read goes away");
  assert.ok(page.hasFocus(page.find("Your learning dashboard", "H1")), "the button is gone, so the focus moves to its heading");
});

const LOADING = ["your activity", "your check-ins", "your feedback", "your profile settings", "your next steps", "this report", "your notes and quiz history"];
const UNKNOWN_FIGURES = /–%– lessons completed.*– \/ 100Follows your check-ins after the first one\..*– \/ 100– active days.*–%– planned hours.*Consistency – \/ 100/;

test("while the dashboard's first reads run, the course is there and nothing is a zero, empty or a choice of the learner", async (t) => {
  const page = await open(t, dashboardPage(), () => new Promise(() => undefined));
  assert.equal(page.saidAtFirst, "");
  for (const what of LOADING) assert.ok(page.has(`Loading ${what}...`), what);
  assert.match(page.text(), UNKNOWN_FIGURES);
  assert.match(page.text(), /First module.*–% progress/);
  assert.doesNotMatch(page.text().replace("Loading your feedback", ""), /could not|Could not|Save profile|Self-rating|stabilize|% ready.*0%/);
});

test("a personal read of the dashboard that fails hides nothing of the course and nothing of the other reads, and is tried again on its own", async (t) => {
  let broken = "";
  const page = await open(t, dashboardPage(), (request) => (request.path === broken || !broken ? down() : dashboardReads(request)));
  await page.settle();
  assert.deepEqual(page.said(), [
    "Your progress could not be loaded.", "Your next steps could not be loaded.", "This report could not be loaded.",
    "Your module states, notes and quiz history could not be loaded.",
  ]);
  assert.match(page.text(), /First module.*–% progress/);
  assert.match(page.text(), /Could not load your profile settings\. You can try again at the top of this page\./);
  assert.doesNotMatch(page.text(), /Loading|Save profile|Internal|upstream/);
  // One after the other comes back. What was typed meanwhile stays.
  const typed = page.find("Current blocker", "TEXTAREA");
  await page.change(typed, "The notation.");
  broken = "none";
  for (const [title, tag, shown] of [
    ["Recent notes and quiz history", "H2", /First modulein progress \| 50% progress.*A kept note\./], ["Role-fit readiness", "H2", /37% ready/],
    ["Your next steps", "H2", /The kept path\./], ["Your learning dashboard", "H1", /41%5 lessons completed.*Save profile/],
  ] as const) {
    assert.doesNotMatch(page.text(), shown);
    const heading = page.find(title, tag);
    const retry = heading.closest("section")?.all().find((node) => node.nodeName === "BUTTON" && node.textContent === "Try again");
    assert.ok(retry, title);
    await page.press(retry);
    await page.settle();
    assert.match(page.text(), shown);
    assert.ok(page.hasFocus(heading));
  }
  assert.deepEqual(page.said(), []);
  assert.equal(page.value(typed), "The notation.");
});

test("the panel about the self-ratings is there before, with and without an answer, and asks only a learner with the defaults", async (t) => {
  const NEUTRAL = /OnboardingYour skill baselineOpen self-ratingsYour adaptive path and skill-gap analysis start from the self-ratings in your profile settings\./;
  const ASKS = /OnboardingSet your skill baselineOpen self-ratings.*still leaning on default self-ratings/;
  for (const [name, api, text] of [
    ["loading", () => new Promise<Response>(() => undefined), NEUTRAL], ["failed", down, NEUTRAL], ["own ratings", dashboardReads, NEUTRAL],
    ["default ratings", (request: Request) => (request.path.endsWith("/dashboard") ? json({ ...DASHBOARD, profile: { ...PROFILE, self_ratings: { optimization: 2 } } }) : dashboardReads(request)), ASKS],
  ] as const) {
    await t.test(name, async (inner) => {
      const page = await open(inner, dashboardPage(), api);
      await page.settle();
      assert.match(page.text(), text);
    });
  }
});

test("an entry of the profile that was typed stays when the profile is read again", async (t) => {
  const page = await openDashboard(t, dashboardReads);
  const role = page.find(/^Target role/, "LABEL").childNodes[1];
  await page.change(role, "Quantum Optimization Analyst");
  await readAgain(page, "learning-dashboard");
  assert.equal(page.value(role), "Quantum Optimization Analyst");
});

// ----------------------------------------------------------------------------------------------------------- projects

const BRIEF = { slug: "p1", title: "A public brief", summary: "", difficulty: "core", estimated_hours: 4, deliverable: "", linked_lessons: [], rubric: [], submitted_count: 0, peer_reviews_received: 0 };
const SUBMISSION = {
  id: 1, project_slug: "p1", project_title: "P", title: "My own work", solution_summary: "", implementation_notes: "", confidence_level: 3, status: "submitted",
  ai_feedback_summary: null, ai_recommendations: [], average_peer_score: null, review_count: 0, created_at: "2026-12-01T12:00:00Z",
};
const NO_WORK = /No peer submissions are waiting|No project submissions yet/;

test("the project briefs are there before and without the learner's own lists, each of which loads, fails and is tried again on its own", async (t) => {
  let queue: () => Answer = () => new Promise(() => undefined);
  let own: () => Answer = () => new Promise(() => undefined);
  const api = ({ path }: Request) => (path.endsWith("/review-queue") ? queue() : path.endsWith("/my-submissions") ? own() : json([BRIEF]));
  const studio = () => createElement(ProjectsStudio, { initialCatalog: [BRIEF], pageRead: newRead() });
  await t.test("loading", async (inner) => {
    const page = await open(inner, studio(), api);
    assert.match(page.text(), /A public brief/);
    assert.ok(page.has("Loading your submissions...") && page.has("Loading the review queue..."));
    assert.doesNotMatch(page.text(), NO_WORK);
    assert.ok(page.has("–"), "the number of open reviews is unknown");
  });
  await t.test("one fails, as for a missing author in the queue", async (inner) => {
    queue = () => json({ detail: "Conflict." }, 409);
    own = () => json([SUBMISSION]);
    const page = await open(inner, studio(), api);
    await page.settle();
    assert.deepEqual(page.said(), ["The review queue could not be loaded."]);
    assert.match(page.text(), /A public brief.*My own work/);
    assert.doesNotMatch(page.text(), /Conflict|No peer submissions are waiting/);
    queue = () => json([]);
    await page.press(page.find("Try again", "BUTTON"));
    await page.settle();
    assert.deepEqual(page.said(), []);
    assert.ok(page.hasFocus(page.find("Review queue", "H2")));
  });
  await t.test("the learner's own list fails", async (inner) => {
    own = down;
    const page = await open(inner, studio(), api);
    await page.settle();
    assert.deepEqual(page.said(), ["Your submissions could not be loaded."]);
    assert.match(page.text(), /No peer submissions are waiting/);
    assert.doesNotMatch(page.text(), /No project submissions yet/);
  });
  await t.test("a later read that fails keeps the list", async (inner) => {
    own = () => json([SUBMISSION]);
    const page = await open(inner, studio(), api);
    await page.settle();
    own = down;
    await readAgain(page, "project-submissions");
    assert.deepEqual(page.said(), ["Your submissions could not be refreshed. The last known list is shown."]);
    assert.match(page.text(), /My own work/);
  });
});

// ----------------------------------------------------------------------------------------------------- project studio

const ROUTING_BRIEF = {
  slug: "routing", title: "Routing brief", summary: "", difficulty: "core", estimated_hours: 4, deliverable: "", linked_lessons: [], rubric: [],
  submitted_count: 7, peer_reviews_received: 3,
};
const submission = (id: number, status = "submitted") => ({
  id, project_slug: "routing", project_title: "Routing brief", title: `Work ${id}`, solution_summary: "", implementation_notes: "", confidence_level: 3,
  status, ai_feedback_summary: null, ai_recommendations: [], average_peer_score: null, review_count: 0, created_at: "2026-12-01T12:00:00Z",
});
const review = (id: number) => ({
  submission_id: id, project_slug: "routing", project_title: "Routing brief", title: `Review ${id}`, author_handle: "handle-1", solution_summary: "",
  implementation_notes: "", rubric: [{ id: "clarity", label: "Clarity", description: "" }],
});
type Studio = { catalog: Array<typeof ROUTING_BRIEF>; mine: Array<ReturnType<typeof submission>>; queue: Array<ReturnType<typeof review>> };
const studioPage = ({ catalog }: Studio) =>
  createElement(ProjectsStudio, { initialCatalog: catalog, pageRead: newRead() });
const studioReads = (state: Studio) => ({ path }: Request) =>
  json(path.endsWith("/catalog") ? state.catalog : path.endsWith("/my-submissions") ? state.mine : state.queue);

const STUDIO: Studio = { catalog: [ROUTING_BRIEF], mine: [submission(1)], queue: [review(2)] };

test("the project studio has separate texts for empty lists and for failed reads, and keeps what it has", async (t) => {
  const emptyStudio = { catalog: [], mine: [], queue: [] };
  const page = await open(t, studioPage(emptyStudio), down, "/", studioReads(emptyStudio));
  assert.equal(page.saidAtFirst, "");
  const empty = [/No projects are available yet\./, /No project submissions yet\./, /No peer submissions are waiting for review yet\./];
  for (const text of empty) assert.match(page.text(), text);
  await act(async () => { await page.client.invalidateQueries(); });
  await page.settle();
  for (const text of empty) assert.doesNotMatch(page.text(), text, "a failed read is not an empty list");
  assert.deepEqual(page.said(), ["The projects could not be loaded.", "Your submissions could not be loaded.", "The review queue could not be loaded."]);
  assert.match(page.text(), /Some of these numbers could not be refreshed\. The last known ones are shown\./);
});

test("the project studio keeps its lists when a new read fails, with a note", async (t) => {
  const page = await open(t, studioPage(STUDIO), down, "/", studioReads(STUDIO));
  await act(async () => { await page.client.invalidateQueries(); });
  await page.settle();
  for (const text of [/Routing brief/, /Work 1/, /Review 2/]) assert.match(page.text(), text);
  assert.deepEqual(page.said(), [
    "The projects could not be refreshed. The last known list is shown.",
    "Your submissions could not be refreshed. The last known list is shown.",
    "The review queue could not be refreshed. The last known list is shown.",
  ]);
});

const UNKNOWN_SUBMISSION = 'Your project may not have arrived. Look for it under "Submitted evidence" first, and submit again only if it is not there. Your text is still here.';

test("a project submission says its outcome, sends once, and keeps the entries and the focus on a failure", async (t) => {
  const state: Studio = { catalog: [ROUTING_BRIEF], mine: [], queue: [] };
  let answer = gate();
  const page = await open(t, studioPage(state), (request) => (request.method === "GET" ? studioReads(state)(request) : answer.answer), "/", studioReads(state));
  const summary = page.find("Solution summary", "TEXTAREA");
  await page.change(summary, "A short plan.");
  const submit = page.find("Submit assignment", "BUTTON");
  const posts = () => page.sent.filter(({ method }) => method === "POST").length;
  await page.press(submit, 3);
  assert.equal(posts(), 1);
  answer.release(down());
  await page.settle();
  // Nobody knows if it has arrived, so only the learner's own choice sends it again, after a look at the list.
  assert.deepEqual(page.said(), [UNKNOWN_SUBMISSION]);
  assert.ok(page.hasFocus(submit) && isBusy(submit));
  await page.press(submit);
  assert.equal(posts(), 1);
  answer = gate();
  await page.press(page.find("Submit again", "BUTTON"));
  assert.ok(page.hasFocus(submit), "the pressed button is gone");
  assert.equal(page.sent.at(-1)?.body.solution_summary, "A short plan.");
  answer.release(json(submission(1)));
  await page.settle();
  assert.deepEqual(page.said(), ["Your project was submitted."]);
  await page.change(summary, "Another plan.");
  assert.deepEqual(page.said(), []);

  answer = gate();
  await page.press(submit);
  const other = page.find(/^coreRouting brief/, "BUTTON");
  await page.press(other);
  await page.press(submit);
  assert.equal(page.sent.filter(({ method }) => method === "POST").length, 3, "another choice does not send a running submission again");
  assert.ok(isBusy(submit));
  answer.release(down());
  await page.settle();
  // The new form was still empty, so the text comes back. Another choice of the project does not make the outcome known.
  assert.deepEqual(page.said(), [UNKNOWN_SUBMISSION]);
  assert.equal(page.sent.at(-1)?.method, "GET", "the list is read again");
  await page.press(other);
  assert.deepEqual(page.said(), [UNKNOWN_SUBMISSION]);
  answer = gate();
  await page.press(page.find("Submit again", "BUTTON"));
  assert.equal(page.sent.at(-1)?.body.solution_summary, "Another plan.");
});

test("a retraction says its outcome in its own card, and the focus stays in the card when the button goes", async (t) => {
  const state: Studio = { catalog: [ROUTING_BRIEF], mine: [submission(1), submission(3)], queue: [] };
  let answer: () => Answer = down;
  const page = await open(t, studioPage(state), (request) => (request.method === "GET" ? studioReads(state)(request) : answer()), "/", studioReads(state));
  const card = page.find(/^Work 3/, "ARTICLE");
  const retract = card.all().find((node) => node.nodeName === "BUTTON");
  assert.ok(retract);
  await page.press(retract);
  await page.settle();
  const failed = "It is not known if this submission was retracted. You can try again.";
  assert.deepEqual(page.said(), [failed]);
  assert.ok(card.textContent.includes(failed), "the text is in the card of the pressed button");
  assert.ok(page.hasFocus(retract));

  const slow = gate();
  answer = () => slow.answer;
  await page.press(retract, 3);
  assert.equal(page.sent.filter(({ method }) => method !== "GET").length, 2, "one failed call and one running call");
  assert.ok(page.hasFocus(retract) && isBusy(retract));
  state.mine = [submission(1), submission(3, "retracted")];
  slow.release(json(state.mine[1]));
  await page.settle();
  assert.deepEqual(page.said(), ["Submission retracted."]);
  assert.ok(!retract.isConnected);
  assert.ok(page.hasFocus(card));
});

test("a retraction whose answer is lost is shown once the list has it", async (t) => {
  const state: Studio = { catalog: [ROUTING_BRIEF], mine: [submission(3)], queue: [] };
  const page = await open(t, studioPage(state), (request) => {
    if (request.method === "GET") return studioReads(state)(request);
    state.mine = [submission(3, "retracted")];
    return down();
  }, "/", studioReads(state));
  const card = page.find(/^Work 3/, "ARTICLE");
  await page.press(buttonOf(card) as FakeNode);
  await page.settle();
  assert.deepEqual(page.said(), ["Submission retracted."]);
  assert.match(card.textContent, /Status: retracted\./);
  assert.ok(!buttonOf(card) && page.hasFocus(card));
});

test("a retraction that waits for the connection says so, also when the page is shown again", async (t) => {
  const state: Studio = { catalog: [ROUTING_BRIEF], mine: [submission(1), submission(3)], queue: [] };
  const view = studioPage(state);
  const page = await open(t, view, (request) => (request.method === "GET" ? studioReads(state)(request) : down()), "/", studioReads(state));
  offline(t);
  await page.press(buttonOf(page.find(/^Work 3/, "ARTICLE")) as FakeNode);
  const wait = "Waiting for a connection to retract this submission. Keep this tab open.";
  assert.deepEqual(page.said(), [wait]);
  await page.openSamePage(null);
  await page.openSamePage(view);
  assert.ok(page.has(wait));
  await online();
  await page.settle();
  assert.ok(!page.has(wait));
  assert.equal(page.sent.filter(({ method }) => method === "DELETE").length, 1);
});

test("a review that was started is not called gone from the queue while the same page reads its queue again", async (t) => {
  const state: Studio = { catalog: [ROUTING_BRIEF], mine: [], queue: [review(4)] };
  const slow = gate();
  const page = await open(t, studioPage(state), (request) => (request.path.endsWith("/review-queue") ? slow.answer : studioReads(state)(request)), "/", studioReads(state));
  await page.change(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
  await page.openSamePage(studioPage(state));
  await page.settle();
  assert.ok(page.has("Loading the review queue..."));
  assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA")), "Name the baseline.");
  assert.doesNotMatch(page.text(), /no longer has this submission/);
  slow.release(json([review(4)]));
  await page.settle();
  assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA")), "Name the baseline.");
});

const buttonOf = (card: FakeNode) => card.all().find((node) => node.nodeName === "BUTTON");
const readAgain = async (page: Awaited<ReturnType<typeof open>>, name: string) => {
  await act(async () => { await page.client.invalidateQueries({ queryKey: [name] }); });
  await page.settle();
};

for (const [name, late] of [["fails", false], ["is late", true]] as const) {
  test(`an accepted retraction is shown when the refresh of the list ${name}, and is not offered again`, async (t) => {
    const state: Studio = { catalog: [ROUTING_BRIEF], mine: [submission(1), submission(3)], queue: [] };
    const slow = gate();
    let reads: (request: Request) => Answer = (request) => (late && request.path.endsWith("/my-submissions") ? slow.answer : down());
    const view = studioPage(state);
    const page = await open(t, view, (request) => (request.method === "GET" ? reads(request) : json(submission(3, "retracted"))), "/", studioReads(state));
    const card = page.find(/^Work 3/, "ARTICLE");
    const retracted = () => {
      const now = page.find(/^Work 3/, "ARTICLE");
      assert.match(now.textContent, /Status: retracted\./);
      assert.ok(!buttonOf(now), "Retract is not offered again");
      const other = page.find(/^Work 1/, "ARTICLE");
      assert.match(other.textContent, /Status: submitted\./);
      assert.equal(buttonOf(other)?.textContent, "Retract submission");
    };
    const button = buttonOf(card);
    assert.ok(button);
    await page.press(button);
    await page.settle();
    retracted();
    assert.ok(page.hasFocus(card));
    assert.ok(page.said().includes("Submission retracted."));
    if (late) {
      slow.release(down());
      await page.settle();
      retracted();
    }
    assert.ok(page.said().includes("Your submissions could not be refreshed. The last known list is shown."), "the rest of the list may be old");
    // An answer that the API gave before the retraction, with a new number of reviews.
    reads = (request) => (request.path.endsWith("/my-submissions") ? json([submission(1), { ...submission(3), review_count: 2 }]) : down());
    await readAgain(page, "project-submissions");
    retracted();
    assert.match(card.textContent, /2 peer reviews recorded/);
    reads = studioReads(state);
    await page.showAgain();
    await page.settle();
    retracted();
    assert.equal(page.sent.filter(({ method }) => method === "DELETE").length, 1);
  });
}

test("only the card in use says that it is retracting or that its review is on its way, also when the page is shown again", async (t) => {
  const state: Studio = { catalog: [ROUTING_BRIEF], mine: [submission(1), submission(3)], queue: [review(2), review(4)] };
  const slow = gate();
  const page = await open(t, studioPage(state), (request) => (request.method === "GET" ? studioReads(state)(request) : slow.answer), "/", studioReads(state));
  const labels = () => [/^Work 1/, /^Work 3/, /^Review 2/, /^Review 4/].map((card) => {
    const button = buttonOf(page.find(card, "ARTICLE"));
    assert.ok(button);
    return `${button.textContent}${isBusy(button) ? " (busy)" : ""}`;
  });
  const press = async (card: RegExp) => {
    const button = buttonOf(page.find(card, "ARTICLE"));
    assert.ok(button);
    await page.press(button, 2);
  };
  await press(/^Work 3/);
  await press(/^Review 4/);
  const running = ["Retract submission (busy)", "Retracting... (busy)", "Submit review (busy)", "Submitting... (busy)"];
  assert.deepEqual(labels(), running);
  await press(/^Work 1/);
  await press(/^Review 2/);
  await page.showAgain();
  await page.settle();
  assert.deepEqual(labels(), running);
  await press(/^Work 3/);
  await press(/^Work 1/);
  assert.equal(page.sent.filter(({ method }) => method !== "GET").length, 2, "one retraction and one review");
  slow.release(down());
  await page.settle();
  assert.deepEqual(labels(), ["Retract submission", "Retract submission", "Submit review", "Submit review"]);
});

for (const [name, late] of [["fails", false], ["is late", true]] as const) {
  test(`an accepted submission is in the list when the refresh ${name}, once, and can be retracted`, async (t) => {
    const state: Studio = { catalog: [ROUTING_BRIEF], mine: [], queue: [] };
    const slow = gate();
    let reads: (request: Request) => Answer = (request) => (late && request.path.endsWith("/my-submissions") ? slow.answer : down());
    let id = 6;
    const page = await open(t, studioPage(state), (request) =>
      request.method === "GET" ? reads(request) : json(request.method === "POST" ? submission((id += 1)) : submission(7, "retracted")), "/", studioReads(state));
    const titles = () => page.find("Submitted evidence", "H2").closest("section")?.all()
      .filter((node) => node.nodeName === "STRONG").map((node) => node.textContent);
    const submit = page.find("Submit assignment", "BUTTON");
    await page.press(submit);
    await page.settle();
    assert.ok(page.said().includes("Your project was submitted."));
    assert.ok(page.hasFocus(submit));
    assert.deepEqual(titles(), ["Work 7"]);
    assert.doesNotMatch(page.text(), /No project submissions yet/);
    if (late) {
      slow.release(down());
      await page.settle();
      assert.deepEqual(titles(), ["Work 7"]);
    }
    assert.ok(page.said().includes("Your submissions could not be refreshed. The last known list is shown."));
    await page.press(submit);
    await page.settle();
    assert.deepEqual(titles(), ["Work 8", "Work 7"], "the newest is first, as in the API's list");

    const card = page.find(/^Work 7/, "ARTICLE");
    const retract = buttonOf(card);
    assert.ok(retract);
    await page.press(retract);
    await page.settle();
    assert.match(card.textContent, /Status: retracted\./);
    assert.ok(!buttonOf(card) && page.hasFocus(card));
    await page.showAgain();
    assert.deepEqual(titles(), ["Work 8", "Work 7"], "the page from the browser's history has the old list too");

    // The API gives the newest submissions only, so an older one can leave the list.
    reads = studioReads({ ...state, mine: [submission(9), submission(8)] });
    await readAgain(page, "project-submissions");
    assert.deepEqual(titles(), ["Work 9", "Work 8"]);
    // The list of a new visit can be older than the answers too. They are of the same learner: another one gets a new cache.
    reads = studioReads(state);
    await page.showAgain(studioPage(state));
    await page.settle();
    assert.deepEqual(titles(), ["Work 8", "Work 7"]);
    assert.ok(!page.said().includes("Your project was submitted."), "that was said on the earlier visit");
  });
}

test("a submission keeps its state when the learner opens the same page again while it runs", async (t) => {
  const state: Studio = { catalog: [ROUTING_BRIEF], mine: [], queue: [] };
  let answer = gate();
  const page = await open(t, studioPage(state), (request) => (request.method === "GET" ? down() : answer.answer), "/", studioReads(state));
  const submit = page.find("Submit assignment", "BUTTON");
  const posts = () => page.sent.filter(({ method }) => method === "POST").length;

  await page.press(submit);
  await page.openSamePage(studioPage(state));
  assert.ok(submit.isConnected && isBusy(submit));
  assert.equal(submit.textContent, "Submitting...");
  await page.press(submit);
  assert.equal(posts(), 1, "the running submission is not sent again");
  answer.release(json(submission(7)));
  await page.settle();
  assert.ok(page.said().includes("Your project was submitted."));
  assert.ok(page.said().includes("Your submissions could not be refreshed. The last known list is shown."));
  page.find(/^Work 7/, "ARTICLE");
  assert.ok(!isBusy(submit) && page.hasFocus(submit));

  // A fresh visit also keeps the accepted submission while the personal reads are unavailable.
  await page.openSamePage(studioPage(state));
  page.find(/^Work 7/, "ARTICLE");

  answer = gate();
  await page.press(submit);
  assert.equal(posts(), 2, "a later press sends");
  await page.openSamePage(studioPage(state));
  answer.release(json({ detail: "The summary is too short." }, 422));
  await page.settle();
  assert.ok(page.said().includes("The summary is too short."), "a refusal is said too");
  assert.ok(!isBusy(submit));
  await page.press(submit);
  assert.equal(posts(), 3);
});

test("a peer review says its outcome, and the focus moves to the queue's heading when the card goes", async (t) => {
  const state: Studio = { catalog: [ROUTING_BRIEF], mine: [], queue: [review(2), review(4)] };
  let answer: () => Answer = down;
  const page = await open(t, studioPage(state), (request) => (request.method === "GET" ? studioReads(state)(request) : answer()), "/", studioReads(state));
  const card = page.find(/^Review 4/, "ARTICLE");
  const send = card.all().find((node) => node.nodeName === "BUTTON");
  const feedback = card.all().find((node) => node.nodeName === "TEXTAREA");
  assert.ok(send && feedback);
  await page.change(feedback, "Name the baseline.");
  await page.press(send);
  await page.settle();
  const failed = "Your review has not arrived so far. Your text is still here, so you can try again.";
  assert.deepEqual(page.said(), [failed]);
  assert.ok(card.textContent.includes(failed));
  assert.ok(page.hasFocus(send));

  const slow = gate();
  answer = () => slow.answer;
  await page.press(send, 3);
  assert.equal(page.sent.filter(({ method }) => method !== "GET").length, 2);
  assert.equal(page.sent.at(-1)?.body.feedback, "Name the baseline.", "the text is still there after a failure");
  assert.ok(page.hasFocus(send) && isBusy(send));
  state.queue = [review(2)];
  slow.release(json({}));
  await page.settle();
  assert.deepEqual(page.said(), ["Your review was sent."]);
  assert.ok(page.hasFocus(page.find("Review queue", "H2")));
});

for (const [name, view, reads, panels] of [
  ["dashboard", dashboardPage, dashboardReads, [
    ["/insights/dashboard", "Your learning dashboard", "H1"], ["/insights/path", "Your next steps", "H2"],
    ["/insights/skill-gap", "Role-fit readiness", "H2"], ["/content/progress", "Recent notes and quiz history", "H2"],
  ]],
  ["project studio", () => studioPage(STUDIO), studioReads(STUDIO), [
    ["/projects/catalog", "Pick a practical challenge", "H2"], ["/projects/my-submissions", "Submitted evidence", "H2"],
    ["/projects/review-queue", "Review queue", "H2"],
  ]],
] as const) {
  test(`each Try again of the ${name} reads its own list, and the focus goes to its own heading`, async (t) => {
    let answer: (request: Request) => Answer = down;
    const page = await open(t, view(), (request) => answer(request), "/", reads);
    const field = page.find(name === "dashboard" ? "Describe your study question" : "Solution summary", "TEXTAREA");
    for (const [path, title, tag] of panels) {
      const heading = page.find(title, tag);
      const failAll = async () => {
        answer = () => json({}, 500);
        await act(async () => { await page.client.invalidateQueries(); });
        await page.settle();
      };
      const pressRetry = async () => {
        const retry = heading.closest("section")?.all().find((node) => node.nodeName === "BUTTON" && node.textContent === "Try again");
        assert.ok(retry, `${title} has its Try again`);
        const before = page.sent.length;
        await page.press(retry);
        assert.deepEqual(page.sent.slice(before).map((request) => request.path), [path]);
      };
      await failAll();
      answer = reads;
      await pressRetry();
      await page.settle();
      assert.ok(page.hasFocus(heading), `the focus is on ${title}`);

      await failAll();
      const slow = gate();
      answer = () => slow.answer;
      await pressRetry();
      field.focus({ preventScroll: true });
      slow.release(await reads({ method: "GET", path, body: {} }));
      await page.settle();
      assert.ok(page.hasFocus(field), "a field that the learner has moved to keeps the focus");
    }
  });
}

// -------------------------------------------------------------------------------------------------------------- notes

const NOTE = { id: 1, lesson_slug: "lesson", body: "A kept note.", anchor_type: null, anchor_value: null, created_at: "2026-12-01T12:00:00Z" };

test("the notes tell loading, empty and failed apart, and a failed Try again keeps the focus", async (t) => {
  let answer = gate();
  const page = await open(t, createElement(NotesPanel, { lessonSlug: "lesson" }), () => answer.answer);
  const [loading, empty, failed] = ["Loading saved notes...", "No notes yet. Save one as you study the lesson.", "Your notes could not be loaded."];
  assert.equal(page.saidAtFirst, "");
  assert.ok(page.has(loading) && !page.has(empty) && !page.has(failed));
  answer.release(down());
  await page.settle();
  assert.deepEqual(page.said(), [failed]);
  assert.ok(!page.has(loading) && !page.has(empty));

  const retry = page.find("Try again", "BUTTON");
  answer = gate();
  await page.press(retry, 3);
  assert.equal(page.sent.length, 2, "one new read, however often the button is pressed");
  assert.deepEqual(page.said(), ["Trying again..."]);
  assert.ok(page.text().indexOf("Try again") < page.text().indexOf(loading), "the placeholder does not push the button away");
  assert.ok(page.hasFocus(retry));
  answer.release(down());
  await page.settle();
  assert.deepEqual(page.said(), [failed], "the second failure is announced too");
  assert.ok(page.hasFocus(retry));

  answer = gate();
  await page.press(retry);
  answer.release(json([]));
  await page.settle();
  assert.ok(page.has(empty) && !page.has(loading) && !page.has(failed));
  assert.ok(page.hasFocus(page.find("Linked lesson notes", "H2")));

  answer = gate();
  answer.release(down());
  await act(async () => { await page.client.invalidateQueries(); });
  await page.settle();
  assert.ok(page.has(failed) && !page.has(empty), "a failed new read does not say that there are no notes");
});

test("a note says that it is saved or not, is sent once, and older notes stay when the new read fails", async (t) => {
  let reads: () => Answer = () => json([NOTE]);
  let answer = gate();
  const page = await open(t, createElement(NotesPanel, { lessonSlug: "lesson" }), ({ method, path }) =>
    method === "GET" ? reads() : path.endsWith("/notes") ? answer.answer : json({}));
  await page.settle();
  assert.deepEqual(page.said(), []);
  const field = page.find("Lesson note", "TEXTAREA");
  await page.change(field, "A new note.");
  const save = page.find("Save note", "BUTTON");
  const writes = () => page.sent.filter(({ method, path }) => method === "POST" && path.endsWith("/notes")).length;
  await page.press(save, 3);
  assert.equal(writes(), 1);
  answer.release(down());
  await page.settle();
  assert.deepEqual(page.said(), ["It is not known if your note was saved. You can try again."]);
  assert.ok(page.hasFocus(save));

  answer = gate();
  reads = down;
  await page.press(save);
  answer.release(json(NOTE));
  await page.settle();
  assert.deepEqual(page.said(), ["Note saved.", "Your notes could not be refreshed. The last known list is shown."]);
  assert.match(page.text(), /A kept note\./);
  assert.ok(page.hasFocus(save));
  await page.change(field, "The next note.");
  assert.equal(page.said().length, 1);
});

test("a note typed while the earlier one is saved stays, and is not called saved", async (t) => {
  let answer = gate();
  const page = await open(t, createElement(NotesPanel, { lessonSlug: "lesson" }), ({ method, path }) =>
    method === "GET" ? json([]) : path.endsWith("/notes") ? answer.answer : json({}));
  const field = page.find("Lesson note", "TEXTAREA");
  const save = page.find("Save note", "BUTTON");
  await page.change(field, "First note.  ");
  await page.press(save);
  await page.change(field, "First note. And a second thought.");
  answer.release(json(NOTE));
  await page.settle();
  assert.equal(page.value(field), "First note. And a second thought.");
  assert.deepEqual(page.said(), ["Your note was saved as you sent it. The text that is here now is not saved yet."]);
  await page.change(field, "Second note. ");
  assert.deepEqual(page.said(), []);
  answer = gate();
  await page.press(save);
  answer.release(json(NOTE));
  await page.settle();
  assert.deepEqual(page.sent.filter(({ method, path }) => method === "POST" && path.endsWith("/notes")).map(({ body }) => body.body), ["First note.", "Second note."]);
  assert.equal(page.value(field), "", "the text that was sent goes");
  assert.deepEqual(page.said(), ["Note saved."]);
});

const offline = (t: TestContext) => {
  t.after(() => onlineManager.setOnline(true));
  onlineManager.setOnline(false);
};
const online = () => act(async () => onlineManager.setOnline(true));
const NOTES_WAIT = "Waiting for a connection to load your notes.";

test("a first read of the notes that waits for the network says so, and goes on when the connection returns", async (t) => {
  offline(t);
  let answer = gate();
  const page = await open(t, createElement(NotesPanel, { lessonSlug: "lesson" }), () => answer.answer);
  const [loading, empty, failed] = ["Loading saved notes...", "No notes yet. Save one as you study the lesson.", "Your notes could not be loaded."];
  assert.deepEqual(page.said(), [NOTES_WAIT]);
  assert.ok(!page.has(loading) && !page.has(empty) && !page.has(failed));
  assert.equal(page.sent.length, 0);
  const field = page.find("Lesson note", "TEXTAREA");
  field.focus({ preventScroll: true });

  await online();
  await page.settle();
  assert.deepEqual(page.said(), []);
  assert.ok(page.has(loading) && !page.has(empty));
  assert.equal(page.sent.length, 1, "nobody has to press a button");
  answer.release(down());
  await page.settle();
  assert.deepEqual(page.said(), [failed]);

  // The same wait after a failure: the learner has pressed Try again, and the button must not go under the focus.
  const retry = page.find("Try again", "BUTTON");
  await act(async () => onlineManager.setOnline(false));
  await page.press(retry, 3);
  assert.deepEqual(page.said(), [failed, NOTES_WAIT]);
  assert.ok(page.hasFocus(retry) && !page.has(empty) && !page.has(loading));
  answer = gate();
  await online();
  await page.settle();
  assert.deepEqual(page.said(), ["Trying again..."]);
  answer.release(json([]));
  await page.settle();
  assert.deepEqual(page.said(), []);
  assert.ok(page.has(empty));
  assert.equal(page.sent.length, 2);
  assert.ok(page.hasFocus(page.find("Linked lesson notes", "H2")));
});

test("notes that arrive after the wait leave the focus where the learner writes", async (t) => {
  offline(t);
  const page = await open(t, createElement(NotesPanel, { lessonSlug: "lesson" }), () => json([NOTE]));
  const field = page.find("Lesson note", "TEXTAREA");
  field.focus({ preventScroll: true });
  await online();
  await page.settle();
  assert.match(page.text(), /A kept note\./);
  assert.deepEqual(page.said(), []);
  assert.ok(page.hasFocus(field));
});

test("a new read that waits for the network says so beside the last answer, and an empty list is not called empty", async (t) => {
  let answer: () => Answer = () => json([]);
  const page = await open(t, createElement(NotesPanel, { lessonSlug: "lesson" }), () => answer());
  const empty = "No notes yet. Save one as you study the lesson.";
  await page.settle();
  assert.ok(page.has(empty));
  offline(t);
  await readAgain(page, "notes");
  assert.deepEqual(page.said(), [NOTES_WAIT]);
  assert.ok(!page.has(empty), "a note may have been saved since");
  const slow = gate();
  answer = () => slow.answer;
  await online();
  await page.settle();
  assert.ok(!page.has(empty), "nor while the new read runs");
  slow.release(json([NOTE]));
  await page.settle();
  assert.match(page.text(), /A kept note\./);
  await act(async () => onlineManager.setOnline(false));
  await readAgain(page, "notes");
  assert.deepEqual(page.said(), [NOTES_WAIT]);
  assert.match(page.text(), /A kept note\./);
});

for (const [name, view, reads, waits, old] of [
  ["dashboard", dashboardPage, dashboardReads, {
    "learning-dashboard": "your progress", "adaptive-path": "your next steps", "skill-gap": "this report", "course-progress": "your module states, notes and quiz history",
  }, [/This list could not be refreshed\. Your newest check-in may be missing\./]],
  ["project studio", () => studioPage({ catalog: [], mine: [], queue: [] }), studioReads({ catalog: [], mine: [], queue: [] }), {
    "project-catalog": "the projects", "project-submissions": "your submissions", "project-review-queue": "the review queue",
  }, [/Some of these numbers could not be refreshed\. The last known ones are shown\./]],
] as const) {
  test(`each part of the ${name} says when its new read waits for the network`, async (t) => {
    const page = await open(t, view(), reads, "/", reads);
    const empty = [/No projects are available yet/, /No project submissions yet/, /No peer submissions are waiting/];
    assert.deepEqual(page.said(), []);
    offline(t);
    const said: string[] = [];
    for (const [key, what] of Object.entries(waits)) {
      await readAgain(page, key);
      said.push(`Waiting for a connection to load ${what}.`);
      assert.deepEqual(page.said(), said);
    }
    for (const text of old) assert.match(page.text(), text);
    for (const text of empty) assert.doesNotMatch(page.text(), text);
    assert.equal(page.sent.length, 0);
    await online();
    await page.settle();
    assert.deepEqual(page.said(), []);
    assert.equal(page.sent.length, Object.keys(waits).length);
    for (const text of old) assert.doesNotMatch(page.text(), text);
    if (name === "project studio") for (const text of empty) assert.match(page.text(), text);
  });
}

test("a paused first lesson history read explains the wait and resumes without submitting the question", async (t) => {
  offline(t);
  const answer = gate();
  const page = await open(t, createElement(QAPanel, { lessonSlug: "lesson", seedQuestions: [] }), () => answer.answer);
  const wait = "Waiting for a connection to load recent questions.";
  const empty = "No saved Q&A yet for this lesson.";
  const loading = "Loading recent questions...";
  assert.ok(!page.has(wait), "the closed panel does not announce a background wait");
  const toggle = page.find("Show recent questions", "BUTTON");
  await page.press(toggle);
  assert.ok(page.has(wait) && !page.has(empty) && !page.has(loading));
  assert.ok(page.hasFocus(toggle));
  assert.equal(page.sent.length, 0);
  await online();
  await page.settle();
  assert.deepEqual(page.sent.map(({ method, path }) => [method, path]), [["GET", "/qa/history"]]);
  assert.ok(page.has(loading) && !page.has(wait) && !page.has(empty));
  answer.release(json([]));
  await page.settle();
  assert.ok(page.has(empty) && !page.has(wait) && !page.has(loading));
  assert.ok(page.hasFocus(toggle));
});

test("an empty question history is not called empty while its next read waits, runs or has failed", async (t) => {
  let answer: () => Answer = () => json([]);
  const page = await open(t, createElement(QAPanel, { lessonSlug: "lesson", seedQuestions: [] }), () => answer());
  const empty = "No saved Q&A yet for this lesson.";
  await page.press(page.find("Show recent questions", "BUTTON"));
  assert.ok(page.has(empty));
  offline(t);
  await readAgain(page, "qa-history");
  assert.ok(page.has("Waiting for a connection to load recent questions.") && !page.has(empty));
  const slow = gate();
  answer = () => slow.answer;
  await online();
  await page.settle();
  assert.ok(!page.has(empty));
  slow.release(down());
  await page.settle();
  assert.ok(page.has("Could not load recent questions.") && !page.has(empty));
});

test("a question is asked once, and its button keeps the focus until the answer is there", async (t) => {
  const slow = gate();
  const page = await open(t, createElement(QAPanel, { lessonSlug: "lesson", seedQuestions: ["Why?"] }), ({ path }) => (path === "/qa/ask" ? slow.answer : json([])));
  const ask = page.find("Ask a question", "BUTTON");
  await page.press(ask);
  await page.press(ask);
  assert.ok(page.has("Retrieving...") && isBusy(ask) && page.hasFocus(ask));
  assert.equal(page.sent.filter(({ path }) => path === "/qa/ask").length, 1);
  slow.release(down());
  await page.settle();
  assert.ok(!isBusy(ask) && page.hasFocus(ask));
});

const panelFailures = [
  [502, null],
  [0, null],
  [422, "Review this field."],
  [429, "Too many requests right now. Wait about 12 seconds and try again."],
] as const;

function failedReply(status: number): Response {
  if (status === 0) throw new TypeError("synthetic connection loss");
  return Response.json({ detail: status === 422 ? "Review this field." : "synthetic upstream detail" }, {
    status, headers: { "Retry-After": "12" },
  });
}

test("lesson answers and recent questions hide internal errors but keep refusals and the rate limit", async (t) => {
  for (const [status, refusal] of panelFailures) {
    await t.test(String(status || "lost reply"), async (inner) => {
      const panel = createElement(QAPanel, { lessonSlug: "lesson", seedQuestions: ["Why?"] });
      const page = await open(inner, panel, () => failedReply(status));
      await page.press(page.find("Show recent questions", "BUTTON"));
      await page.press(page.find("Ask a question", "BUTTON"));
      await page.settle();
      assert.deepEqual(page.sent.map(({ path }) => path), ["/qa/history", "/qa/ask"]);
      const [answer, history] = page.text().split("Your last 5 questions");
      assert.ok(answer.includes(refusal ?? "Could not retrieve an answer right now."));
      assert.ok(history.includes(refusal ?? "Could not load recent questions."));
      assert.doesNotMatch(page.text(), /synthetic (connection loss|upstream detail)/);
    });
  }
});

test("a quiz save with no confirmation never reports the earlier save as this one", async (t) => {
  for (const [status, refusal] of panelFailures) {
    await t.test(String(status || "lost reply"), async (inner) => {
      let attempts = 0;
      const panel = createElement(QuizPanel, { lessonSlug: "lesson", questions: [
        { id: "q1", question_type: "short_answer", prompt: "Why?", choices: [], difficulty: "core" },
      ] });
      const held = gate();
      const page = await open(inner, panel, ({ path }) => {
        if (path === "/analytics/events") return json({});
        assert.equal(path, "/content/quiz-attempts");
        attempts += 1;
        return attempts === 1 ? json({ attempt_id: 7, score: 1, feedback: [] }) : held.answer.then(() => failedReply(status));
      });
      const field = page.find("Answer for question 1: Why?", "TEXTAREA");
      await page.change(field, "First answer.");
      await page.press(page.find("Save attempt", "BUTTON"));
      await page.settle();
      assert.match(page.text(), /Saved attempt #7/);
      await page.change(field, "Another answer.");
      const save = page.find("Save attempt", "BUTTON");
      await page.press(save);
      await page.press(save);
      assert.ok(page.has("Saving...") && isBusy(save) && page.hasFocus(save));
      assert.doesNotMatch(page.text(), /Saved attempt #/, "nor while it runs");
      held.release(json({}));
      await page.settle();
      assert.equal(attempts, 2);
      assert.ok(page.hasFocus(save));
      assert.ok(page.has(refusal ?? "We couldn't confirm whether this attempt was saved. Saving again may create another attempt."));
      assert.doesNotMatch(page.text(), /synthetic (connection loss|upstream detail)|Saved attempt #|Recorded score:/);
    });
  }
});

// ------------------------------------------------------------------------------------------------------------ account

const GUEST = { user_id: "guest-1", email: null, role: "learner", auth_provider: "guest" };
const LOCAL = { ...GUEST, user_id: "local-1", email: "learner@example.test", auth_provider: "local" };
const UNKNOWN = "We could not check if you are signed in.";

// The page as a new document, whose reads of the session get the answer of me().
async function openAccount(t: TestContext, me: () => Answer, action: () => Answer) {
  const page = await open(t, () => {
    newDocument();
    const { AccountConsole } = siteModule<typeof import("../src/components/account-console")>("components/account-console");
    return createElement(AccountConsole, { auth0Configured: false, authStatus: null });
  }, ({ path }) => (path === "/auth/me" ? me() : action()), "/account");
  await page.settle();
  const count = (kind: "reads" | "actions") => page.sent.filter(({ path }) => (path === "/auth/me") === (kind === "reads")).length;
  return { ...page, count };
}

test("an outage of the session check never reads as signed out, and a real answer stays as it was", async (t) => {
  const outages: Array<() => Answer> = [
    down, () => json({}, 500), () => json({ detail: "Too many requests" }, 429), () => Promise.reject(new TypeError("fetch failed")),
  ];
  for (const outage of outages) {
    await t.test(String(outage), async (inner) => {
      const text = (await openAccount(inner, outage, down)).text();
      assert.ok(text.includes(UNKNOWN), text);
      assert.match(text, /Try again/);
      assert.doesNotMatch(text, /No authenticated|Anonymous request|Guest activity|Create an account|Create account|Sign out|Continue studying/);
    });
  }
  for (const [answer, shown] of [
    [() => json({ detail: "Sign in to continue." }, 401), /No authenticated or guest identity was resolved for this request\..*Create account with email/],
    [() => json(GUEST), /Guest session in this browser/],
    [() => json(LOCAL), /learner@example\.test/],
  ] as const) {
    await t.test(String(shown), async (inner) => {
      const text = (await openAccount(inner, answer, down)).text();
      assert.match(text, shown);
      assert.ok(!text.includes(UNKNOWN));
    });
  }
});

test("Try again checks the session again, keeps the focus after a failure, and leaves it on the panel after an answer", async (t) => {
  let answer = down;
  const page = await openAccount(t, () => answer(), down);
  const retry = page.find("Try again", "BUTTON");
  await page.press(retry);
  await page.settle();
  assert.equal(page.count("reads"), 2);
  assert.ok(page.said().some((text) => text.includes(UNKNOWN)));
  assert.ok(page.hasFocus(retry));
  answer = () => json(LOCAL);
  await page.press(retry);
  await page.settle();
  assert.match(page.text(), /learner@example\.test/);
  assert.ok(!page.text().includes(UNKNOWN));
  assert.ok(page.hasFocus(page.find("Identity and controls", "H2")));
});

// What an action that works, or may have worked, comes to is in session-change.integration.test.ts: the page is loaded anew.
for (const [user, labels] of [[GUEST, ["Sign in", "Create account"]], [LOCAL, ["Delete user account", "Sign out"]]] as const) {
  test(`every account action of a ${user.auth_provider} user that changes nothing says so in one live region, is sent once, and keeps the page and the focus`, async (t) => {
    let answer = gate();
    const page = await openAccount(t, () => json(user), () => answer.answer);
    assert.equal(page.saidAtFirst, "");
    for (const label of labels) {
      const button = page.find(label, "BUTTON");
      // A lost answer changes nothing only for a sign-in: the other two may have ended the session.
      for (const [response, said] of [[json({ detail: "No." }, 403), "No."], ...(user === GUEST ? [[down(), "We could not confirm that this worked. You can try again."] as const] : [])] as const) {
        const before = page.count("actions");
        await page.press(button, 3);
        assert.equal(page.count("actions"), before + 1, "one request, however often the form is submitted");
        assert.ok(isBusy(button));
        assert.deepEqual(page.said(), [], "the earlier outcome is gone while the action runs");
        answer.release(response);
        await page.settle();
        answer = gate();
        assert.deepEqual(page.said(), [said]);
        assert.ok(page.hasFocus(button));
      }
    }
  });
}

test("an account action is not sent again while the session is read again after it", async (t) => {
  let me: () => Answer = () => json(LOCAL);
  const page = await openAccount(t, () => me(), () => json({ detail: "No." }, 403));
  const held = gate();
  me = () => held.answer;
  const signOut = page.find("Sign out", "BUTTON");
  await page.press(signOut);
  await page.settle();
  assert.equal(page.count("reads"), 2, "the action is done and the page reads the session again");
  assert.ok(isBusy(signOut));
  await page.press(signOut, 2);
  assert.equal(page.count("actions"), 1);
  held.release(json(LOCAL));
  await page.settle();
  assert.deepEqual(page.said(), ["No."]);
  await page.press(signOut);
  assert.equal(page.count("actions"), 2, "the next action is sent");
});
