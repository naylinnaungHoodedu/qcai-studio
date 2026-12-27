import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { setImmediate as nextTurn } from "node:timers/promises";
import test from "node:test";
import type { TestContext } from "node:test";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import type { ReactElement } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";

import { AssistantCitationList } from "../src/components/citation-lists";
import { QAPanel } from "../src/components/qa-panel";
import { TeachingAssistantChat } from "../src/components/teaching-assistant-chat";
import { beginSubmission, submissionOwner, TUTOR_SESSION_CHANGED, TUTOR_SUBMISSION_STORAGE_KEY } from "../src/lib/tutor-submission";
import { newDocument, siteModule } from "./new-document";

// Sources of a saved answer: a reopened tutor conversation, a retried tutor answer and the Q&A history show what the
// API stored, under the API's numbers. The real components run on the installed React. No browser DOM library is
// installed, so the few DOM operations that React needs are below, and the API is a table of answers.

const UNVERIFIED = "Unverified historical reference";
const LIST = "Sources for this answer";

const escaped = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/'/g, "&#x27;");

class FakeNode {
  parentNode: FakeNode | null = null;
  childNodes: FakeNode[] = [];
  attributes: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty() {} };
  namespaceURI = "http://www.w3.org/1999/xhtml";
  nodeValue: string | null = null;
  ownerDocument: unknown = null;
  // Told about each insertion before it happens.
  onInsert: ((parent: FakeNode, child: FakeNode) => void) | null = null;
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
  get html(): string {
    if (this.nodeType === 3) return escaped(this.nodeValue ?? "");
    const name = this.nodeName.toLowerCase();
    const attributes = Object.entries(this.attributes).map(([key, value]) => ` ${key}="${escaped(value)}"`).join("");
    return `<${name}${attributes}>${this.childNodes.map((child) => child.html).join("")}</${name}>`;
  }
  insertBefore(child: FakeNode, before: FakeNode | null) {
    this.onInsert?.(this, child);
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
  getAttribute(name: string) { return this.attributes[name] ?? null; }
  removeAttribute(name: string) { delete this.attributes[name]; }
  addEventListener() {}
  removeEventListener() {}
  scrollTo() {}
  focus() {}
  all(): FakeNode[] { return [this, ...this.childNodes.flatMap((child) => child.all())]; }
}

type Answers = (path: string, options: RequestInit) => unknown;

function tabStorage() {
  const saved = new Map<string, string>();
  return {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => void saved.set(key, value),
    removeItem: (key: string) => void saved.delete(key),
  };
}

