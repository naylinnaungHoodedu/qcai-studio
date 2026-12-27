import assert from "node:assert/strict";
import { setTimeout as pause } from "node:timers/promises";
import test from "node:test";
import type { TestContext } from "node:test";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";

import { BuilderFeed, BuilderStudio } from "../src/components/builder-studio";
import type { BuilderScenario, BuilderSubmissionResult } from "../src/lib/types";

// What the builder shows and sends belongs to the scenario on the screen and to the board as it is now, in every order of
// the learner's actions and the API's answers. The real component runs on the installed React. No browser DOM library is
// installed, so the few DOM operations that React needs are below (as in newer-text.integration.test.ts).

class FakeNode {
  parentNode: FakeNode | null = null;
  childNodes: FakeNode[] = [];
  attributes: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty() {} };
  namespaceURI = "http://www.w3.org/1999/xhtml";
  nodeValue: string | null = null;
  ownerDocument: { activeElement: FakeNode | null } | null = null;
  constructor(readonly nodeType: number, readonly nodeName: string) {}
  get parentElement(): FakeNode | null { return this.parentNode; }
  querySelector(name: string): FakeNode | null { return this.all().find((node) => node.nodeName === name.toUpperCase()) ?? null; }
  get tagName() { return this.nodeName; }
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
  focus() {
    if (this.ownerDocument && (/^(?:BUTTON|INPUT|TEXTAREA)$/.test(this.nodeName) || "tabindex" in this.attributes)) {
      this.ownerDocument.activeElement = this;
    }
  }
  all(): FakeNode[] { return [this, ...this.childNodes.flatMap((child) => child.all())]; }
}

const NODES = [
  { id: "encode", label: "Encode", description: "Encode it.", color: "#123" },
  { id: "measure", label: "Measure", description: "Measure it.", color: "#456" },
];
const scenario = (name: string, more: Partial<BuilderScenario> = {}): BuilderScenario => ({
  slug: name.toLowerCase(), title: `Circuit ${name}`, domain: "Routing", summary: "", unlock_order: 1, points_reward: 100, nodes: NODES,
  slots: [{ id: "in", label: "Step 1", description: "Begin.", x: 8, y: 30 }, { id: "out", label: "Step 2", description: "End.", x: 50, y: 30 }],
  connections: [], unlocked: true, completed: false, best_completion_percent: 0, ...more,
});
const DONE = { completed: true, best_completion_percent: 100 };
const A = scenario("A");
const B = scenario("B");
const LOCKED_B = scenario("B", { unlocked: false });
const MAP = { in: "encode", out: "measure" };
const result = (slug: string, more: Partial<BuilderSubmissionResult> = {}) => Response.json({
  scenario_slug: slug, completion_percent: 100, correct_slots: 2, total_slots: 2, points_earned: 140, unlocked_next_slug: null, completed: true,
  incorrect_slots: [], current_streak: 1, badges: [], ...more,
});
const FIRST_CAPTION = "Built a clean dependency graph under pressure.";

