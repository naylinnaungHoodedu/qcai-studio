import assert from "node:assert/strict";
import { setTimeout as pause } from "node:timers/promises";
import test from "node:test";
import type { TestContext } from "node:test";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import type { ComponentProps, ReactNode } from "react";
import { createRoot } from "react-dom/client";

import { LearningDashboardView } from "../src/components/learning-dashboard";
import { NotesPanel } from "../src/components/notes-panel";
import { ProjectsStudio } from "../src/components/projects-studio";
import { hasNewerEntries, keepNewerEntries } from "../src/lib/newer-entries";

// A learner goes on typing while a save runs, or chooses another project. The real components run on the installed React.
// No browser DOM library is installed, so the few DOM operations that React needs are below (as in
// learner-page-states.integration.test.ts, which has the tests of the other outcomes).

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
async function open(t: TestContext, page: ReactNode, reads: (path: string) => unknown) {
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
  let release: (answer: Response) => void = () => undefined;
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.replace("/api/backend", "");
    const method = options.method ?? "GET";
    if (method === "GET") return json(reads(path));
    if (path.startsWith("/analytics")) return json({});
    // The automatic check of a long project draft.
    if (path.endsWith("/realtime-feedback") && JSON.parse(String(options.body)).context_type === "project_submission") return json({}, 500);
    sent.push({ method, path, body: JSON.parse(String(options.body)) });
    return new Promise<Response>((resolve) => (release = resolve));
  });
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, gcTime: Infinity, retry: false }, mutations: { gcTime: Infinity } } });
  const root = createRoot(container as unknown as Element);
  const settle = (milliseconds = 1) => act(async () => { for (let turn = 0; turn < 6; turn += 1) await pause(milliseconds); });
  await act(async () => { root.render(createElement(QueryClientProvider, { client }, page)); });
  await settle();
  t.after(async () => {
    await act(async () => root.unmount());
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
    find, seek, sent, settle, document,
    value: (node: FakeNode) => String((propsOf(node) as Record<string, unknown>).value),
    type: (node: FakeNode, value: string) =>
      act(async () => {
        node.focus();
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
    progress: { user_id: "learner", total_lessons: 0, visited_lessons: 0, completed_lessons: 0, progress_percent: 0, modules: [], lessons: [], recent_notes: [], recent_quiz_attempts: [] },
    initialDashboard: DASHBOARD, initialPath: PATH, initialGapReport: GAP, pageRead: newRead(),
  }), (path) => (path.endsWith("/dashboard") ? DASHBOARD : path.endsWith("/path") ? PATH : GAP));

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
  submission_id: id, project_slug: "routing", project_title: "Routing brief", title: `Review ${id}`, author_handle: "handle-1", solution_summary: "",
  implementation_notes: "", rubric: [{ id: "clarity", label: "Clarity", description: "" }],
});
async function openStudio(t: TestContext, queue: Array<ReturnType<typeof review>> = []) {
  const state = { queue };
  const catalog = [brief("routing", "Routing brief"), brief("chemistry", "Chemistry brief")];
  const page = await open(
    t,
    createElement(ProjectsStudio, { initialCatalog: catalog, initialSubmissions: [], initialQueue: queue, pageRead: newRead() }),
    (path) => (path.endsWith("/catalog") ? catalog : path.endsWith("/review-queue") ? state.queue : []),
  );
  return {
    ...page, state,
    summary: page.find("Solution summary", "TEXTAREA"),
    notes: page.find("Implementation notes", "TEXTAREA"),
    title: page.find("Submission title", "INPUT"),
    submit: page.find("Submit assignment", "BUTTON"),
    choose: (title: string) => page.press(page.find(new RegExp(`^core${title}`), "BUTTON")),
  };
}

test("text typed while a project is submitted stays, and is not called submitted", async (t) => {
  const page = await openStudio(t);
  await page.type(page.title, "My routing");
  await page.type(page.summary, "The plan.");
  await page.press(page.submit);
  await page.type(page.notes, "A late constraint.");
  await page.answer(json({}));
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
  await page.answer(json({}));
  assert.match(page.text(), /Automatic feedback could not be loaded/);
  assert.equal(page.value(page.summary), text);
  assert.equal(page.value(page.title), "Chemistry brief submission");
  assert.deepEqual(page.said(), ['Your submission for "Routing brief" was sent.']);
  await page.press(page.submit);
  assert.deepEqual(page.sent.map(({ body }) => body.project_slug), ["routing", "chemistry"]);
  assert.equal(page.sent[1].body.title, "Chemistry brief submission");
});

for (const [name, answer, said] of [
  ["a refusal", () => json({ detail: "The title is too short." }, 422),
    'Your submission for "Routing brief" was refused, and its text is no longer in this form. The title is too short.'],
  ["an unknown outcome", () => json({}, 502), 'Your submission for "Routing brief" may not have arrived. Its text is no longer in this form.'],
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
    assert.deepEqual(page.said(), ["Add a baseline."], "the shown project's own refusal stays as the API says it");
  });
}

test("a review changed during its sending keeps the newer text in its card, which cannot be sent again", async (t) => {
  const page = await openStudio(t, [review(2), review(4)]);
  const card = page.find(/^Review 4/, "ARTICLE");
  const feedback = page.find("Peer review feedback", "TEXTAREA", card);
  await page.type(feedback, "Name the baseline.");
  await page.press(page.find("Submit review", "BUTTON", card));
  await page.type(feedback, "Name the baseline. And the metric.");
  page.state.queue = [review(2)];
  await page.answer(json({}));
  assert.deepEqual(page.said(), ["Your review was sent. The changes that you made since then were not sent."]);
  assert.ok(card.isConnected && page.document.activeElement === feedback, "the learner can go on in the same field");
  assert.equal(page.value(feedback), "Name the baseline. And the metric.");
  assert.match(card.textContent, /This review was sent without your latest changes\. You can review a submission only once\./);
  assert.equal(page.seek("Submit review", "BUTTON", card), undefined);
  assert.ok(page.seek(/^Review 2/, "ARTICLE"), "the rest of the queue is there");

  await page.press(page.find("Remove this text", "BUTTON", card));
  assert.ok(!card.isConnected);
  assert.ok(page.document.activeElement === page.find("Review queue", "H2"));
});

test("a card with newer text keeps its place, at the success and after the queue has dropped it", async (t) => {
  const page = await openStudio(t, [1, 2, 3, 4].map(review));
  const cards = () => [...page.text().matchAll(/Review (\d)/g)].map(([, id]) => Number(id));
  const sendAndType = async (id: number) => {
    const card = page.find(new RegExp(`^Review ${id}`), "ARTICLE");
    await page.press(page.find("Submit review", "BUTTON", card));
    await page.type(page.find("Peer review feedback", "TEXTAREA", card), "One more point.");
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
  assert.deepEqual(cards(), [1, 2, 3, 4], "the queue has dropped the third card");
  // The first card goes without newer text, and another submission arrives at the end.
  page.state.queue = [4, 5].map(review);
  await page.press(page.find("Submit review", "BUTTON", page.find(/^Review 1/, "ARTICLE")));
  await page.answer(json({}));
  assert.deepEqual(cards(), [2, 3, 4, 5]);
});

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
  assert.equal(page.seek(/^Review 4/, "ARTICLE"), undefined);
  assert.equal(page.value(field(2)), "Text for the other one.");
});
