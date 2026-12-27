import assert from "node:assert/strict";
import { setTimeout as pause } from "node:timers/promises";
import test from "node:test";
import type { TestContext } from "node:test";

import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cloneElement, createElement } from "react";
import type { ComponentProps, ReactElement } from "react";
import { createRoot } from "react-dom/client";


import { LearningDashboardView } from "../src/components/learning-dashboard";
import { NotesPanel } from "../src/components/notes-panel";
import { ProjectsStudio } from "../src/components/projects-studio";
import { hasNewerEntries, keepNewerEntries } from "../src/lib/newer-entries";

// A learner goes on typing while a save runs, or chooses another project. The real components run on the installed React.
// No browser DOM library is installed, so the few DOM operations that React needs are below (as in
// learner-page-states.integration.test.ts, which has the tests of the other outcomes).

const scrolled = { y: 0 };

class FakeNode {
  parentNode: FakeNode | null = null;
  childNodes: FakeNode[] = [];
  attributes: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty() {} };
  namespaceURI = "http://www.w3.org/1999/xhtml";
  nodeValue: string | null = null;
  ownerDocument: { activeElement: FakeNode | null } | null = null;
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
  // Every node before this one takes 10 pixels.
  getBoundingClientRect() {
    const top = (this.closest("html")?.all().indexOf(this) ?? 0) * 10 - scrolled.y;
    return { top, bottom: top + 10 };
  }
  closest(selector: string): FakeNode | null {
    return this.nodeName === selector.toUpperCase() ? this : (this.parentNode?.closest(selector) ?? null);
  }
  focus() {
    if (this.ownerDocument && (/^(?:BUTTON|INPUT|TEXTAREA)$/.test(this.nodeName) || "tabindex" in this.attributes)) {
      this.ownerDocument.activeElement = this;
    }
  }
  all(): FakeNode[] { return [this, ...this.childNodes.flatMap((child) => child.all())]; }
}

type Request = { method: string; path: string; body: Record<string, unknown> };
const json = (value: unknown, status = 200) => Response.json(value, { status });

// Opens the page. Reads are answered at once; a write waits until the test answers it.
async function open(t: TestContext, page: ReactElement, reads: (path: string) => unknown) {
  const create = (type: number, name: string) => Object.assign(new FakeNode(type, name), { ownerDocument: document });
  let focused: FakeNode | null = null;
  const document = {
    nodeType: 9, nodeName: "#document", cookie: "", defaultView: globalThis,
    addEventListener() {}, removeEventListener() {},
    createElement: (name: string) => create(1, name.toUpperCase()),
    createElementNS: (_: string, name: string) => create(1, name),
    createTextNode: (text: string) => Object.assign(create(3, "#text"), { nodeValue: text }),
    documentElement: null as FakeNode | null,
    body: null as FakeNode | null,
    get activeElement() { return focused?.isConnected ? focused : this.body; },
    set activeElement(node: FakeNode | null) { focused = node; },
  };
  const container = create(1, "DIV");
  document.documentElement = create(1, "HTML");
  document.body = create(1, "BODY");
  document.documentElement.appendChild(document.body);
  document.body.appendChild(container);
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  scrolled.y = 0;
  const globals = {
    innerHeight: 5000, scrollBy: ({ top }: { top: number }) => { scrolled.y += top; },
    window: globalThis, self: globalThis, document, HTMLIFrameElement: class {}, IS_REACT_ACT_ENVIRONMENT: true,
    localStorage: storage, sessionStorage: storage, addEventListener() {}, removeEventListener() {}, dispatchEvent: () => true,
    location: { href: "http://localhost/", origin: "http://localhost", protocol: "http:", pathname: "/" },
  };
  const earlier = Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)] as const);
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const sent: Request[] = [];
  let release: (answer: Response) => void = () => undefined;
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.replace("/api/backend", "");
    if (path === "/auth/me") return json({ user_id: "learner" });
    const method = options.method ?? "GET";
    // `reads` may give a promise: a read that is slow, or that fails.
    if (method === "GET") return json(await reads(path));
    if (path.startsWith("/analytics")) return json({});
    // The automatic check of a long project draft.
    if (path.endsWith("/realtime-feedback") && JSON.parse(String(options.body)).context_type === "project_submission") return json({}, 500);
    sent.push({ method, path, body: JSON.parse(String(options.body ?? "{}")) });
    return new Promise<Response>((resolve) => (release = resolve));
  });
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false }, mutations: { gcTime: 300_000 } } });
  const root = createRoot(container as unknown as Element);
  const settle = (milliseconds = 1) => act(async () => { for (let turn = 0; turn < 6; turn += 1) await pause(milliseconds); });
  const show = async (key: string, view = page) => {
    await act(async () => { root.render(createElement(QueryClientProvider, { client }, cloneElement(view, { key }))); });
    await settle();
  };
  await show("first");
  t.after(async () => {
    await act(async () => root.unmount());
    for (const mutation of client.getMutationCache().getAll()) mutation.destroy();
    client.clear();
    for (const [name, descriptor] of earlier) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
  });

  const seek = (what: string | RegExp, tag: string, inside: FakeNode = container) =>
    inside.all().find((node) => node.nodeName === tag
      && (typeof what === "string" ? node.textContent === what || node.attributes["aria-label"] === what : what.test(node.textContent)));
  const find = (...where: Parameters<typeof seek>) => {
    const node = seek(...where);
    assert.ok(node, `${where[0]} is on the page`);
    return node;
  };
  const propsOf = (node: FakeNode) => {
    const key = Object.keys(node).find((name) => name.startsWith("__reactProps$"));
    return key ? (node as unknown as Record<string, Record<string, (event: object) => void>>)[key] : {};
  };
  return {
    find, seek, sent, settle, document, client,
    // Another visit in the same tab: the cache stays, and the page has a read of its own.
    visit: async (view: ReactElement) => {
      await act(async () => root.render(null));
      await show("visit", view);
    },
    // The page again, as from the browser's history after a long time: the same props, none of the earlier state, and of the
    // cache only what has no time limit.
    showAgain: async () => {
      await act(async () => root.render(null));
      for (const query of client.getQueryCache().getAll()) if (query.gcTime !== Infinity) client.getQueryCache().remove(query);
      for (const mutation of client.getMutationCache().getAll()) {
        if (mutation.gcTime !== Infinity && mutation.state.status !== "pending") client.getMutationCache().remove(mutation);
      }
      await show("again");
    },
    value: (node: FakeNode) => String((propsOf(node) as Record<string, unknown>).value),
    type: (node: FakeNode, value: string) =>
      act(async () => {
        node.focus();
        propsOf(node).onFocus?.({});
        propsOf(node).onChange({ target: { value } });
        for (let up = node.parentNode; up?.parentNode; up = up.parentNode) propsOf(up).onChange?.({ target: { value } });
      }),
    press: async (button: FakeNode) => {
      await act(async () => {
        button.focus();
        const form = button.closest("form");
        if (form) propsOf(form).onSubmit({ preventDefault() {} });
        else propsOf(button).onClick({ currentTarget: button });
      });
      await settle();
    },
    focus: (node: FakeNode) =>
      act(async () => {
        node.focus();
        propsOf(node).onFocus?.({});
      }),
    // Answers the latest write later, also after another one.
    release: () => release,
    answer: async (answer: Response) => {
      release(answer);
      await settle();
    },
    // What a screen reader is told.
    said: () => container.all().filter((node) => node.attributes["aria-atomic"] === "true").map((node) => node.textContent).filter(Boolean),
    text: () => container.textContent,
  };
}

const newRead = () => ({ id: crypto.randomUUID(), readAt: 0 });

test("entries that changed after the sending stay, the others take the saved form", () => {
  const empty = { goal: "", blocker: "", focus: 3 };
  const sent = { goal: "Sent.", blocker: "Sent too.", focus: 5 };
  assert.deepEqual(keepNewerEntries(sent, sent, empty), empty);
  assert.deepEqual(keepNewerEntries({ ...sent, blocker: "Newer." }, sent, empty), { goal: "", blocker: "Newer.", focus: 3 });
  assert.deepEqual(keepNewerEntries<Record<string, number>>({ a: 1, b: 4 }, { a: 1, b: 2 }, { a: 1 }), { a: 1, b: 4 }, "an entry that the answer leaves out");
  assert.ok(!hasNewerEntries({ ...empty }, empty));
  assert.ok(hasNewerEntries({ ...empty, goal: "x" }, empty));
  const scores = (rubric_scores: Record<string, number>) => ({ feedback: "", rubric_scores });
  assert.ok(!hasNewerEntries(scores({ clarity: 3, rigor: 4 }), scores({ rigor: 4, clarity: 3 })), "the order of the scores says nothing");
  assert.ok(hasNewerEntries(scores({ clarity: 3, rigor: 4 }), scores({ rigor: 3, clarity: 4 })));
});

test("a note typed while the earlier one is saved stays, and is not called saved", async (t) => {
  const page = await open(t, createElement(NotesPanel, { lessonSlug: "lesson" }), () => []);
  const field = page.find("Lesson note", "TEXTAREA");
  const save = page.find("Save note", "BUTTON");
  await page.type(field, "First note.  ");
  await page.press(save);
  await page.type(field, "First note. And a second thought.");
  await page.answer(json({}));
  assert.equal(page.value(field), "First note. And a second thought.");
  assert.deepEqual(page.said(), ["Your note was saved as you sent it. The text that is here now is not saved yet."]);
  await page.type(field, "Second note. ");
  assert.deepEqual(page.said(), []);
  await page.press(save);
  assert.deepEqual(page.sent.map(({ body }) => body.body), ["First note.", "Second note."]);
  await page.answer(json({}));
  assert.equal(page.value(field), "", "the text that was sent goes");
  assert.deepEqual(page.said(), ["Note saved."]);
});

// ---------------------------------------------------------------------------------------------------------- dashboard