// Opens the builder. Its reads are answered at once, from `api` (while `down`, the scenarios cannot be read); each write
// waits until the test answers it.
async function open(t: TestContext, ...start: BuilderScenario[]) {
  const api = { scenarios: start, down: start.length === 0 };
  const create = (type: number, name: string) => Object.assign(new FakeNode(type, name), { ownerDocument: document });
  let focused: FakeNode | null = null;
  let focusedAs = "";
  const document = {
    nodeType: 9, nodeName: "#document", cookie: "", defaultView: globalThis,
    addEventListener() {}, removeEventListener() {},
    createElement: (name: string) => create(1, name.toUpperCase()),
    createElementNS: (_: string, name: string) => create(1, name),
    createTextNode: (text: string) => Object.assign(create(3, "#text"), { nodeValue: text }),
    documentElement: null as FakeNode | null,
    body: null as FakeNode | null,
    get activeElement() { return focused?.isConnected ? focused : this.body; },
    set activeElement(node: FakeNode | null) { focused = node; focusedAs = node?.textContent ?? ""; },
  };
  const container = create(1, "DIV");
  document.documentElement = create(1, "HTML");
  document.body = create(1, "BODY");
  document.documentElement.appendChild(document.body);
  document.body.appendChild(container);
  const globals = {
    window: globalThis, self: globalThis, document, HTMLIFrameElement: class {}, IS_REACT_ACT_ENVIRONMENT: true,
    addEventListener() {}, removeEventListener() {}, location: { href: "http://localhost/", origin: "http://localhost", protocol: "http:", pathname: "/builder" },
  };
  const earlier = Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)] as const);
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  const sent: Array<{ path: string; body: Record<string, unknown>; answer: (reply: Response) => Promise<void> }> = [];
  const settle = () => act(async () => { for (let turn = 0; turn < 6; turn += 1) await pause(1); });
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.replace("/api/backend", "");
    if ((options.method ?? "GET") === "GET") {
      if (api.down && path.endsWith("/scenarios")) return Response.json({ detail: "Not now." }, { status: 503 });
      return Response.json(path.endsWith("/scenarios") ? api.scenarios : path.endsWith("/feed") ? [] : { user_id: "learner", badges: [] });
    }
    return new Promise<Response>((release) => {
      sent.push({ path, body: JSON.parse(String(options.body)), answer: async (reply) => { release(reply); await settle(); } });
    });
  });
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, gcTime: Infinity, retry: false }, mutations: { gcTime: Infinity } } });
  const root = createRoot(container as unknown as Element);
  const pageRead = { id: crypto.randomUUID(), readAt: 0 };
  const studio = createElement(BuilderStudio, { feed: createElement(BuilderFeed, { initialFeed: null, pageRead }), pageRead });
  await act(async () => { root.render(createElement(QueryClientProvider, { client }, studio)); });
  await settle();
  t.after(async () => {
    await act(async () => root.unmount());
    client.clear();
    for (const [name, descriptor] of earlier) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
  });

  const seek = (tag: string, what: RegExp) => container.all().find((node) => node.nodeName === tag && what.test(node.attributes["aria-label"] ?? node.textContent));
  const find = (tag: string, what: RegExp) => {
    const node = seek(tag, what);
    assert.ok(node, `${what} is on the page`);
    return node;
  };
  const propsOf = (node: FakeNode) => {
    const key = Object.keys(node).find((name) => name.startsWith("__reactProps$"));
    assert.ok(key);
    return (node as unknown as Record<string, Record<string, unknown> & { onClick: (event: object) => void; onChange: (event: object) => void }>)[key];
  };
  const press = async (what: RegExp, times = 1) => {
    const button = find("BUTTON", what);
    assert.ok(!propsOf(button).disabled, `${what} can be pressed`);
    await act(async () => {
      button.focus();
      for (let time = 0; time < times; time += 1) propsOf(button).onClick({ currentTarget: button, stopPropagation() {} });
    });
    await settle();
  };
  // A key on the focused button, as a browser gives it: to all that contain it, and then Enter presses the button.
  const key = async (name: string, repeat = false) => {
    const button = document.activeElement as FakeNode;
    let refused = false;
    await act(async () => {
      for (let node: FakeNode | null = button; node && node !== container; node = node.parentNode) {
        const handle = propsOf(node).onKeyDown as ((event: object) => void) | undefined;
        handle?.({ key: name, repeat, target: button, currentTarget: node, preventDefault: () => (refused = true) });
      }
      if (name === "Enter" && !refused) propsOf(button).onClick({ currentTarget: button, stopPropagation() {} });
    });
    await settle();
  };
  // A click in a browser that gives a clicked button no focus.
  const click = (what: RegExp) => act(async () => {
    const button = find("BUTTON", what);
    propsOf(button).onClick({ currentTarget: button, stopPropagation() {} });
  });
  const caption = () => find("TEXTAREA", /^Caption/);
  return {
    api, sent, press, seek, key, click,
    writeCaption: () => caption().focus(),
    choose: (name: string) => press(new RegExp(`^RoutingCircuit ${name}`)),
    async build() {
      for (const [node, step] of [["Encode", "Step 1"], ["Measure", "Step 2"]]) {
        await press(new RegExp(`^${node}`));
        await press(new RegExp(`^Place here: ${node} in ${step}$`));
      }
    },
    reread: async () => { await act(() => client.invalidateQueries({ queryKey: ["builder-scenarios"] })); await settle(); },
    write: (value: string) => act(async () => propsOf(caption()).onChange({ target: { value } })),
    caption: () => propsOf(caption()).value,
    canPublish: () => !propsOf(find("BUTTON", /^(Publish|Sharing)/)).disabled,
    // The workbench's scenario, its number of placed concepts, and the figure of its result.
    board: () => [container.all().filter((node) => node.nodeName === "H2")[1].textContent, /(\d+) \/ \d+ placed/.exec(container.textContent)?.[1], seek("H3", /^(Circuit complete|Partial circuit) /)?.textContent ?? null],
    said: () => container.all().find((node) => node.attributes.id === "builder-workbench-status")?.textContent,
    // The text that the focused element had when it took the focus: a screen reader may read that one.
    focus: () => (focused?.isConnected ? focusedAs : null),
    texts: () => container.all().filter((node) => node.nodeName === "P").map((node) => node.textContent),
    text: () => container.textContent,
  };
}

