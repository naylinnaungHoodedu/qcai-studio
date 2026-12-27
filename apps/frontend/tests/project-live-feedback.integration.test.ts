import assert from "node:assert/strict";
import { setImmediate as nextTurn } from "node:timers/promises";
import test from "node:test";
import type { TestContext } from "node:test";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";

import { ProjectsStudio } from "../src/components/projects-studio";

// The project studio checks a draft by itself, once the learner has stopped typing. These tests run the real component
// with its effects and mutations, on the installed React and react-query. No browser DOM library is installed, so the few
// DOM operations that React needs to build the page are below. The clock is node's mock, and the API is a list of
// requests that each test answers itself.

class FakeNode {
  parentNode: FakeNode | null = null;
  childNodes: FakeNode[] = [];
  attributes: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty() {} };
  namespaceURI = "http://www.w3.org/1999/xhtml";
  nodeValue: string | null = null;
  ownerDocument: unknown = null;
  constructor(readonly nodeType: number, readonly nodeName: string) {}
  get tagName() { return this.nodeName; }
  get firstChild(): FakeNode | null { return this.childNodes[0] ?? null; }
  get lastChild(): FakeNode | null { return this.childNodes.at(-1) ?? null; }
  get nextSibling(): FakeNode | null {
    return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] ?? null;
  }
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
  setAttribute(name: string, value: string) { this.attributes[name] = String(value); }
  removeAttribute(name: string) { delete this.attributes[name]; }
  addEventListener() {}
  removeEventListener() {}
  all(): FakeNode[] { return [this, ...this.childNodes.flatMap((child) => child.all())]; }
}

function fakeDocument() {
  const create = (type: number, name: string) => Object.assign(new FakeNode(type, name), { ownerDocument: document });
  const document: Record<string, unknown> = {
    nodeType: 9,
    nodeName: "#document",
    cookie: "",
    activeElement: null,
    addEventListener() {},
    removeEventListener() {},
    createElement: (name: string) => create(1, name.toUpperCase()),
    createElementNS: (_: string, name: string) => create(1, name),
    createTextNode: (text: string) => Object.assign(create(3, "#text"), { nodeValue: text }),
  };
  document.defaultView = globalThis;
  document.documentElement = create(1, "HTML");
  return { document, container: create(1, "DIV") };
}

const project = (slug: string, title: string) => ({
  slug, title, summary: "", difficulty: "core", estimated_hours: 4, deliverable: "", linked_lessons: [], rubric: [],
  submitted_count: 0, peer_reviews_received: 0,
});
const CATALOG = [project("routing", "Routing brief"), project("chemistry", "Chemistry brief")];
const answer = (summary: string) => ({
  summary, signal: "advance", confidence_label: "medium", recommended_actions: [], suggested_resources: [],
});
const DRAFT = "The classical baseline comes first. ".repeat(6).trim();
const FAILED = /Automatic feedback could not be loaded/;

type Sent = { content: string; context_type: string; project_slug: string; answer: (summary: string) => void; fail: () => void };