const FEEDBACK = { summary: "", signal: "stabilize", confidence_label: "medium", recommended_actions: [], suggested_resources: [] };
const PROFILE = { user_id: "learner", target_role: "Quantum ML Engineer", weekly_goal_hours: 4, preferred_pace: "balanced", self_ratings: { optimization: 3, roadmapping: 2 } };
const DASHBOARD = {
  profile: PROFILE,
  metrics: {
    progress_percent: 0, motivation_score: 60, focus_score: 58, momentum_score: 0, consistency_score: 0, active_streak_days: 1,
    weekly_goal_hours: 4, weekly_goal_progress_percent: 0, completed_lessons: 0, projects_submitted: 0, peer_reviews_completed: 0,
  },
  activity: [], pulses: [], module_insights: [], recommendations: [], heatmap: [], coach_feedback: FEEDBACK,
};
const PATH = { target_role: "", pace_mode: "balanced", adaptation_summary: "", steps: [] };
const GAP = { target_role: "", role_summary: "", readiness_percent: 0, strengths: [], gaps: [], recommendations: [] };
const openDashboard = (t: TestContext) =>
  open(t, createElement(LearningDashboardView, {
    course: { id: "course", title: "", summary: "", modules: [], source_assets: [] } as ComponentProps<typeof LearningDashboardView>["course"],
    pageRead: newRead(),
  }), (path) => {
    if (path === "/content/progress") return { user_id: "learner", total_lessons: 0, visited_lessons: 0, completed_lessons: 0, progress_percent: 0, modules: [], lessons: [], recent_notes: [], recent_quiz_attempts: [] };
    return path.endsWith("/dashboard") ? DASHBOARD : path.endsWith("/path") ? PATH : GAP;
  });

test("a check-in entry changed during the save stays, and is not called saved", async (t) => {
  const page = await openDashboard(t);
  const goal = page.find("Most important outcome for this session", "TEXTAREA");
  const blocker = page.find("Current blocker", "TEXTAREA");
  const save = page.find("Save check-in", "BUTTON");
  await page.type(goal, "Read the proof.");
  await page.press(save);
  await page.type(blocker, "The notation.");
  await page.answer(json({}));
  assert.equal(page.value(goal), "");
  assert.equal(page.value(blocker), "The notation.");
  assert.deepEqual(page.said(), ["Your check-in was saved as you sent it. The entries that you changed since then are not saved yet."]);
  await page.press(save);
  assert.equal(page.sent[1].body.blocker, "The notation.");
  await page.answer(json({}));
  assert.equal(page.value(blocker), "");
  assert.deepEqual(page.said(), ["Check-in saved."]);
});

test("a profile entry changed during the save stays, and the others take the saved values", async (t) => {
  const page = await openDashboard(t);
  const field = (label: RegExp) => page.find(label, "LABEL").all().find((node) => node.nodeName === "INPUT") as FakeNode;
  const save = page.find("Save profile", "BUTTON");
  await page.press(save);
  await page.type(field(/^Optimization/), "5");
  await page.answer(json({ ...PROFILE, weekly_goal_hours: 6, self_ratings: { optimization: 3, roadmapping: 4 } }));
  assert.deepEqual([field(/^Weekly goal/), field(/^Optimization/), field(/^Roadmapping/)].map(page.value), ["6", "5", "4"]);
  assert.deepEqual(page.said(), ["Your profile was saved as you sent it. The entries that you changed since then are not saved yet."]);
  await page.press(save);
  assert.deepEqual(page.sent[1].body.self_ratings, { optimization: 5, roadmapping: 4 });
  await page.answer(json({ ...PROFILE, self_ratings: { optimization: 5, roadmapping: 4 } }));
  assert.deepEqual(page.said(), ["Profile saved."]);
});

test("study feedback says when it is not about the newer text, and the text stays", async (t) => {
  const page = await openDashboard(t);
  const field = page.find("Describe your study question", "TEXTAREA");
  await page.type(field, "What is a QUBO?");
  await page.press(page.find("Get feedback", "BUTTON"));
  await page.type(field, "What is an ansatz?");
  await page.answer(json({ ...FEEDBACK, summary: "Start with the baseline." }));
  assert.equal(page.value(field), "What is an ansatz?");
  assert.deepEqual(page.said(), ["The feedback on the text that you sent is ready below. It is not about your newer text."]);
  await page.type(field, "What is a gate?");
  assert.deepEqual(page.said(), []);
  assert.match(page.text(), /Start with the baseline\./, "the feedback itself stays");
});

// ----------------------------------------------------------------------------------------------------- project studio

const brief = (slug: string, title: string) => ({
  slug, title, summary: "", difficulty: "core", estimated_hours: 4, deliverable: "", linked_lessons: [], rubric: [], submitted_count: 0, peer_reviews_received: 0,
});
const review = (id: number) => ({
  submission_id: id, project_slug: "routing", project_title: "Routing brief", title: `Review ${id}`, author_handle: `handle-${id}`,
  solution_summary: `Peer summary ${id}.`, implementation_notes: `Peer notes ${id}.`, rubric: [{ id: "clarity", label: "Clarity", description: "" }],
});
// The API's answer to a submission, each with a new number.
let submissions = 0;
const submitted = () => json({
  id: (submissions += 1), project_slug: "routing", project_title: "Routing brief", title: "Routing brief submission", solution_summary: "", implementation_notes: "",
  confidence_level: 3, status: "submitted", ai_feedback_summary: null, ai_recommendations: [], average_peer_score: null, review_count: 0,
  created_at: "2026-12-01T12:00:00Z",
});
// What another learner wrote.
const PEER_TEXT = /Review \d|handle-\d|Peer summary|Peer notes/;
const CATALOG = [brief("routing", "Routing brief"), brief("chemistry", "Chemistry brief")];
async function openStudio(t: TestContext, queue: Array<ReturnType<typeof review>> = [], catalog = CATALOG) {
  const state: { queue: unknown; catalog: unknown; mine: unknown } = { queue, catalog, mine: [] };
  const view = () => createElement(ProjectsStudio, { initialCatalog: catalog, pageRead: newRead() });
  const page = await open(
    t,
    view(),
    (path) => (path.endsWith("/catalog") ? state.catalog : path.endsWith("/review-queue") ? state.queue : state.mine),
  );
  return {
    ...page, state, view,
    // Another action, or a connection that returns, reads the queue again.
    readQueueAgain: async (queue: unknown) => {
      state.queue = queue;
      await act(async () => { await page.client.invalidateQueries({ queryKey: ["project-review-queue"] }); });
      await page.settle();
    },
    readCatalogAgain: async (catalog: unknown) => {
      state.catalog = catalog;
      await act(async () => { await page.client.invalidateQueries({ queryKey: ["project-catalog"] }); });
      await page.settle();
    },
    // The fields of the form that is there now.
    get summary() { return page.find("Solution summary", "TEXTAREA"); },
    get notes() { return page.find("Implementation notes", "TEXTAREA"); },
    get title() { return page.find("Submission title", "INPUT"); },
    get submit() { return page.find(/^(?:Submit assignment|Submitting\.\.\.)$/, "BUTTON"); },
    choose: (title: string) => page.press(page.find(new RegExp(`^core${title}`), "BUTTON")),
  };
}

test("text typed while a project is submitted stays, and is not called submitted", async (t) => {
  const page = await openStudio(t);
  await page.type(page.title, "My routing");
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  await page.type(page.notes, "A late constraint.");
  await page.answer(submitted());
  assert.deepEqual([page.title, page.summary, page.notes].map(page.value), ["Routing brief submission", "", "A late constraint."]);
  assert.deepEqual(page.said(), ["Your project was submitted as you sent it. The entries that you changed since then are not submitted yet."]);
  await page.type(page.notes, "");
  assert.deepEqual(page.said(), []);
});

test("the success of an earlier project names it, and leaves the next project's text and its failed check alone", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The routing plan. ".repeat(12));
  await page.press(page.submit);
  await page.choose("Chemistry brief");
  // The same text again: it is now for the other project.
  const text = "The routing plan. ".repeat(12);
  await page.type(page.summary, text);
  await page.settle(150);
  assert.match(page.text(), /Automatic feedback could not be loaded/);
  await page.answer(submitted());
  assert.match(page.text(), /Automatic feedback could not be loaded/);
  assert.equal(page.value(page.summary), text);
  assert.equal(page.value(page.title), "Chemistry brief submission");
  assert.deepEqual(page.said(), ['Your submission for "Routing brief" was sent.']);
  await page.press(page.submit);
  assert.deepEqual(page.sent.map(({ body }) => body.project_slug), ["routing", "chemistry"]);
  assert.equal(page.sent[1].body.title, "Chemistry brief submission");
});

test("the success of an earlier submission leaves a new form for the same project alone", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The plan.");
  await page.type(page.notes, "The first notes.");
  await page.press(page.submit);
  await page.choose("Chemistry brief");
  await page.choose("Routing brief");
  // The same summary again, in a new form.
  await page.type(page.summary, "The plan.");
  await page.type(page.notes, "Other notes.");
  await page.answer(submitted());
  assert.deepEqual([page.title, page.summary, page.notes].map(page.value), ["Routing brief submission", "The plan.", "Other notes."]);
  assert.deepEqual(page.said(), ['Your submission for "Routing brief" was sent.']);
  await page.press(page.submit);
  assert.deepEqual(page.sent[1].body, {
    project_slug: "routing", title: "Routing brief submission", solution_summary: "The plan.", implementation_notes: "Other notes.", confidence_level: 3,
  });
  await page.answer(submitted());
  assert.deepEqual([page.summary, page.notes].map(page.value), ["", ""], "its own success empties it");
  assert.deepEqual(page.said(), ["Your project was submitted."]);
});

test("the failed check of a newer draft stays when the earlier submission succeeds, and goes with its own draft", async (t) => {
  const page = await openStudio(t);
  const failed = /Automatic feedback could not be loaded/;
  await page.type(page.summary, "The routing plan. ".repeat(12));
  await page.type(page.notes, "The notes.");
  await page.press(page.submit);
  await page.type(page.summary, "Another routing plan. ".repeat(12));
  await page.type(page.notes, "Other notes.");
  await page.settle(150);
  assert.match(page.text(), failed);
  await page.answer(submitted());
  assert.equal(page.value(page.notes), "Other notes.");
  assert.match(page.text(), failed);
  await page.press(page.submit);
  await page.answer(submitted());
  assert.equal(page.value(page.notes), "");
  assert.doesNotMatch(page.text(), failed);
});

for (const [name, answer, said] of [
  ["a refusal", () => json({ detail: "The title is too short." }, 422),
    'Your submission for "Routing brief" was refused. The title is too short. Choose that project to get its text back.'],
  ["an unknown outcome", () => json({}, 502), 'Your submission for "Routing brief" may not have arrived. Choose that project to get its text back.'],
] as const) {
  test(`${name} of an earlier project names that project`, async (t) => {
    const page = await openStudio(t);
    await page.type(page.summary, "The routing plan.");
    await page.press(page.submit);
    await page.choose("Chemistry brief");
    await page.type(page.summary, "The chemistry plan.");
    await page.answer(answer());
    assert.deepEqual(page.said(), [said]);
    assert.equal(page.value(page.summary), "The chemistry plan.");
    await page.press(page.submit);
    await page.answer(json({ detail: "Add a baseline." }, 422));
    assert.deepEqual(page.said(), [`Add a baseline. ${said}`], "the shown project's own refusal comes first, as the API says it");
    await page.choose("Routing brief");
    assert.equal(page.value(page.summary), "The routing plan.");
    await page.choose("Chemistry brief");
    assert.equal(page.value(page.summary), "The chemistry plan.");
  });
}