test("a completed scenario stays with its map and result, and the next one is offered", async (t) => {
  // The new list can arrive before the learner sees the result, or the read of it can bring nothing new.
  for (const refreshed of [true, false]) {
    await t.test(`the list is new: ${refreshed}`, async (inner) => {
      const page = await open(inner, A, LOCKED_B);
      await page.build();
      await page.press(/^Check circuit$/);
      assert.equal(page.said(), "Scoring Circuit A...");
      if (refreshed) page.api.scenarios = [{ ...A, ...DONE }, B];
      await page.sent[0].answer(result("a", { unlocked_next_slug: "b" }));
      assert.deepEqual(page.board(), ["Circuit A", "2", "Circuit complete | 100%"]);
      assert.equal(page.said(), "Circuit A: circuit complete, 100%. Next scenario: Circuit B.");
      assert.equal(page.focus(), "Check circuit", "the answer moves no focus");
      assert.equal(page.caption(), "Completed Circuit A with a clean circuit.");
      await page.press(/^Publish to feed$/);
      assert.deepEqual(page.sent[1].body, { scenario_slug: "a", caption: "Completed Circuit A with a clean circuit.", placements: MAP });
      await page.sent[1].answer(Response.json({}));
      assert.equal(page.said(), "Your map of Circuit A is published.");
      await page.press(/^Open Circuit B$/);
      assert.deepEqual(page.board(), ["Circuit B", "0", null]);
      assert.equal(page.caption(), FIRST_CAPTION);
      assert.equal(page.canPublish(), false);
      assert.equal(page.focus(), "Circuit B", "the button has left, so the focus is on the workbench's heading");
      assert.match(page.said() ?? "", /^Circuit B loaded\./);
    });
  }
});

test("a list read again never changes the scenario under the learner's hands", async (t) => {
  // It starts with the first scenario that is still to be done.
  const page = await open(t, scenario("C", DONE), A, LOCKED_B);
  assert.equal(page.board()[0], "Circuit A");
  await page.build();
  page.api.scenarios = [{ ...A, ...DONE }, B];
  await page.reread();
  assert.deepEqual(page.board(), ["Circuit A", "2", null]);
  // A scenario that is no longer in the list takes its board with it.
  page.api.scenarios = [B];
  await page.reread();
  assert.deepEqual(page.board(), ["Circuit B", "0", null]);
  assert.match(page.said() ?? "", /^Circuit B loaded\./);
});

test("the answer for a board that was left changes nothing on the board that is shown", async (t) => {
  const leave: Record<string, (page: Awaited<ReturnType<typeof open>>) => Promise<void>> = {
    "another scenario": (page) => page.choose("B"),
    "another scenario and back": async (page) => { await page.choose("B"); await page.choose("A"); await page.build(); },
    "a reset": (page) => page.press(/^Reset board$/),
    "a changed map": (page) => page.press(/^Measure: remove/),
  };
  for (const [name, go] of Object.entries(leave)) {
    for (const works of [true, false]) {
      await t.test(`${name}, the check works: ${works}`, async (inner) => {
        const page = await open(inner, A, B);
        await page.build();
        await page.press(/^Check circuit$/);
        await go(page);
        assert.ok(page.seek("BUTTON", /^Scoring an earlier board\.\.\.$/));
        const before = [page.board(), page.said()];
        await page.write("My own words.");
        await page.sent[0].answer(works ? result("a", { unlocked_next_slug: "b" }) : Response.json({ detail: "Refused." }, { status: 400 }));
        assert.deepEqual([page.board(), page.said()], before);
        assert.equal(page.caption(), "My own words.");
        assert.equal(page.canPublish(), false);
        assert.doesNotMatch(page.text(), /Refused/);
        // The board that is shown can be checked at once, and has its own answer.
        await page.press(/^Check circuit$/);
        await page.sent[1].answer(result(String(page.sent[1].body.scenario_slug), { completed: false, completion_percent: 50 }));
        assert.equal(page.board()[2], "Partial circuit | 50%");
      });
    }
  }
});