// Mounts one component on the page above. An Error in the table of answers is a failed request, a promise a slow one.
async function mount(t: TestContext, element: ReactElement, answers: Answers, sessionStorage = tabStorage()) {
  const errors = t.mock.method(console, "error", () => {});
  // What a screen reader can hear of the log. It sees the page once per frame, after the frame's callbacks: a message
  // that is new there is read out when the log is polite at that moment. A log that has just opened is not read.
  const heard: string[] = [];
  const insertedWhilePolite: string[] = [];
  let seen: { log?: FakeNode; items: FakeNode[] } = { items: [] };
  const look = () => {
    const log = container.all().find((node) => node.attributes.role === "log");
    const items = log?.childNodes ?? [];
    if (log && log === seen.log && log.attributes["aria-live"] === "polite") {
      heard.push(...items.filter((item) => !seen.items.includes(item)).map((item) => item.childNodes.find((part) => part.attributes.class !== "assistant-ai-label")?.textContent ?? ""));
    }
    seen = { log, items: [...items] };
  };
  const frames = { held: false, due: [] as Array<() => void> };
  const frame = async () => {
    if (frames.held) return;
    for (const run of frames.due.splice(0)) run();
    // What the callbacks resolve still belongs to this frame.
    for (let step = 0; step < 20; step += 1) await null;
    look();
  };
  const onInsert = (parent: FakeNode, child: FakeNode) => {
    if (parent.attributes.role === "log" && parent.attributes["aria-live"] === "polite") insertedWhilePolite.push(child.textContent);
  };
  const create = (type: number, name: string) => Object.assign(new FakeNode(type, name), { ownerDocument: document, onInsert });
  const listeners: Array<[string, () => void]> = [];
  const window: Record<string, unknown> = {
    addEventListener: (name: string, run: () => void) => void listeners.push([name, run]),
    removeEventListener: (name: string, run: () => void) => void listeners.splice(listeners.findIndex((item) => item[0] === name && item[1] === run), 1),
    dispatchEvent: (event: Event) => listeners.filter((item) => item[0] === event.type).forEach((item) => item[1]()),
    HTMLIFrameElement: class {}, sessionStorage,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  };
  const document: Record<string, unknown> = {
    nodeType: 9, nodeName: "#document", cookie: "", activeElement: null, defaultView: window,
    addEventListener() {}, removeEventListener() {},
    createElement: (name: string) => create(1, name.toUpperCase()),
    createElementNS: (_: string, name: string) => create(1, name),
    createTextNode: (text: string) => Object.assign(create(3, "#text"), { nodeValue: text }),
  };
  window.document = document;
  document.documentElement = create(1, "HTML");
  const container = create(1, "DIV");
  const globals = {
    window, document, IS_REACT_ACT_ENVIRONMENT: true, cancelAnimationFrame() {},
    requestAnimationFrame: (run: () => void) => {
      if (frames.due.push(run) === 1) setImmediate(frame);
      return 1;
    },
  };
  const earlier = Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)] as const);
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  // At once, so that every wait below ends in a known number of turns.
  t.mock.method(crypto.subtle, "digest", async (_: string, data: Uint8Array) => new Uint8Array(createHash("sha256").update(data).digest()).buffer);
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    const body = await answers(new URL(url, "http://localhost").pathname.replace(/^\/api\/backend/, ""), options);
    return body instanceof Error ? Response.json({ detail: body.message }, { status: 503 }) : Response.json(body ?? {});
  });

  const root = createRoot(container as unknown as Element);
  const settle = async () => {
    await act(async () => {
      for (let turn = 0; turn < 24; turn += 1) await nextTurn();
    });
    if (!frames.held) look();
  };
  await act(async () => root.render(element));
  await settle();
  t.after(async () => {
    await act(async () => root.unmount());
    assert.deepEqual(errors.mock.calls.map((call) => String(call.arguments[0])), [], "React reports no error");
    for (const [name, descriptor] of earlier) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
  });

  const all = (match: (node: FakeNode) => boolean) => container.all().filter((node) => node.nodeType === 1 && match(node));
  // Calls the handler that React holds for the element, as an event of the browser would: nothing waits for its promise.
  const fire = async (match: (node: FakeNode) => boolean, handler: string, event: object = {}) => {
    const [node] = all(match);
    assert.ok(node, "the element is on the page");
    const key = Object.keys(node).find((name) => name.startsWith("__reactProps$"));
    assert.ok(key);
    await act(async () => {
      (node as unknown as Record<string, Record<string, (event: object) => void>>)[key][handler](event);
    });
    await settle();
  };
  return {
    all, fire, settle, heard, insertedWhilePolite, text: () => container.textContent,
    dispatch: (name: string) => act(async () => listeners.filter((item) => item[0] === name).forEach((item) => item[1]())),
    unmount: () => act(async () => root.render(null)),
    holdFrames: () => { frames.held = true; },
    releaseFrames: () => {
      frames.held = false;
      if (frames.due.length) setImmediate(frame);
      return settle();
    },
  };
}

const citation = (section: string, extra: object = {}) => ({
  chunk_id: `chunk-${section}`, span_id: null, source_title: "Example", source_kind: "lesson", section_title: section,
  excerpt: `Excerpt of ${section}.`, timestamp_label: null, source_filename: null, provisional: true, ...extra,
});
const shown = (number: number, section: string) => ({ number, state: "shown", citation: citation(section) });
const unresolved = (number: number, section: string) => ({
  number, state: "unresolved",
  citation: citation(section, { source_title: "Earlier edition", resolution: "legacy_unresolved", label: "unverified historical reference" }),
});
const withheld = (number: number) => ({ number, state: "withheld" });

type Reply = { sources?: unknown; withdrawn?: boolean };
const AT = "2026-12-01T10:00:00Z";
const message = (id: string, role: "user" | "assistant", content: string, extra: object = {}) => ({ id, role, content, created_at: AT, ...extra });
const threadOf = (...messages: object[]) => ({ id: "thread-1", title: "Qubits", created_at: AT, updated_at: AT, messages });