test("a review changed during its sending keeps only the reviewer's own text, in its place, once the queue has dropped it", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  const card = page.find(/^Review 4/, "ARTICLE");
  const feedback = page.find("Peer review feedback", "TEXTAREA", card);
  await page.type(feedback, "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON", card));
  await page.type(feedback, "Name the baseline. And the metric.");
  await page.type(card.all().find((node) => node.nodeName === "INPUT") as FakeNode, "5");
  feedback.focus();
  let refresh: (queue: unknown) => void = () => undefined;
  page.state.queue = new Promise((resolve) => (refresh = resolve));
  const { top } = feedback.getBoundingClientRect();
  await page.answer(json({}));
  assert.match(card.textContent, /Peer summary 4\./, "nothing above the field moves at the success");
  assert.ok(card.isConnected && page.document.activeElement === feedback);
  assert.ok(!page.seek("Submit review", "BUTTON", card));

  await act(async () => refresh([review(2)]));
  await page.settle();
  assert.deepEqual(page.said(), ["Your review was sent. The changes that you made since then were not sent."]);
  assert.ok(card.isConnected && page.document.activeElement === feedback, "the learner can go on in the same field");
  assert.equal(page.value(feedback), "Name the baseline. And the metric.");
  assert.doesNotMatch(card.textContent, PEER_TEXT);
  assert.match(card.textContent, /^Your own text and scores from a review that was sentRouting brief \| The other learner's text is no longer shown here\./);
  assert.equal(feedback.getBoundingClientRect().top, top, "the field does not move when the text above it goes");
  assert.match(card.textContent, /This review was sent without your latest changes\. You can review a submission only once\./);
  assert.match(card.textContent, /Your scores here: Clarity 5\./);
  assert.ok(!page.seek("Submit review", "BUTTON", card));
  assert.ok(page.seek(/^Review 2/, "ARTICLE"), "the rest of the queue is there");

  await page.press(page.find("Remove this text", "BUTTON", card));
  assert.ok(!card.isConnected);
  assert.ok(page.document.activeElement === page.find("Review queue", "H2"));
});

test("a card with newer text keeps its place, at the success and after the queue has dropped it", async (t) => {
  const page = await openStudio(t, [1, 2, 3, 4].map(review));
  const cards = () => [...page.text().matchAll(/Review (\d)|One more point for (\d)|Your own text/g)].map(([text, id]) => Number(id) || text);
  const own = "Your own text";
  const sendAndType = async (id: number) => {
    const card = page.find(new RegExp(`^Review ${id}`), "ARTICLE");
    await page.press(page.find("Submit review", "BUTTON", card));
    await page.type(page.find("Peer review feedback", "TEXTAREA", card), `One more point for ${id}.`);
  };
  await sendAndType(3);
  // The queue still has the card.
  await page.answer(json({}));
  assert.deepEqual(cards(), [1, 2, 3, 4]);
  // A text above the cards would push the field down.
  assert.match(page.find(/^Review 3/, "ARTICLE").textContent, /The changes that you made since then were not sent\.$/);
  page.state.queue = [1, 2, 4].map(review);
  await sendAndType(2);
  await page.answer(json({}));
  assert.deepEqual(cards(), [1, 2, own, 4], "the queue has dropped the third card");
  // The first card goes without newer text, and another submission arrives at the end.
  page.state.queue = [4, 5].map(review);
  await page.press(page.find("Submit review", "BUTTON", page.find(/^Review 1/, "ARTICLE")));
  await page.answer(json({}));
  assert.deepEqual(cards(), [own, own, 4, 5]);
  const kept = page.find("Review queue", "H2").closest("section")?.all().filter((node) => node.nodeName === "TEXTAREA").map(page.value);
  assert.deepEqual(kept, ["One more point for 2.", "One more point for 3.", "", ""]);
});

// The refresh after an accepted review can be slow, and it can fail. The page then still has the old queue.
for (const newer of [false, true]) {
  test(`an accepted review ${newer ? "whose newer text was removed " : ""}cannot be sent again while the queue is old`, async (t) => {
    const page = await openStudio(t, [review(4)]);
    const card = page.find(/^Review 4/, "ARTICLE");
    await page.press(page.find("Submit review", "BUTTON", card));
    if (newer) {
      await page.type(page.find("Peer review feedback", "TEXTAREA", card), "One more point.");
    }
    let fail: (error: Error) => void = () => undefined;
    page.state.queue = new Promise((_, reject) => (fail = reject));
    await page.answer(json({}));
    if (newer) {
      await page.press(page.find("Remove this text", "BUTTON", card));
    }
    const gone = () => {
      assert.ok(!page.seek("Submit review", "BUTTON"));
      assert.doesNotMatch(page.text(), PEER_TEXT);
      assert.match(page.text(), /Peer queue0/);
    };
    gone();
    assert.ok(page.document.activeElement === page.find("Review queue", "H2"));
    await act(async () => fail(new Error("no connection")));
    await page.settle();
    assert.match(page.text(), /The review queue could not be loaded\./);
    gone();
    // Even a new read can return the same stale item.
    page.state.queue = [review(4)];
    await page.showAgain();
    gone();
    assert.equal(page.sent.length, 1);
  });
}

test("a card with newer text is on the page once, also while the queue still has it", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  const card = page.find(/^Review 4/, "ARTICLE");
  await page.press(page.find("Submit review", "BUTTON", card));
  await page.type(page.find("Peer review feedback", "TEXTAREA", card), "One more point.");
  await page.answer(json({}));
  assert.equal(page.text().split("Review 4").length - 1, 1);
});

test("a review that did not change goes with its card, and another review's text stays", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  const field = (id: number) => page.find("Peer review feedback", "TEXTAREA", page.find(new RegExp(`^Review ${id}`), "ARTICLE"));
  await page.type(field(4), "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON", page.find(/^Review 4/, "ARTICLE")));
  await page.type(field(2), "Text for the other one.");
  page.state.queue = [review(2)];
  await page.answer(json({}));
  assert.deepEqual(page.said(), ["Your review was sent."]);
  assert.ok(!page.seek(/^Review 4/, "ARTICLE"));
  assert.equal(page.value(field(2)), "Text for the other one.");
});

for (const where of ["on the screen", "out of view"]) {
  test(`a review that goes at its success does not move the field in use in another card, when it is ${where}`, async (t) => {
    const page = await openStudio(t, [1, 2].map(review));
    const field = page.find("Peer review feedback", "TEXTAREA", page.find(/^Review 2/, "ARTICLE"));
    await page.press(page.find("Submit review", "BUTTON", page.find(/^Review 1/, "ARTICLE")));
    await page.type(field, "Text for the second one.");
    if (where === "out of view") scrolled.y = 4000;
    const { y } = scrolled;
    const { top } = field.getBoundingClientRect();
    page.state.queue = [review(2)];
    await page.answer(json({}));
    assert.ok(!page.seek(/^Review 1/, "ARTICLE"));
    assert.ok(page.document.activeElement === field);
    if (where === "on the screen") assert.equal(field.getBoundingClientRect().top, top);
    else assert.equal(scrolled.y, y, "the learner is reading another part of the page");
  });
}

test("a review that is accepted after the learner has opened the page again cannot be sent again", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  await page.press(page.find("Submit review", "BUTTON", page.find(/^Review 4/, "ARTICLE")));
  await page.visit(page.view());
  const card = page.find(/^Review 4/, "ARTICLE");
  await page.press(page.find("Submitting...", "BUTTON", card));
  assert.equal(page.sent.length, 1, "the review is still on its way");
  let fail: (error: Error) => void = () => undefined;
  page.state.queue = new Promise((_, reject) => (fail = reject));
  await page.answer(json({}));
  assert.ok(!card.isConnected);
  assert.deepEqual(page.said(), ["Your review was sent."]);
  await act(async () => fail(new Error("no connection")));
  await page.settle();
  assert.ok(!page.seek(/^Review 4/, "ARTICLE"));
  await page.press(page.find("Submit review", "BUTTON", page.find(/^Review 2/, "ARTICLE")));
  assert.deepEqual(page.sent.map(({ body }) => body.submission_id), [4, 2]);
  await page.answer(json({}));
  await page.visit(page.view());
  assert.ok(!page.seek("Submit review", "BUTTON"));
  assert.ok(!page.said().includes("Your review was sent."), "that was said on the earlier visit");
});

test("text started on the page that is shown again stays when the earlier review succeeds", async (t) => {
  const page = await openStudio(t, [review(4)]);
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Sent.");
  await page.press(page.find("Submit review", "BUTTON"));
  await page.showAgain();
  const field = page.find("Peer review feedback", "TEXTAREA");
  await page.type(field, "Text that was started later.");
  page.state.queue = [];
  await page.answer(json({}));
  assert.ok(field.isConnected && page.document.activeElement === field);
  assert.equal(page.value(field), "Text that was started later.");
  assert.deepEqual(page.said(), ["Your review was sent. The changes that you made since then were not sent."]);
  await page.type(field, "Sent.");
  assert.ok(field.isConnected, "the card does not go under the learner's hands");
  assert.ok(!page.seek("Submit review", "BUTTON"));
});

test("the focus goes to the queue's heading when the field in use goes on a later visit", async (t) => {
  const page = await openStudio(t, [review(4)]);
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Sent.");
  await page.press(page.find("Submit review", "BUTTON"));
  await page.visit(page.view());
  const field = page.find("Peer review feedback", "TEXTAREA");
  await page.type(field, "Sent.");
  await page.answer(json({}));
  assert.ok(!field.isConnected, "the same text was sent");
  assert.ok(page.document.activeElement === page.find("Review queue", "H2"));
});