test("a result leaves with the board it was given for", async (t) => {
  const change: Record<string, (page: Awaited<ReturnType<typeof open>>) => Promise<void>> = {
    "a removed concept": (page) => page.press(/^Measure: remove/),
    "a reset": (page) => page.press(/^Reset board$/),
    "another scenario and back": async (page) => { await page.choose("B"); await page.choose("A"); },
  };
  for (const [name, go] of Object.entries(change)) {
    await t.test(name, async (inner) => {
      const page = await open(inner, A, B);
      await page.build();
      await page.press(/^Check circuit$/);
      page.api.scenarios = [{ ...A, ...DONE }, B];
      await page.sent[0].answer(result("a"));
      assert.equal(page.board()[2], "Circuit complete | 100%");
      await go(page);
      assert.deepEqual(page.board(), ["Circuit A", name === "a removed concept" ? "1" : "0", null]);
      // The board is not the completed one any more, so its map is not published.
      await page.press(/^Publish to feed$/);
      assert.deepEqual(page.sent[1].body.placements, {});
    });
  }
});

test("the answer to a check leaves the error of a refused publish in sight", async (t) => {
  const page = await open(t, A);
  await page.build();
  await page.press(/^Check circuit$/);
  await page.sent[0].answer(result("a"));
  await page.press(/^Publish to feed$/);
  await page.press(/^Check circuit$/);
  await page.sent[1].answer(Response.json({ detail: "Refused." }, { status: 400 }));
  await page.sent[2].answer(result("a"));
  assert.equal(page.said(), "Circuit A: circuit complete, 100%.");
  assert.ok(page.texts().includes("Circuit A: Refused."));
  // The learner's next check or publish takes it away.
  await page.press(/^Check circuit$/);
  assert.doesNotMatch(page.text(), /Refused/);
});

test("quick presses send one check and one map, and the next press after the answer sends again", async (t) => {
  const page = await open(t, A);
  await page.build();
  await page.press(/^Check circuit$/, 2);
  assert.equal(page.sent.length, 1);
  await page.press(/^Scoring\.\.\.$/);
  await page.press(/^Check current circuit$/);
  assert.equal(page.sent.length, 1);
  await page.sent[0].answer(result("a"));
  await page.press(/^Publish to feed$/, 2);
  await page.press(/^Sharing\.\.\.$/);
  assert.deepEqual(page.sent.map(({ path }) => path.replace(/^.*\/builder/, "")), ["/submit", "/share"]);
  await page.sent[1].answer(Response.json({ detail: "Refused." }, { status: 400 }));
  assert.equal(page.said(), "Circuit A: Refused.");
  await page.press(/^Publish to feed$/);
  await page.press(/^Check circuit$/);
  assert.equal(page.sent.length, 4);
  assert.deepEqual(page.sent[3].body, { scenario_slug: "a", placements: MAP });
  // The button in the empty list of shared maps, which comes with the page, does the same.
  await page.sent[3].answer(result("a"));
  await page.press(/^Check current circuit$/);
  assert.deepEqual([page.sent.length, page.sent[4]?.body], [5, { scenario_slug: "a", placements: MAP }]);
});

test("a caption stays with its scenario, and an answer does not replace the learner's words", async (t) => {
  const page = await open(t, A, B);
  await page.build();
  await page.press(/^Check circuit$/);
  await page.write("My words about A.");
  await page.sent[0].answer(result("a"));
  assert.equal(page.caption(), "My words about A.");
  await page.choose("B");
  assert.equal(page.caption(), FIRST_CAPTION);
  await page.choose("A");
  assert.equal(page.caption(), "My words about A.");
});

test("a caption written before the scenarios are known goes to the first one that opens", async (t) => {
  const page = await open(t);
  assert.equal(page.board()[0], "Scenarios not loaded");
  await page.write("My early words.");
  Object.assign(page.api, { down: false, scenarios: [A, B] });
  await page.reread();
  assert.equal(page.board()[0], "Circuit A");
  assert.equal(page.caption(), "My early words.");
  await page.choose("B");
  assert.equal(page.caption(), FIRST_CAPTION);
});

