import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";

import { PathnameContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { act, createElement } from "react";

// The real PrimaryNav, mounted by the real react-dom on a small page model: no browser DOM library is installed. The
// model has only what the navigation uses: a tree, attributes, bubbling events, and focus that a hidden element refuses.

type Listener = (event: PageEvent) => void;

class PageEvent {
  target: PageNode | null = null;
  currentTarget: PageNode | null = null;
  bubbles = true;
  cancelable = true;
  defaultPrevented = false;
  stopped = false;
  timeStamp = 0;
  constructor(readonly type: string, readonly key = "", readonly button = 0) {}
  preventDefault() {
    this.defaultPrevented = true;
  }
  stopPropagation() {
    this.stopped = true;
  }
}

class PageNode {
  parentNode: PageNode | null = null;
  childNodes: PageNode[] = [];
  attributes = new Map<string, string>();
  listeners: { type: string; listener: Listener; capture: boolean }[] = [];
  style = {};
  namespaceURI = "http://www.w3.org/1999/xhtml";
  nodeValue = "";
  activeElement: PageNode | null = null;
  defaultView: unknown = null;
  constructor(readonly nodeType: number, readonly nodeName: string, readonly ownerDocument: PageNode | null) {}

  // Assertions compare labels, not nodes: a failed comparison of nodes would print the whole page.
  get label() {
    return `${this.nodeName} ${this.textContent}`.trim();
  }
  get tagName() {
    return this.nodeName;
  }
  get firstChild() {
    return this.childNodes[0] ?? null;
  }
  get lastChild(): PageNode | null {
    return this.childNodes.at(-1) ?? null;
  }
  get textContent(): string {
    return this.nodeType === 3 ? this.nodeValue : this.childNodes.map((child) => child.textContent).join("");
  }
  set textContent(value: string) {
    this.childNodes = [];
    if (value) {
      this.appendChild(this.ownerDocument!.createTextNode(value));
    }
  }
  createElement(name: string) {
    return new PageNode(1, name.toUpperCase(), this);
  }
  createTextNode(value: string) {
    const node = new PageNode(3, "#text", this);
    node.nodeValue = value;
    return node;
  }
  appendChild(child: PageNode) {
    return this.insertBefore(child, null);
  }
  insertBefore(child: PageNode, before: PageNode | null) {
    child.parentNode?.removeChild(child);
    this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, child);
    child.parentNode = this;
    return child;
  }
  removeChild(child: PageNode) {
    this.childNodes.splice(this.childNodes.indexOf(child), 1);
    child.parentNode = null;
    return child;
  }
  setAttribute(name: string, value: string) {
    this.attributes.set(name, String(value));
  }
  getAttribute(name: string) {
    return this.attributes.get(name) ?? null;
  }
  hasAttribute(name: string) {
    return this.attributes.has(name);
  }
  removeAttribute(name: string) {
    this.attributes.delete(name);
  }
  addEventListener(type: string, listener: Listener, options?: boolean | { capture?: boolean }) {
    const capture = typeof options === "object" ? Boolean(options.capture) : Boolean(options);
    this.listeners.push({ type, listener, capture });
  }
  removeEventListener(type: string, listener: Listener) {
    this.listeners = this.listeners.filter((item) => item.type !== type || item.listener !== listener);
  }
  ancestors(): PageNode[] {
    return [this, ...(this.parentNode?.ancestors() ?? [])];
  }
  contains(other: PageNode | null) {
    return Boolean(other?.ancestors().includes(this));
  }
  // The two forms of selector the navigation uses: a tag name, and a tag name with one attribute.
  matches(selector: string) {
    const parts = /^([a-z]+)(?:\[([a-z]+)\])?$/.exec(selector);
    assert.ok(parts, `selector ${selector}`);
    return this.nodeName === parts[1].toUpperCase() && (!parts[2] || this.hasAttribute(parts[2]));
  }
  closest(selector: string) {
    return this.ancestors().find((node) => node.nodeType === 1 && node.matches(selector)) ?? null;
  }
  querySelectorAll(selector: string): PageNode[] {
    return this.childNodes.flatMap((child) =>
      child.nodeType === 1 ? [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)] : [],
    );
  }
  querySelector(selector: string) {
    return this.querySelectorAll(selector)[0] ?? null;
  }
  isShown(): boolean {
    const classes = (this.getAttribute("class") ?? "").split(" ");
    if (classes.includes("site-nav-toggle") && !page.phone) {
      return false;
    }
    if (classes.includes("site-nav") && page.phone && !classes.includes("is-open")) {
      return false;
    }
    const parent = this.parentNode;
    if (parent?.nodeName === "DETAILS" && !parent.hasAttribute("open") && this.nodeName !== "SUMMARY") {
      return false;
    }
    return parent ? parent.isShown() : true;
  }
  getClientRects() {
    return this.isShown() ? [{}] : [];
  }
  focus() {
    if (this.isShown()) {
      page.focusMoves.push(this.label);
      page.document.activeElement = this;
    }
  }
}