async function openStudio(t: TestContext) {
  const { document, container } = fakeDocument();
  const globals = {
    window: globalThis, self: globalThis, document, HTMLIFrameElement: class {}, IS_REACT_ACT_ENVIRONMENT: true,
    location: { href: "http://localhost/projects", origin: "http://localhost", protocol: "http:", pathname: "/projects" },
  };
  const earlier = Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)] as const);
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const sent: Sent[] = [];
  let submissions = 0;
  // A test can hold the answer to a submission back.
  const saving = { done: Promise.resolve() };
  t.mock.method(globalThis, "fetch", (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname;
    if (path.endsWith("/auth/me")) return Promise.resolve(Response.json({ user_id: "learner" }));
    if (path.endsWith("/projects/submissions")) {
      return saving.done.then(() => Response.json({
        id: (submissions += 1), project_slug: "", project_title: "", title: "Sent", solution_summary: "", implementation_notes: "", confidence_level: 3,
        status: "submitted", ai_recommendations: [], review_count: 0, created_at: "2026-12-01T12:00:00Z",
      }));
    }
    if (path.endsWith("/projects/catalog")) {
      return Promise.resolve(Response.json(CATALOG));
    }
    if (!path.endsWith("/insights/realtime-feedback")) {
      return Promise.resolve(Response.json([]));
    }
    return new Promise<Response>((resolve) => {
      sent.push({
        ...JSON.parse(String(options.body)),
        answer: (summary) => resolve(Response.json(answer(summary))),
        fail: () => resolve(Response.json({}, { status: 500 })),
      });
    });
  });

  // Lets the answers that have arrived reach the mutation, then moves the clock.
  const settle = async (milliseconds = 0) => {
    for (let turn = 0; turn < 5; turn += 1) {
      await nextTurn();
      t.mock.timers.tick(0);
    }
    t.mock.timers.tick(milliseconds);
    await nextTurn();
  };
  const wait = async (milliseconds = 0) => {
    for (let left = milliseconds; left >= 0; left -= 50) {
      await act(() => settle(Math.min(left, 50)));
    }
  };
  // Calls the handler that React holds for the element, as an event of the browser would.
  const fire = (find: (node: FakeNode) => boolean, handler: string, event: object = {}) => {
    const node = container.all().find(find);
    assert.ok(node, "the element is on the page");
    const key = Object.keys(node).find((name) => name.startsWith("__reactProps$"));
    assert.ok(key);
    (node as unknown as Record<string, Record<string, (event: object) => void>>)[key][handler](event);
  };

  const root = createRoot(container as unknown as Element);
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, gcTime: Infinity } } });
  await act(async () => {
    root.render(
      createElement(
        QueryClientProvider,
        { client },
        createElement(ProjectsStudio, {
          initialCatalog: CATALOG, pageRead: { id: crypto.randomUUID(), readAt: 0 },
        }),
      ),
    );
  });
  t.after(async () => {
    await act(async () => root.unmount());
    client.clear();
    for (const [name, descriptor] of earlier) {
      if (descriptor) {
        Object.defineProperty(globalThis, name, descriptor);
      } else {
        Reflect.deleteProperty(globalThis, name);
      }
    }
  });

  const choose = (title: string) =>
    fire((node) => node.nodeName === "BUTTON" && node.textContent.includes(title), "onClick");
  return {
    choose, saving, sent, settle, wait,
    type: (text: string, field = "Solution summary") =>
      act(async () => fire((node) => node.attributes["aria-label"] === field, "onChange", { target: { value: text } })),
    submit: () => act(async () => fire((node) => node.nodeName === "FORM", "onSubmit", { preventDefault() {} })),
    text: () => container.textContent,
    status: () => container.all().filter((node) => node.attributes.role === "status"),
  };
}

test("one unchanged draft is checked once, and a changed draft once more", async (t) => {
  const { sent, text, type, wait } = await openStudio(t);
  await type("x".repeat(179));
  await wait(2000);
  assert.equal(sent.length, 0, "a draft under 180 characters is not checked");

  await type(DRAFT);
  await wait(600);
  assert.equal(sent.length, 0, "the check waits for a pause of 650 ms");
  await wait(100);
  assert.equal(sent.length, 1);
  await wait(3000);
  assert.equal(sent.length, 1, "a slow answer does not start a second check");
  sent[0].answer("First answer.");
  await wait(5000);
  assert.match(text(), /First answer\./);
  assert.equal(sent.length, 1, "the answer does not start a second check");
  await type("A new title", "Submission title");
  await wait(2000);
  assert.equal(sent.length, 1, "the title is not a part of the draft");

  await type(`${DRAFT} More.`);
  assert.doesNotMatch(text(), /First answer\./);
  await wait(400);
  await type("A constraint.", "Implementation notes");
  await wait(600);
  assert.equal(sent.length, 1, "typing starts the pause again");
  await wait(2000);
  assert.equal(sent.length, 2);
  assert.equal(sent[1].content, `Routing brief\n${DRAFT} More.\nA constraint.`);
  sent[1].answer("Second answer.");
  await wait(5000);
  assert.match(text(), /Second answer\./);
  assert.equal(sent.length, 2);
});

test("a failed check is said once in a live region that was there before, and is not repeated by itself", async (t) => {
  const { sent, status, submit, text, type, wait } = await openStudio(t);
  const [region, ...more] = status();
  assert.ok(region && more.length === 0, "the page has its one live region from the start");
  assert.equal(region.textContent, "");

  await type(DRAFT);
  await wait(700);
  sent[0].fail();
  await wait(5000);
  assert.equal(sent.length, 1, "no automatic repeat after a failure");
  assert.equal(status()[0], region, "the text arrives in the region that was already on the page");
  assert.match(region.textContent, FAILED);

  await type(`${DRAFT} More.`);
  assert.equal(region.textContent, "", "a changed draft takes the text away");
  await wait(700);
  assert.equal(sent.length, 2);
  sent[1].answer("It works again.");
  await wait(1000);
  assert.match(text(), /It works again\./);
  assert.equal(region.textContent, "");

  await type(DRAFT);
  await wait(700);
  sent[2].fail();
  await wait(100);
  assert.match(region.textContent, FAILED);
  await submit();
  await wait(100);
  assert.equal(region.textContent, "", "the emptied form has no failed check");
});