// The queue can drop a submission before the page knows what became of the review.
for (const [name, answer, title, said, note] of [
  ["succeeds", () => json({}), /^Your own text and scores from a review that was sent/,
    "Your review was sent. The changes that you made since then were not sent.", /This review was sent without your latest changes\./],
  ["has an unknown outcome", () => json({}, 502), /^Your own text and scores for a review/,
    "Your review may have been sent. The review queue no longer has this submission. Your entries are still here.", /It is not known if this review was sent\./],
  ["is refused", () => json({ detail: "This submission was retracted." }, 400), /^Your own text and scores for a review/,
    "This submission was retracted.", /You cannot send a review of this submission from here\./],
] as const) {
  test(`text stays in use when the queue drops the submission and then its review ${name}`, async (t) => {
    const page = await openStudio(t, [review(2), review(4)]);
    const card = page.find(/^Review 4/, "ARTICLE");
    const field = page.find("Peer review feedback", "TEXTAREA", card);
    await page.press(page.find("Submit review", "BUTTON", card));
    await page.type(field, "Newer text.");
    const { top } = field.getBoundingClientRect();
    const isInUse = () => {
      assert.ok(field.isConnected && page.document.activeElement === field);
      assert.equal(field.getBoundingClientRect().top, top);
      assert.equal(page.value(field), "Newer text.");
      assert.doesNotMatch(card.textContent, PEER_TEXT);
    };
    await page.readQueueAgain([review(2)]);
    isInUse();
    assert.deepEqual(page.said(), []);
    assert.ok(page.seek("Submitting...", "BUTTON", card));
    await page.answer(answer());
    isInUse();
    assert.match(card.textContent, title);
    assert.match(card.textContent, note);
    assert.deepEqual(page.said(), [said]);
    assert.ok(!page.seek("Submit review", "BUTTON", card));
  });
}

test("a review with an unknown outcome keeps its text when the queue then drops the submission", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  const card = page.find(/^Review 4/, "ARTICLE");
  const field = page.find("Peer review feedback", "TEXTAREA", card);
  await page.type(field, "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON", card));
  field.focus();
  await page.answer(json({}, 502));
  assert.deepEqual(page.said(), ["Your review has not arrived so far. Your text is still here, so you can try again."]);
  await page.readQueueAgain([review(2)]);
  assert.ok(field.isConnected && page.document.activeElement === field);
  assert.equal(page.value(field), "Name the baseline.");
  assert.deepEqual(page.said(), ["Your review may have been sent. The review queue no longer has this submission. Your entries are still here."]);
  assert.ok(!page.seek("Submit review", "BUTTON", card));
  await page.press(page.find("Remove this text", "BUTTON", card));
  assert.ok(!card.isConnected && page.document.activeElement === page.find("Review queue", "H2"));
});

test("a review that was not sent keeps its text when the queue drops the submission", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  const field = page.find("Peer review feedback", "TEXTAREA", page.find(/^Review 4/, "ARTICLE"));
  await page.type(field, "Name the baseline.");
  await page.readQueueAgain([review(2)]);
  assert.ok(field.isConnected && page.document.activeElement === field);
  assert.deepEqual(page.said(), ["The review queue no longer has this submission. Your entries are still here."]);
  assert.match(page.text(), /You cannot send a review of this submission from here\./);
});

test("the focus goes to the queue's heading when the card that has it goes", async (t) => {
  const page = await openStudio(t, [review(4)]);
  const card = page.find(/^Review 4/, "ARTICLE");
  await page.type(page.find("Peer review feedback", "TEXTAREA", card), "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON", card));
  await page.readQueueAgain([]);
  assert.ok(page.document.activeElement === page.find("Submitting...", "BUTTON", card));
  await page.answer(json({}));
  assert.ok(!card.isConnected);
  assert.ok(page.document.activeElement === page.find("Review queue", "H2"));
});

// ------------------------------------------------------------------------------- what was sent, after a return to the page

const LOOK_FIRST = 'Look for it under "Submitted evidence" first, and submit again only if it is not there.';
const noConnection = () => Promise.reject(new Error("no connection"));

test("a submission that still runs cannot be sent again after a return, and its late success is shown", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  await page.visit(page.view());
  await page.type(page.summary, "The plan.");
  assert.equal(page.submit.textContent, "Submitting...");
  assert.equal(page.submit.attributes["aria-disabled"], "true");
  await page.press(page.submit);
  assert.equal(page.sent.length, 1);
  page.state.mine = noConnection();
  await page.answer(submitted());
  assert.ok(page.said().includes('Your submission for "Routing brief" was sent.'));
  assert.equal(page.find("Submitted evidence", "H2").closest("section")?.all().filter((node) => node.nodeName === "ARTICLE").length, 1);
  assert.equal(page.value(page.summary), "The plan.", "text of the later form stays");
  assert.equal(page.submit.attributes["aria-disabled"], "false");
});

test("two presses in one render send a submission and a review once each", async (t) => {
  const page = await openStudio(t, [review(4)]);
  const twice = async (button: FakeNode, handler: string) => {
    const node = handler === "onSubmit" ? button.closest("form") : button;
    const key = Object.keys(node ?? {}).find((name) => name.startsWith("__reactProps$")) ?? "";
    const press = (node as unknown as Record<string, Record<string, (event: object) => void>>)[key][handler];
    await act(async () => { press({ preventDefault() {} }); press({ preventDefault() {} }); });
    await page.settle();
  };
  await twice(page.submit, "onSubmit");
  await twice(page.find("Submit review", "BUTTON"), "onClick");
  assert.deepEqual(page.sent.map(({ path }) => path), ["/projects/submissions", "/projects/reviews"]);
});

test("another project can be sent while the first one runs", async (t) => {
  const page = await openStudio(t);
  await page.press(page.submit);
  await page.choose("Chemistry brief");
  await page.press(page.submit);
  assert.deepEqual(page.sent.map(({ body }) => body.project_slug), ["routing", "chemistry"]);
});

test("a submission with an unknown outcome gives its text back after a return, and waits for the learner's choice", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  await page.visit(page.view());
  await page.answer(json({}, 502));
  assert.equal(page.value(page.summary), "The plan.");
  assert.deepEqual(page.said(), [`Your project may not have arrived. ${LOOK_FIRST} Your text is still here.`]);
  await page.press(page.submit);
  assert.equal(page.sent.length, 1, "Enter in a field does not send either");

  // Another visit starts its own read. A decision still waits for that answer.
  let read: (mine: unknown) => void = () => undefined;
  page.state.mine = new Promise((resolve) => (read = resolve));
  await page.visit(page.view());
  assert.equal(page.value(page.summary), "The plan.");
  assert.deepEqual(page.said(), ["Your project may not have arrived. Your submissions are being loaded again. Your text is still here."]);
  const early = page.find("Submit again", "BUTTON");
  assert.equal(early.attributes["aria-disabled"], "true", "not before the list is there");
  await page.press(early);
  assert.equal(page.sent.length, 1);
  await act(async () => read([]));
  await page.settle();
  await page.press(page.find("Submit again", "BUTTON"));
  assert.equal(page.sent.length, 2);
  assert.equal(page.sent[1].body.solution_summary, "The plan.");
  assert.ok(page.document.activeElement === page.submit);
  await page.answer(submitted());
  assert.deepEqual(page.said(), ["Your project was submitted."]);
  assert.equal(page.value(page.summary), "");
});

test("the learner can say that a submission with an unknown outcome is in the list", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  await page.type(page.notes, "A later thought.");
  await page.answer(json({}, 502));
  await page.press(page.find("It is in the list", "BUTTON"));
  assert.deepEqual([page.summary, page.notes].map(page.value), ["", "A later thought."], "as after a success");
  assert.deepEqual(page.said(), []);
  await page.press(page.submit);
  assert.equal(page.sent.length, 2);
});

test("when the list cannot be read after an unknown outcome, the page says so and still leaves the choice", async (t) => {
  const page = await openStudio(t);
  await page.press(page.submit);
  page.state.mine = noConnection();
  await page.answer(json({}, 502));
  assert.match(page.said().join(" "), /Your submissions could not be loaded again\. If you submit again now, your work may be there twice\./);
  assert.equal(page.find("It is in the list", "BUTTON").attributes["aria-disabled"], "true");
  await page.press(page.find("It is in the list", "BUTTON"));
  await page.press(page.submit);
  assert.equal(page.sent.length, 1, "without the list nothing can be found in it");
  await page.press(page.find("Submit again", "BUTTON"));
  assert.equal(page.sent.length, 2);
});

test("a failed submission never replaces newer text, and its own text stays readable", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The sent plan.");
  await page.press(page.submit);
  await page.visit(page.view());
  await page.type(page.summary, "A newer plan.");
  await page.answer(json({ detail: "Add a baseline." }, 422));
  assert.equal(page.value(page.summary), "A newer plan.");
  assert.deepEqual(page.said(), ['Your submission for "Routing brief" was refused. Add a baseline. Its text is below.']);
  const kept = page.find('The text that you sent for "Routing brief"', "TEXTAREA");
  assert.equal(page.value(kept), "Routing brief submission\n\nThe sent plan.");
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.ok(!kept.isConnected);
  assert.deepEqual(page.said(), []);
  await page.press(page.submit);
  assert.equal(page.sent[1].body.solution_summary, "A newer plan.");
});

test("a review that fails after a return gives the reviewer's own text and scores back", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  const card = () => page.find(/^Review 4/, "ARTICLE");
  const score = () => card().all().find((node) => node.nodeName === "INPUT") as FakeNode;
  await page.type(page.find("Peer review feedback", "TEXTAREA", card()), "Name the baseline.");
  await page.type(score(), "5");
  await page.press(page.find("Submit review", "BUTTON", card()));
  await page.visit(page.view());
  await page.answer(json({}, 502));
  const returned = () => {
    assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA", card())), "Name the baseline.");
    assert.equal(page.value(score()), "5");
  };
  returned();
  await page.press(page.find("Submit review", "BUTTON", card()));
  returned();
  assert.equal(count(page), 2);
  await page.answer(json({}, 502));
  returned();
  assert.deepEqual(page.said(), ["Your review has not arrived so far. Your text is still here, so you can try again."]);

  // On the next visit the queue has dropped it: only the reviewer's own text is left.
  page.state.queue = [review(2)];
  await page.visit(page.view());
  const own = page.find(/^Your own text and scores for a review/, "ARTICLE");
  assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA", own)), "Name the baseline.");
  assert.doesNotMatch(own.textContent, PEER_TEXT);
  assert.match(own.textContent, /Clarity 5/);
  assert.ok(!page.seek("Submit review", "BUTTON", own));
  await page.press(page.find("Remove this text", "BUTTON", own));
  await page.visit(page.view());
  assert.ok(!page.seek(/^Your own text/, "ARTICLE"), "it does not come back");
});