const page = {
  phone: false,
  focusMoves: [] as string[],
  document: new PageNode(9, "#document", null),
  window: new PageNode(0, "#window", null),
};

function dispatch(target: PageNode, event: PageEvent) {
  event.target = target;
  const path = [...target.ancestors(), page.window];
  for (const [nodes, capture] of [[[...path].reverse(), true], [path, false]] as const) {
    for (const node of nodes) {
      event.currentTarget = node;
      for (const item of [...node.listeners]) {
        if (item.type === event.type && item.capture === capture) {
          item.listener(event);
        }
      }
      if (event.stopped) {
        return;
      }
    }
  }
}

const focused = () => page.document.activeElement!.label;
const press = (key: string) => act(async () => dispatch(page.document.activeElement!, new PageEvent("keydown", key)));
const pointerDown = (target: PageNode) => act(async () => dispatch(target, new PageEvent("pointerdown")));
const click = (target: PageNode) => act(async () => dispatch(target, new PageEvent("click")));

async function mountNav(t: TestContext, { phone }: { phone: boolean }) {
  const document = new PageNode(9, "#document", null);
  Object.assign(page, { phone, document, window: new PageNode(0, "#window", null) });
  const html = document.appendChild(document.createElement("html"));
  const body = html.appendChild(document.createElement("body"));
  const container = body.appendChild(document.createElement("header"));
  const field = body.appendChild(document.createElement("input"));
  const chat = body.appendChild(document.createElement("aside"));
  const chatField = chat.appendChild(document.createElement("textarea"));
  Object.assign(document, { body, documentElement: html, activeElement: body, defaultView: page.window });
  Object.assign(page.window, { document, HTMLIFrameElement: class {}, location: { href: "http://localhost/" } });
  const globals = {
    window: page.window,
    document,
    Node: PageNode,
    Element: PageNode,
    HTMLElement: PageNode,
    // next/link asks for idle time to prefetch; there is none here.
    self: { requestIdleCallback: () => 0, cancelIdleCallback: () => undefined },
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const before = Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)] as const);
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  }

  // Loaded only now: react-dom looks for the page when it loads.
  const { createRoot } = await import("react-dom/client");
  const { PrimaryNav } = await import("../src/components/primary-nav");
  const root = createRoot(container as unknown as Element);
  const show = (path: string) =>
    act(async () => root.render(createElement(PathnameContext.Provider, { value: path }, createElement(PrimaryNav))));
  await show("/modules");
  t.after(async () => {
    await act(async () => root.unmount());
    for (const node of [page.window, document]) {
      assert.equal(node.listeners.filter((item) => ["click", "keydown", "pointerdown"].includes(item.type)).length, 0, "no listener is left");
    }
    for (const [name, descriptor] of before) {
      if (descriptor) {
        Object.defineProperty(globalThis, name, descriptor);
      } else {
        Reflect.deleteProperty(globalThis, name);
      }
    }
  });

  const find = (selector: string) => {
    const node = container.querySelector(selector);
    assert.ok(node, selector);
    return node;
  };
  const group = find("details");
  page.focusMoves = [];
  return {
    body,
    field,
    chat,
    chatField,
    group,
    heading: group.querySelector("summary")!,
    groupLink: group.querySelector("a")!,
    toggle: find("button"),
    show,
    isMenuOpen: () => find("button").getAttribute("aria-expanded") === "true",
    // What the browser does when a learner opens a group: the attribute, without React.
    openGroup: () => group.setAttribute("open", ""),
    place: (node: PageNode) => {
      page.document.activeElement = node;
      page.focusMoves = [];
    },
  };
}

test("Escape in the open phone menu closes it and moves focus to the Menu button", async (t) => {
  const nav = await mountNav(t, { phone: true });
  for (const start of ["heading", "groupLink", "toggle", "body"] as const) {
    await click(nav.toggle);
    assert.equal(nav.isMenuOpen(), true, start);
    nav.openGroup();
    nav.place(nav[start]);
    await press("Escape");
    assert.equal(nav.isMenuOpen(), false, start);
    assert.equal(nav.group.hasAttribute("open"), false, start);
    assert.equal(focused(), nav.toggle.label, start);
  }
});

test("Escape in a page field closes the phone menu but leaves focus in the field", async (t) => {
  const nav = await mountNav(t, { phone: true });
  await click(nav.toggle);
  nav.place(nav.field);
  await press("Escape");
  assert.equal(nav.isMenuOpen(), false);
  assert.deepEqual(page.focusMoves, []);
});