// The chat, opened: it loads the learner's latest conversation, one question and one stored answer.
async function openSaved(t: TestContext, reply: Reply) {
  const thread = threadOf(message("m-1", "user", "What is a qubit?"), message("m-2", "assistant", "Two states [1].", reply));
  const chat = await mount(t, createElement(TeachingAssistantChat), (path) =>
    path === "/assistant/threads" ? [thread] : path === "/assistant/threads/thread-1" ? thread : {});
  await chat.fire((node) => node.attributes["aria-label"] === "Open teaching assistant", "onClick");
  assert.match(chat.text(), /What is a qubit\?/, "the conversation is shown");
  return chat;
}

// The Q&A panel of a lesson with its recent questions open: one stored answer.
async function openHistory(t: TestContext, reply: Reply) {
  const item = { id: 7, lesson_slug: "l", question: "What is a qubit?", answer: "Two states [1].", citations: [citation("Old field")], created_at: AT, ...reply };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  t.after(() => client.clear());
  const panel = await mount(t, createElement(QueryClientProvider, { client }, createElement(QAPanel, { lessonSlug: "l", seedQuestions: [] })), () => [item]);
  await panel.fire((node) => node.textContent === "Show recent questions", "onClick");
  assert.match(panel.text(), /What is a qubit\?/, "the history is shown");
  return panel;
}

type Page = Awaited<ReturnType<typeof mount>>;
const lists = (page: Page) => page.all((node) => node.attributes["aria-label"] === LIST);
const rows = (page: Page) => lists(page).flatMap((list) => list.childNodes.map((row) => {
  assert.equal(row.nodeName, "LI", "a list holds list items");
  return row.childNodes.map((part) => part.textContent);
}));

const PLACES = [["the chat", openSaved], ["the Q&A history", openHistory]] as const;

for (const [place, open] of PLACES) {
  // The Q&A card also has the excerpt.
  const card = (title: string, source: string, section: string, ...state: string[]) =>
    [title, source, ...state, ...(open === openHistory ? [`Excerpt of ${section}.`] : [])];
  const line = "Example | Provisional citation";

  test(`${place} shows a saved answer's sources under the API's own numbers, holes and repeats included`, async (t) => {
    const page = await open(t, { sources: [shown(1, "A"), shown(3, "B"), shown(3, "A"), shown(7, "C")] });
    assert.equal(lists(page).length, 1);
    assert.deepEqual(rows(page), [card("[1] A", line, "A"), card("[3] B", line, "B"), card("[3] A", line, "A"), card("[7] C", line, "C")]);
  });

  test(`${place} labels an unverified source and gives it no link or control`, async (t) => {
    const page = await open(t, { sources: [shown(1, "A"), unresolved(2, "B")] });
    assert.deepEqual(rows(page), [card("[1] A", line, "A"), card("[2] B", "Earlier edition | Provisional citation", "B", UNVERIFIED)]);
    const [list] = lists(page);
    assert.deepEqual(list.all().filter((node) => ["A", "BUTTON"].includes(node.nodeName) || "tabindex" in node.attributes), []);
  });

  test(`${place} shows a source's time and marks only a provisional one as provisional`, async (t) => {
    const source = { number: 1, state: "shown", citation: citation("A", { provisional: false, timestamp_label: "02:10" }) };
    assert.deepEqual(rows(await open(t, { sources: [source] })), [card("[1] A", "Example | 02:10", "A")]);
  });

  test(`${place} names a withheld source by its number only, neighbours on one line`, async (t) => {
    const leaky = { ...withheld(2), title: "Secret title", citation: citation("Secret section", { source_title: "Secret title" }) };
    const page = await open(t, { sources: [shown(1, "A"), leaky, shown(3, "B"), withheld(4), withheld(5), withheld(6)] });
    assert.deepEqual(rows(page), [
      card("[1] A", line, "A"),
      ["Source 2 is no longer available."],
      card("[3] B", line, "B"),
      ["Sources 4, 5 and 6 are no longer available."],
    ]);
    assert.doesNotMatch(page.text(), /Secret/);
  });

  test(`${place} still lists the numbers when every source is withheld`, async (t) => {
    const page = await open(t, { sources: [withheld(1), withheld(2)] });
    assert.deepEqual(rows(page), [["Sources 1 and 2 are no longer available."]]);
  });

  test(`${place} treats an unknown state or a broken entry as withheld and stays readable`, async (t) => {
    const page = await open(t, {
      sources: [
        { ...shown(1, "New state"), state: "archived" }, { number: 2, state: "shown" }, { ...shown(3, "No text"), citation: citation("x", { section_title: null }) },
        shown(4, "D"), { ...shown(4, "Bad number"), number: "5" }, shown(6, "F"), null, "text", shown(9, "G"), shown(0, "Zero"),
      ],
    });
    assert.deepEqual(rows(page), [
      ["Sources 1, 2 and 3 are no longer available."],
      card("[4] D", line, "D"),
      ["A source is no longer available."],
      card("[6] F", line, "F"),
      ["Some sources are no longer available."],
      card("[9] G", line, "G"),
      ["A source is no longer available."],
    ]);
    assert.doesNotMatch(page.text(), /New state|Bad number|No text|Zero|\[0\]|Source 0|undefined|null|object/);
  });

  test(`${place} is unchanged by an API without the field, and by a field that is no list`, async (t) => {
    for (const reply of [{}, { sources: null }, { sources: [] }, { sources: { number: 1 } }, { sources: "text" }]) {
      await t.test(JSON.stringify(reply), async (inner) => {
        const page = await open(inner, reply);
        assert.equal(lists(page).length, 0);
        assert.doesNotMatch(page.text(), /source for|sources for|no source|no longer available/i);
        assert.doesNotMatch(page.text(), /Old field/);
      });
    }
  });

  test(`${place} shows no sources under a withdrawn reply`, async (t) => {
    const page = await open(t, { withdrawn: true, sources: [shown(1, "A"), withheld(2)] });
    assert.equal(lists(page).length, 0);
    assert.doesNotMatch(page.text(), /Example|no longer available/);
  });
}