test("a late answer or failure of an older draft never replaces the newer state", async (t) => {
  const { sent, text, type, wait } = await openStudio(t);
  await type(DRAFT);
  await wait(700);
  await type(`${DRAFT} More.`);
  sent[0].answer("Old answer.");
  await wait(300);
  assert.doesNotMatch(text(), /Old answer\./, "nor while the newer draft still waits for its check");
  await wait(400);
  await type(`${DRAFT} More and more.`);
  await wait(700);
  assert.equal(sent.length, 3);
  sent[2].answer("New answer.");
  await wait(100);
  sent[1].fail();
  await wait(1000);
  assert.match(text(), /New answer\./);
  assert.doesNotMatch(text(), FAILED);
});

test("an answer for another project is never shown, and the same draft is checked once for each project", async (t) => {
  const { choose, sent, settle, text, type, wait } = await openStudio(t);
  await type(DRAFT);
  await wait(700);
  // The answer arrives after the click and before React has drawn the other project.
  await act(async () => {
    choose("Chemistry brief");
    sent[0].answer("Routing answer.");
    await settle();
  });
  await wait(1000);
  assert.doesNotMatch(text(), /Routing answer\./);

  await type(DRAFT);
  await wait(3000);
  assert.deepEqual(sent.map((request) => request.project_slug), ["routing", "chemistry"]);
  sent[1].answer("Chemistry answer.");
  await wait(3000);
  assert.match(text(), /Chemistry answer\./);
  assert.equal(sent.length, 2);
});

test("a submitted draft keeps the feedback that it had, and an answer that comes later is not shown", async (t) => {
  const { sent, submit, text, type, wait } = await openStudio(t);
  await type(DRAFT);
  await wait(700);
  sent[0].answer("Shown answer.");
  await wait(100);
  await submit();
  await wait(2000);
  assert.match(text(), /Shown answer\./);
  assert.equal(sent.length, 1);

  await type(DRAFT);
  await wait(700);
  await submit();
  await wait(100);
  sent[1].answer("Late answer.");
  await wait(2000);
  assert.doesNotMatch(text(), /Late answer\./);
  assert.equal(sent.length, 2);
});

test("a draft of 180 characters is checked, and its late failure is not said for a newer draft", async (t) => {
  const { sent, text, type, wait } = await openStudio(t);
  await type("x".repeat(180));
  await wait(700);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].context_type, "project_submission");
  await type(`${DRAFT} More.`);
  sent[0].fail();
  await wait(300);
  assert.equal(sent.length, 1, "the newer draft still waits for its check");
  assert.doesNotMatch(text(), FAILED);
});

test("changed notes or another project take the shown feedback or failure away", async (t) => {
  const { choose, sent, text, type, wait } = await openStudio(t);
  const changes = [
    () => type("A constraint.", "Implementation notes"),
    () => act(async () => choose("Chemistry brief")),
  ];
  for (const change of changes) {
    for (const outcome of ["answer", "fail"] as const) {
      await act(async () => choose("Routing brief"));
      // A form keeps its text, so the notes of the turn before go here.
      await type("", "Implementation notes");
      await type(DRAFT);
      await wait(700);
      sent.at(-1)?.[outcome]("Shown answer.");
      await wait(100);
      const shown = outcome === "answer" ? /Shown answer\./ : FAILED;
      assert.match(text(), shown);
      await change();
      assert.doesNotMatch(text(), shown);
    }
  }
  assert.equal(sent.length, 4);
});

test("coaching goes when a submission takes a part of the checked draft away", async (t) => {
  const { saving, sent, submit, text, type, wait } = await openStudio(t);
  let save: () => void = () => undefined;
  saving.done = new Promise((resolve) => (save = resolve));
  await type("The first plan.");
  await type("The notes that go now.", "Implementation notes");
  await submit();
  await type("x".repeat(169));
  await wait(700);
  assert.equal(sent.length, 1);
  sent[0].answer("Coaching with the notes.");
  await wait(100);
  assert.match(text(), /Coaching with the notes\./);
  save();
  await wait(2000);
  assert.match(text(), /The entries that you changed since then are not submitted yet/);
  assert.equal(sent.length, 1, "the rest is too short for a check");
  assert.doesNotMatch(text(), /Coaching with the notes\./);
});