test("only a completed map is published: an unchecked board of a completed scenario sends no map of its own", async (t) => {
  const page = await open(t, { ...A, ...DONE }, { ...B, ...DONE });
  assert.equal(page.caption(), "Completed Circuit A with a clean circuit.");
  await page.press(/^Encode/);
  await page.press(/^Place here: Encode in Step 2$/);
  await page.press(/^Publish to feed$/);
  // The API then takes the learner's last completed map of this scenario.
  assert.deepEqual(page.sent[0].body, { scenario_slug: "a", caption: "Completed Circuit A with a clean circuit.", placements: {} });
  // The outcome of a map that is on its way names its scenario, because another one may be on the screen.
  await page.choose("B");
  await page.press(/^Sharing an earlier map\.\.\.$/);
  assert.equal(page.sent.length, 1);
  await page.sent[0].answer(Response.json({ detail: "Refused." }, { status: 400 }));
  assert.equal(page.said(), "Circuit A: Refused.");
  assert.equal(page.texts().filter((text) => text === "Circuit A: Refused.").length, 2, "it is also in sight");
  await page.press(/^Publish to feed$/);
  assert.deepEqual(page.sent[1].body, { scenario_slug: "b", caption: "Completed Circuit B with a clean circuit.", placements: {} });
});

test("a check that fails says so for the board it was sent for", async (t) => {
  const page = await open(t, A);
  await page.press(/^Check circuit$/);
  await page.sent[0].answer(Response.json({ detail: "Refused." }, { status: 400 }));
  assert.equal(page.said(), "Circuit A: Refused.");
  assert.ok(page.seek("BUTTON", /^Check circuit$/));
});

test("placing or replacing a concept keeps keyboard focus on that step, even when another step is filled", async (t) => {
  const page = await open(t, A);
  await page.press(/^Encode/);
  await page.press(/^Place here: Encode in Step 2$/);
  assert.equal(page.focus(), "Encode: remove from Step 2");
  await page.press(/^Measure/);
  await page.press(/^Place here: Measure in Step 2$/);
  assert.equal(page.focus(), "Measure: remove from Step 2");
  await page.press(/^Encode/);
  await page.press(/^Place here: Encode in Step 1$/);
  assert.equal(page.focus(), "Encode: remove from Step 1");
  assert.equal(page.board()[1], "2");
  assert.equal(page.sent.length, 0);
});

test("removing a concept keeps keyboard focus on its step, and a held Enter key neither removes nor places one again", async (t) => {
  const page = await open(t, A);
  for (const name of ["Delete", "Backspace", "Enter"]) {
    await page.press(/^Encode/);
    await page.press(/^Place here: Encode in Step 2$/);
    await page.key("Enter", true);
    assert.equal(page.focus(), "Encode: remove from Step 2", "the key that has placed it is still down");
    // Another chosen concept: the key that removes must not place it.
    await page.press(/^Measure/);
    page.seek("BUTTON", /^Encode: remove/)?.focus();
    await page.key(name);
    assert.equal(page.board()[1], "0");
    assert.equal(page.focus(), "Place here: Measure in Step 2");
    await page.key("Enter", true);
    assert.equal(page.board()[1], "0");
    await page.press(/^Measure/);
  }
});

test("a click that places or removes a concept leaves the focus where the learner writes", async (t) => {
  const page = await open(t, A);
  await page.press(/^Encode/);
  page.writeCaption();
  const field = page.focus();
  await page.click(/^Place here: Encode in Step 2$/);
  assert.equal(page.board()[1], "1");
  assert.equal(page.focus(), field);
  await page.click(/^Encode: remove/);
  assert.equal(page.board()[1], "0");
  assert.equal(page.focus(), field);
});

test("checking a circuit hides a server or transport error but keeps an API refusal readable", async (t) => {
  const page = await open(t, A);
  await page.build();
  for (const reply of [
    Response.json({ detail: "synthetic internal error" }, { status: 502 }),
    new Response("Unreadable JSON"),
  ]) {
    await page.press(/^Check circuit$/);
    await page.sent.at(-1)!.answer(reply);
    assert.equal(page.said(), "Circuit A: Could not score the builder run.");
    assert.doesNotMatch(page.text(), /synthetic internal error|Unreadable JSON/);
    assert.equal(page.focus(), "Check circuit");
  }
  await page.press(/^Check circuit$/);
  await page.sent.at(-1)!.answer(Response.json({ detail: "Complete this step first." }, { status: 400 }));
  assert.equal(page.said(), "Circuit A: Complete this step first.");
});