test("text that was written over while it was sent stays readable after a failure", async (t) => {
  const page = await openStudio(t, [review(4)]);
  const feedback = page.find("Peer review feedback", "TEXTAREA");
  await page.type(feedback, "The sent review.");
  await page.press(page.find("Submit review", "BUTTON"));
  await page.type(feedback, "Another review.");
  await page.answer(json({}, 502));
  assert.equal(page.value(feedback), "Another review.");
  assert.equal(page.value(page.find("The review that you sent before", "TEXTAREA")), "The sent review.");

  await page.type(page.summary, "The sent plan.");
  await page.press(page.submit);
  await page.type(page.summary, "Another plan.");
  await page.answer(json({}, 502));
  assert.equal(page.value(page.summary), "Another plan.");
  assert.match(page.value(page.find('The text that you sent for "Routing brief"', "TEXTAREA")), /The sent plan\./);
  assert.ok(page.said().includes(`Your submission for "Routing brief" may not have arrived. ${LOOK_FIRST} Its text is below.`));
  await page.press(page.find("Submit the new text", "BUTTON"));
  assert.equal(page.sent.at(-1)?.body.solution_summary, "Another plan.");
});

test("a failed review never replaces newer text", async (t) => {
  const page = await openStudio(t, [review(4)]);
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "The sent text.");
  await page.press(page.find("Submit review", "BUTTON"));
  await page.visit(page.view());
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Newer text.");
  await page.answer(json({ detail: "At least one rubric score is required." }, 400));
  assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA")), "Newer text.");
  assert.equal(page.value(page.find("The review that you sent before", "TEXTAREA")), "The sent text.");
  assert.deepEqual(page.said(), ["At least one rubric score is required."]);
  await page.press(page.find("Submit review", "BUTTON"));
  assert.equal(page.sent[1].body.feedback, "Newer text.");
});

test("a review with an unknown outcome is not sent again by its old button while the queue could not be read", async (t) => {
  const page = await openStudio(t, [review(4)]);
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON"));
  page.state.queue = noConnection();
  await page.answer(json({}, 502));
  assert.ok(page.said().includes("It is not known if your review was sent, and the review queue could not be loaded again. Your text is still here."));
  await page.press(page.find("Submit review", "BUTTON"));
  assert.equal(page.sent.length, 1);
  await page.press(page.find("Submit again anyway", "BUTTON"));
  assert.equal(page.sent.length, 2);
  await page.answer(json({}, 502));
  await page.readQueueAgain([review(4)]);
  await page.press(page.find("Submit review", "BUTTON"));
  assert.equal(page.sent.length, 3, "a queue that still has the submission allows it");
});

// ------------------------------------------------------------------------------------ a project that leaves the catalog

test("the text for a project that has left the catalog is never sent to another project", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The routing plan.");
  const field = page.summary;
  await page.readCatalogAgain([CATALOG[1]]);
  assert.ok(field.isConnected, "the learner can go on reading and copying");
  assert.equal(page.value(field), "The routing plan.");
  assert.ok(page.seek("Routing brief", "H2"));
  assert.deepEqual(page.said(), ['"Routing brief" is no longer in the project catalog, so its text cannot be submitted or checked. The text stays here to copy. Choose a project to go on.']);
  assert.equal(page.submit.attributes["aria-disabled"], "true");
  assert.ok(!page.seek('Your text for "Routing brief"', "TEXTAREA"), "the text is on the page once");
  // A draft that is long enough for a check, whose answer here is always a failure.
  await page.type(page.summary, "The routing plan. ".repeat(12));
  await page.settle(150);
  assert.doesNotMatch(page.text(), /Automatic feedback could not be loaded/);
  await page.press(page.submit);
  assert.equal(page.sent.length, 0);

  await page.choose("Chemistry brief");
  assert.equal(page.value(page.summary), "");
  const kept = page.find('Your text for "Routing brief"', "TEXTAREA");
  assert.match(page.value(kept), /The routing plan\./);
  await page.type(page.summary, "The chemistry plan.");
  await page.press(page.submit);
  assert.deepEqual(page.sent[0].body, {
    project_slug: "chemistry", title: "Chemistry brief submission", solution_summary: "The chemistry plan.", implementation_notes: "", confidence_level: 3,
  });
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.ok(!kept.isConnected);
});

test("a failed submission for a project that has left the catalog stays readable", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The routing plan.");
  await page.press(page.submit);
  await page.choose("Chemistry brief");
  await page.readCatalogAgain([CATALOG[1]]);
  await page.answer(json({}, 502));
  assert.deepEqual(page.said(), ['Your submission for "Routing brief" may not have arrived. Its text is below.']);
  assert.match(page.value(page.find('The text that you sent for "Routing brief"', "TEXTAREA")), /The routing plan\./);
});

test("a shown project that has left the catalog is not offered to be submitted again, and an empty form has no text to copy", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The routing plan.");
  await page.press(page.submit);
  await page.readCatalogAgain([CATALOG[1]]);
  await page.answer(json({}, 502));
  assert.deepEqual(page.said(), [
    '"Routing brief" is no longer in the project catalog, so its text cannot be submitted or checked. The text stays here to copy. Choose a project to go on.',
    "Your project may not have arrived. Your text is still here.",
  ]);
  await page.readCatalogAgain(CATALOG);
  await page.press(page.find("Submit again", "BUTTON"));
  page.state.catalog = [CATALOG[1]];
  await page.answer(submitted());
  assert.deepEqual(page.said(), [
    '"Routing brief" is no longer in the project catalog. Choose a project to go on.', "Your project was submitted.",
  ]);
});

test("the first catalog that is not empty gives a form for its first project", async (t) => {
  const page = await openStudio(t, [], []);
  assert.ok(!page.seek("Solution summary", "TEXTAREA"));
  await page.readCatalogAgain([CATALOG[1]]);
  assert.equal(page.value(page.title), "Chemistry brief submission");
  await page.type(page.summary, "The chemistry plan.");
  await page.press(page.submit);
  assert.deepEqual([page.sent[0].body.project_slug, page.sent[0].body.title], ["chemistry", "Chemistry brief submission"]);
});

// ------------------------------------------------------------------------------------------- one form for each project

const refused = () => json({ detail: "Add a baseline." }, 422);
const SENT_ROUTING = 'The text that you sent for "Routing brief"';

test("a draft stays when the learner chooses another project to get a refused text back", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The routing plan.");
  await page.press(page.submit);
  await page.choose("Chemistry brief");
  await page.type(page.summary, "Long chemistry draft.");
  await page.type(page.title, "My chemistry");
  await page.answer(refused());
  await page.choose("Routing brief");
  assert.equal(page.value(page.summary), "The routing plan.");
  // A change of the refused text is a draft too.
  await page.type(page.summary, "The routing plan with a baseline.");
  await page.choose("Chemistry brief");
  assert.deepEqual([page.title, page.summary].map(page.value), ["My chemistry", "Long chemistry draft."]);
  await page.choose("Routing brief");
  assert.equal(page.value(page.summary), "The routing plan with a baseline.");
  await page.press(page.submit);
  assert.deepEqual([page.sent[1].body.project_slug, page.sent[1].body.solution_summary], ["routing", "The routing plan with a baseline."]);
});

test("the card of the shown project changes nothing, and newer text stays beside the refused one", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "Old.");
  await page.press(page.submit);
  await page.type(page.summary, "Newer.");
  await page.answer(refused());
  const both = () => {
    assert.equal(page.value(page.summary), "Newer.");
    assert.match(page.value(page.find(SENT_ROUTING, "TEXTAREA")), /Old\./);
  };
  await page.choose("Routing brief");
  both();
  await page.choose("Chemistry brief");
  await page.choose("Routing brief");
  both();
});

test("a draft that changed while it was sent keeps only the newer entries, also when its success comes under another project", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  await page.type(page.notes, "A later thought.");
  await page.choose("Chemistry brief");
  await page.answer(submitted());
  await page.choose("Routing brief");
  assert.deepEqual([page.summary, page.notes].map(page.value), ["", "A later thought."]);
});

test("a refused text does not jump into a field that the learner empties", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "Old.");
  await page.press(page.submit);
  await page.type(page.summary, "Newer.");
  await page.answer(refused());
  await page.type(page.summary, "");
  assert.equal(page.value(page.summary), "");
  assert.match(page.value(page.find(SENT_ROUTING, "TEXTAREA")), /Old\./);
});

test("a refused text that the learner has changed and sent again does not come back while that runs", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  await page.answer(refused());
  await page.type(page.summary, "The plan with a baseline.");
  await page.press(page.submit);
  await page.visit(page.view());
  assert.equal(page.submit.textContent, "Submitting...");
  assert.ok(!page.seek(SENT_ROUTING, "TEXTAREA"));
});

test("a refusal of the second try does not hide that the first one may have arrived", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  page.state.mine = noConnection();
  await page.answer(json({}, 502));
  await page.press(page.find("Submit again", "BUTTON"));
  page.state.mine = [];
  await page.answer(json({}, 429));
  assert.deepEqual(page.said(), [`API request failed: 429. But an earlier try may have arrived. ${LOOK_FIRST} Your text is still here.`]);
  assert.equal(page.submit.attributes["aria-disabled"], "true");
  await page.press(page.submit);
  await page.visit(page.view());
  await page.press(page.submit);
  assert.equal(page.sent.length, 2, "only the learner's own choice sends it again");
  await page.press(page.find("Submit again", "BUTTON"));
  assert.equal(page.sent.length, 3);
  await page.answer(json({}, 429));
  await page.press(page.find("It is in the list", "BUTTON"));
  assert.equal(page.value(page.summary), "");
  assert.deepEqual(page.said(), []);
  assert.equal(page.submit.attributes["aria-disabled"], "false");
});

test("a new text that was refused stays when the earlier one is in the list", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "Old.");
  await page.press(page.submit);
  await page.type(page.summary, "New.");
  await page.answer(json({}, 502));
  await page.press(page.find("Submit the new text", "BUTTON"));
  await page.type(page.summary, "Newest.");
  await page.answer(refused());
  await page.press(page.find("It is in the list", "BUTTON"));
  assert.equal(page.value(page.summary), "Newest.");
  assert.match(page.value(page.find(SENT_ROUTING, "TEXTAREA")), /New\./);
  assert.equal(page.submit.attributes["aria-disabled"], "false");
});

test("the focus goes to the studio's heading when a kept text is removed", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "Old.");
  await page.press(page.submit);
  await page.type(page.summary, "Newer.");
  await page.answer(refused());
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.ok(page.document.activeElement === page.find("Routing brief", "H2"));

  await page.readCatalogAgain([CATALOG[1]]);
  await page.choose("Chemistry brief");
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.ok(!page.seek('Your text for "Routing brief"', "TEXTAREA"));
  assert.ok(page.document.activeElement === page.find("Chemistry brief", "H2"));
});