test("a learner's own message never carries sources", async (t) => {
  const thread = threadOf(message("m-1", "user", "What is a qubit?", { sources: [shown(1, "A")] }));
  const chat = await mount(t, createElement(TeachingAssistantChat), (path) => (path === "/assistant/threads" ? [thread] : thread));
  await chat.fire((node) => node.attributes["aria-label"] === "Open teaching assistant", "onClick");
  assert.match(chat.text(), /What is a qubit\?/);
  assert.equal(lists(chat).length, 0);
});

const log = (chat: Page) => chat.all((node) => node.attributes.role === "log")[0];

test("a retried answer keeps the live answer's cards, and what is on screen is not built again", async (t) => {
  const live = [citation("A"), citation("B")];
  const liveMarkup = renderToStaticMarkup(createElement(AssistantCitationList, { citations: live, keyPrefix: "live" }));
  const answer = (text: string) => ({
    answer: text, citations: live, retrieval_mode: "lexical", provider: "anthropic", model: "m", grounded: true, thread_id: "thread-1", decision: "answer",
  });
  const stored = { generated_by: "anthropic", sources: [shown(1, "A"), shown(2, "B")] };
  let sends = 0;
  const chat = await mount(t, createElement(TeachingAssistantChat), (path) => {
    if (path === "/assistant/threads") return [];
    if (path === "/health") return { tutor_submission_keys: "uuidv7" };
    if (path === "/auth/me") return { user_id: "u-1", auth_provider: "guest" };
    if (path === "/assistant/chat") return [answer("First [1] [2]."), new Error("Try again."), answer("Second [1] [2].")][sends++];
    if (path === "/assistant/threads/thread-1") {
      return threadOf(
        message("m-1", "user", "One?"), message("m-2", "assistant", "First [1] [2].", stored),
        message("m-3", "user", "Two?"), message("m-4", "assistant", "Second [1] [2].", stored),
      );
    }
    return {};
  });
  await chat.fire((node) => node.attributes["aria-label"] === "Open teaching assistant", "onClick");
  assert.equal(log(chat).attributes["aria-live"], "off", "an old conversation is not read out when it loads");
  const send = async (text: string) => {
    await chat.fire((node) => node.nodeName === "TEXTAREA", "onChange", { target: { value: text } });
    await chat.fire((node) => node.nodeName === "FORM", "onSubmit", { preventDefault() {} });
  };
  await send("One?");
  assert.equal(log(chat).attributes["aria-live"], "polite", "a new answer is read out");
  assert.deepEqual(lists(chat).map((list) => list.html), [liveMarkup]);
  const [first] = lists(chat);
  await send("Two?");
  assert.match(chat.text(), /Try again\./);
  await send("Two?");
  assert.equal(sends, 3);
  assert.deepEqual(lists(chat).map((list) => list.html), [liveMarkup, liveMarkup], "the stored cards equal the live ones");
  assert.ok(lists(chat)[0] === first, "the first answer was left alone, so it is not read out again");
  assert.equal(chat.all((node) => node.nodeName === "ARTICLE").length, 4);
});

