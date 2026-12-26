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

// What the dashboard and the lesson notes say while they load, save and fail. The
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
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, gcTime: Infinity, retry: false } } });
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
  let shownKey: string | undefined;
  const render = (shown: ReactNode, key = shownKey) => act(async () => {
    shownKey = key;
    root.render(createElement(AppRouterContext.Provider, { key, value: router }, createElement(QueryClientProvider, { client }, shown)));
  });
  // The page again, as from the browser's history after a long time: the same props, and of the cache only what has no limit.
  const showAgain = async (view = page) => {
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

const readAgain = async (page: Awaited<ReturnType<typeof open>>, name: string) => {
  await act(async () => { await page.client.invalidateQueries({ queryKey: [name] }); });
  await page.settle();
};

for (const [name, view, reads, panels] of [
  ["dashboard", dashboardPage, dashboardReads, [
    ["/insights/dashboard", "Your learning dashboard", "H1"], ["/insights/path", "Your next steps", "H2"],
    ["/insights/skill-gap", "Role-fit readiness", "H2"],
  ]],
] as const) {
  test(`each Try again of the ${name} reads its own list, and the focus goes to its own heading`, async (t) => {
    let answer: (request: Request) => Answer = down;
    const page = await open(t, view(), (request) => answer(request));
    const field = page.find("Describe your study question", "TEXTAREA");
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
    "learning-dashboard": "your progress", "adaptive-path": "your next steps", "skill-gap": "this report",
  }, [/This list could not be refreshed\. Your newest check-in may be missing\./]],
] as const) {
  test(`each part of the ${name} says when its new read waits for the network`, async (t) => {
    const page = await open(t, view(), reads);
    assert.deepEqual(page.said(), []);
    offline(t);
    const said: string[] = [];
    for (const [key, what] of Object.entries(waits)) {
      await readAgain(page, key);
      said.push(`Waiting for a connection to load ${what}.`);
      assert.deepEqual(page.said(), said);
    }
    for (const text of old) assert.match(page.text(), text);
    assert.equal(page.sent.length, 0);
    await online();
    await page.settle();
    assert.deepEqual(page.said(), []);
    assert.equal(page.sent.length, 3);
    for (const text of old) assert.doesNotMatch(page.text(), text);
  });
}