for (const [name, answer, copies] of [["fails", () => json({}, 502), 1], ["succeeds", submitted, 0]] as const) {
  test(`the text for a project that has left the catalog is shown ${copies ? "once" : "no more"} when its submission ${name}`, async (t) => {
    const page = await openStudio(t);
    await page.type(page.summary, "The routing plan.");
    await page.press(page.submit);
    await page.readCatalogAgain([CATALOG[1]]);
    await page.choose("Chemistry brief");
    await page.answer(answer());
    const texts = page.document.body?.all().filter((node) => node.nodeName === "TEXTAREA" && page.value(node).includes("The routing plan."));
    assert.equal(texts?.length, copies);
  });
}

test("a draft is back in its form when its project returns to the catalog", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The routing plan.");
  await page.readCatalogAgain([CATALOG[1]]);
  await page.choose("Chemistry brief");
  assert.match(page.text(), /no longer in the catalog/);
  await page.readCatalogAgain(CATALOG);
  assert.doesNotMatch(page.text(), /no longer in the catalog/);
  await page.choose("Routing brief");
  assert.equal(page.value(page.summary), "The routing plan.");
});

// --------------------------------------------------------------- several attempts for one project or one review

const count = (page: { sent: Request[] }) => page.sent.length;

test("a refusal does not hide that an earlier try of the review may have been sent", async (t) => {
  const page = await openStudio(t, [review(4)]);
  // Return to the same visit with its cached queue, while the next read is unresolved.
  const view = page.view();
  await page.visit(view);
  const submit = () => page.find("Submit review", "BUTTON");
  const again = "But it is not known if an earlier try was sent, and the review queue could not be loaded again. Your text is still here.";
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
  await page.press(submit());
  page.state.queue = noConnection();
  await page.answer(json({}, 502));
  await page.press(page.find("Submit again anyway", "BUTTON"));
  page.state.queue = noConnection();
  await page.answer(json({ detail: "Add a reason" }, 422));
  const isHeld = async () => {
    assert.ok(page.said().includes(`Add a reason. ${again}`), page.said().join("|"));
    assert.equal(submit().attributes["aria-disabled"], "true");
    await page.press(submit());
    assert.equal(count(page), 2);
    assert.ok(page.seek("Submit again anyway", "BUTTON"));
  };
  await isHeld();
  let fail: (error: Error) => void = () => undefined;
  page.state.queue = new Promise((_, reject) => (fail = reject));
  await page.visit(view);
  await act(async () => fail(new Error("no connection")));
  await page.settle();
  await isHeld();

  // The queue is being read: nothing is offered. When it still has the submission, no earlier try has arrived.
  let read: (queue: unknown) => void = () => undefined;
  page.state.queue = new Promise((resolve) => (read = resolve));
  await page.visit(view);
  assert.equal(submit().attributes["aria-disabled"], "true");
  assert.equal(page.find("Submit again anyway", "BUTTON").attributes["aria-disabled"], "true");
  await page.press(page.find("Submit again anyway", "BUTTON"));
  assert.equal(count(page), 2);
  await act(async () => read([review(4)]));
  await page.settle();
  assert.deepEqual(page.said(), ["Add a reason"]);
  await page.press(submit());
  assert.equal(count(page), 3);
  page.state.queue = [review(4)];
  await page.answer(json({}));
  assert.ok(!page.seek("Submit review", "BUTTON"), "an accepted review stays closed while the queue is old");
});

for (const [name, answer, said, note] of [
  ["is the API's word that it has the review", () => json({ detail: "You have already reviewed this submission." }, 400),
    "You have already reviewed this submission.", /You cannot send a review of this submission from here\./],
  ["says nothing about the earlier try", () => json({ detail: "Too many requests." }, 422),
    "Too many requests. But an earlier try may have been sent. The review queue no longer has this submission. Your entries are still here.",
    /It is not known if this review was sent\./],
] as const) {
  test(`a refusal of the second try of a review that has arrived late ${name}`, async (t) => {
    const page = await openStudio(t, [review(4)]);
    await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
    await page.press(page.find("Submit review", "BUTTON"));
    await page.answer(json({}, 504));
    await page.press(page.find("Submit review", "BUTTON"));
    page.state.queue = [];
    await page.answer(answer());
    assert.deepEqual(page.said(), [said]);
    assert.match(page.text(), note);
    assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA")), "Name the baseline.");
  });
}

test("only the exact duplicate detail on a 400 settles an earlier unknown review", async (t) => {
  const duplicate = "You have already reviewed this submission.";
  for (const [status, body] of [
    [400, { detail: "You cannot review your own submission." }],
    [400, { detail: "At least one rubric score is required." }],
    [400, {}],
    [400, { error: duplicate }],
    [400, { detail: [{ msg: duplicate }] }],
    [400, { detail: duplicate + " " }],
    [422, { detail: duplicate }],
  ] as const) {
    await t.test(`${status} ${JSON.stringify(body)}`, async (inner) => {
      const page = await openStudio(inner, [review(4)]);
      await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the routing baseline.");
      await page.press(page.find("Submit review", "BUTTON"));
      await page.answer(json({}, 504));
      await page.press(page.find("Submit review", "BUTTON"));
      page.state.queue = [];
      await page.answer(json(body, status));
      assert.match(page.text(), /But an earlier try may have been sent/);
      assert.match(page.text(), /It is not known if this review was sent/);
      assert.equal(count(page), 2);
    });
  }
});

test("an explicit duplicate closes even cached and stale review actions and keeps the draft to copy", async (t) => {
  const page = await openStudio(t, [review(4)]);
  const view = page.view();
  await page.visit(view);
  const feedback = "Name the routing baseline.";
  await page.type(page.find("Peer review feedback", "TEXTAREA"), feedback);
  const send = drawnClick(page.find("Submit review", "BUTTON"));
  await page.press(page.find("Submit review", "BUTTON"));
  page.state.queue = noConnection();
  await page.answer(json({}, 504));
  const again = drawnClick(page.find("Submit again anyway", "BUTTON"));
  await page.press(page.find("Submit again anyway", "BUTTON"));
  page.state.queue = noConnection();
  const duplicate = "You have already reviewed this submission.";
  await page.answer(json({ detail: duplicate }, 400));

  const closed = async () => {
    assert.ok(page.said().includes(duplicate));
    assert.ok(!page.seek("Submit review", "BUTTON") && !page.seek("Submit again anyway", "BUTTON"));
    assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA")), feedback);
    assert.match(page.text(), /Copy the text from here/);
    assert.doesNotMatch(page.text(), /Your review was sent|an earlier try|It may have been sent/);
    await act(async () => { send(); again(); });
    await page.settle();
    assert.equal(count(page), 2, "even the old handlers cannot send");
  };
  await closed();
  await page.readQueueAgain([review(4)]);
  await closed();
  await page.visit(view);
  await closed();
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.ok(!page.seek("Submit review", "BUTTON"));
  await page.visit(page.view());
  await act(async () => { send(); again(); });
  await page.settle();
  assert.ok(!page.seek("Submit review", "BUTTON"));
  assert.equal(count(page), 2);
});

test("a queue that waits for the connection does not settle an unknown review", async (t) => {
  t.after(() => onlineManager.setOnline(true));
  const page = await openStudio(t, [review(4)]);
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON"));
  onlineManager.setOnline(false);
  await page.answer(json({}, 502));
  await page.press(page.find("Submit review", "BUTTON"));
  assert.equal(count(page), 1);
  assert.ok(page.seek("Submit again anyway", "BUTTON"));
});

test("a submission and a review that wait for the connection say so, also after a return, and go out by themselves", async (t) => {
  t.after(() => onlineManager.setOnline(true));
  const page = await openStudio(t, [review(4)]);
  const view = page.view();
  await page.visit(view);
  onlineManager.setOnline(false);
  await page.type(page.summary, "The routing plan.");
  await page.press(page.submit);
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON"));
  const waits = [
    'Waiting for a connection to send your submission for "Routing brief". Keep this tab open.',
    "Waiting for a connection to send your review. Keep this tab open.",
  ];
  assert.deepEqual(page.said(), waits);
  await page.visit(view);
  assert.deepEqual(page.said(), waits);
  await page.choose("Chemistry brief");
  assert.deepEqual(page.said(), waits, "also when another project is shown");
  await page.press(page.submit);
  const both = `Waiting for a connection to send your submission for "Chemistry brief". Keep this tab open. ${waits[0]}`;
  assert.deepEqual(page.said(), [both, waits[1]]);
  assert.equal(count(page), 0);
  await act(async () => onlineManager.setOnline(true));
  await page.settle();
  assert.deepEqual(page.said(), []);
  assert.deepEqual(page.sent.map(({ path }) => path).sort(), ["/projects/reviews", "/projects/submissions", "/projects/submissions"]);
});

test("a review's button says when it sends another text, and both earlier texts stay", async (t) => {
  const page = await openStudio(t, [review(4)]);
  const field = page.find("Peer review feedback", "TEXTAREA");
  const kept = () => page.document.body?.all().filter((node) => node.attributes["aria-label"] === "The review that you sent before").map(page.value);
  await page.type(field, "First.");
  await page.press(page.find("Submit review", "BUTTON"));
  page.state.queue = noConnection();
  await page.answer(json({}, 502));
  assert.ok(page.seek("Submit again anyway", "BUTTON"));
  await page.type(field, "Second.");
  assert.deepEqual(kept(), ["First."]);
  await page.press(page.find("Submit the new text anyway", "BUTTON"));
  page.state.queue = noConnection();
  await page.answer(json({}, 502));
  await page.type(field, "Third.");
  assert.deepEqual(kept(), ["First.", "Second."]);
  const names = page.document.body?.all().filter((node) => node.nodeName === "LI" && /It may have been sent/.test(node.textContent)).map((node) => node.textContent);
  assert.equal(names?.length, 2);
  assert.match(names?.[0] ?? "", /^Sent .+: "First\."\. It may have been sent\.$/);
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.deepEqual(kept(), ["Second."]);
  await page.press(page.find("Submit review", "BUTTON"));
  assert.equal(count(page), 2, "a removed text does not settle its outcome");
});