// A conversation with one earlier question and answer, a second question whose reply was lost, and the retry's answer.
const OLD = ["Old question?", "Old answer [1]."];
const NEW = ["Two?", "Second [1]."];
const ALL = [...OLD, ...NEW];
const stored = { generated_by: "anthropic", sources: [shown(1, "A")] };
const conversation = (...contents: string[]) => threadOf(...contents.map((content, index) =>
  index % 2 ? message(`m-${index}`, "assistant", content, stored) : message(`m-${index}`, "user", content)));
const replyOf = (text: string) => ({
  answer: text, citations: [citation("A")], retrieval_mode: "lexical", provider: "anthropic", model: "m", grounded: true, thread_id: "thread-1", decision: "answer",
});
const slow = () => {
  let release: (value: unknown) => void = () => {};
  const answer = new Promise((resolve) => { release = resolve; });
  return { answer, release };
};
const openChat = (chat: Page) => chat.fire((node) => node.attributes["aria-label"] === "Open teaching assistant", "onClick");
const closeChat = (chat: Page) => chat.fire((node) => node.attributes["aria-label"] === "Close teaching assistant", "onClick");
const submit = (chat: Page) => chat.fire((node) => node.nodeName === "FORM", "onSubmit", { preventDefault() {} });
const ask = async (chat: Page, text: string) => {
  await chat.fire((node) => node.nodeName === "TEXTAREA", "onChange", { target: { value: text } });
  await submit(chat);
};
const live = (chat: Page) => log(chat).attributes["aria-live"];
const bubbles = (chat: Page) => chat.all((node) => node.nodeName === "ARTICLE").map((node) => {
  const [text] = node.childNodes.filter((part) => part.attributes.class !== "assistant-ai-label");
  return `${node.attributes.class.replace(/assistant-bubble(--)?/g, "").trim()}: ${text.textContent}`;
});
const asBubbles = (contents: string[]) => contents.map((content, index) => `${index % 2 ? "assistant" : "user"}: ${content}`);
const spoken = (chat: Page, texts: string[]) => chat.heard.filter((text) => texts.includes(text));
const politeInserts = (chat: Page, texts: string[]) => chat.insertedWhilePolite.filter((text) => texts.some((part) => text.includes(part)));

// The tab was reloaded after a lost reply: the question waits in the tab's storage, and the chat opens again and sends
// it before the list of conversations has arrived.
async function retryAfterReload(t: TestContext, answers: Answers = () => undefined) {
  const storage = tabStorage();
  beginSubmission(storage, await submissionOwner({ user_id: "u-1", auth_provider: "guest" }), { message: NEW[0], thread_id: "thread-1" });
  const threads = slow();
  const chat = await mount(t, createElement(TeachingAssistantChat), (path, options) => answers(path, options) ?? ({
    "/assistant/threads": threads.answer, "/health": { tutor_submission_keys: "uuidv7" }, "/auth/me": { user_id: "u-1", auth_provider: "guest" },
    "/assistant/chat": replyOf(NEW[1]), "/assistant/threads/thread-1": conversation(...ALL),
  } as Record<string, unknown>)[path] ?? {}, storage);
  await openChat(chat);
  return { chat, threads };
}

