import assert from "node:assert/strict";
import { setTimeout as pause } from "node:timers/promises";
import test from "node:test";
import type { TestContext } from "node:test";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AppRouterContext } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { act, createElement, isValidElement, startTransition, useState } from "react";
import type { ComponentProps, ReactElement, ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";

import AccountPage from "../src/app/account/page";
import { AccountConsole } from "../src/components/account-console";
import { LearningDashboardView } from "../src/components/learning-dashboard";
import { ignoreHeldKey } from "../src/components/live-status";
import { NotesPanel } from "../src/components/notes-panel";
import { ProjectsStudio } from "../src/components/projects-studio";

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

async function open(t: TestContext, page: ReactNode, api: (request: Request) => Answer, refresh: () => void = () => undefined) {
  const { document, container } = fakeDocument();
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  const globals = {
    window: globalThis, self: globalThis, document, HTMLIFrameElement: class {}, IS_REACT_ACT_ENVIRONMENT: true,
    localStorage: storage, sessionStorage: storage, addEventListener() {}, removeEventListener() {}, dispatchEvent: () => true,
    location: { href: "http://localhost/", origin: "http://localhost", protocol: "http:", pathname: "/" },
  };
  const earlier = Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)] as const);
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const sent: Request[] = [];
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.replace("/api/backend", "");
    const request = { method: options.method ?? "GET", path, body: options.body ? JSON.parse(String(options.body)) : {} };
    sent.push(request);
    return api(request);
  });
  // The site repeats a failed read three times first; here the first failure counts.
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, gcTime: Infinity, retry: false }, mutations: { gcTime: Infinity } } });
  const root = createRoot(container as unknown as Element);
  const router = { refresh } as unknown as ComponentProps<typeof AppRouterContext.Provider>["value"];
  const settle = () => act(async () => { for (let turn = 0; turn < 6; turn += 1) await pause(1); });
  const isLive = ({ attributes }: FakeNode) =>
    attributes["aria-live"] === "polite" && (attributes["aria-atomic"] === "true" || attributes.role === "status");
  // The live regions of the first paint: a screen reader announces only a text that arrives in a region it knows.
  await act(async () => {
    root.render(createElement(AppRouterContext.Provider, { value: router }, createElement(QueryClientProvider, { client }, page)));
  });
  const known = container.all().filter(isLive);
  const places = known.map((node) => node.attributes.class);
  const saidAtFirst = known.map((node) => node.textContent).join("");
  t.after(async () => {
    await act(async () => root.unmount());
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
        const form = button.closest("form");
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
  return {
    change, client, find, press, sent, settle, saidAtFirst,
    has: (text: string) => container.all().some((node) => node.nodeType === 1 && node.textContent === text),
    text: () => container.textContent,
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
const PATH = { target_role: "", pace_mode: "balanced", adaptation_summary: "The kept path.", steps: [] };
const GAP = { target_role: "", role_summary: "The kept report.", readiness_percent: 37, strengths: [], gaps: [], recommendations: [] };
const dashboardPage = () =>
  createElement(LearningDashboardView, {
    course: { id: "course", title: "", summary: "", modules: [], source_assets: [] } as unknown as ComponentProps<typeof LearningDashboardView>["course"],
    progress: { user_id: "learner", total_lessons: 0, visited_lessons: 0, completed_lessons: 0, progress_percent: 0, modules: [], lessons: [], recent_notes: [], recent_quiz_attempts: [] },
    initialDashboard: DASHBOARD, initialPath: PATH, initialGapReport: GAP, pageRead: newRead(),
  });
const dashboardReads = ({ path }: Request) => json(path.endsWith("/dashboard") ? DASHBOARD : path.endsWith("/path") ? PATH : GAP);

test("each day of the study heat map has its text, and no day is a tab stop", () => {
  const html = renderToStaticMarkup(createElement(QueryClientProvider, { client: new QueryClient() }, dashboardPage()));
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
  ["check-in", "/insights/check-ins", "Save check-in", "Check-in saved.", "Your check-in may not be saved. Your entries are still here, so you can try again.", "Current blocker"],
  ["profile", "/insights/profile", "Save profile", "Profile saved.", "Your profile may not be saved. Your entries are still here, so you can try again.", ""],
] as const) {
  test(`the ${name} says that it is saved or not, in a live region from the first paint, and focus stays on its button`, async (t) => {
    let answer = gate();
    const page = await open(t, dashboardPage(), (request) => (request.method === "GET" ? dashboardReads(request) : answer.answer));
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
  const page = await open(t, dashboardPage(), () => answer());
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

test("the dashboard keeps its numbers when a new read fails, says so, and offers Try again", async (t) => {
  let answer: (request: Request) => Answer = down;
  const page = await open(t, dashboardPage(), (request) => answer(request));
  await act(async () => { await page.client.invalidateQueries({ queryKey: ["skill-gap"] }); });
  await page.settle();
  assert.deepEqual(page.said(), ["This report could not be refreshed. The last one is shown."]);
  await act(async () => { await page.client.invalidateQueries(); });
  await page.settle();
  assert.deepEqual(page.said(), [
    "Your progress could not be refreshed. The last known numbers are shown.",
    "Your next steps could not be refreshed. The last ones are shown.",
    "This report could not be refreshed. The last one is shown.",
  ]);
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
  assert.equal(page.said().length, 2, "the note of the answered read goes away");
  assert.ok(page.hasFocus(page.find("Your learning dashboard", "H1")), "the button is gone, so the focus moves to its heading");
});

// ----------------------------------------------------------------------------------------------------- project studio

const BRIEF = {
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
type Studio = { catalog: Array<typeof BRIEF>; mine: Array<ReturnType<typeof submission>>; queue: Array<ReturnType<typeof review>> };
const studioPage = ({ catalog, mine, queue }: Studio) =>
  createElement(ProjectsStudio, { initialCatalog: catalog, initialSubmissions: mine, initialQueue: queue, pageRead: newRead() });
const studioReads = (state: Studio) => ({ path }: Request) =>
  json(path.endsWith("/catalog") ? state.catalog : path.endsWith("/my-submissions") ? state.mine : state.queue);

const STUDIO: Studio = { catalog: [BRIEF], mine: [submission(1)], queue: [review(2)] };

test("the project studio has separate texts for empty lists and for failed reads, and keeps what it has", async (t) => {
  const page = await open(t, studioPage({ catalog: [], mine: [], queue: [] }), down);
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
  const page = await open(t, studioPage({ catalog: [BRIEF], mine: [submission(1)], queue: [review(2)] }), down);
  await act(async () => { await page.client.invalidateQueries(); });
  await page.settle();
  for (const text of [/Routing brief/, /Work 1/, /Review 2/]) assert.match(page.text(), text);
  assert.deepEqual(page.said(), [
    "The projects could not be refreshed. The last known list is shown.",
    "Your submissions could not be refreshed. The last known list is shown.",
    "The review queue could not be refreshed. The last known list is shown.",
  ]);
});

test("a project submission says its outcome, sends once, and keeps the entries and the focus on a failure", async (t) => {
  const state: Studio = { catalog: [BRIEF], mine: [], queue: [] };
  let answer = gate();
  const page = await open(t, studioPage(state), (request) => (request.method === "GET" ? studioReads(state)(request) : answer.answer));
  const summary = page.find("Solution summary", "TEXTAREA");
  await page.change(summary, "A short plan.");
  const submit = page.find("Submit assignment", "BUTTON");
  await page.press(submit, 3);
  assert.equal(page.sent.filter(({ method }) => method === "POST").length, 1);
  answer.release(down());
  await page.settle();
  assert.deepEqual(page.said(), ["Your project may not be submitted. Your text is still here, so you can try again."]);
  assert.ok(page.hasFocus(submit));
  answer = gate();
  await page.press(submit);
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
  answer = gate();
  answer.release(down());
  assert.deepEqual(page.said(), ['Your submission for "Routing brief" may not have arrived. Its text is no longer in this form.']);
  await page.change(summary, "The next plan.");
  await page.press(submit);
  await page.settle();
  assert.deepEqual(page.said(), ["Your project may not be submitted. Your text is still here, so you can try again."]);
  await page.press(other);
  assert.deepEqual(page.said(), [], "the text of one project is not shown for the next one");
});

test("a retraction says its outcome in its own card, and the focus stays in the card when the button goes", async (t) => {
  const state: Studio = { catalog: [BRIEF], mine: [submission(1), submission(3)], queue: [] };
  let answer: () => Answer = down;
  const page = await open(t, studioPage(state), (request) => (request.method === "GET" ? studioReads(state)(request) : answer()));
  const card = page.find(/^Work 3/, "ARTICLE");
  const retract = card.all().find((node) => node.nodeName === "BUTTON");
  assert.ok(retract);
  await page.press(retract);
  await page.settle();
  const failed = "This submission may not be retracted. You can try again.";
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

test("a peer review says its outcome, and the focus moves to the queue's heading when the card goes", async (t) => {
  const state: Studio = { catalog: [BRIEF], mine: [], queue: [review(2), review(4)] };
  let answer: () => Answer = down;
  const page = await open(t, studioPage(state), (request) => (request.method === "GET" ? studioReads(state)(request) : answer()));
  const card = page.find(/^Review 4/, "ARTICLE");
  const send = card.all().find((node) => node.nodeName === "BUTTON");
  const feedback = card.all().find((node) => node.nodeName === "TEXTAREA");
  assert.ok(send && feedback);
  await page.change(feedback, "Name the baseline.");
  await page.press(send);
  await page.settle();
  const failed = "Your review may not be sent. Your text is still here, so you can try again.";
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
    ["/insights/skill-gap", "Role-fit readiness", "H2"],
  ]],
  ["project studio", () => studioPage(STUDIO), studioReads(STUDIO), [
    ["/projects/catalog", "Pick a practical challenge", "H2"], ["/projects/my-submissions", "Submitted evidence", "H2"],
    ["/projects/review-queue", "Review queue", "H2"],
  ]],
] as const) {
  test(`each Try again of the ${name} reads its own list, and the focus goes to its own heading`, async (t) => {
    let answer: (request: Request) => Answer = down;
    const page = await open(t, view(), (request) => answer(request));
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
  assert.deepEqual(page.said(), ["Your note may not be saved. Your text is still here, so you can try again."]);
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

// ------------------------------------------------------------------------------------------------------------ account

const GUEST = { user_id: "guest-1", email: null, role: "learner", auth_provider: "guest" } as unknown as NonNullable<ComponentProps<typeof AccountConsole>["initialUser"]>;
const LOCAL = { ...GUEST, user_id: "local-1", email: "learner@example.test", auth_provider: "local" };
const UNKNOWN = "We could not check if you are signed in.";
type ConsoleProps = ComponentProps<typeof AccountConsole>;

// The props that the page gives to its console after the API's answer.
async function consoleProps(t: TestContext, answer: () => Answer): Promise<ConsoleProps> {
  const mocked = t.mock.method(globalThis, "fetch", async () => answer());
  try {
    const boundary = (AccountPage({ searchParams: Promise.resolve({}) }) as ReactElement<{ children: ReactNode }>).props.children;
    const data = (Array.isArray(boundary) ? boundary.at(-1) : boundary) as ReactElement<{ children: ReactElement<object> }>;
    const inner = data.props.children;
    assert.ok(isValidElement(inner));
    const made = await (inner.type as (props: object) => Promise<ReactElement<ConsoleProps>>)(inner.props);
    assert.equal(made.type, AccountConsole);
    return made.props;
  } finally {
    mocked.mock.restore();
  }
}
const consoleText = (props: ConsoleProps) =>
  renderToStaticMarkup(createElement(AppRouterContext.Provider, { value: {} as never }, createElement(AccountConsole, props))).replace(/<[^>]+>/g, "\n");

test("an outage of the session check never reads as signed out, and a real answer stays as it was", async (t) => {
  const outages: Array<() => Answer> = [
    down, () => json({}, 500), () => json({ detail: "Too many requests" }, 429), () => Promise.reject(new TypeError("fetch failed")),
  ];
  for (const outage of outages) {
    const text = consoleText(await consoleProps(t, outage));
    assert.ok(text.includes(UNKNOWN), text);
    assert.match(text, /Try again/);
    assert.doesNotMatch(text, /No authenticated|Anonymous request|Guest activity|Create an account|Create account|Sign out|Continue studying/);
  }
  const signedOut = consoleText(await consoleProps(t, () => json({ detail: "Sign in to continue." }, 401)));
  assert.match(signedOut, /No authenticated or guest identity was resolved for this request\./);
  assert.match(signedOut, /Create account with email/);
  const guest = consoleText(await consoleProps(t, () => json(GUEST)));
  assert.match(guest, /Guest session in this browser/);
  const local = consoleText(await consoleProps(t, () => json(LOCAL)));
  assert.match(local, /learner@example\.test/);
  for (const text of [signedOut, guest, local]) assert.ok(!text.includes(UNKNOWN));
});

// The router's refresh as Next.js does it: a transition that ends when the server's new answer is on the screen.
function refreshing(first: ConsoleProps) {
  let show: (next: ConsoleProps | Promise<ConsoleProps>) => void = () => undefined;
  let next: ConsoleProps | Promise<ConsoleProps> = first;
  function Page() {
    const [props, setProps] = useState(first);
    show = (value) => startTransition(async () => {
      const settled = await value;
      startTransition(() => setProps(settled));
    });
    return createElement(AccountConsole, props);
  }
  const calls = { count: 0 };
  return {
    calls, page: createElement(Page), answerWith: (value: ConsoleProps | Promise<ConsoleProps>) => { next = value; },
    refresh: () => { calls.count += 1; show(next); },
  };
}

test("Try again checks the session again, keeps the focus after a failure, and leaves it on the panel after an answer", async (t) => {
  const known = { auth0Configured: false, statusMessage: null, sessionChecked: true };
  const unknown = { ...known, initialUser: null, sessionChecked: false };
  const server = refreshing(unknown);
  const page = await open(t, server.page, down, server.refresh);
  const retry = page.find("Try again", "BUTTON");
  await page.press(retry);
  await page.settle();
  assert.equal(server.calls.count, 1);
  assert.ok(page.said().some((text) => text.includes(UNKNOWN)));
  assert.ok(page.hasFocus(retry));
  server.answerWith({ ...known, initialUser: LOCAL });
  await page.press(retry);
  await page.settle();
  assert.match(page.text(), /learner@example\.test/);
  assert.ok(!page.text().includes(UNKNOWN));
  assert.ok(page.hasFocus(page.find("Identity and controls", "H2")));
});

test("every account action says its outcome in one live region, is sent once, and keeps the focus on a failure", async (t) => {
  const known = { auth0Configured: false, statusMessage: null, sessionChecked: true };
  let answer = gate();
  const server = refreshing({ ...known, initialUser: GUEST });
  const page = await open(t, server.page, () => answer.answer, server.refresh);
  assert.equal(page.saidAtFirst, "");
  const act1 = async (button: FakeNode, response: Response) => {
    const before = page.sent.length;
    await page.press(button, 3);
    assert.equal(page.sent.length, before + 1, "one request, however often the form is submitted");
    assert.ok(isBusy(button));
    assert.deepEqual(page.said(), [], "the earlier outcome is gone while the action runs");
    answer.release(response);
    await page.settle();
    answer = gate();
  };
  const unsure = "We could not confirm that this worked. You can try again.";
  const signIn = page.find("Sign in", "BUTTON");
  await act1(signIn, json({ detail: "Invalid email or password." }, 401));
  assert.deepEqual(page.said(), ["Invalid email or password."]);
  assert.ok(page.hasFocus(signIn));
  const create = page.find("Create account", "BUTTON");
  await act1(create, down());
  assert.deepEqual(page.said(), [unsure]);
  server.answerWith({ ...known, initialUser: LOCAL });
  await act1(signIn, json({}));
  assert.deepEqual(page.said(), ["You are now signed in with a persistent account session."]);
  assert.ok(page.hasFocus(page.find("Identity and controls", "H2")), "the form is gone, so the focus moves to the panel");

  const remove = page.find("Delete user account", "BUTTON");
  await act1(remove, json({ detail: "Internal Server Error" }, 500));
  assert.deepEqual(page.said(), [unsure]);
  assert.ok(page.hasFocus(remove));
  server.answerWith({ ...known, initialUser: GUEST });
  await act1(page.find("Sign out", "BUTTON"), json({}));
  assert.deepEqual(page.said(), ["You signed out of the local account session."]);
});

test("an account action is not sent again while its new answer is still on its way to the screen", async (t) => {
  const known = { auth0Configured: false, statusMessage: null, sessionChecked: true };
  const server = refreshing({ ...known, initialUser: LOCAL });
  let show: (props: ConsoleProps) => void = () => undefined;
  server.answerWith(new Promise((resolve) => (show = resolve)));
  const page = await open(t, server.page, () => json({}), server.refresh);
  const signOut = page.find("Sign out", "BUTTON");
  await page.press(signOut);
  assert.equal(server.calls.count, 1, "the action is done and the page reads the session again");
  assert.ok(isBusy(signOut));
  await page.press(signOut, 2);
  assert.equal(page.sent.length, 1);
  show({ ...known, initialUser: GUEST });
  await page.settle();
  assert.deepEqual(page.said(), ["You signed out of the local account session."]);
  await page.press(page.find("Sign in", "BUTTON"));
  assert.equal(page.sent.length, 2, "the next action is sent");
});