test("removing a refused text leaves the earlier unknown submission as it is", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "Text A.");
  await page.press(page.submit);
  await page.type(page.summary, "Text B.");
  await page.answer(json({}, 502));
  await page.press(page.find("Submit the new text", "BUTTON"));
  await page.type(page.summary, "Text C.");
  await page.answer(refused());
  const kept = () => page.document.body?.all().filter((node) => node.attributes["aria-label"] === SENT_ROUTING);
  assert.deepEqual(kept()?.map((node) => page.value(node).split("\n\n")[1]), ["Text A.", "Text B."]);
  await page.press(page.find("Remove this text", "BUTTON", kept()?.[1].closest("div") as FakeNode));
  const isHeld = async () => {
    assert.match(page.said().join(" "), /may not have arrived/);
    assert.ok(page.seek(/^Sent .+: "Text A\."$/, "P"));
    await page.press(page.submit);
    assert.equal(count(page), 2);
  };
  assert.deepEqual(kept()?.map((node) => page.value(node).split("\n\n")[1]), ["Text A."]);
  await isHeld();
  // Also after its own text was removed.
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.deepEqual(kept(), []);
  assert.match(page.said().join(" "), /may not have arrived/);
  await page.press(page.submit);
  assert.equal(count(page), 2);
  await page.visit(page.view());
  assert.equal(page.value(page.summary), "", "a removed text does not come back");
  await page.press(page.submit);
  assert.equal(count(page), 2);
  await page.press(page.find("It is in the list", "BUTTON"));
  await page.press(page.submit);
  assert.equal(count(page), 3);
});

test("the learner settles one of two unknown submissions, and the other one stays", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "Text A.");
  await page.press(page.submit);
  await page.type(page.summary, "Text B.");
  await page.answer(json({}, 502));
  await page.press(page.find("Submit the new text", "BUTTON"));
  await page.answer(json({}, 502));
  const row = (text: string) => page.find(new RegExp(`^Sent .+: "${text}"$`), "P").closest("div") as FakeNode;
  await page.press(page.find("It is in the list", "BUTTON", row("Text B\\.")));
  assert.ok(row("Text A\\."));
  assert.equal(page.value(page.summary), "");
  await page.press(page.submit);
  assert.equal(count(page), 2);
  await page.press(page.find("It is in the list", "BUTTON", row("Text A\\.")));
  assert.ok(!page.seek(SENT_ROUTING, "TEXTAREA"));
  await page.press(page.submit);
  assert.equal(count(page), 3);
});

for (const visits of [false, true]) {
  test(`a later form that was refused stays whole when the earlier one is in the list${visits ? ", also after a return" : ""}`, async (t) => {
    const page = await openStudio(t);
    await page.type(page.summary, "The plan.");
    await page.type(page.notes, "Notes 1.");
    await page.press(page.submit);
    await page.type(page.notes, "Notes 2.");
    await page.answer(json({}, 502));
    await page.press(page.find("Submit the new text", "BUTTON"));
    await page.answer(refused());
    if (visits) {
      await page.visit(page.view());
    }
    assert.ok(page.seek("Submit the new text", "BUTTON"), "the form has another text than the one that may have arrived");
    await page.press(page.find("It is in the list", "BUTTON"));
    assert.deepEqual([page.summary, page.notes].map(page.value), ["The plan.", "Notes 2."]);
    assert.deepEqual(page.said(), ["Add a baseline."]);
    assert.ok(!page.seek(SENT_ROUTING, "TEXTAREA"));
    await page.press(page.submit);
    assert.equal(page.sent[2].body.solution_summary, "The plan.");
  });
}

const SENT_REVIEW = "The review that you sent before";

test("removing the kept text of one review leaves another review with the same words and scores", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  const card = (id: number) => page.find(new RegExp(`^Review ${id}`), "ARTICLE");
  for (const id of [2, 4]) {
    const field = page.find("Peer review feedback", "TEXTAREA", card(id));
    await page.type(field, "Clear and well argued work.");
    await page.press(page.find("Submit review", "BUTTON", card(id)));
    await page.type(field, `Newer ${id}.`);
    await page.answer(refused());
  }
  await page.press(page.find("Remove this text", "BUTTON", card(4)));
  assert.ok(!page.seek(SENT_REVIEW, "TEXTAREA", card(4)));
  assert.equal(page.value(page.find(SENT_REVIEW, "TEXTAREA", card(2))), "Clear and well argued work.");
  assert.deepEqual(page.said(), ["Add a baseline."], "the refusal of the other review stays");
});

test("a removed text is not called still here, and a button does not offer it as a new one", async (t) => {
  const page = await openStudio(t, [review(4)]);
  const field = page.find("Peer review feedback", "TEXTAREA");
  await page.type(field, "First.");
  await page.press(page.find("Submit review", "BUTTON"));
  await page.type(field, "Second.");
  page.state.queue = noConnection();
  await page.answer(json({}, 502));
  await page.press(page.find("Remove this text", "BUTTON"));
  await page.type(field, "");
  const unknown = "It is not known if your review was sent, and the review queue could not be loaded again.";
  assert.deepEqual(page.said().filter((text) => text.startsWith("It is not known")), [unknown]);
  assert.ok(page.seek("Submit anyway", "BUTTON"));
  assert.ok(!page.seek("Submit the new text anyway", "BUTTON"));
});

test("a project form that was emptied is not called still here, and is no new text", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "Text A.");
  await page.press(page.submit);
  await page.type(page.summary, "Text B.");
  await page.answer(json({}, 502));
  await page.press(page.find("Remove this text", "BUTTON"));
  await page.press(page.find("Submit the new text", "BUTTON"));
  await page.answer(refused());
  await page.type(page.summary, "");
  assert.deepEqual(page.said(), [`Add a baseline. But an earlier try may have arrived. ${LOOK_FIRST}`]);
  assert.ok(page.seek("Submit anyway", "BUTTON"));
  assert.ok(!page.seek("Submit the new text", "BUTTON"));
});

test("a kept review text says if it may have been sent", async (t) => {
  const page = await openStudio(t, [review(4)]);
  const field = page.find("Peer review feedback", "TEXTAREA");
  const notes = () => page.document.body?.all()
    .filter((node) => node.attributes["aria-label"] === SENT_REVIEW)
    .map((node) => [page.value(node), /It may have been sent\./.test(node.closest("div")?.textContent ?? "")]);
  await page.type(field, "First.");
  await page.press(page.find("Submit review", "BUTTON"));
  await page.type(field, "Second.");
  page.state.queue = noConnection();
  await page.answer(json({}, 502));
  await page.press(page.find("Submit the new text anyway", "BUTTON"));
  await page.type(field, "Third.");
  page.state.queue = noConnection();
  await page.answer(refused());
  assert.deepEqual(notes(), [["First.", true], ["Second.", false]]);
  await page.readQueueAgain([review(4)]);
  assert.deepEqual(notes(), [["First.", false], ["Second.", false]], "the queue shows that nothing has arrived");
});

for (const name of ["It is in the list", "Submit again"]) {
  test(`the focus stays on "${name}" while the list is read again`, async (t) => {
    const page = await openStudio(t);
    await page.type(page.summary, "The plan.");
    await page.press(page.submit);
    await page.answer(json({}, 502));
    const button = page.find(name, "BUTTON");
    button.focus();
    let read: (mine: unknown) => void = () => undefined;
    page.state.mine = new Promise((resolve) => (read = resolve));
    await act(async () => { void page.client.invalidateQueries({ queryKey: ["project-submissions"] }); });
    await page.settle();
    assert.ok(page.document.activeElement === button);
    assert.equal(button.attributes["aria-disabled"], "true");
    await page.press(button);
    assert.ok(page.document.activeElement === button);
    assert.equal(count(page), 1);
    assert.match(page.said().join(" "), /may not have arrived/, "a press during the read settles nothing");
    await act(async () => read([]));
    await page.settle();
    assert.ok(page.document.activeElement === button);
    assert.equal(button.attributes["aria-disabled"], "false");
  });
}

test("the focus stays in the review's card while the queue is read again", async (t) => {
  const page = await openStudio(t, [review(4)]);
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON"));
  page.state.queue = noConnection();
  await page.answer(json({}, 502));
  const button = page.find("Submit again anyway", "BUTTON");
  await page.focus(button);
  let read: (queue: unknown) => void = () => undefined;
  page.state.queue = new Promise((resolve) => (read = resolve));
  await act(async () => { void page.client.invalidateQueries({ queryKey: ["project-review-queue"] }); });
  await page.settle();
  assert.ok(page.document.activeElement === button);
  // The queue still has the submission, so the plain button is free again and this one goes.
  await act(async () => read([review(4)]));
  await page.settle();
  assert.ok(!button.isConnected);
  assert.ok(page.document.activeElement === page.find(/^Review 4/, "ARTICLE"));
});

test("the unknown outcome of another project is told beside the message of the shown one", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The routing plan.");
  await page.press(page.submit);
  const answerRouting = page.release();
  await page.choose("Chemistry brief");
  await page.type(page.summary, "The chemistry plan.");
  await page.press(page.submit);
  // The API's own text has no full stop here.
  await page.answer(json({}, 429));
  assert.deepEqual(page.said(), ["API request failed: 429"]);
  answerRouting(json({}, 502));
  await page.settle();
  assert.deepEqual(page.said(), ['API request failed: 429. Your submission for "Routing brief" may not have arrived. Choose that project to get its text back.']);
});

test("the message about a project that has left the catalog ends with its text, and its outcome stays unknown", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The routing plan.");
  await page.press(page.submit);
  await page.choose("Chemistry brief");
  await page.readCatalogAgain([CATALOG[1]]);
  await page.answer(json({}, 502));
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.deepEqual(page.said(), []);
  await page.readCatalogAgain(CATALOG);
  await page.choose("Routing brief");
  await page.press(page.submit);
  assert.equal(count(page), 1, "it may still have arrived");
  assert.ok(page.seek("It is in the list", "BUTTON"));
});

// ---------------------------------------------------------------------------- a list that is older than the failure

// The button's handler as React has drawn it.
const drawnClick = (node: FakeNode) => {
  const key = Object.keys(node).find((name) => name.startsWith("__reactProps$")) ?? "";
  return (node as unknown as Record<string, Record<string, () => void>>)[key].onClick;
};

for (const [name, change] of [["stands still", 0], ["was set back", -60_000]] as const) {
  test(`a press before the page is drawn again does not send a review twice when the clock ${name}`, async (t) => {
    let now = 1_800_000_000_000;
    t.mock.method(Date, "now", () => now);
    const page = await openStudio(t, [review(4)]);
    await page.readQueueAgain([review(4)]);
    await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
    await page.press(page.find("Submit review", "BUTTON"));
    let read: (queue: unknown) => void = () => undefined;
    page.state.queue = new Promise((resolve) => (read = resolve));
    now += change;
    const press = drawnClick(page.find("Submitting...", "BUTTON"));
    let presses = 0;
    // At the moment when the failure is known, and the queue is already being read.
    const stop = page.client.getMutationCache().subscribe(({ mutation }) => {
      if (mutation?.state.status === "error" && !presses) {
        presses += 1;
        assert.equal(page.client.isFetching({ queryKey: ["project-review-queue"] }), 1);
        press();
      }
    });
    await page.answer(json({}, 502));
    stop();
    assert.equal(presses, 1);
    assert.equal(count(page), 1, "the queue on the page is older than the failure");
    await act(async () => read([review(4)]));
    await page.settle();
    await page.press(page.find("Submit review", "BUTTON"));
    assert.equal(count(page), 2, "a queue that was read after the failure allows it");
  });
}