test("an old conversation that arrives after a failed question is not read out, and the next answer is", async (t) => {
  const threads = slow();
  let sends = 0;
  const chat = await mount(t, createElement(TeachingAssistantChat), (path) => {
    if (path === "/assistant/threads") return threads.answer;
    if (path === "/assistant/threads/thread-1") return conversation(...OLD);
    return path === "/assistant/chat" ? [new Error("Try again."), replyOf(NEW[1])][sends++] : {};
  });
  await openChat(chat);
  await ask(chat, NEW[0]);
  assert.match(chat.text(), /Try again\./);
  threads.release([conversation(...OLD)]);
  await chat.settle();
  assert.deepEqual(bubbles(chat), asBubbles(OLD));
  assert.equal(live(chat), "off");
  await ask(chat, NEW[0]);
  assert.deepEqual(bubbles(chat), asBubbles(ALL));
  assert.deepEqual(spoken(chat, OLD), []);
  assert.deepEqual(politeInserts(chat, OLD), []);
  assert.deepEqual(spoken(chat, [NEW[1]]), [NEW[1]], "the new answer is read out once");
});

test("a retry that brings an old conversation with it reads out the new answer once and nothing old", async (t) => {
  const { chat, threads } = await retryAfterReload(t);
  await submit(chat);
  assert.deepEqual(bubbles(chat), asBubbles(ALL));
  assert.deepEqual(spoken(chat, OLD), []);
  assert.deepEqual(politeInserts(chat, OLD), []);
  assert.deepEqual(spoken(chat, [NEW[1]]), [NEW[1]]);
  assert.equal(politeInserts(chat, [NEW[1]]).length, 1, "the log is polite before the answer comes in");
  threads.release([conversation(...ALL)]);
  await chat.settle();
  assert.deepEqual(bubbles(chat), asBubbles(ALL));
  assert.deepEqual(spoken(chat, ALL), [NEW[1]], "the late list of conversations changes nothing");
});

test("a retried answer is read out even when another tab has added a later message", async (t) => {
  const later = ["Three?", "Third [1]."];
  const { chat } = await retryAfterReload(t, (path) => (path === "/assistant/threads/thread-1" ? conversation(...ALL, ...later) : undefined));
  await submit(chat);
  assert.deepEqual(bubbles(chat), asBubbles([...ALL, ...later]));
  assert.deepEqual(spoken(chat, OLD), []);
  assert.deepEqual(spoken(chat, [NEW[1]]), [NEW[1]]);
  assert.deepEqual(spoken(chat, later), later);
});

test("a retried answer is shown and read out when its conversation cannot be read", async (t) => {
  const { chat } = await retryAfterReload(t, (path) => (path === "/assistant/threads/thread-1" ? new Error("no") : undefined));
  await submit(chat);
  assert.deepEqual(bubbles(chat).slice(-2), asBubbles(NEW));
  assert.deepEqual(spoken(chat, [NEW[1]]), [NEW[1]]);
});

test("a retried answer is shown and read out when its conversation comes back without messages", async (t) => {
  const { chat } = await retryAfterReload(t, (path) => (path === "/assistant/threads/thread-1" ? conversation() : undefined));
  await submit(chat);
  assert.deepEqual(bubbles(chat).slice(-2), asBubbles(NEW));
  assert.deepEqual(spoken(chat, [NEW[1]]), [NEW[1]]);
});

test("a retried answer is shown and read out when its stored conversation does not hold it yet", async (t) => {
  for (const [name, stored, expected] of [
    ["the question is the last message", [...OLD, NEW[0]], asBubbles(ALL)],
    ["neither the question nor the answer is there", OLD, asBubbles(NEW)],
  ] as const) {
    await t.test(name, async (inner) => {
      const { chat } = await retryAfterReload(inner, (path) => (path === "/assistant/threads/thread-1" ? conversation(...stored) : undefined));
      await submit(chat);
      assert.deepEqual(bubbles(chat).slice(-expected.length), expected);
      assert.deepEqual(spoken(chat, [...OLD, NEW[1]]), [NEW[1]]);
    });
  }
});

test("a retried answer keeps its question when only an earlier turn has the same question or the same answer", async (t) => {
  for (const [name, stored] of [
    ["the same question", [NEW[0], "Another answer [1].", ...OLD]],
    ["the same answer", ["Another question?", NEW[1], ...OLD]],
  ] as const) {
    await t.test(name, async (inner) => {
      const { chat, threads } = await retryAfterReload(inner, (path) => (path === "/assistant/threads/thread-1" ? conversation(...stored) : undefined));
      threads.release([conversation(...stored)]);
      await chat.settle();
      await submit(chat);
      assert.deepEqual(bubbles(chat), asBubbles([...stored, ...NEW]));
      assert.deepEqual(chat.heard, NEW, "nothing old is read out");
    });
  }
});