test("Escape in an open desktop group closes it and moves focus to its heading", async (t) => {
  const nav = await mountNav(t, { phone: false });
  for (const start of ["groupLink", "heading"] as const) {
    nav.openGroup();
    nav.place(nav[start]);
    await press("Tab");
    assert.equal(nav.group.hasAttribute("open"), true, "another key leaves the group open");
    await press("Escape");
    assert.equal(nav.group.hasAttribute("open"), false, start);
    assert.equal(focused(), nav.heading.label, start);
  }
});

test("a menu opened on a narrow window does not lose focus after the window is made wide", async (t) => {
  const nav = await mountNav(t, { phone: true });
  await click(nav.toggle);
  page.phone = false;
  nav.openGroup();
  nav.place(nav.groupLink);
  await press("Escape");
  assert.equal(nav.isMenuOpen(), false);
  assert.equal(nav.group.hasAttribute("open"), false);
  assert.equal(focused(), nav.heading.label);
});

for (const phone of [false, true]) {
  const width = phone ? "phone" : "desktop";

  test(`Escape moves no focus when nothing is open (${width})`, async (t) => {
    const nav = await mountNav(t, { phone });
    for (const start of ["body", "field", "toggle", "heading"] as const) {
      nav.place(nav[start]);
      await press("Escape");
      assert.deepEqual(page.focusMoves, [], start);
    }
  });

  test(`an outside click or a page change closes the navigation without moving focus (${width})`, async (t) => {
    const nav = await mountNav(t, { phone });
    const open = async () => {
      if (phone) {
        await click(nav.toggle);
      }
      nav.openGroup();
      nav.place(nav.groupLink);
    };
    await open();
    await pointerDown(nav.groupLink);
    assert.equal(nav.group.hasAttribute("open"), true, "a click inside leaves it open");
    assert.equal(nav.isMenuOpen(), phone);

    await pointerDown(nav.field);
    assert.equal(nav.group.hasAttribute("open"), false, "outside click");
    assert.equal(nav.isMenuOpen(), false);
    assert.deepEqual(page.focusMoves, []);

    await open();
    await nav.show("/search");
    assert.equal(nav.group.hasAttribute("open"), false, "page change");
    assert.equal(nav.isMenuOpen(), false);
    assert.deepEqual(page.focusMoves, []);
  });
}

test("Escape outside an open desktop group leaves the group and focus alone", async (t) => {
  const nav = await mountNav(t, { phone: false });
  nav.openGroup();
  nav.place(nav.field);
  await press("Escape");
  assert.equal(nav.group.hasAttribute("open"), true);
  assert.deepEqual(page.focusMoves, []);
});

test("a control outside that is pressed with the keyboard closes the phone menu, and the focus stays where it went", async (t) => {
  const nav = await mountNav(t, { phone: true });
  // As the chat's button does: it leaves the page during its own click, and the chat's message field takes the focus.
  const launcher = nav.body.appendChild(nav.body.ownerDocument!.createElement("button"));
  launcher.addEventListener("click", () => {
    nav.body.removeChild(launcher);
    nav.place(nav.chatField);
  });
  await click(nav.toggle);
  nav.openGroup();
  assert.equal(nav.isMenuOpen(), true, "the Menu button's own click opens the menu");
  await click(nav.heading);
  assert.equal(nav.isMenuOpen(), true, "a click inside leaves it open");
  await click(launcher);
  assert.equal(nav.isMenuOpen(), false);
  assert.equal(nav.group.hasAttribute("open"), false);
  assert.equal(focused(), nav.chatField.label);
  assert.deepEqual(page.focusMoves, []);
});

test("an Escape inside the tutor chat stays with the chat, and one Escape never closes both", async (t) => {
  // The chat's two listeners (teaching-assistant-chat.tsx): the panel keeps its own Escape; the window listener, added
  // when the chat opens, takes one only while focus is on the body.
  const nav = await mountNav(t, { phone: true });
  let chatClosed = 0;
  nav.chat.addEventListener("keydown", (event) => {
    event.stopPropagation();
    chatClosed += 1;
  });
  page.window.addEventListener("keydown", function chatWindow() {
    if (page.document.activeElement === nav.body) {
      chatClosed += 1;
    }
  });
  await click(nav.toggle);
  nav.place(nav.chatField);
  await press("Escape");
  assert.equal(chatClosed, 1);
  assert.equal(nav.isMenuOpen(), true);
  assert.deepEqual(page.focusMoves, []);

  nav.place(nav.body);
  await press("Escape");
  assert.equal(nav.isMenuOpen(), false);
  assert.equal(focused(), nav.toggle.label);
  assert.equal(chatClosed, 1, "the chat stays open");
  page.window.listeners = page.window.listeners.filter((item) => item.listener.name !== "chatWindow");
});