test("lists that were asked for before a failure and arrive after it are read again, also when the clock was set back", async (t) => {
  let now = 1_800_000_000_000;
  t.mock.method(Date, "now", () => now);
  const page = await openStudio(t, [review(4)]);
  const view = page.view();
  await page.visit(view);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  const answerProject = page.release();
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON"));
  let readEarly: () => void = () => undefined;
  const early = new Promise<void>((resolve) => (readEarly = resolve));
  page.state.mine = early.then(() => []);
  page.state.queue = early.then(() => [review(4)]);
  await act(async () => {
    void page.client.invalidateQueries({ queryKey: ["project-submissions"] });
    void page.client.invalidateQueries({ queryKey: ["project-review-queue"] });
  });
  // Both outcomes arrive while another page is shown, so the reads go on.
  await page.visit(createElement("p"));
  answerProject(json({}, 502));
  await page.answer(json({}, 502));
  now += 1000;
  await act(async () => readEarly());
  await page.settle();
  assert.equal(page.client.isFetching(), 0);
  now -= 60_000;
  let readMine: (mine: unknown) => void = () => undefined;
  let readQueue: (queue: unknown) => void = () => undefined;
  page.state.mine = new Promise((resolve) => (readMine = resolve));
  page.state.queue = new Promise((resolve) => (readQueue = resolve));
  await page.visit(view);
  const found = () => page.find("It is in the list", "BUTTON");
  assert.equal(found().attributes["aria-disabled"], "true");
  await page.press(found());
  assert.ok(found(), "a press settles nothing");
  await page.press(page.find("Submit review", "BUTTON"));
  assert.equal(count(page), 2);
  await act(async () => { readMine([]); readQueue([review(4)]); });
  await page.settle();
  await page.press(page.find("Submit review", "BUTTON"));
  assert.equal(count(page), 3);
  await page.press(found());
  assert.ok(!page.seek("It is in the list", "BUTTON"));
});

test("a page that is shown again does not wait for lists that were asked for before a failure", async (t) => {
  const page = await openStudio(t, [review(4)]);
  const view = page.view();
  await page.visit(view);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  const answerProject = page.release();
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON"));
  let readEarly: () => void = () => undefined;
  const early = new Promise<void>((resolve) => (readEarly = resolve));
  page.state.mine = early.then(() => []);
  page.state.queue = early.then(() => [review(4)]);
  await act(async () => {
    void page.client.invalidateQueries({ queryKey: ["project-submissions"] });
    void page.client.invalidateQueries({ queryKey: ["project-review-queue"] });
  });
  await page.visit(createElement("p"));
  answerProject(json({}, 502));
  await page.answer(json({}, 502));
  page.state.mine = [];
  page.state.queue = [review(4)];
  // The early reads end only after the return.
  await page.visit(view);
  await act(async () => readEarly());
  await page.settle();
  assert.equal(page.client.isFetching(), 0);
  assert.equal(page.find("Submit review", "BUTTON").attributes["aria-disabled"], "false", "the queue was read after the failure");
  assert.equal(page.find("It is in the list", "BUTTON").attributes["aria-disabled"], "false", "so was the list of submissions");
});

test("a press before the page is drawn again does not find a submission in a list that is being read", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  await page.answer(json({}, 502));
  const button = page.find("It is in the list", "BUTTON");
  assert.equal(button.attributes["aria-disabled"], "false");
  let read: (mine: unknown) => void = () => undefined;
  page.state.mine = new Promise((resolve) => (read = resolve));
  await act(async () => {
    void page.client.invalidateQueries({ queryKey: ["project-submissions"] });
    drawnClick(button)();
  });
  await page.settle();
  assert.ok(page.seek("It is in the list", "BUTTON"));
  assert.equal(page.value(page.summary), "The plan.");
  await act(async () => read([]));
  await page.settle();
  await page.press(page.find("It is in the list", "BUTTON"));
  assert.ok(!page.seek("It is in the list", "BUTTON"));
});

// ------------------------------------------------------------------------------ a text that was sent more than once

const fieldsNamed = (page: { document: { body: FakeNode | null } }, name: string) =>
  page.document.body?.all().filter((node) => node.attributes["aria-label"] === name) ?? [];

test("removing a project text takes all its copies, and settles none of the submissions", async (t) => {
  const page = await openStudio(t);
  const rows = () => page.document.body?.all().filter((node) => node.nodeName === "P" && /^Sent /.test(node.textContent)).length;
  await page.type(page.summary, "Text O.");
  await page.press(page.submit);
  await page.answer(json({}, 502));
  await page.type(page.summary, "Text A.");
  await page.press(page.find("Submit the new text", "BUTTON"));
  await page.answer(json({}, 502));
  await page.press(page.find("Submit again", "BUTTON"));
  await page.answer(json({}, 502));
  await page.type(page.summary, "Text B.");
  const kept = () => fieldsNamed(page, SENT_ROUTING).map((node) => page.value(node).split("\n\n")[1]);
  assert.deepEqual(kept(), ["Text O.", "Text A."]);
  await page.press(page.find("Remove this text", "BUTTON", fieldsNamed(page, SENT_ROUTING)[1].closest("div") as FakeNode));
  assert.deepEqual(kept(), ["Text O."], "no other copy takes its place, and another text stays");
  assert.equal(page.value(page.summary), "Text B.");
  assert.equal(rows(), 3);
  await page.press(page.find("Remove this text", "BUTTON"));
  await page.visit(page.view());
  assert.equal(page.value(page.summary), "", "a removed text does not come back");
  assert.deepEqual(kept(), []);
  for (const left of [2, 1, 0]) {
    await page.press(page.submit);
    assert.equal(count(page), 3, "each submission may still have arrived");
    await page.press(page.find("It is in the list", "BUTTON"));
    assert.equal(rows(), left);
  }
  await page.press(page.submit);
  assert.equal(count(page), 4);
});

// Sends the same review twice, both with an unknown outcome, and then starts another text.
async function twiceUnknown(t: TestContext) {
  const page = await openStudio(t, [review(4)]);
  const view = page.view();
  await page.visit(view);
  const field = () => page.find("Peer review feedback", "TEXTAREA");
  await page.type(field(), "First.");
  for (const button of ["Submit review", "Submit again anyway"]) {
    await page.press(page.find(button, "BUTTON"));
    page.state.queue = noConnection();
    await page.answer(json({}, 502));
  }
  await page.type(field(), "Second.");
  assert.deepEqual(fieldsNamed(page, SENT_REVIEW).map(page.value), ["First."]);
  return { ...page, field, revisit: () => page.visit(view) };
}

test("removing a review's text takes all its copies, and settles none of the reviews", async (t) => {
  const page = await twiceUnknown(t);
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.deepEqual(fieldsNamed(page, SENT_REVIEW).map(page.value), []);
  assert.equal(page.value(page.field()), "Second.");
  let fail: (error: Error) => void = () => undefined;
  page.state.queue = new Promise((_, reject) => (fail = reject));
  await page.revisit();
  await act(async () => fail(new Error("no connection")));
  await page.settle();
  assert.equal(page.value(page.field()), "", "a removed text does not come back");
  assert.equal(page.document.body?.all().filter((node) => node.nodeName === "LI" && /It may have been sent/.test(node.textContent)).length, 2);
  await page.press(page.find("Submit review", "BUTTON"));
  assert.equal(count(page), 2);
});

test("removing the text in a review's own field leaves the text that is kept beside it, also when that was sent twice", async (t) => {
  const page = await twiceUnknown(t);
  await page.readQueueAgain([]);
  assert.deepEqual(fieldsNamed(page, SENT_REVIEW).map(page.value), ["First."]);
  await page.press(page.find("Remove this text", "BUTTON"));
  assert.equal(page.value(page.field()), "First.");
});

test("a fresh visit keeps only the reviewer's entries until its own queue has answered", async (t) => {
  const page = await openStudio(t, [review(4)]);
  await page.type(page.find("Peer review feedback", "TEXTAREA"), "Check the measurement.");
  await page.press(page.find("Submit review", "BUTTON"));
  page.state.queue = noConnection();
  await page.answer(json({}, 502));

  let fail: (error: Error) => void = () => undefined;
  page.state.queue = new Promise((_, reject) => (fail = reject));
  await page.visit(page.view());
  const unconfirmed = () => {
    assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA")), "Check the measurement.");
    assert.doesNotMatch(page.text(), PEER_TEXT);
    assert.match(page.text(), /It is not known if your review was sent/);
    assert.match(page.text(), /Until the review queue loads, you cannot send this review\./);
    assert.doesNotMatch(page.text(), /no longer has this submission|No peer submissions are waiting/);
    assert.ok(!page.seek("Submit review", "BUTTON"));
    assert.ok(!page.seek("Submit again anyway", "BUTTON"));
    assert.equal(count(page), 1);
  };
  unconfirmed();
  await act(async () => fail(new Error("no connection")));
  await page.settle();
  unconfirmed();
  await page.readQueueAgain([review(4)]);
  assert.equal(page.find("Submit review", "BUTTON").attributes["aria-disabled"], "false");
  assert.equal(page.value(page.find("Peer review feedback", "TEXTAREA")), "Check the measurement.");
});

test("a first list in flight when a submission fails cannot settle that submission", async (t) => {
  const page = await openStudio(t);
  await page.type(page.summary, "My plan.");
  await page.press(page.submit);
  let early: (items: unknown[]) => void = () => undefined;
  page.state.mine = new Promise((resolve) => (early = resolve));
  await page.visit(page.view());
  assert.equal(page.client.isFetching({ queryKey: ["project-submissions"] }), 1);
  let later: (items: unknown[]) => void = () => undefined;
  page.state.mine = new Promise((resolve) => (later = resolve));
  await page.answer(json({}, 502));
  await act(async () => early([]));
  await page.settle();
  const found = () => page.find("It is in the list", "BUTTON");
  assert.equal(found().attributes["aria-disabled"], "true");
  assert.doesNotMatch(page.text(), /No project submissions yet/);
  await page.press(found());
  assert.equal(count(page), 1);
  await act(async () => later([]));
  await page.settle();
  assert.equal(found().attributes["aria-disabled"], "false");
  assert.equal(page.value(page.summary), "My plan.");
});