test("a chat that is closed, removed or signed out before a retried answer is shown causes no error", async (t) => {
  await t.test("closed", async (inner) => {
    const { chat } = await retryAfterReload(inner);
    chat.holdFrames();
    await submit(chat);
    assert.doesNotMatch(chat.text(), /Second/, "the answer waits until the old messages are on screen");
    await closeChat(chat);
    await chat.releaseFrames();
    await openChat(chat);
    assert.deepEqual(bubbles(chat), asBubbles(ALL));
    assert.equal(live(chat), "off");
  });
  await t.test("removed", async (inner) => {
    const { chat } = await retryAfterReload(inner);
    chat.holdFrames();
    await submit(chat);
    await chat.unmount();
    await chat.releaseFrames();
    assert.equal(chat.text(), "");
  });
  await t.test("signed out", async (inner) => {
    const { chat } = await retryAfterReload(inner);
    chat.holdFrames();
    await submit(chat);
    await chat.dispatch(TUTOR_SESSION_CHANGED);
    await chat.releaseFrames();
    assert.equal(bubbles(chat).length, 1);
    assert.match(chat.text(), /Welcome to QC\+AI Studio/);
    assert.equal(live(chat), "off");
  });
});

test("a session change while a retry reads the conversation leaves only the welcome message", async (t) => {
  const thread = slow();
  const { chat } = await retryAfterReload(t, (path) => (path === "/assistant/threads/thread-1" ? thread.answer : undefined));
  await submit(chat);
  assert.equal(live(chat), "polite");
  await chat.dispatch(TUTOR_SESSION_CHANGED);
  thread.release(conversation(...ALL));
  await chat.settle();
  assert.equal(bubbles(chat).length, 1);
  assert.match(chat.text(), /Welcome to QC\+AI Studio/);
  assert.equal(live(chat), "off");
});

test("a conversation that arrives after a session change is not shown", async (t) => {
  const thread = slow();
  const chat = await mount(t, createElement(TeachingAssistantChat), (path) =>
    path === "/assistant/threads" ? [conversation(...OLD)] : path === "/assistant/threads/thread-1" ? thread.answer : {});
  await openChat(chat);
  await chat.dispatch(TUTOR_SESSION_CHANGED);
  thread.release(conversation(...OLD));
  await chat.settle();
  assert.doesNotMatch(chat.text(), /Old/);
  assert.equal(bubbles(chat).length, 1);
});

test("a tutor question whose owner is worked out only after a session change leaves nothing in the tab or the chat", async (t) => {
  for (const step of ["sending", "opening"]) {
    await t.test(step, async (inner) => {
      // A document of its own, because it ends here.
      newDocument();
      const { TeachingAssistantChat } = siteModule<typeof import("../src/components/teaching-assistant-chat")>("components/teaching-assistant-chat");
      const { endIfChanged } = siteModule<typeof import("../src/lib/session-change")>("lib/session-change");
      const storage = tabStorage();
      let sent = 0;
      const chat = await mount(inner, createElement(TeachingAssistantChat), (path) => {
        if (path === "/assistant/chat") sent += 1;
        return ({ "/assistant/threads": [], "/health": { tutor_submission_keys: "uuidv7" }, "/auth/me": { user_id: "u-1", auth_provider: "guest" } } as Record<string, unknown>)[path] ?? {};
      }, storage);
      const own = await submissionOwner({ user_id: "u-1", auth_provider: "guest" });
      const digest = slow();
      inner.mock.method(crypto.subtle, "digest", () => digest.answer);
      if (step === "opening") beginSubmission(storage, own, { message: "Question of anna" });
      await openChat(chat);
      if (step === "sending") await ask(chat, "Question of anna");
      Object.assign(window, { location: { pathname: "/lessons/l1" } });
      await act(async () => { document.cookie = "qcai_auth_csrf=ben"; endIfChanged(); });
      // The next learner of the tab has a question of their own by now.
      storage.setItem(TUTOR_SUBMISSION_STORAGE_KEY, "of ben");
      digest.release(Uint8Array.from(own.match(/../g) ?? [], (byte) => Number.parseInt(byte, 16)).buffer);
      await chat.settle();
      assert.equal(storage.getItem(TUTOR_SUBMISSION_STORAGE_KEY), "of ben");
      assert.equal(sent, 0);
      assert.equal(bubbles(chat).length, 1);
      assert.doesNotMatch(chat.text(), /anna|session changed/);
      const [composer] = chat.all((node) => node.nodeName === "TEXTAREA");
      assert.equal((composer as unknown as Record<string, { value: string }>)[Object.keys(composer).find((name) => name.startsWith("__reactProps$")) ?? ""].value, "");
    });
  }
});

test("a chat that is opened again after an answer does not read the conversation out", async (t) => {
  const chat = await mount(t, createElement(TeachingAssistantChat), (path) =>
    path === "/assistant/threads" ? [] : path === "/assistant/chat" ? replyOf(NEW[1]) : {});
  await openChat(chat);
  await ask(chat, NEW[0]);
  assert.equal(live(chat), "polite");
  await closeChat(chat);
  await openChat(chat);
  assert.equal(live(chat), "off");
});

test("a chat that is closed and opened again while a question is on its way reads the answer out", async (t) => {
  const reply = slow();
  const chat = await mount(t, createElement(TeachingAssistantChat), (path) =>
    path === "/assistant/threads" ? [] : path === "/assistant/chat" ? reply.answer : {});
  await openChat(chat);
  await ask(chat, NEW[0]);
  await closeChat(chat);
  await openChat(chat);
  reply.release(replyOf(NEW[1]));
  await chat.settle();
  assert.deepEqual(spoken(chat, [NEW[1]]), [NEW[1]]);
});

test("a retry shows each stored message once and in order when messages have the same words", async (t) => {
  // "Echo" is a question and an answer, "Try again." an old answer and the error on screen.
  const all = ["Why?", "Echo", "How?", "Try again.", "Echo", "First.", "Echo", "Echo"];
  let sends = 0;
  const { chat } = await retryAfterReload(t, (path) => {
    if (path === "/assistant/chat") return [new Error("Try again."), replyOf("Echo")][sends++];
    return path === "/assistant/threads/thread-1" ? conversation(...all) : undefined;
  });
  await chat.fire((node) => node.nodeName === "TEXTAREA", "onChange", { target: { value: "Echo" } });
  await submit(chat);
  assert.match(chat.text(), /Try again\./);
  const before = chat.heard.length;
  await submit(chat);
  assert.equal(sends, 2);
  assert.deepEqual(chat.heard.slice(before).filter((text) => all.includes(text)), ["Echo"], "only the last answer is read out");
  assert.deepEqual(bubbles(chat), asBubbles(all));
  assert.equal(lists(chat).length, 4, "each stored answer has its sources");
});

test("the live Q&A answer numbers its cards by position, as its text and the history do", async (t) => {
  const repeated = [citation("A"), citation("B"), citation("A")];
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  t.after(() => client.clear());
  const panel = await mount(t, createElement(QueryClientProvider, { client }, createElement(QAPanel, { lessonSlug: "l", seedQuestions: ["Why?"] })), (path) =>
    path === "/qa/ask" ? { answer: "[1] [2] [3]", citations: repeated, retrieval_mode: "lexical", decision: "answer", grounded: false } : []);
  await panel.fire((node) => node.nodeName === "FORM", "onSubmit", { preventDefault() {} });
  assert.deepEqual(rows(panel).map((row) => row[0]), ["[1] A", "[2] B", "[3] A"]);
});

test("a long title or address wraps inside the source lists and the live answer, and a note under saved sources has a gap", () => {
  const css = readFileSync(new URL("../src/app/globals.css", import.meta.url), "utf8").replace(/\r\n/g, "\n");
  assert.match(css, /\n\.citation-list,\n\.qa-response \{\n {2}overflow-wrap: anywhere;\n\}/);
  assert.match(css, /\.citation-card > \.citation-list \+ \.assistant-evidence-panel \{\n {2}margin-top: 12px;\n\}/);
});

test("the chat header says what the answers come from and claims no availability", async (t) => {
  const chat = await openSaved(t, {});
  const [status] = chat.all((node) => node.attributes.class === "assistant-status-line");
  assert.equal(status.html, '<p class="assistant-status-line">Answers from the course material</p>');
});
