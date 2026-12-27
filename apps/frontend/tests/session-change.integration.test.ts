import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { basename, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as pause } from "node:timers/promises";
import test from "node:test";
import type { TestContext } from "node:test";

import { onlineManager, useQueryClient } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { AppRouterContext } from "next/dist/shared/lib/app-router-context.shared-runtime";
import { act, createElement, useState } from "react";
import type { ComponentProps, ReactElement, ReactNode } from "react";
import { NextRequest } from "next/server";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

import { GET as authCallback } from "../src/app/auth/callback/route";
import { GET as authLogout } from "../src/app/auth/logout/route";
import { verifyGuestToken } from "../src/lib/guest-session";
import { BROWSER_STORAGE_INVENTORY } from "../src/lib/privacy-disclosures";
import { proxy } from "../src/proxy";
import { newDocument, siteModule } from "./new-document";

// What the site has in one document. Each open() below is a new one, so nothing that ended in the one before is ended here.
const modules = () => ({
  ...siteModule<typeof import("../src/components/account-console")>("components/account-console"),
  ...siteModule<typeof import("../src/components/arena-panel")>("components/arena-panel"),
  ...siteModule<typeof import("../src/components/notes-panel")>("components/notes-panel"),
  ...siteModule<typeof import("../src/components/projects-studio")>("components/projects-studio"),
  ...siteModule<typeof import("../src/components/providers")>("components/providers"),
  ...siteModule<typeof import("../src/components/qa-panel")>("components/qa-panel"),
  ...siteModule<typeof import("../src/components/quiz-panel")>("components/quiz-panel"),
  ...siteModule<typeof import("../src/components/search-page")>("components/search-page"),
  ...siteModule<typeof import("../src/components/support-intake-form")>("components/support-intake-form"),
  ...siteModule<typeof import("../src/components/teaching-assistant-chat")>("components/teaching-assistant-chat"),
  ...siteModule<typeof import("../src/lib/learner-record-sync")>("lib/learner-record-sync"),
  ...siteModule<typeof import("../src/lib/tutor-submission")>("lib/tutor-submission"),
  api: siteModule<typeof import("../src/lib/api")>("lib/api"),
});
let {
  AccountConsole, ArenaPanel, NotesPanel, ProjectsStudio, Providers, QAPanel, QuizPanel, SearchPageView, SupportIntakeForm,
  TeachingAssistantChat, createLearnerRecordOperation, beginSubmission, submissionOwner, api,
} = modules();
const chatWithTeachingAssistant: typeof api.chatWithTeachingAssistant = (...args) => api.chatWithTeachingAssistant(...args);
const deleteAccount = (password: string) => api.deleteAccount(password);
const fetchMe = () => api.fetchMe();
const loginAccount = (email: string, password: string) => api.loginAccount(email, password);
const logoutAccount = () => api.logoutAccount();
const registerAccount = (email: string, password: string) => api.registerAccount(email, password);

// What stays in the tab when another learner takes it over. The real components and the real provider of the query cache
// run on the installed React. No browser DOM library is installed, so the few DOM operations that React needs are below.

class FakeNode {
  parentNode: FakeNode | null = null;
  hidden = false;
  childNodes: FakeNode[] = [];
  attributes: Record<string, string> = {};
  style: Record<string, unknown> = { setProperty() {} };
  namespaceURI = "http://www.w3.org/1999/xhtml";
  nodeValue: string | null = null;
  ownerDocument: object | null = null;
  constructor(readonly nodeType: number, readonly nodeName: string) {}
  get tagName() { return this.nodeName; }
  get options() { return this.all().filter((node) => node.nodeName === "OPTION"); }
  get firstChild(): FakeNode | null { return this.childNodes[0] ?? null; }
  get lastChild(): FakeNode | null { return this.childNodes.at(-1) ?? null; }
  get nextSibling(): FakeNode | null {
    return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] ?? null;
  }
  get textContent(): string { return this.nodeValue ?? this.childNodes.map((child) => child.textContent).join(""); }
  set textContent(text: string) {
    this.childNodes = [];
    if (text) this.appendChild(Object.assign(new FakeNode(3, "#text"), { nodeValue: text }));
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
  getAttribute(name: string) { return this.attributes[name] ?? null; }
  scrollTo() {}
  // As in a browser: nothing in a hidden page takes the focus.
  focus() { if (!document.documentElement.hidden) focused.node = this; }
  removeAttribute(name: string) { delete this.attributes[name.toLowerCase()]; }
  addEventListener() {}
  removeEventListener() {}
  all(): FakeNode[] { return [this, ...this.childNodes.flatMap((child) => child.all())]; }
}

const focused = { node: null as FakeNode | null };

function fakeDocument() {
  const create = (type: number, name: string) => Object.assign(new FakeNode(type, name), { ownerDocument: document });
  // Only what the site itself listens to: React puts its own listeners here too, and they need a real event.
  const watchers = new EventTarget();
  const document = {
    nodeType: 9, nodeName: "#document", cookie: "", defaultView: globalThis, activeElement: null, visibilityState: "visible",
    addEventListener(name: string, run: () => void) { if (name === "visibilitychange") watchers.addEventListener(name, run); },
    removeEventListener(name: string, run: () => void) { watchers.removeEventListener(name, run); },
    dispatchEvent: (event: Event) => watchers.dispatchEvent(event),
    createElement: (name: string) => create(1, name.toUpperCase()),
    createElementNS: (_: string, name: string) => create(1, name),
    createTextNode: (text: string) => Object.assign(create(3, "#text"), { nodeValue: text }),
    documentElement: null as FakeNode | null,
  };
  const container = create(1, "DIV");
  document.documentElement = create(1, "HTML");
  return { document, container };
}

type Request = { method: string; path: string };
type Answer = Response | Promise<Response>;
const json = (value: unknown, status = 200) => Response.json(value, { status });

// What the API says to who is signed in, for the account page that account() makes. Without it the test's own answer counts.
let me: { user: object | null; checked: boolean } | null = null;
const answerMe = ({ user, checked }: NonNullable<typeof me>) => (!checked ? json({}, 503) : user ? json(user) : json({ detail: "Sign in to continue." }, 401));

type Address = { pathname?: string; search?: string; cookie?: string; onLine?: boolean; visit?: string; typing?: boolean; refused?: () => never; keeps?: boolean;
  // asks: the test itself answers who is signed in. Else the API names anna as long as an account cookie is here.
  asks?: boolean;
  // What comes of the request that ends the cookies of an account. Else they are gone with the answer.
  clear?: () => Answer };
type PageOf = ReactNode | (() => ReactNode);

// One document, from its load to its end.
async function open(t: TestContext, page: PageOf, answer: (request: Request) => Answer = () => json({}), stored: Record<string, string> = {}, { cookie = "", onLine = true, visit = "navigate", refused, keeps, asks, clear, ...address }: Address = {}) {
  const { document, container } = fakeDocument();
  document.cookie = cookie;
  const events = new EventTarget();
  const removed: string[] = [];
  const kept = new Map(Object.entries(stored));
  const storage = {
    getItem: (key: string) => kept.get(key) ?? null, setItem(key: string, value: string) { kept.set(key, value); },
    removeItem(key: string) { if (keeps) throw new Error("Not allowed."); kept.delete(key); removed.push(key); },
    ...(refused ? { getItem: refused, setItem: refused, removeItem: refused } : {}),
  };
  const navigator = { onLine };
  const location = { href: "http://localhost/account", origin: "http://localhost", protocol: "http:", pathname: "/account", search: "", hash: "", reads: 0, loads: 0, clears: [] as string[],
    // The new page never comes, as when the browser is slow: only pagehide says that this one is gone.
    // A load of a page that is not hidden first makes each count of the loads wrong.
    reload() { this.loads += document.documentElement?.hidden || /This page has to|Checking what happened/.test(container.textContent) ? 1 : 1000; }, ...address };
  class History {
    state = null;
    replaceState(_state: unknown, _title: string, path: string) { [location.pathname, location.search] = [path.split("?")[0], path.includes("?") ? path.slice(path.indexOf("?")) : ""]; }
  }
  const globals = {
    window: globalThis, self: globalThis, document, HTMLIFrameElement: class {}, IS_REACT_ACT_ENVIRONMENT: true, location, navigator,
    History, history: new History(),
    localStorage: storage, sessionStorage: storage,
    addEventListener: events.addEventListener.bind(events), removeEventListener: events.removeEventListener.bind(events),
    dispatchEvent: events.dispatchEvent.bind(events),
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    requestAnimationFrame: (run: () => void) => setImmediate(run), cancelAnimationFrame: clearImmediate,
  };
  const earlier = Object.keys(globals).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)] as const);
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  me = null;
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    const path = new URL(url, "http://localhost").pathname.replace("/api/backend", "");
    if (path === "/auth/me") location.reads += 1;
    if (path === "/auth/end-session") {
      location.clears.push(`${options.method} ${new Headers(options.headers).get("x-qcai-csrf")}`);
      if (clear) return clear();
      document.cookie = document.cookie.split("; ").filter((item) => !item.startsWith("qcai_auth_csrf=")).join("; ");
      return new Response(null, { status: 204 });
    }
    if (path === "/auth/me" && !me && !asks && document.cookie.includes("qcai_auth_csrf=")) return json(learner("anna"));
    return path === "/auth/me" && me ? answerMe(me) : answer({ method: options.method ?? "GET", path });
  });
  t.mock.method(performance, "getEntriesByType", () => [{ type: visit }]);
  if (visit === "reload" && !("mock" in performance.now)) {
    // The clock of a page starts with its load.
    const now = performance.now.bind(performance);
    const start = now();
    t.mock.method(performance, "now", () => now() - start);
  }
  newDocument();
  ({
    AccountConsole, ArenaPanel, NotesPanel, ProjectsStudio, Providers, QAPanel, QuizPanel, SearchPageView, SupportIntakeForm,
    TeachingAssistantChat, createLearnerRecordOperation, beginSubmission, submissionOwner, api,
  } = modules());
  const root = createRoot(container as unknown as Element);
  const router = {} as unknown as ComponentProps<typeof AppRouterContext.Provider>["value"];
  await act(async () => root.render(createElement(AppRouterContext.Provider, { value: router }, typeof page === "function" ? page() : page)));
  let closed = false;
  const close = async () => {
    if (closed) return;
    closed = true;
    leave();
    await act(async () => root.unmount());
    for (const [name, descriptor] of earlier) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
  };
  t.after(close);
  return {
    t, answer, close,
    live: () => container.all().find((node) => node.attributes.role === "status")?.textContent,
    fields: () => container.all().filter((node) => /^(?:FORM|INPUT|TEXTAREA)$/.test(node.nodeName)).length,
    location, document, removed, kept, storage, navigator,
    settle: () => act(async () => { for (let turn = 0; turn < 6; turn += 1) await pause(3); }),
    text: () => container.textContent,
    banner: () => container.all().find((node) => /-banner$/.test(node.attributes.class ?? ""))?.attributes.class,
    submit: (label: string) => act(async () => {
      const form = container.all().find((item) => item.nodeName === "FORM" && item.textContent.includes(label));
      assert.ok(form, `the form with ${label} is on the page`);
      reactProps(form).onSubmit({ preventDefault() {} });
    }),
    type: (name: string, value: string) => act(async () => {
      const field = container.all().find((item) => item.nodeName === "TEXTAREA" && (item.attributes["aria-label"] ?? "") === name);
      assert.ok(field, `${name} is on the page`);
      reactProps(field).onChange({ target: { value } });
    }),
    typed: (name: string) => {
      const field = container.all().find((item) => item.nodeName === "TEXTAREA" && (item.attributes["aria-label"] ?? "") === name);
      return field && (reactProps(field) as unknown as { value: string }).value;
    },
    field: (label: string) => {
      const node = container.all().find((item) => item.nodeName === "LABEL" && item.textContent === label)?.all().find((item) => item.nodeName === "INPUT");
      assert.ok(node, `${label} is on the page`);
      return {
        node, value: () => (reactProps(node) as unknown as { value: string }).value,
        type: (value: string) => act(async () => reactProps(node).onChange({ target: { value } })),
      };
    },
    link: (href: string) => container.all().find((item) => item.nodeName === "A" && item.attributes.href === href) ?? assert.fail(),
    button: (label: string) => {
      const node = container.all().find((item) => item.nodeName === "BUTTON" && (item.textContent === label || item.attributes["aria-label"] === label));
      assert.ok(node, `${label} is on the page`);
      return node;
    },
  };
}
// The load that a page has asked for: a new document with the same address, cookies and storage.
async function newPage(page: Page, next: PageOf, changed: Address = {}): Promise<Page> {
  await page.close();
  return open(page.t, next, page.answer, Object.fromEntries(page.kept), { cookie: page.document.cookie, pathname: page.location.pathname, search: page.location.search, visit: "reload", ...changed });
}
function reactProps(node: FakeNode): Record<string, (event: object) => void> {
  const key = Object.keys(node).find((name) => name.startsWith("__reactProps$")) ?? "";
  return (node as unknown as Record<string, Record<string, (event: object) => void>>)[key];
}
// The page goes away. The next test, or the page shown again, starts with no load ahead.
const leave = () => window.dispatchEvent(new Event("pagehide"));
const click = (node: FakeNode) => act(async () => reactProps(node).onClick({ currentTarget: node }));
const PRIVATE_KEYS = [
  ["notes", "l1"], ["qa-history", "l1"], ["arena-profile"], ["arena-leaderboard", "r"], ["arena-status", "r"],
  ["builder-scenarios", "r"], ["builder-profile", "r"], ["builder-feed", "r"], ["learning-dashboard", "r"], ["adaptive-path", "r"],
  ["skill-gap", "r"], ["project-catalog", "r"], ["project-submissions", "r"], ["project-review-queue", "r"],
];
// One answer of the API to who is signed in.
type Profile = object | null;
const read = (user: Profile, checked = true) => ({ user, checked });
const guest = (id: string) => ({ user_id: id, role: "learner", auth_provider: "guest" });
const learner = (name: string) => ({ user_id: `local-${name}`, email: `${name}@example.test`, role: "learner", auth_provider: "local" });
// The account page as a visit opens it. It reads who is signed in, and gets this answer.
let visits = 0;
const account = (value: ReturnType<typeof read>, props: Partial<ComponentProps<typeof AccountConsole>> = {}) => {
  me = value;
  return createElement(AccountConsole, { key: visits += 1, auth0Configured: false, authStatus: null, ...props });
};
const lost = () => Promise.reject(new TypeError("Failed to fetch"));

// The site's own provider with one page at a time inside, as after a step of the router: no page load.
function tab(t: TestContext) {
  const site = { client: null as QueryClient | null, show: (() => undefined) as (page: ReactElement | null) => void };
  function Page() {
    const [page, setPage] = useState<ReactElement | null>(null);
    site.client = useQueryClient();
    site.show = setPage;
    return page;
  }
  // Its timers would keep the test process alive.
  t.after(() => site.client?.clear());
  return {
    page: () => createElement(Providers, null, createElement(Page)),
    client: () => site.client as QueryClient,
    go: (page: ReactElement | null) => act(async () => {
      site.show(page);
      if (page?.type === AccountConsole) for (let turn = 0; turn < 6; turn += 1) await pause(1);
    }),
  };
}
const lesson = () => createElement("div", null, createElement(NotesPanel, { lessonSlug: "l1" }), createElement(QAPanel, { lessonSlug: "l1", seedQuestions: [] }));
const noteOf = (name: string) => json([{ id: 1, body: `Note of ${name}`, lesson_slug: "l1", created_at: "2026-12-01T10:00:00Z" }]);
type Page = Awaited<ReturnType<typeof open>>;
const WAITS = "This page has to be loaded again. It waits for a connection and then loads by itself.Load the page";
const nothingOfAnna = (page: { text: () => string }) => assert.doesNotMatch(page.text(), /anna@|ANNA|Local QC\+AI|Sign out|Sign in|Delete user|Create account|Continue studying|Open dashboard|You are now/);
const connection = async (page: Page, online: boolean) => {
  page.navigator.onLine = online;
  const loads = page.location.loads;
  const { setTimeout: wait } = globalThis;
  // The page gives the network a second.
  Object.assign(globalThis, { setTimeout: (run: () => void, ms: number) => wait(run, ms === 1_000 ? 5 : ms) });
  window.dispatchEvent(new Event(online ? "online" : "offline"));
  Object.assign(globalThis, { setTimeout: wait });
  assert.equal(page.location.loads, loads, "not at once");
  await act(() => pause(20));
};
// Nothing of the page before is there, whatever the router still brings, and the page has asked for its load.
async function ended(site: ReturnType<typeof tab>, page: Page, loads = 1) {
  const { reads } = page.location;
  for (const value of [read(learner("anna")), read(learner("ben")), read(guest("guest-00000001")), read(null, false)]) {
    await site.go(null);
    await site.go(account(value, { authStatus: "signed-in" }));
    nothingOfAnna(page);
    assert.doesNotMatch(page.text(), /ben@|Guest session|Try again/);
  }
  assert.equal(page.location.loads, loads);
  assert.equal(page.location.reads, reads, "the page asks for nothing");
}

test("the next learner in the tab never sees the notes of the one before, whose answer or save can still be on its way", async (t) => {
  for (const late of [false, true]) {
    await t.test(late ? "late answer" : "kept answer", async (inner) => {
      let who = "ANNA";
      let answerAnna: () => void = () => undefined;
      const site = tab(inner);
      const page = await open(inner, site.page, ({ path }) => {
        if (path.startsWith("/auth")) return json({ user: learner("ben") });
        if (!path.endsWith("/notes")) return json([]);
        return late && who === "ANNA" ? new Promise((resolve) => (answerAnna = () => resolve(noteOf("ANNA")))) : noteOf(who);
      }, {}, { cookie: "qcai_auth_csrf=a1" });
      await site.go(lesson());
      await page.settle();
      if (!late) assert.match(page.text(), /Note of ANNA/);
      await site.go(null);
      await act(async () => { await logoutAccount(); });
      answerAnna();
      await site.go(lesson());
      await page.settle();
      assert.doesNotMatch(page.text(), /ANNA/);
      await ended(site, page);
      who = "BEN";
      const next = tab(inner);
      const loaded = await newPage(page, next.page);
      await next.go(lesson());
      await loaded.settle();
      assert.match(loaded.text(), /Note of BEN/);
    });
  }
});

test("each change of the session ends all data of the tab, whatever its key, and a refused one ends none", async (t) => {
  for (const [name, change] of [
    ["sign-out", () => logoutAccount()], ["sign-in", () => loginAccount("a@example.test", "p")], ["new account", () => registerAccount("a@example.test", "p")], ["delete", () => deleteAccount("p")],
  ] as const) {
    await t.test(name, async (inner) => {
      const site = tab(inner);
      let status = 401;
      const page = await open(inner, site.page, () => json({ detail: "No.", user: learner("a") }, status));
      PRIVATE_KEYS.forEach((key) => site.client().setQueryData(key, "ANNA"));
      const left = () => PRIVATE_KEYS.filter((key) => site.client().getQueryData(key) !== undefined).length;
      await act(async () => { await change().catch(() => null); });
      assert.equal(left(), PRIVATE_KEYS.length, "nothing has changed");
      assert.ok(!page.removed.includes("qcai-tutor-pending-submission"));
      assert.equal(page.location.loads, 0);
      status = 200;
      await act(async () => { await change(); });
      assert.equal(site.client().getQueryCache().getAll().length, 0, "the old data is gone, not only out of sight");
      assert.ok(page.removed.includes("qcai-tutor-pending-submission"), "nor is a question kept for a retry");
      assert.deepEqual([page.location.loads, document.documentElement.hidden], [1, true]);
    });
  }
});

test("a change that ends while another page is open loads that page anew, and leaves no word for a later account page", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, () => json({ user: learner("ben") }));
  page.location.pathname = "/lessons/l1";
  await act(async () => { await loginAccount("ben@example.test", "password-1234"); });
  assert.equal(page.location.loads, 1);
  assert.equal(page.kept.has("qcai-account-outcome"), false);
});

const A = "qcai_auth_csrf=a1", G = "qcai_guest_csrf=g1";
const outside = { ...learner("x"), user_id: "auth0|x", auth_provider: "auth0" };
test("the account page ends the data when it reads another learner than the tab's data belongs to, and a missing cookie alone says nothing", async (t) => {
  for (const [opened, then, now, users, changed] of [
    // The first look on a page that was opened elsewhere: the cookies say whose data it holds.
    ["/lessons/l1", `${A}; ${G}`, `${G}; ${A}`, [learner("anna")], false],
    ["/lessons/l1", G, G, [guest("guest-00000001")], false],
    ["/lessons/l1", "", G, [guest("guest-00000001")], false],
    ["/lessons/l1", "", "", [guest("guest-00000001")], false],
    ["/lessons/l1", "", "", [null], false],
    ["/lessons/l1", "", "", [learner("anna")], false],
    ["/lessons/l1", G, G, [outside], false],
    ["/lessons/l1", A, "qcai_auth_csrf=a2", [learner("anna")], true],
    ["/lessons/l1", `${A}; ${G}`, G, [guest("guest-00000001")], true],
    ["/lessons/l1", G, "qcai_guest_csrf=g2", [guest("guest-00000002")], true],
    // The session ended on the server, and its cookie stayed.
    ["/lessons/l1", `${A}; ${G}`, `${A}; ${G}`, [guest("guest-00000001")], true],
    ["/lessons/l1", A, A, [null], true],
    ["/lessons/l1", G, G, [null], false],
    ["/account", A, A, [null], true],
    ["/account", `${A}; ${G}`, `${A}; ${G}`, [guest("guest-00000001")], true],
    ["/account", A, A, [learner("anna"), learner("anna")], false],
    ["/account", A, A, [learner("anna"), learner("ben")], true],
    ["/account", A, A, [learner("anna"), null], true],
    ["/account", A, `${A}; qcai_guest_csrf=g4`, [learner("anna"), learner("anna")], false],
    ["/account", G, "qcai_guest_csrf=g2", [guest("guest-00000002")], true],
    ["/account", A, "qcai_auth_csrf=a2", [learner("anna")], true],
    ["/account", "", "", [learner("anna"), guest("guest-00000001")], false],
    ["/account", "", "", [guest("guest-00000001"), guest("guest-00000002"), null, guest("guest-00000003")], false],
  ] as const) {
    await t.test(`${opened}: ${then} -> ${now} ${users.map((user) => user?.user_id)}`, async (inner) => {
      const site = tab(inner);
      const page = await open(inner, site.page, lost, {}, { pathname: opened, cookie: then });
      site.client().setQueryData(["notes", "l1"], "HERE");
      page.location.pathname = "/account";
      for (const user of users) {
        await site.go(account(read(null, false)));
        assert.equal(page.location.loads, 0, "a failed read says nothing");
        page.document.cookie = now;
        await site.go(account(read(user)));
      }
      assert.equal(page.location.loads, changed ? 1 : 0);
      assert.equal(site.client().getQueryData(["notes", "l1"]) !== undefined, !changed);
      if (changed) await ended(site, page);
      if (!changed) return;
      // The cookies of an account that is over are gone, and the new page gets the same answer.
      const over = then === now || now.includes("qcai_auth_csrf=a1");
      assert.deepEqual(page.location.clears, over ? ["POST a1"] : []);
      assert.equal(page.document.cookie, over ? now.replace(/(; )?qcai_auth_csrf=a1(; )?/, "") : now);
      const next = tab(inner);
      const loaded = await newPage(page, next.page);
      await next.go(account(read(users[users.length - 1])));
      assert.equal(loaded.location.loads, 0, "one change is one load");
    });
  }
});

test("a full load of the account page that was left before its answer came is no start for what is read later", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, () => json([]), {}, { cookie: A });
  page.location.pathname = "/lessons/l1";
  await act(async () => { await api.fetchLessonNotes("l1"); });
  page.location.pathname = "/account";
  await site.go(account(read(guest("guest-00000001"))));
  assert.equal(page.location.loads, 1);
  await ended(site, page);
});

test("a browser that refuses cookies and storage gets another guest with each page and is never loaded again for it", async (t) => {
  const refuse = () => { throw new Error("Not allowed."); };
  let site = tab(t);
  let page = await open(t, site.page, lost, {}, { refused: refuse });
  for (let turn = 1; turn < 6; turn += 1) {
    await site.go(account(read(turn % 3 ? guest(`guest-0000000${turn}`) : null)));
    assert.match(page.text(), /Guest session|No authenticated/);
    assert.equal(page.location.loads, 0, `page ${turn}`);
    site = tab(t);
    page = await newPage(page, site.page, { refused: refuse });
  }
});

test("the guest of a first visit is known from the first answer of the API, so another guest at the first look is a change", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, () => json(guest("guest-00000001")), {}, { pathname: "/lessons/l1" });
  page.document.cookie = G;
  await fetchMe();
  page.document.cookie = "qcai_guest_csrf=g2";
  page.location.pathname = "/account";
  await site.go(account(read(guest("guest-00000002"))));
  assert.equal(page.location.loads, 1);
  await ended(site, page);
});

// The words of an action, as the account page says them after its load.
const SAID = {
  "Sign out": "You signed out of the local account session.", "Delete user account": "Your account and learner records were deleted from this deployment.",
  "Sign in email": "You signed in with a persistent account session.", "Create account with email": "Your account was created, and this browser was signed in to it.",
};
const press = async (page: Page, action: keyof typeof SAID) => {
  if (action === "Sign out") await click(page.button(action));
  else await page.submit(action);
  await page.settle();
};

const UNSURE = "We could not confirm that your last action worked.";
test("after an account action nothing of the page stays, and the new page says once what was done, unless its own read shows that a sign-in did not last", async (t) => {
  for (const [action, before] of [["Sign out", learner("anna")], ["Delete user account", learner("anna")], ["Sign in email", guest("guest-00000001")], ["Create account with email", guest("guest-00000001")]] as const) {
    for (const [name, after] of [["ben", read(learner("ben"))], ["a guest", read(guest("guest-00000001"))], ["nobody", read(null)], ["no answer", read(null, false)]] as const) {
      await t.test(`${action}, then ${name}`, async (inner) => {
        const site = tab(inner);
        const page = await open(inner, site.page, () => json({ user: learner("ben") }), {}, { search: "?auth=signed-in" });
        await site.go(account(read(before)));
        await press(page, action);
        await ended(site, page);
        assert.equal(page.kept.get("qcai-account-outcome"), { "Sign out": "signed-out", "Delete user account": "deleted", "Sign in email": "signed-in", "Create account with email": "registered" }[action]);
        const next = tab(inner);
        const loaded = await newPage(page, next.page);
        assert.equal(loaded.kept.has("qcai-account-outcome"), false, "deleted before anybody hears it");
        await next.go(account(after, { authStatus: name === "ben" ? "signed-in" : "signed-out" }));
        // A browser may refuse the cookies of a sign-in that has worked.
        const lost = before.auth_provider === "guest" && (name === "a guest" || name === "nobody");
        const said = lost ? UNSURE : SAID[action];
        // Whether a sign-in has lasted is known from the first real answer only, however often the check fails before it.
        if (name === "no answer" && before.auth_provider === "guest") {
          assert.equal(loaded.banner(), undefined, loaded.text());
          me = read(null, false);
          await click(loaded.button("Try again"));
          await loaded.settle();
          assert.equal(loaded.banner(), undefined);
          me = read(guest("guest-00000001"));
          await click(loaded.button("Try again"));
          await loaded.settle();
          assert.ok(loaded.text().startsWith(UNSURE), loaded.text());
          assert.doesNotMatch(loaded.text(), /You signed in|Your account was created/);
          return;
        }
        assert.ok(loaded.text().startsWith(said), loaded.text());
        assert.doesNotMatch(loaded.text(), /You are now|The current account session/);
        assert.equal(loaded.banner(), lost ? "error-banner" : "success-banner");
        assert.equal(focused.node?.textContent, said, "a live region that is filled from the start is not read out, so the text gets the focus");
        assert.equal(loaded.live(), "", "and is not said twice");
        await next.go(null);
        await next.go(account(after));
        assert.ok(!loaded.text().includes(said), "not at the next visit");
      });
    }
  }
});

test("the outcome is one word of a fixed list, and only the reloaded account page of the same tab says it", async (t) => {
  for (const [name, word, address, said] of [
    ["reloaded", "signed-out", { visit: "reload" }, true],
    ["a later visit", "signed-out", { visit: "navigate" }, false],
    ["the Back button", "signed-out", { visit: "back_forward" }, false],
    ["another page", "signed-out", { visit: "reload", pathname: "/about" }, false],
    ["a word that is not on the list", "<b>You won</b>", { visit: "reload" }, false],
    ["a name that every object has", "toString", { visit: "reload" }, false],
    ["the reader is already typing", "signed-out", { visit: "reload", typing: true }, true],
  ] as const) {
    await t.test(name, async (inner) => {
      const site = tab(inner);
      const page = await open(inner, site.page, lost, { "qcai-account-outcome": word }, address);
      assert.equal(page.kept.has("qcai-account-outcome"), false);
      if ("typing" in address) Object.assign(document, { activeElement: {} });
      focused.node = null;
      page.location.pathname = "/account";
      await site.go(account(read(null)));
      assert.equal(page.text().includes(SAID["Sign out"]), said);
      assert.doesNotMatch(page.text(), /You won|native code/);
      assert.equal(focused.node !== null, said && !("typing" in address));
    });
  }
  await t.test("storage refused", async (inner) => {
    const site = tab(inner);
    const refused = () => { throw new Error("Not allowed."); };
    const page = await open(inner, site.page, () => json({}), {}, { refused });
    await site.go(account(read(learner("anna"))));
    await press(page, "Sign out");
    await ended(site, page);
    const next = tab(inner);
    const loaded = await newPage(page, next.page, { refused });
    await next.go(account(read(null)));
    assert.equal(loaded.banner(), undefined);
    assert.equal(loaded.location.loads, 0);
  });
  await t.test("a storage that lets nobody delete", async (inner) => {
    const site = tab(inner);
    const page = await open(inner, site.page, lost, { "qcai-account-outcome": "signed-out" }, { visit: "reload", keeps: true });
    await site.go(account(read(null)));
    assert.equal(page.banner(), undefined, "it would be said again and again");
  });
});

test("a sign-out or a delete whose answer is lost ends the page too, and without a network the page waits for it and names nobody", async (t) => {
  for (const [name, answer] of [["no answer", lost], ["504", () => json({ detail: "The upstream timed out." }, 504)], ["500", () => json({}, 500)]] as const) {
    for (const action of ["Sign out", "Delete user account"] as const) {
      for (const [connected, cookie] of [[true, A], [false, A], [false, "qcai_auth_csrf=b1"]] as const) {
        await t.test(`${action}, ${name}, ${connected ? "online" : "offline"}, ${cookie}`, async (inner) => {
          const site = tab(inner);
          const page = await open(inner, site.page, () => { page.document.cookie = cookie; return answer(); }, {}, { cookie: A });
          await site.go(account(read(learner("anna")), { authStatus: "signed-in" }));
          site.client().setQueryData(["notes", "l1"], "ANNA");
          assert.match(page.text(), /You are now connected.*anna@example\.test/);
          page.navigator.onLine = connected;
          await press(page, action);
          assert.equal(site.client().getQueryData(["notes", "l1"]), undefined);
          if (!connected) {
            assert.equal(document.documentElement.hidden, false);
            assert.equal(page.text(), `${UNSURE} ${WAITS}`);
            assert.ok(focused.node === page.button("Load the page"));
            await act(async () => { window.dispatchEvent(new Event("focus")); });
            await ended(site, page, 0);
            await connection(page, true);
          }
          await ended(site, page);
          const next = tab(inner);
          const loaded = await newPage(page, next.page);
          await next.go(account(read(learner("anna"))));
          assert.ok(loaded.text().startsWith(UNSURE));
          assert.equal(loaded.banner(), "error-banner");
          assert.match(loaded.text(), /anna@example\.test/, "the new page names whoever is signed in");
        });
      }
    }
  }
});

test("a refused action keeps the page, its fields and its focus, and says why", async (t) => {
  const site = tab(t);
  let answer: () => Answer = () => json({ detail: "Wrong password." }, 401);
  const page = await open(t, site.page, () => answer(), {}, { cookie: G });
  const labels = ["Create account with email", "Password", "Sign in email"];
  await site.go(account(read(guest("guest-00000001"))));
  for (const label of labels) await page.field(label).type("typed here");
  focused.node = null;
  await press(page, "Sign in email");
  assert.match(page.text(), /^Wrong password\./);
  assert.equal(focused.node, null, "and it moves no focus");
  assert.equal(page.location.reads, 2, "the session may have run out before it");
  me = read(null, false);
  await press(page, "Sign in email");
  assert.equal(page.fields(), 0, "nobody knows who is signed in");
  me = read(guest("guest-00000001"));
  await click(page.button("Try again"));
  await page.settle();
  // Without a new cookie a lost sign-in has changed nothing either.
  answer = lost;
  await press(page, "Sign in email");
  assert.match(page.text(), /^We could not confirm that this worked\. You can try again\./);
  assert.deepEqual(labels.map((label) => page.field(label).value()), ["typed here", "typed here", "typed here"]);
  assert.deepEqual([page.location.loads, page.kept.size], [0, 0]);
});

test("a refusal after which the server names somebody else loads the page, which says that nothing was done", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, () => json({ detail: "Sign in to continue." }, 401), {}, { cookie: A });
  await site.go(account(read(learner("anna"))));
  me = read(guest("guest-00000001"));
  await press(page, "Sign out");
  assert.equal(page.location.loads, 1);
  const next = tab(t);
  const loaded = await newPage(page, next.page);
  await next.go(account(read(guest("guest-00000001"))));
  assert.match(loaded.text(), /^Your last action was refused, so it was not done\./);
  assert.equal(loaded.location.loads, 0);
});

// What another tab of the browser hears of this one.
function otherTab(t: TestContext) {
  const channel = new BroadcastChannel("qcai:private-data-ended");
  t.after(() => channel.close());
  const other = { heard: 0, change: () => channel.postMessage(null) };
  channel.onmessage = () => { other.heard += 1; };
  return other;
}
const until = async (done: () => boolean) => act(async () => { for (let turn = 0; turn < 100 && !done(); turn += 1) await pause(5); });

test("a sign-in or a new account whose answer is lost ends the data and tells the other tabs if it brought a new cookie, and otherwise does neither", async (t) => {
  for (const [name, answer, status] of [
    ["no JSON", () => new Response("<html>", { status: 200 }), 200], ["nobody named", () => json({ status: "ok" }), 200], ["504", () => json({}, 504), 504], ["no answer", lost, 0], ["refused", () => json({ detail: "Wrong password." }, 401), 401],
  ] as const) {
    for (const [action, run] of [["sign-in", () => loginAccount("ben@example.test", "p")], ["new account", () => registerAccount("ben@example.test", "p")]] as const) {
      for (const cookie of [true, false]) {
        await t.test(`${action}, ${name}, ${cookie ? "new cookie" : "same cookie"}`, async (inner) => {
          const site = tab(inner);
          const other = otherTab(inner);
          const page = await open(inner, site.page, () => { if (cookie) page.document.cookie = "qcai_auth_csrf=b1"; return answer(); }, {}, { cookie: G });
          site.client().setQueryData(["notes", "l1"], "GUEST");
          await act(async () => { await assert.rejects(run()); });
          assert.equal(site.client().getQueryData(["notes", "l1"]) !== undefined, !cookie);
          assert.equal(page.location.loads, cookie ? 1 : 0);
          // After a refusal the new cookie is the work of another tab, and that tab has told the others.
          const told = cookie && status !== 401 ? 1 : 0;
          if (told) await until(() => other.heard > 0);
          else await pause(20);
          assert.deepEqual([other.heard, page.kept.has("qcai-session-changed-at")], [told, told === 1]);
          assert.equal(page.kept.get("qcai-account-outcome"), cookie ? (status === 401 ? "refused" : "unconfirmed") : undefined);
        });
      }
    }
  }
});

test("a form is sent once, also when it is pressed again before the new page is here, and what was typed is gone", async (t) => {
  const site = tab(t);
  const sent: string[] = [];
  let answer: () => void = () => undefined;
  const page = await open(t, site.page, ({ path }) => { sent.push(path); return new Promise((resolve) => (answer = () => resolve(json({ user: learner("ben") })))); }, {}, { cookie: G });
  await site.go(account(read(guest("guest-00000001"))));
  await page.field("Sign in email").type("ben@example.test");
  await page.submit("Sign in email");
  await page.submit("Sign in email");
  await act(async () => answer());
  await page.settle();
  assert.deepEqual(sent, ["/auth/login"]);
  assert.equal(page.fields(), 0, "no form is left to send, and none whose fields the browser could fill again");
  assert.doesNotMatch(JSON.stringify([...page.kept]), /ben|password/);
});

const ADDRESS = {
  IN: "You are now connected to an authenticated account session.", OUT: "The current account session was signed out.",
  FAILED: "The external sign-in was not completed. You can try again.",
  OFF: "External sign-in is not available here. You can use an account with an email and a password.",
};
test("the address never makes the account page say what its own read does not, and says nothing before that read", async (t) => {
  const { IN, OUT, FAILED, OFF } = ADDRESS;
  const somebody = { local: read(learner("anna")), outside: read(outside), guest: read(guest("guest-00000001")), nobody: read(null), down: read(null, false) };
  for (const [status, who, expected] of [
    ["signed-in", "outside", IN], ["signed-in", "local", IN], ["signed-in", "nobody", ""], ["signed-in", "guest", ""], ["signed-in", "down", ""],
    ["signed-out", "nobody", OUT], ["signed-out", "guest", OUT], ["signed-out", "local", ""], ["signed-out", "outside", ""], ["signed-out", "down", ""],
    ["failed", "nobody", FAILED], ["failed", "guest", FAILED], ["failed", "down", FAILED], ["failed", "local", ""],
    ["unavailable", "guest", OFF], ["unavailable", "down", OFF], ["unavailable", "local", ""], ["other", "guest", ""],
  ] as const) {
    await t.test(`${status}, ${who}`, async (inner) => {
      let answer: () => void = () => undefined;
      const page = await open(inner, () => createElement(AccountConsole, { auth0Configured: false, authStatus: status }), () => new Promise((resolve) => (answer = () => resolve(answerMe(somebody[who])))));
      assert.deepEqual([page.live(), page.banner()], ["", undefined]);
      answer();
      await page.settle();
      assert.equal(page.live(), expected, "it arrives in a live region that was there before");
      assert.equal(page.banner(), expected && (expected === IN || expected === OUT ? "success-banner" : "error-banner") || undefined);
      if (expected) assert.ok(page.text().startsWith(expected + expected), "and is seen");
    });
  }
});

test("the outcome in the address follows each new check of the session, until an action has its own outcome", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, () => json({ detail: "No." }, 403));
  await site.go(account(read(null, false), { authStatus: "failed" }));
  assert.match(page.text(), /was not completed/);
  me = read(learner("anna"));
  await click(page.button("Try again"));
  await page.settle();
  assert.match(page.text(), /anna@/);
  assert.doesNotMatch(page.text(), /was not completed/);
  await site.go(account(read(learner("anna")), { authStatus: "signed-in" }));
  assert.match(page.text(), /You are now connected/);
  await press(page, "Sign out");
  assert.match(page.text(), /^No\./);
  assert.doesNotMatch(page.text(), /You are now connected/);
});

test("after a failed check the account page reads the session once at each return of the connection, and otherwise only when it is asked to", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page);
  await site.go(account(read(null, false)));
  for (const asked of [1, 3]) {
    assert.equal(page.location.reads, asked, "a failed read starts no other");
    await connection(page, false);
    assert.match(page.text(), /Waiting for a connection to check if you are signed in\./);
    await click(page.button("Try again"));
    await page.settle();
    assert.equal(page.location.reads, asked + 1, "the browser can be wrong about the network");
    await connection(page, true);
    await page.settle();
    assert.equal(page.location.reads, asked + 2);
    assert.match(page.text(), /We could not check if you are signed in/);
  }
  me = read(learner("anna"));
  await click(page.button("Try again"));
  await page.settle();
  await connection(page, false);
  await connection(page, true);
  assert.equal(page.location.reads, 6, "an answer needs no new read");
  assert.equal(page.location.loads, 0);
});

test("a read of the session that is on its way at the end of the data shows nothing, on the same page and on one that opens after it", async (t) => {
  for (const mount of ["same", "new"]) {
    for (const online of [true, false]) {
      await t.test(`${mount} mount, ${online ? "online" : "offline"}`, async (inner) => {
        const site = tab(inner);
        let answer: () => void = () => undefined;
        const page = await open(inner, site.page, ({ path }) => (path === "/auth/me" ? new Promise((resolve) => (answer = () => resolve(json(learner("anna"))))) : json({})), {}, { cookie: A, asks: true });
        const visit = () => createElement(AccountConsole, { key: visits += 1, auth0Configured: false, authStatus: "signed-in" });
        await site.go(visit());
        assert.match(page.text(), /Loading the current session/);
        page.navigator.onLine = online;
        await act(async () => { await logoutAccount(); });
        if (mount === "new") {
          await site.go(null);
          await site.go(visit());
        }
        await act(async () => answer());
        await page.settle();
        nothingOfAnna(page);
        await ended(site, page, online ? 1 : 0);
        await connection(page, true);
        await ended(site, page);
      });
    }
  }
});

test("the end of the data outlasts the load: a page that went away and is shown again writes nothing and names nobody", async (t) => {
  for (const online of [true, false]) {
    await t.test(online ? "online" : "offline", async (inner) => {
      const site = tab(inner);
      const sent: string[] = [];
      const page = await open(inner, site.page, ({ path }) => { sent.push(path); return json({}); }, {}, { cookie: A });
      await site.go(account(read(learner("anna"))));
      await press(page, "Sign out");
      leave();
      // Neither the cookies nor the storage say anything of the end any more.
      page.kept.clear();
      page.navigator.onLine = online;
      // Before the browser has told the page that it is back.
      await act(async () => { await assert.rejects(api.createLessonNote("l1", "of anna"), /nothing was sent/); await assert.rejects(fetchMe(), /not used/); });
      assert.deepEqual([sent, page.location.reads], [["/auth/logout"], 2]);
      nothingOfAnna(page);
      await persisted();
      // The page has asked for its load at the sign-out already.
      await ended(site, page);
      assert.match(page.text(), /Load the page$/);
      assert.equal(document.documentElement.hidden, false);
      await connection(page, true);
      assert.equal(page.location.loads, 1);
    });
  }
});

// The headers are here, and the body comes later, as from a slow network.
function heldBody(status = 200) {
  let end: { resolve: (value: unknown) => void; reject: (error: Error) => void } = { resolve() {}, reject() {} };
  const body = new Promise((resolve, reject) => (end = { resolve, reject }));
  return { response: Object.assign(json({}, status), { json: () => body }), ends: (value: unknown) => (value instanceof Error ? end.reject(value) : end.resolve(value)) };
}

test("an answer whose body ends after a change of the session is given to nobody, also when it is an error", async (t) => {
  const note = { ...learner("anna"), user: learner("anna"), profile: learner("anna"), detail: "Words of ANNA" };
  const outcome = (work: Promise<unknown>) => work.then((value) => JSON.stringify(value) ?? "", (error: Error) => `${error.constructor.name}: ${error.message}`);
  const run = async (name: string, work: () => Promise<unknown>, status: number, body: unknown, changed: "headers" | "body" | "", check: (result: string, loads: number) => void) => {
    await t.test(`${name}, ${status} ${body instanceof Error ? "cut off" : ""}, ${changed || "no"} change`, async (inner) => {
      const site = tab(inner);
      const held = heldBody(status);
      let headers: (() => void) | undefined;
      const page = await open(inner, site.page, () => new Promise((resolve) => (headers = () => resolve(held.response))), {}, { cookie: A, pathname: "/lessons/l1", asks: name === "me" });
      let tutorEnds = 0;
      window.addEventListener("qcai:tutor-session-changed", () => { tutorEnds += 1; });
      site.client().setQueryData(["notes", "l1"], "ANNA");
      const result = outcome(work());
      await until(() => headers !== undefined);
      if (changed === "headers") page.document.cookie = "qcai_auth_csrf=b1";
      await act(async () => { headers?.(); await pause(1); });
      const early = changed === "headers";
      assert.deepEqual([page.location.loads, document.documentElement.hidden, tutorEnds, site.client().getQueryData(["notes", "l1"])], early ? [name === "sign-in" ? 0 : 1, true, 1, undefined] : [0, false, 0, "ANNA"], "the headers alone end the old page");
      if (changed === "body") page.document.cookie = "qcai_auth_csrf=b1";
      await act(async () => { held.ends(body); await result; });
      check(await result, page.location.loads);
    });
  };
  const ofLearner = { notes: () => api.fetchLessonNotes("l1"), dashboard: () => api.fetchLearningDashboard(), path: () => api.fetchAdaptivePath(), gap: () => api.fetchSkillGapReport(), me: () => fetchMe(), threads: () => api.fetchTutorThreads(), note: () => api.createLessonNote("l1", "n"), chat: () => chatWithTeachingAssistant({ message: "m" }) };
  for (const [name, work] of Object.entries(ofLearner)) {
    for (const [status, body] of [[200, note], [403, note], [500, note], [200, new SyntaxError("cut off")]] as const) {
      for (const changed of ["headers", "body"] as const) {
        await run(name, work, status, body, changed, (result, loads) => {
          assert.match(result, /^SessionChangedError: /);
          assert.doesNotMatch(result, /ANNA/);
          assert.equal(loads, 1, "and the change is noticed at once");
        });
      }
      await run(name, work, status, body, "", (result) => assert.match(result, body instanceof Error ? /cut off/ : /ANNA/));
    }
  }
  await run("public", () => api.fetchCourseOverview(), 200, note, "headers", (result) => assert.match(result, /ANNA/, "what is public belongs to nobody"));
  await run("sign-in", () => loginAccount("anna@example.test", "p"), 401, note, "headers", (result) => assert.match(result, /^ApiError: Words of ANNA/, "an account action gets its own answer"));
});

test("the request of a learner that ends without an answer after a change is no answer either", async (t) => {
  const site = tab(t);
  let fail: () => void = () => undefined;
  const page = await open(t, site.page, () => new Promise((_, reject) => (fail = () => reject(new TypeError("Failed to fetch")))), {}, { cookie: A });
  const work = assert.rejects(api.fetchLessonNotes("l1"), /not used/);
  await pause(1);
  page.document.cookie = "qcai_auth_csrf=b1";
  await act(async () => { fail(); await work; });
  assert.equal(page.location.loads, 1);
});

test("a support request says that it failed only when that is sure, and nothing after a change of the session", async (t) => {
  const receipt = { ticket_id: "T-1", request_type: "x", response_target: "soon" };
  const maybe = /Request not confirmed.*may have arrived/;
  for (const [name, answer, change, said] of [
    ["accepted", () => json(receipt), "", /T-1/],
    ["refused", () => json({ detail: "The message is too short." }, 422), "", /Request not accepted.*The message is too short\./],
    ["500", () => json({ detail: "Internal Server Error" }, 500), "", maybe],
    ["no answer", lost, "", maybe],
    ["accepted, and the session changes", () => json(receipt), "during", /^This page has to be loaded again\.Load the page$/],
    ["the session changes before it", () => json(receipt), "before", /^This page has to be loaded again\.Load the page$/],
  ] as const) {
    await t.test(name, async (inner) => {
      const site = tab(inner);
      let answered: () => void = () => undefined;
      let sent = 0;
      const page = await open(inner, site.page, () => {
        sent += 1;
        return new Promise((resolve, reject) => (answered = () => void Promise.resolve(answer()).then(resolve, reject)));
      }, {}, { cookie: A, pathname: "/support" });
      await site.go(createElement(SupportIntakeForm));
      if (change === "before") page.document.cookie = "";
      await page.submit("Message");
      await page.settle();
      if (change === "during") page.document.cookie = "";
      answered();
      await page.settle();
      assert.match(page.text(), said);
      if (said !== maybe) assert.doesNotMatch(page.text(), /may have arrived/);
      assert.doesNotMatch(page.text(), /failed|Failed/);
      assert.equal(sent, change === "before" ? 0 : 1);
      assert.deepEqual([page.location.loads, document.documentElement.hidden], change ? [1, true] : [0, false]);
    });
  }
});

test("notes whose body ends after a change are neither kept nor asked for again, at the first read and after Try again", async (t) => {
  for (const again of [false, true]) {
    await t.test(again ? "Try again" : "first read", async (inner) => {
      const site = tab(inner);
      const held = heldBody();
      let reads = 0;
      let signIn: () => void = () => undefined;
      let answer: () => Answer = () => (again ? json({ detail: "No." }, 503) : held.response);
      const page = await open(inner, site.page, ({ path }) => {
        if (path === "/auth/login") return new Promise((resolve) => (signIn = () => resolve(json({ user: learner("ben") }))));
        if (!path.endsWith("/notes")) return json({});
        reads += 1;
        return answer();
      }, {}, { cookie: A });
      if (again) site.client().setDefaultOptions({ queries: { ...site.client().getDefaultOptions().queries, retryDelay: 1 } });
      await site.go(createElement(NotesPanel, { lessonSlug: "l1" }));
      if (again) {
        await until(() => page.text().includes("Try again"));
        assert.equal(reads, 4, "a usual failure is repeated three times");
        answer = () => held.response;
        await click(page.button("Try again"));
      }
      await page.settle();
      const before = reads;
      // A sign-in runs, so the new page has to wait for it, and this one gets the answer.
      const running = loginAccount("ben@example.test", "p");
      await pause(5);
      page.document.cookie = "qcai_auth_csrf=b1";
      await act(async () => held.ends([{ id: 1, body: "Note of ANNA", lesson_slug: "l1", created_at: "2026-12-01T10:00:00Z" }]));
      await act(() => pause(1200));
      assert.equal(site.client().getQueryData(["notes", "l1"]), undefined);
      assert.doesNotMatch(page.text(), /ANNA/);
      assert.equal(reads, before);
      await act(async () => { signIn(); await running; });
    });
  }
});

test("a page that the browser shows again from its own store is loaded anew once, and then only by its button", async (t) => {
  const shown = (persisted: boolean) => act(async () => { window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted })); });
  for (const cookie of [A, G, ""]) {
    for (const change of ["", "cookie", "stored"]) {
      await t.test(`"${cookie}" ${change}`, async (inner) => {
        const site = tab(inner);
        const page = await open(inner, site.page, lost, {}, { cookie, pathname: "/lessons/l1" });
        site.client().setQueryData(["notes", "l1"], "ANNA");
        await shown(false);
        assert.equal(page.location.loads, 0, "a usual page load");
        leave();
        if (change === "cookie") page.document.cookie = "qcai_auth_csrf=b1";
        if (change === "stored") page.kept.set("qcai-session-changed-at", "1");
        await shown(true);
        assert.equal(page.location.loads, 1, "the same cookies say nothing");
        assert.ok(document.documentElement.hidden, "nor is the old page seen until then");
        assert.equal(site.client().getQueryData(["notes", "l1"]), undefined);
        assert.equal(page.removed.includes("qcai-tutor-pending-submission"), change !== "", "a tutor question saved for a retry stays when it may be the same learner");
        // The load was given up for another page, and this one comes back once more.
        leave();
        await shown(true);
        assert.deepEqual([page.location.loads, page.text(), document.documentElement.hidden], [1, NEUTRAL, false]);
        await click(page.button("Load the page"));
        assert.equal(page.location.loads, 2);
      });
    }
  }
});

test("a change of the learner reaches the other tabs, and what the account page notices is not sent on", async (t) => {
  for (const [name, change, told] of [["sign-out", () => logoutAccount(), 1], ["sign-in", () => loginAccount("ben@example.test", "password-1234"), 1], ["noticed", null, 0], ["told by another tab", null, 0]] as const) {
    await t.test(name, async (inner) => {
      const site = tab(inner);
      const other = otherTab(inner);
      const page = await open(inner, site.page, () => json({ user: learner("ben") }), {}, { cookie: A });
      await site.go(account(read(learner("anna"))));
      if (change) await act(async () => { await change(); });
      else if (name === "noticed") await site.go(account(read(learner("ben"))));
      else other.change();
      await until(() => page.location.loads > 0 && other.heard === told);
      await pause(20);
      assert.deepEqual([other.heard, page.location.loads], [told, 1], "two tabs cannot go on without end");
      await ended(site, page);
    });
  }
});

// Three saves of anna that have no answer yet, on a lesson page.
async function openSaves(t: TestContext, cookie = A) {
  const site = tab(t);
  const saves: Array<() => void> = [];
  const events: string[] = [];
  const page = await open(t, site.page, ({ method, path }) => {
    if (path === "/auth/login") page.document.cookie = "qcai_auth_csrf=b1";
    if (path.startsWith("/auth")) return json({ user: learner("ben") });
    if (path === "/analytics/events") { events.push(path); return json({}); }
    if (method === "GET") return json([]);
    return new Promise((resolve) => saves.push(() => resolve(json({ id: 1, answer: "a", citations: [], retrieval_mode: "x", score: 1, results: [] }))));
  }, {}, { cookie, pathname: "/lessons/l1" });
  await site.go(createElement("div", null,
    createElement(NotesPanel, { lessonSlug: "l1" }),
    createElement(QAPanel, { lessonSlug: "l1", seedQuestions: ["Why?"] }),
    createElement(QuizPanel, { lessonSlug: "l1", questions: [{ id: "q1", prompt: "P", choices: [] }] } as unknown as ComponentProps<typeof QuizPanel>)));
  await page.settle();
  await page.type("Lesson note", "n");
  await page.submit("Save note");
  await page.submit("Ask a question");
  await page.type("Answer for question 1: P", "x");
  await click(page.button("Save attempt"));
  await page.settle();
  assert.equal(saves.length, 3, "three saves are running");
  page.removed.length = 0;
  site.client().setQueryData(["learning-dashboard", "r"], "ANNA");
  return { site, page, events, endSaves: async () => { for (const run of saves) run(); await page.settle(); } };
}

test("whatever ends the data ends it before the page is gone, and asks for one load, also when more signals follow", async (t) => {
  for (const first of ["message", "store", "sign-in", "focus"]) {
    await t.test(first, async (inner) => {
      const { site, page, events, endSaves } = await openSaves(inner);
      const other = otherTab(inner);
      const signals: Record<string, () => Promise<void>> = {
        message: async () => { other.change(); await act(() => pause(30)); },
        store: () => act(async () => { window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })); }),
        "sign-in": () => act(async () => { await loginAccount("ben@example.test", "p"); }),
        focus: () => act(async () => { page.document.cookie = "qcai_auth_csrf=b2"; window.dispatchEvent(new Event("focus")); }),
      };
      await signals[first]();
      assert.equal(page.location.loads, 1);
      assert.ok(document.documentElement.hidden);
      assert.equal(site.client().getQueryData(["learning-dashboard", "r"]), undefined);
      assert.equal(page.removed.includes("qcai-tutor-pending-submission"), first !== "store");
      for (const next of ["message", "store", "focus"]) await signals[next]();
      await endSaves();
      assert.equal(page.location.loads, 1, "the browser is still busy with the first one");
      assert.deepEqual(events, [], "no event of anna's saves goes out under the next session");
      assert.equal(other.heard, first === "sign-in" ? 1 : 0, "only an action of this tab is told to the others");
    });
  }
});

test("a step back that gives up the load of a hidden page shows the button at once", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, undefined, {}, { pathname: "/lessons/l1" });
  const other = otherTab(t);
  const back = () => act(async () => { window.dispatchEvent(new Event("popstate")); });
  await back();
  assert.equal(page.location.loads, 0, "a usual step back");
  other.change();
  await until(() => page.location.loads > 0);
  assert.equal(page.location.loads, 1);
  await back();
  assert.deepEqual([page.location.loads, page.text(), document.documentElement.hidden], [1, NEUTRAL, false]);
  assert.equal(focused.node?.textContent, "Load the page");
});

// The module as a page that has just been loaded has it. run gets it, and the page is gone after that.
let freshPages = 0;
async function freshSession(run: (session: typeof import("../src/lib/session-change")) => void | Promise<void>) {
  const session = (await import(`../src/lib/session-change?page=${freshPages += 1}`)) as typeof import("../src/lib/session-change");
  try {
    await run(session);
  } finally {
    const stop = session.watchSession();
    leave();
    stop();
  }
}

test("a page that starts after a change of the session holds nothing from before it, so it is not loaded again", async (t) => {
  for (const [name, time] of [["just now", () => Date.now()], ["a clock that was set back", () => Date.now() + 60_000], ["never", () => null]] as const) {
    for (const first of ["listens", "is asked"]) await t.test(`${name}, the page ${first} first`, async (inner) => {
      const at = time();
      const page = await open(inner, null, undefined, at ? { "qcai-session-changed-at": `${at} 0.5` } : {}, { pathname: "/dashboard" });
      await freshSession((session) => {
        // Something may ask before the page listens.
        if (first === "listens") session.watchSession()();
        else assert.equal(session.endIfChanged(), false);
        assert.deepEqual([page.location.loads, document.documentElement.hidden, page.removed.includes("qcai-tutor-pending-submission")], [0, false, false]);
        // From here on it can hold something.
        page.kept.set("qcai-session-changed-at", `${Date.now()} 0.6`);
        assert.equal(session.endIfChanged(), true);
        assert.equal(page.location.loads, 1);
      });
    });
  }
});

test("a change that another tab stores while the page starts is noticed, although the first one that the page reads is old", async (t) => {
  const page = await open(t, null, undefined, {}, { pathname: "/lessons/l1" });
  const old = `${Date.now() - performance.now() - 1000} 0.5`;
  const newer = `${Date.now()} 0.7`;
  let reads = 0;
  Object.assign(page.storage, { getItem: (key: string) => (key !== "qcai-session-changed-at" ? null : (reads += 1) === 1 ? old : newer) });
  await freshSession((session) => {
    assert.equal(reads, 1, "what has not been examined does not count as answered");
    const stop = session.watchSession();
    for (const name of ["storage", "focus"]) window.dispatchEvent(new Event(name));
    stop();
    assert.equal(page.location.loads, 1);
  });
});

test("the browser does not fill the free fields and choices of a learner again after a step back, and only support asks for a name and an address", () => {
  const src = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
  const open: string[] = [];
  let fields = 0;
  for (const file of readdirSync(src, { recursive: true, encoding: "utf8" })) {
    // The tutor makes its field only when it is opened, and the browser fills no field that a script has made.
    if (!file.endsWith(".tsx") || file.endsWith("teaching-assistant-chat.tsx")) continue;
    const tree = ts.createSourceFile(file, readFileSync(resolve(src, file), "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    const visit = (node: ts.Node, formOff: boolean) => {
      let off = formOff;
      const tag = ts.isJsxElement(node) ? node.openingElement : ts.isJsxSelfClosingElement(node) ? node : null;
      if (tag) {
        const has = (name: string) => tag.attributes.properties.find((item) => ts.isJsxAttribute(item) && item.name.getText() === name)?.getText().split("=")[1] ?? "";
        const name = tag.tagName.getText();
        if (name === "form") off = has("autoComplete") === '"off"';
        if (["textarea", "select"].includes(name) || (name === "input" && ["", '"text"', '"radio"'].includes(has("type")))) {
          fields += 1;
          // A value of its own counts more than the one of the form.
          const own = has("autoComplete");
          if (own ? own !== '"off"' : !off) open.push(`${basename(file)} ${name} ${own}`);
        }
      }
      node.forEachChild((child) => visit(child, off));
    };
    visit(tree, false);
  }
  assert.ok(fields > 45, "the fields are found");
  assert.deepEqual(open, ['support-intake-form.tsx input "name"'], "whom to answer: the token helps those who cannot type it with ease");
});

test("the arena keeps a typed name only on the open page, and deletes the one that an earlier version has stored", async (t) => {
  for (const refused of [false, true]) {
    await t.test(refused ? "storage refused" : "storage", async (inner) => {
      const site = tab(inner);
      const page = await open(inner, site.page, ({ path }) => json(path === "/arena/status" ? { enabled: false } : []), { "qcai-arena-player-name": "marked-1 Anna", "qcai-arena-player-id": "old" }, { cookie: "qcai_auth_csrf=anna-0001", pathname: "/arena" });
      const refuse = () => { throw new Error("Not allowed."); };
      if (refused) Object.assign(page.storage, { getItem: refuse, setItem: refuse, removeItem: refuse });
      const arena = createElement(ArenaPanel, { apiBaseUrl: "http://api.test", initialLeaderboard: [], initialStatus: null, pageRead: { id: "r", readAt: 0 } });
      await site.go(arena);
      assert.equal(page.field("Arena handle").value(), "Hybrid Challenger");
      if (!refused) assert.deepEqual([...page.kept.keys()].filter((key) => key.includes("arena")), []);
      await page.field("Arena handle").type("Anna the player");
      assert.equal(page.field("Arena handle").value(), "Anna the player");
      assert.doesNotMatch(JSON.stringify([...page.kept]), /Anna the player/);
      await site.go(null);
      await site.go(arena);
      assert.equal(page.field("Arena handle").value(), "Hybrid Challenger");
      await page.field("Arena handle").type("Anna the player");
      page.document.cookie = "qcai_auth_csrf=ben-00001";
      await act(async () => { window.dispatchEvent(new Event("focus")); });
      assert.deepEqual([page.location.loads, document.documentElement.hidden], [1, true], "another learner gets a new page, and the old one is not seen until then");
    });
  }
});

test("a tab that was told nothing compares its cookies when it is looked at, and before an event of an earlier save", async (t) => {
  for (const [name, look, then, now, changed] of [
    ["focus", "focus", "qcai_auth_csrf=a1", "qcai_auth_csrf=b1", true],
    ["shown", "visibilitychange", "qcai_auth_csrf=a1", "qcai_guest_csrf=g1", true],
    ["guest signs in elsewhere", "focus", "qcai_guest_csrf=g1", "qcai_guest_csrf=g1; qcai_auth_csrf=a1", true],
    ["another guest", "focus", "qcai_guest_csrf=g1", "qcai_guest_csrf=g2", true],
    ["same session", "focus", "qcai_auth_csrf=a1", "qcai_auth_csrf=a1", false],
    ["first guest cookie", "visibilitychange", "", "qcai_guest_csrf=g1", false],
    ["event", "", "qcai_auth_csrf=a1", "qcai_auth_csrf=b1", true],
    ["event of the same session", "", "qcai_auth_csrf=a1", "qcai_auth_csrf=a1", false],
  ] as const) {
    await t.test(name, async (inner) => {
      const { page, events, endSaves } = await openSaves(inner, then);
      page.document.cookie = now;
      if (look) {
        const target = look === "focus" ? window : document;
        Object.assign(document, { visibilityState: "hidden" });
        await act(async () => { target.dispatchEvent(new Event(look)); });
        assert.equal(page.location.loads, 0, "a tab that nobody sees waits");
        Object.assign(document, { visibilityState: "visible" });
        await act(async () => { target.dispatchEvent(new Event(look)); target.dispatchEvent(new Event(look)); });
        assert.equal(page.location.loads, changed ? 1 : 0);
        return;
      }
      await endSaves();
      assert.equal(events.length, changed ? 0 : 3);
      assert.equal(page.location.loads, changed ? 1 : 0);
    });
  }
});

test("a browser without the channel, or one that refuses it, works and still notices a change", async (t) => {
  for (const [name, channel] of [["missing", undefined], ["refused", class { constructor() { throw new Error("Not allowed."); } }]] as const) {
    await t.test(name, async (inner) => {
      const own = Object.getOwnPropertyDescriptor(globalThis, "BroadcastChannel") as PropertyDescriptor;
      Object.defineProperty(globalThis, "BroadcastChannel", { configurable: true, writable: true, value: channel });
      inner.after(() => Object.defineProperty(globalThis, "BroadcastChannel", own));
      const site = tab(inner);
      const page = await open(inner, site.page, () => json({ user: learner("anna") }), {}, { cookie: G });
      await act(async () => { await loginAccount("anna@example.test", "p"); });
      const next = tab(inner);
      const loaded = await newPage(page, next.page, { cookie: A });
      assert.equal(loaded.location.loads, 0);
      loaded.document.cookie = "qcai_auth_csrf=b1";
      await act(async () => { window.dispatchEvent(new Event("focus")); });
      assert.equal(loaded.location.loads, 1);
    });
  }
});

test("a search sends its event with its words, unless the learner has changed before its answer", async (t) => {
  for (const change of ["none", "sign-out", "cookie"]) {
    await t.test(change, async (inner) => {
      const site = tab(inner);
      let answer: () => void = () => undefined;
      const events: string[] = [];
      const page = await open(inner, site.page, ({ path }) => {
        if (path === "/analytics/events") events.push(path);
        return path === "/search" ? new Promise((resolve) => (answer = () => resolve(json([])))) : json({});
      }, {}, { cookie: A });
      await site.go(createElement(SearchPageView));
      await page.type("Search query", "words of anna");
      await page.submit("Search");
      await page.settle();
      if (change === "sign-out") {
        await site.go(null);
        await act(async () => { await logoutAccount(); });
      }
      if (change === "cookie") page.document.cookie = "qcai_auth_csrf=b1";
      answer();
      await page.settle();
      assert.equal(events.length, change === "none" ? 1 : 0);
    });
  }
});

test("a late answer about the record of the learner before changes nothing that is stored", async (t) => {
  for (const change of ["nobody", "sign-out during the record", "sign-out during the replica", "cookie during the replica"]) {
    await t.test(change, async (inner) => {
      const site = tab(inner);
      const waiting: Record<string, () => void> = {};
      const page = await open(inner, site.page, ({ path }) => (path.startsWith("/auth") ? json({}) : new Promise((resolve) => {
        const replica = path.endsWith("/replicas");
        waiting[replica ? "replica" : "record"] = () => resolve(json(replica ? { replica_id: `replica-${"a".repeat(32)}` } : { user_id: "local-anna", version_vector: {} }));
      })), {}, { cookie: A });
      const operation = createLearnerRecordOperation("complete_item", { item_id: "one" }).then(({ replica_id }) => replica_id, (error: Error) => error.message);
      for (const step of ["record", "replica"]) {
        await until(() => step in waiting || page.location.loads > 0);
        if (change === `sign-out during the ${step}`) await act(async () => { await logoutAccount(); });
        if (change === `cookie during the ${step}`) page.document.cookie = "qcai_auth_csrf=b1";
        await act(async () => { waiting[step]?.(); await pause(5); });
      }
      const kept = [...page.kept.keys()].filter((key) => key.startsWith("qcai-learner-record"));
      assert.equal(kept.length, change === "nobody" ? 2 : 0);
      assert.match(await operation, change === "nobody" ? /^replica-a/ : /not used|Another learner/);
    });
  }
});

test("a sign-in or a sign-out with the external provider changes a cookie that the open tabs can read, and an address alone changes nothing", async (t) => {
  const names = ["NEXT_PUBLIC_AUTH0_DOMAIN", "NEXT_PUBLIC_AUTH0_CLIENT_ID", "NEXT_PUBLIC_AUTH0_AUDIENCE"];
  for (const name of names) process.env[name] = "provider.test";
  t.after(() => { for (const name of names) delete process.env[name]; });
  const site = tab(t);
  const other = otherTab(t);
  let page = await open(t, site.page, () => json({ access_token: "token", expires_in: 900 }), { "qcai-tutor-pending-submission": "kept" }, { pathname: "/dashboard", search: "?auth=signed-in", cookie: G });
  // What a page can read after the answer of the route.
  const answered = (response: Response) => {
    const jar = new Map(page.document.cookie.split("; ").map((item: string) => item.split("=") as [string, string]));
    for (const cookie of response.headers.getSetCookie()) {
      const [name, value] = cookie.split(";")[0].split("=");
      if (/Max-Age=0/i.test(cookie)) jar.delete(name);
      else if (!/HttpOnly/i.test(cookie)) jar.set(name, value);
    }
    page.document.cookie = [...jar].map((item) => item.join("=")).join("; ");
  };
  const signIn = () => authCallback(new NextRequest("https://qantumlearn.academy/auth/callback?code=c&state=s", { headers: { cookie: "qcai_auth_state=s; qcai_auth_verifier=v" } }));
  const signOut = () => authLogout(new NextRequest("https://qantumlearn.academy/auth/logout"));
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await act(() => pause(20));
  assert.deepEqual([page.location.loads, page.location.search, other.heard, page.kept.get("qcai-tutor-pending-submission")], [0, "?auth=signed-in", 0, "kept"]);
  for (const [name, change] of [["guest to anna", signIn], ["anna to ben", signIn], ["ben to guest", signOut]] as const) {
    const response = await change();
    answered(response);
    // The browser never comes back to the site: only the answer of the route was seen.
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    assert.equal(page.location.loads, 1, name);
    page = await newPage(page, tab(t).page);
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    assert.equal(page.location.loads, 0, "one change is one load");
  }
  assert.equal(page.document.cookie, "qcai_guest_csrf=g1");
});

test("a tab without the channel finds the change that another tab has stored, although its cookies are the same", async (t) => {
  for (const look of ["storage", "focus", "visibilitychange", "event"]) {
    for (const change of ["another tab", "nobody", "this tab"]) {
      await t.test(`${look}, ${change}`, async (inner) => {
        const own = Object.getOwnPropertyDescriptor(globalThis, "BroadcastChannel") as PropertyDescriptor;
        Object.defineProperty(globalThis, "BroadcastChannel", { configurable: true, writable: true, value: undefined });
        inner.after(() => Object.defineProperty(globalThis, "BroadcastChannel", own));
        const { site, page, events, endSaves } = await openSaves(inner);
        const signal = () => (look === "event" ? endSaves() : act(async () => { (look === "visibilitychange" ? document : window).dispatchEvent(new Event(look)); }));
        if (change === "another tab") page.kept.set("qcai-session-changed-at", String(Date.now() + 5));
        if (change === "this tab") await act(async () => { await logoutAccount(); });
        await signal();
        const changed = change !== "nobody";
        assert.deepEqual([page.location.loads, document.documentElement.hidden], [changed ? 1 : 0, changed]);
        assert.equal(site.client().getQueryData(["learning-dashboard", "r"]), change === "nobody" ? "ANNA" : undefined);
        if (look === "event") assert.equal(events.length, change === "nobody" ? 3 : 0);
        await act(async () => { for (const name of ["storage", "focus"]) window.dispatchEvent(new Event(name)); });
        assert.equal(page.location.loads, changed ? 1 : 0, "one change is one load");
      });
    }
  }
});

const stillHere = (t: TestContext) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  return (ms: number) => act(async () => t.mock.timers.tick(ms));
};
const persisted = () => act(async () => { window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })); });
test("the time for the load of a hidden page starts once, also when more signals follow or the page listens anew, and a load that throws is overdue at once", async (t) => {
  for (const name of ["more signals", "listens anew", "before the page listens", "throws"]) {
    await t.test(name, async (inner) => {
      const page = await open(inner, null, undefined, {}, { pathname: "/lessons/l1" });
      page.document.cookie = "qcai_auth_csrf=a1";
      await freshSession(async (session) => {
        const tick = stillHere(inner);
        let stop = () => undefined as void;
        if (name === "throws") page.location.reload = () => { throw new Error("Not allowed."); };
        if (name !== "before the page listens") stop = session.watchSession();
        page.document.cookie = "qcai_auth_csrf=b1";
        assert.ok(session.endIfChanged());
        if (name !== "throws") {
          await tick(6_000);
          if (name === "more signals") {
            page.document.cookie = "qcai_auth_csrf=c1";
            session.endIfChanged();
            await persisted();
          } else {
            stop();
            stop = session.watchSession();
          }
          await tick(3_999);
          assert.deepEqual([page.location.loads, document.documentElement.hidden, session.loadInstead()], [1, true, "pending"]);
          await tick(1);
        }
        assert.equal(session.loadInstead(), "late");
        stop();
      });
    });
  }
});

test("two changes that are stored with the same time are two changes", async (t) => {
  t.mock.method(Date, "now", () => 1_000_000);
  const marks = new Set<string | undefined>();
  let page = await open(t, tab(t).page, () => json({}));
  for (let turn = 0; turn < 2; turn += 1) {
    await act(async () => { await logoutAccount(); });
    const mark = page.kept.get("qcai-session-changed-at");
    marks.add(mark);
    assert.equal(Number.parseInt(mark ?? "", 10), 1_000_000);
    page = await newPage(page, tab(t).page);
    assert.equal(page.location.loads, 0);
  }
  assert.equal(marks.size, 2);
  // What another tab has stored in the same moment as this one.
  page.kept.set("qcai-session-changed-at", "1000000 0.5");
  await act(async () => { window.dispatchEvent(new Event("storage")); });
  assert.equal(page.location.loads, 1);
});

const tutorQuestion = "Question of anna";
test("the tutor sends and keeps nothing of a question when the session changes at any step before it is sent", async (t) => {
  for (const step of ["nothing changes", "health", "profile", "owner", "after the owner"]) {
    await t.test(step, async (inner) => {
      const site = tab(inner);
      const sent: string[] = [];
      let sending = false;
      const change = (at: string) => { if (sending && at === step) document.cookie = "qcai_auth_csrf=b1"; };
      const page = await open(inner, site.page, ({ path }) => {
        if (path === "/assistant/chat") sent.push(path);
        if (path === "/health") change("health");
        if (path === "/auth/me") change("profile");
        return json(({ "/assistant/threads": [], "/health": { tutor_submission_keys: "uuidv7" }, "/auth/me": learner(sending && step === "profile" ? "ben" : "anna"),
          "/assistant/chat": { answer: "Answer.", citations: [], provider: "none", model: "m", thread_id: null } } as Record<string, unknown>)[path] ?? {});
      }, {}, { cookie: A, pathname: "/lessons/l1", asks: true });
      await site.go(createElement(TeachingAssistantChat));
      await click(page.button("Open teaching assistant"));
      await page.settle();
      sending = true;
      const digest = crypto.subtle.digest.bind(crypto.subtle);
      inner.mock.method(crypto.subtle, "digest", (name: string, data: BufferSource) => {
        change("owner");
        const result = digest(name, data);
        // The owner is worked out by then, and the tutor has not gone on with it yet.
        if (step === "after the owner") queueMicrotask(() => void result.then(() => { document.cookie = "qcai_auth_csrf=b1"; window.dispatchEvent(new Event("focus")); }));
        return result;
      });
      const writes: string[] = [];
      const setItem = page.storage.setItem;
      Object.assign(page.storage, { setItem(key: string, value: string) { if (key === "qcai-tutor-pending-submission") writes.push(document.cookie); setItem(key, value); } });
      await page.type("", tutorQuestion);
      await page.submit("");
      const same = step === "nothing changes";
      // The owner is worked out by the real crypto, which has no fixed time.
      await until(() => (same ? page.text().includes("Answer.") : page.location.loads > 0));
      await page.settle();
      assert.equal(sent.length, same ? 1 : 0);
      assert.equal(writes.length, same ? 1 : 0, "not even for a moment");
      assert.equal(page.kept.has("qcai-tutor-pending-submission"), false);
      assert.equal(page.location.loads, same ? 0 : 1);
      assert.equal(page.text().includes(tutorQuestion), same);
    });
  }
});

test("a send whose owner was worked out before a change stays refused when the same owner is worked out again after it", async (t) => {
  const site = tab(t);
  const profiles: Array<() => void> = [];
  let chats = 0;
  const page = await open(t, site.page, ({ path }) => {
    if (path === "/assistant/chat") chats += 1;
    if (path === "/auth/me") return new Promise((resolve) => profiles.push(() => resolve(json(learner("anna")))));
    return json(({ "/assistant/threads": [], "/health": { tutor_submission_keys: "uuidv7" } } as Record<string, unknown>)[path] ?? {});
  }, {}, { cookie: A, pathname: "/lessons/l1", asks: true });
  const owner = await submissionOwner(learner("anna"));
  beginSubmission(page.storage, owner, { message: "Question kept for a retry" });
  const stored = page.kept.get("qcai-tutor-pending-submission");
  assert.ok(stored?.includes(`"owner":"${owner}"`), "the storage holds the fingerprint alone, as before");
  await site.go(createElement(TeachingAssistantChat));
  await click(page.button("Open teaching assistant"));
  await page.type("", "Another question");
  const digest = crypto.subtle.digest.bind(crypto.subtle);
  let goOn: () => void = () => undefined;
  let first = true;
  t.mock.method(crypto.subtle, "digest", async (name: string, data: BufferSource) => {
    if (first) { first = false; await new Promise<void>((resolve) => (goOn = resolve)); }
    return digest(name, data);
  });
  await page.settle();
  await page.submit("");
  await page.settle();
  assert.equal(profiles.length, 3, "one read to restore the question, one for the list of conversations, one to send");
  await act(async () => profiles[2]());
  await page.settle();
  // The conversation ends, and the question stays: it may be the same learner.
  await persisted();
  await act(async () => { profiles[0](); profiles[1](); });
  await page.settle();
  await act(async () => goOn());
  await page.settle();
  assert.deepEqual([page.kept.get("qcai-tutor-pending-submission"), chats], [stored, 0]);
});

test("nothing that a learner writes is sent when the session changes right before, whatever it is", async (t) => {
  const quiet = (work: Promise<unknown>) => work.then(() => "sent", (error: Error) => error.message);
  const writes: Record<string, () => Promise<unknown>> = {
    chat: () => chatWithTeachingAssistant({ message: tutorQuestion }),
    thread: () => api.createTutorThread("t"),
    note: () => api.createLessonNote("l1", "n"),
    question: () => api.askQuestion("q"),
    quiz: () => api.recordQuizAttempt("l1", { q1: "a" }),
    event: () => api.postAnalyticsEvent("search_performed", undefined, { query: "words of anna" }),
    support: () => api.submitSupportRequest({ name: "anna", email: "anna@example.test", request_type: "x", message: "m" }),
    ticket: () => api.requestArenaTicket(),
    builder: () => api.submitBuilderScenario("s", {}),
    share: () => api.shareBuilderScenario("s", "c", {}),
    profile: () => api.updateLearnerProfile({ target_role: "r", weekly_goal_hours: 1, preferred_pace: "p", self_ratings: {} }),
    record: () => api.postLearnerRecordOperations([], 1),
  };
  const moments: Record<string, (write: () => Promise<string>, page: Page) => Promise<string>> = {
    "nothing changes": (write) => write(),
    "changed before": (write, page) => { page.document.cookie = "qcai_auth_csrf=b1"; return write(); },
    "changed meanwhile": (write, page) => { const late = write(); page.document.cookie = "qcai_auth_csrf=b1"; return late; },
    "ended meanwhile": (write) => { const late = write(); window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })); return late; },
  };
  for (const [name, write] of Object.entries(writes)) {
    for (const [moment, run] of Object.entries(moments)) {
      await t.test(`${name}, ${moment}`, async (inner) => {
        const sent: string[] = [];
        const page = await open(inner, tab(inner).page, ({ path }) => { sent.push(path); return json({}); }, {}, { cookie: A });
        // The check and the request are one step, so what is sent before the change is the learner's own. Nobody gets its answer.
        // The tutor asks who is signed in before it sends, so its question has not gone out yet.
        const [result, count] = moment === "nothing changes" ? [/^sent$/, 1] : moment === "changed before" || name === "chat" ? [/nothing was sent/, 0] : [/answer is not used/, 1];
        await act(async () => { assert.match(await run(() => quiet(write()), page), result); });
        assert.equal(sent.length, count);
      });
    }
  }
  // A read is sent, and so is what belongs to nobody.
  for (const other of [() => fetchMe(), () => api.postPublicWebVital({ metric_id: "m", metric_name: "LCP", path: "/", value: 1, rating: "good" })]) {
    await t.test(String(other), async (inner) => {
      let sent = 0;
      const page = await open(inner, tab(inner).page, () => { sent += 1; return json({}); }, {}, { cookie: A, asks: true });
      page.document.cookie = "qcai_auth_csrf=b1";
      await act(async () => { await quiet(other()); });
      assert.equal(sent, 1);
    });
  }
});

test("nothing is sent and nothing of the learner stays while an account action has changed the cookies and still runs", async (t) => {
  let signOut: () => void = () => undefined;
  const sent: string[] = [];
  const site = tab(t);
  const page = await open(t, site.page, ({ method, path }) => {
    if (method === "POST") sent.push(path);
    return path === "/auth/logout" ? new Promise((resolve) => (signOut = () => resolve(json({})))) : json(method === "GET" ? [] : {});
  }, {}, { cookie: A });
  await site.go(createElement(NotesPanel, { lessonSlug: "l1" }));
  await page.type("Lesson note", "my words");
  const running = logoutAccount();
  await pause(5);
  page.document.cookie = "";
  await page.submit("Save note");
  await page.settle();
  assert.deepEqual([page.location.loads, document.documentElement.hidden, page.fields()], [0, true, 0], "only the load waits for the action");
  await act(async () => { signOut(); await running; });
  assert.deepEqual(sent, ["/auth/logout"]);
  await ended(site, page);
});

test("the project page sends no draft by itself while it only waits for its new load", async (t) => {
  for (const changed of [false, true]) {
    await t.test(changed ? "another learner" : "nobody else", async (inner) => {
      const sent: string[] = [];
      const site = tab(inner);
      const page = await open(inner, site.page, ({ method, path }) => { if (method === "POST") sent.push(path); return json(method === "GET" ? [] : { recommended_actions: [], suggested_resources: [] }); }, {}, { cookie: A, pathname: "/projects" });
      const project = { slug: "p1", title: "P", summary: "", difficulty: "core", estimated_hours: 4, deliverable: "", linked_lessons: [], rubric: [], submitted_count: 0, peer_reviews_received: 0 };
      await site.go(createElement(ProjectsStudio, { initialCatalog: [project], pageRead: { id: "r", readAt: Date.now() } }));
      await page.type("Solution summary", "words of anna ".repeat(20));
      if (changed) await act(async () => { page.document.cookie = "qcai_auth_csrf=b1"; window.dispatchEvent(new Event("focus")); });
      await act(() => pause(800));
      assert.deepEqual(sent, changed ? [] : ["/insights/realtime-feedback"]);
      assert.equal(page.location.loads, changed ? 1 : 0);
    });
  }
});

test("the first guest cookie of a visit ends nothing and holds nothing back", async (t) => {
  const sent: string[] = [];
  const site = tab(t);
  const page = await open(t, site.page, ({ path }) => { sent.push(path); return json({}); });
  site.client().setQueryData(["notes", "l1"], "HERE");
  const question = chatWithTeachingAssistant({ message: "First question" });
  page.document.cookie = "qcai_guest_csrf=g1";
  await act(async () => { await question; window.dispatchEvent(new Event("focus")); });
  await chatWithTeachingAssistant({ message: "Second question" });
  assert.equal(sent.filter((path) => path === "/assistant/chat").length, 2);
  assert.deepEqual([page.location.loads, site.client().getQueryData(["notes", "l1"])], [0, "HERE"]);
});

test("the arena opens no socket with the name of one learner and the ticket of the next", async (t) => {
  for (const change of ["nobody", "before the ticket", "during the ticket", "message during the ticket"]) {
    await t.test(change, async (inner) => {
      const own = Object.getOwnPropertyDescriptor(globalThis, "WebSocket") as PropertyDescriptor;
      const sockets: string[] = [];
      class Recorder { constructor(url: URL) { sockets.push(url.searchParams.get("display_name") ?? ""); } close() {} }
      Object.defineProperty(globalThis, "WebSocket", { configurable: true, writable: true, value: Recorder });
      inner.after(() => Object.defineProperty(globalThis, "WebSocket", own));
      const site = tab(inner);
      const other = otherTab(inner);
      let answer: () => void = () => undefined;
      const page = await open(inner, site.page, ({ path }) => {
        if (path === "/arena/ticket") return new Promise((resolve) => (answer = () => resolve(json({ protocol: "arena", ticket: "t" }))));
        return json(path === "/arena/status" ? { enabled: true } : []);
      }, {}, { cookie: A, pathname: "/arena" });
      await site.go(createElement(ArenaPanel, { apiBaseUrl: "http://api.test", initialLeaderboard: [], initialStatus: { enabled: true } as ComponentProps<typeof ArenaPanel>["initialStatus"], pageRead: { id: "r", readAt: Date.now() } }));
      await page.settle();
      await page.field("Arena handle").type("Name of anna");
      if (change === "before the ticket") page.document.cookie = "qcai_auth_csrf=b1";
      await click(page.button("Practice vs bot"));
      if (change === "during the ticket") page.document.cookie = "qcai_auth_csrf=b1";
      if (change === "message during the ticket") { other.change(); await until(() => page.location.loads > 0); }
      answer();
      await page.settle();
      assert.deepEqual(sockets, change === "nobody" ? ["Name of anna"] : []);
      assert.equal(page.location.loads, change === "nobody" ? 0 : 1);
    });
  }
});

test("the privacy page says that the arena name and id are no longer stored, and promises nothing about each tab", () => {
  for (const key of ["qcai-arena-player-name", "qcai-arena-player-id"]) {
    const { setWhen } = BROWSER_STORAGE_INVENTORY.find((item) => item.key === key) ?? assert.fail();
    assert.equal(setWhen, "No longer set; an existing one is deleted when the Arena page next opens.");
  }
  const { purpose, setWhen } = BROWSER_STORAGE_INVENTORY.find((item) => item.key === "qcai-session-changed-at") ?? assert.fail();
  assert.doesNotMatch(`${purpose} ${setWhen}`, /\b(always|every|all)\b/i);
  assert.match(setWhen, /the time and the random number only/);
});

// An answer that a test holds back.
function heldAnswer() {
  let give: (answer: Response | Error) => void = () => undefined;
  const answer = new Promise<Response>((resolve, reject) => (give = (value) => (value instanceof Error ? reject(value) : resolve(value))));
  return { answer, give };
}

test("the account page is the same for everybody until the open page has read who is signed in, and says so without scripts", async (t) => {
  const refused = () => { throw new Error("Not allowed."); };
  for (const storage of ["storage", "no storage"]) {
    await t.test(storage, async (inner) => {
      // Anna asks for the page. The server reads nothing of her session.
      let asked = 0;
      const server = inner.mock.method(globalThis, "fetch", async () => { asked += 1; return json(learner("anna")); });
      newDocument();
      const { default: AccountPage } = siteModule<typeof import("../src/app/account/page")>("app/account/page");
      const made = await AccountPage({ searchParams: Promise.resolve({ auth: "signed-in" }) });
      const html = renderToStaticMarkup(made);
      server.mock.restore();
      assert.equal(asked, 0);
      assert.match(html, /How account safety is handled.*<noscript>.*cannot check if you are signed in, because scripts are turned off\..*href="\/account"[^>]*>try again<.*<\/noscript>.*Loading the current session\.\.\./);
      assert.doesNotMatch(html, /anna|Guest|Sign out|Sign in|Create account|<form|<button|-banner"[^>]*>You|You are now/);
      // Ben is signed in before the scripts of the page start.
      const ben = heldAnswer();
      const site = tab(inner);
      const page = await open(inner, site.page, () => ben.answer, {}, { asks: true, cookie: "qcai_auth_csrf=b1", ...(storage === "no storage" ? { refused } : {}) });
      await site.go(createElement(AccountConsole, { auth0Configured: false, authStatus: "signed-in" }));
      assert.match(page.text(), /Loading the current session.*Loading the account options/);
      assert.doesNotMatch(page.text(), /anna|Sign out|You are now/);
      assert.equal(page.fields(), 0);
      ben.give(json(learner("ben")));
      await page.settle();
      assert.match(page.text(), /You are now connected.*ben@example\.test.*Sign out/);
      assert.equal(page.location.loads, 0);
    });
  }
});

test("while an account action has no answer the empty page says after two seconds what it waits for, and the load still waits", async (t) => {
  for (const end of ["the answer comes", "no answer", "no connection"]) {
    await t.test(end, async (inner) => {
      const site = tab(inner);
      const body = heldBody();
      const page = await open(inner, site.page, () => { page.document.cookie = ""; return body.response; }, {}, { cookie: A });
      await site.go(account(read(learner("anna"))));
      const tick = stillHere(inner);
      const work = logoutAccount().catch(() => null);
      await act(async () => { for (let turn = 0; turn < 20; turn += 1) await Promise.resolve(); });
      await tick(1_999);
      assert.deepEqual([document.documentElement.hidden, page.text().includes("Checking")], [true, false], "a usual answer comes before anything is said");
      await tick(1);
      const CHECKING = "Your session changed. Checking what happened…";
      const checking = () => {
        assert.equal(document.documentElement.hidden, false);
        assert.equal(page.text(), CHECKING, "nothing else, and nothing to press");
        assert.equal(page.live(), CHECKING);
        assert.equal(focused.node?.textContent, CHECKING);
        assert.equal(page.location.loads, 0);
        assert.equal(page.kept.has("qcai-account-outcome"), false, "nobody knows yet what it came to");
      };
      checking();
      await act(async () => { window.dispatchEvent(new Event("popstate")); window.dispatchEvent(new Event("focus")); });
      await persisted();
      checking();
      await tick(9_000);
      checking();
      if (end === "no connection") page.navigator.onLine = false;
      if (end === "no answer") await tick(4_000);
      else body.ends({});
      await act(async () => { await work; });
      assert.equal(page.location.loads, end === "no connection" ? 0 : 1);
      assert.equal(page.kept.get("qcai-account-outcome"), end === "no answer" ? "unconfirmed" : "signed-out");
      assert.match(page.text(), /Load the page$/);
      // The new page takes the focus along. When none comes, the button gets it.
      if (end !== "no connection") await tick(10_000);
      assert.equal(focused.node?.textContent, "Load the page");
    });
  }
});

test("a read of the session that ends after the end of the data takes no word from the next page", async (t) => {
  // The browser was offline at the sign-out, so the load waits and the word waits with it.
  const site = tab(t);
  let answer: () => void = () => undefined;
  const page = await open(t, site.page, ({ path }) => (path === "/auth/me" ? new Promise((resolve) => (answer = () => resolve(json(learner("ben"))))) : json({})), {}, { cookie: A, asks: true });
  const late = fetchMe().then(() => "", (error: Error) => error.message);
  page.navigator.onLine = false;
  await act(async () => { await logoutAccount(); });
  assert.ok(page.text().startsWith(SAID["Sign out"]));
  await act(async () => { answer(); assert.match(await late, /not used/); });
  assert.ok(page.text().startsWith(SAID["Sign out"]), page.text());
  assert.equal(page.location.loads, 0);
  await connection(page, true);
  assert.equal(page.location.loads, 1);
  assert.ok(page.text().startsWith(SAID["Sign out"]), page.text());
  assert.equal(page.kept.get("qcai-account-outcome"), "signed-out");
});

test("a failed read is repeated three times, once after a long wait, and not after an answer that stays the same", async (t) => {
  const site = tab(t);
  await open(t, site.page);
  const { ApiError } = siteModule<typeof import("../src/lib/api-errors")>("lib/api-errors");
  const { TimedOutError } = siteModule<typeof import("../src/lib/unanswered")>("lib/unanswered");
  const retry = site.client().getDefaultOptions().queries?.retry;
  assert.ok(typeof retry === "function");
  for (const status of [400, 401, 403, 404, 409, 422]) assert.equal(retry(0, new ApiError(status, "No.")), false, `${status}`);
  for (const error of [408, 425, 429, 500, 502, 503].map((status) => new ApiError(status, "Later."))) {
    assert.deepEqual([retry(0, error), retry(2, error), retry(3, error)], [true, true, false], `${error.status}`);
  }
  assert.equal(retry(0, new TypeError("Failed to fetch")), true);
  for (const error of [new ApiError(504, "Later."), new TimedOutError("Later.")]) assert.deepEqual([retry(0, error), retry(1, error)], [true, false], error.constructor.name);
});

test("a read that names another learner than the page's is no answer, and the same learner's is", async (t) => {
  for (const [name, same] of [["anna", true], ["ben", false]] as const) {
    await t.test(name, async (inner) => {
      let who = "anna";
      const page = await open(inner, tab(inner).page, () => json(learner(who)), {}, { pathname: "/lessons/l1", cookie: A, asks: true });
      await act(async () => { await fetchMe(); });
      who = name;
      const result = await act(async () => fetchMe().then((user) => user.user_id, (error: Error) => error.message));
      if (same) assert.equal(result, "local-anna");
      else assert.match(result, /not used/);
      assert.equal(page.location.loads, same ? 0 : 1);
    });
  }
});

const ACTIONS = { "Sign out": () => logoutAccount(), "Delete user account": () => deleteAccount("p"), "Sign in email": () => loginAccount("ben@example.test", "p"), "Create account with email": () => registerAccount("ben@example.test", "p") } as const;
test("an account action hides the page as soon as the session has changed, and waits for its answer only so long", async (t) => {
  for (const [action, after] of [["Sign out", ""], ["Delete user account", ""], ["Sign in email", "qcai_auth_csrf=b1"], ["Create account with email", "qcai_auth_csrf=b1"]] as const) {
    for (const end of ["the body comes", "the body never comes"]) {
      await t.test(`${action}, ${end}`, async (inner) => {
        const site = tab(inner);
        const body = heldBody();
        const page = await open(inner, site.page, () => { page.document.cookie = after; return body.response; }, {}, { cookie: after ? "" : A });
        await site.go(account(read(after ? guest("guest-00000001") : learner("anna"))));
        let stored: string | undefined;
        const { reload } = page.location;
        page.location.reload = function () { stored = page.kept.get("qcai-account-outcome"); reload.call(this); };
        const tick = stillHere(inner);
        const work = ACTIONS[action]().then(() => "done", (error: Error) => error.message);
        await act(async () => { for (let turn = 0; turn < 20; turn += 1) await Promise.resolve(); });
        assert.deepEqual([page.location.loads, document.documentElement.hidden, page.fields()], [0, true, 0], "hidden, and no load yet");
        nothingOfAnna(page);
        await act(async () => { window.dispatchEvent(new Event("popstate")); window.dispatchEvent(new Event("focus")); });
        assert.equal(page.location.loads, 0, "nothing else starts the load meanwhile");
        if (end === "the body comes") body.ends({ user: learner("ben") });
        else await tick(15_000);
        assert.match(await work, end === "the body comes" ? /^done$/ : /did not answer within 15 seconds/);
        assert.equal(page.location.loads, 1);
        assert.equal(stored, end === "the body comes" ? { "Sign out": "signed-out", "Delete user account": "deleted", "Sign in email": "signed-in", "Create account with email": "registered" }[action] : "unconfirmed", "saved before the load");
      });
    }
  }
});

test("an account action sends nothing under the session of another learner, whenever that one came", async (t) => {
  for (const [action, run] of Object.entries(ACTIONS)) {
    for (const moment of ["nobody came", "before the press", "after the press", "the page has ended"]) {
      await t.test(`${action}, ${moment}`, async (inner) => {
        const site = tab(inner);
        const sent: string[] = [];
        const page = await open(inner, site.page, ({ path }) => { sent.push(path); return json({ detail: "No." }, 403); }, {}, { cookie: A });
        await site.go(createElement("p", null, "ANNA"));
        if (moment === "the page has ended") {
          await act(async () => { page.document.cookie = ""; await logoutAccount().catch(() => null); });
          assert.equal(page.location.loads, 1);
          page.kept.clear();
        }
        if (moment === "before the press") page.document.cookie = "qcai_auth_csrf=b1";
        const work = run().catch((error: Error) => error.message);
        assert.equal(document.documentElement.hidden, moment === "before the press" || moment === "the page has ended", "at the press itself");
        if (moment === "after the press") page.document.cookie = "qcai_auth_csrf=b1";
        const said = await act(async () => work);
        const same = moment === "nobody came";
        // The check and the request are one step, so after the press it has gone out under the learner's own session.
        const own = same || moment === "after the press";
        assert.match(String(said), own ? /^No\.$/ : /nothing was sent/);
        assert.equal(sent.length, own ? 1 : 0);
        assert.deepEqual([page.location.loads, document.documentElement.hidden], same ? [0, false] : [1, true]);
        assert.equal(page.kept.get("qcai-account-outcome"), same || moment === "the page has ended" ? undefined : "refused");
      });
    }
  }
});

test("a sign-out with the external provider goes to no other learner's session", async (t) => {
  for (const changed of [false, true]) {
    const site = tab(t);
    const page = await open(t, site.page, lost, {}, { cookie: A });
    await site.go(account(read(outside)));
    if (changed) page.document.cookie = "qcai_auth_csrf=b1";
    let stopped = false;
    await act(async () => reactProps(page.link("/auth/logout")).onClick({ preventDefault() { stopped = true; } }));
    assert.deepEqual([stopped, page.location.loads], [changed, changed ? 1 : 0]);
    await page.close();
  }
});

test("the word of an action that changed nothing is gone with the next read, so a later end of the data does not say it", async (t) => {
  for (const [name, next] of [["the same learner", read(guest("guest-00000001"))], ["a failed read", read(null, false)]] as const) {
    await t.test(name, async (inner) => {
      const site = tab(inner);
      const other = otherTab(inner);
      const page = await open(inner, site.page, () => json({ detail: "Wrong password." }, 401), {}, { cookie: G });
      await site.go(account(read(guest("guest-00000001"))));
      me = next;
      await press(page, "Sign in email");
      assert.match(page.text(), /^Wrong password\./);
      other.change();
      await until(() => page.location.loads > 0);
      assert.equal(page.kept.has("qcai-account-outcome"), false);
    });
  }
});

test("a page that ends before it has said the word of the page before gives it to the next one", async (t) => {
  const site = tab(t);
  const other = otherTab(t);
  const held = heldAnswer();
  const page = await open(t, site.page, () => held.answer, { "qcai-account-outcome": "signed-out" }, { visit: "reload" });
  await site.go(createElement(AccountConsole, { auth0Configured: false, authStatus: null }));
  assert.equal(page.banner(), undefined, "nothing is said before the read");
  assert.equal(page.kept.has("qcai-account-outcome"), false);
  page.navigator.onLine = false;
  other.change();
  await until(() => page.text().includes("loaded again"));
  assert.equal(page.kept.get("qcai-account-outcome"), "signed-out");
  // The late answer says it neither here nor instead of the next page.
  held.give(json(learner("anna")));
  await page.settle();
  await connection(page, true);
  assert.deepEqual([page.location.loads, page.text()], [1, `${SAID["Sign out"]} ${WAITS.replace(" It waits for a connection and then loads by itself.", "")}`]);
});

test("the account page has one read of the session on its way at a time", async (t) => {
  let held = heldAnswer();
  const page = await open(t, () => createElement(AccountConsole, { auth0Configured: false, authStatus: null }), () => held.answer);
  await connection(page, true);
  assert.equal(page.location.reads, 1);
  held.give(json({}, 503));
  await page.settle();
  held = heldAnswer();
  await connection(page, true);
  await connection(page, true);
  await click(page.button("Try again"));
  assert.equal(page.location.reads, 2);
  held.give(json(learner("anna")));
  await page.settle();
  assert.match(page.text(), /anna@/);
});

test("Load the page tries it also when the browser says that there is no network", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, () => json({}), {}, { cookie: A });
  await site.go(account(read(learner("anna"))));
  page.navigator.onLine = false;
  await press(page, "Sign out");
  assert.equal(page.text(), `${SAID["Sign out"]} ${WAITS}`);
  assert.equal(page.location.loads, 0);
  const button = page.button("Load the page");
  // A press that was still on its way: the sign-out has worked, and the page goes on to say so.
  await act(async () => { await assert.rejects(logoutAccount(), /nothing was sent/); });
  await click(button);
  assert.equal(page.location.loads, 1);
  await click(button);
  await connection(page, true);
  assert.equal(page.location.loads, 1, "one load at a time");
  assert.ok(page.text().startsWith(SAID["Sign out"]));
  assert.equal(page.kept.get("qcai-account-outcome"), "signed-out");
});

test("the account page knows who is signed in only from an answer of the API, and a failed read is no answer", async (t) => {
  for (const [status, body, expected] of [
    [200, learner("anna"), /anna@example\.test.*Sign out/],
    [200, guest("guest-00000001"), /Guest session.*Create account with email/],
    [401, { detail: "Sign in to continue." }, /No authenticated or guest identity.*Create account with email/],
    ...[[503, {}], [500, {}], [429, {}], [200, null], [200, {}], [200, "text"], [200, { ...learner("anna"), user_id: null }], [200, { ...learner("anna"), user_id: "" }], [200, { ...learner("anna"), user_id: "  " }], [200, { ...learner("anna"), user_id: 7 }]]
      .map(([code, value]) => [code as number, value, /We could not check if you are signed in\. You may still be signed in\..*Try again/] as const),
  ] as const) {
    await t.test(`${status} ${JSON.stringify(body)}`, async (inner) => {
      const page = await open(inner, () => createElement(AccountConsole, { auth0Configured: true, authStatus: null }), () => json(body, status));
      await page.settle();
      assert.match(page.text(), expected);
      if (/check/.test(String(expected))) assert.doesNotMatch(page.text(), /anna|Guest|No authenticated|Create a|Sign out|External|Continue/);
    });
  }
});

test("a note that waits for the network is not sent any more after a change of the learner", async (t) => {
  t.after(() => onlineManager.setOnline(true));
  for (const changed of [false, true]) {
    await t.test(changed ? "another learner" : "nobody else", async (inner) => {
      const sent: string[] = [];
      const site = tab(inner);
      const page = await open(inner, site.page, ({ method, path }) => {
        if (method === "POST" && !path.startsWith("/auth")) sent.push(path);
        return json(path.startsWith("/auth") ? { user: learner("ben") } : []);
      });
      onlineManager.setOnline(true);
      await site.go(createElement(NotesPanel, { lessonSlug: "l1" }));
      await page.settle();
      await act(async () => onlineManager.setOnline(false));
      await page.type("Lesson note", "Note of anna");
      await page.submit("Save note");
      await site.go(null);
      if (changed) await act(async () => { await loginAccount("ben@example.test", "p"); });
      await act(async () => onlineManager.setOnline(true));
      await page.settle();
      assert.deepEqual(sent, changed ? [] : ["/content/lessons/l1/notes", "/analytics/events"]);
    });
  }
});

// The first visit of a browser without cookies, through the site's own proxy and its own route to the API. The list of
// conversations is held back, so another private request overtakes it. The last case is the control: a page that brings no
// cookie leaves it to the two requests, and each makes a guest.
test("a first visit makes one guest, whichever private request is answered first, and nothing that was typed is lost", async (t) => {
  const demo = process.env.ENABLE_DEMO_AUTH;
  process.env.ENABLE_DEMO_AUTH = "false";
  const { GET, POST } = await import("../src/app/api/backend/[...path]/route");
  if (demo === undefined) delete process.env.ENABLE_DEMO_AUTH;
  else process.env.ENABLE_DEMO_AUTH = demo;
  const quiz = { lessonSlug: "l1", questions: [{ id: "q1", prompt: "P", choices: [] }] } as unknown as ComponentProps<typeof QuizPanel>;
  for (const [name, address, other, overtakes] of [
    ["the profile, for a question", "/about", null, "/auth/me"],
    ["the profile, for a saved question", "/", null, "/auth/me"],
    ["the event of a search", "/search", () => createElement(SearchPageView), "/analytics/events"],
    ["the save of a quiz", "/quiz/l1", () => createElement(QuizPanel, quiz), "/content/quiz-attempts"],
    ["no cookie with the page", "/quiz/l1", () => createElement(QuizPanel, quiz), "/content/quiz-attempts"],
  ] as const) {
    await t.test(name, async (inner) => {
      const control = name === "no cookie with the page";
      const site = tab(inner);
      const jar = new Map<string, string>();
      let readable = "";
      let page: Page | null = null;
      const take = (response: Response) => {
        for (const cookie of response.headers.getSetCookie()) {
          const [key, value] = cookie.split(";")[0].split("=");
          jar.set(key, value);
          if (!/HttpOnly/i.test(cookie)) readable = `${key}=${value}`;
        }
        if (page) page.document.cookie = readable;
      };
      const headers = () => ({ accept: "text/html", cookie: [...jar].map((item) => item.join("=")).join("; ") });
      const guests = new Set<string>();
      const answered: string[] = [];
      let finish: () => void = () => undefined;
      const held = new Promise<void>((resolve) => (finish = resolve));
      // The page loads with the cookies of its own answer.
      if (!control) take(await proxy(new NextRequest(`https://qantumlearn.academy${address}`, { headers: headers() })));
      page = await open(inner, site.page, undefined, {}, { pathname: address, cookie: readable });
      inner.mock.method(globalThis, "fetch", async (input: string, options: RequestInit) => {
        const url = new URL(input, "https://qantumlearn.academy");
        const path = url.pathname.replace("/api/backend", "");
        if (url.pathname === path) {
          // The API, as the route calls it.
          const id = verifyGuestToken(/qcai_guest_token=([^;]+)/.exec(new Headers(options.headers).get("cookie") ?? "")?.[1])?.guestId;
          if (id) guests.add(id);
          return json(({ "/assistant/threads": [], "/search": [], "/health": { tutor_submission_keys: "uuidv7" }, "/auth/me": { user_id: id, auth_provider: "guest" },
            "/assistant/chat": { answer: "Answer.", citations: [], provider: "none", model: "m", thread_id: null }, "/content/quiz-attempts": { score: 1, results: [] } } as Record<string, unknown>)[path] ?? {});
        }
        const request = new NextRequest(url, { method: options.method, body: options.body as string, headers: { ...Object.fromEntries(new Headers(options.headers)), cookie: headers().cookie } });
        const response = await (request.method === "GET" ? GET : POST)(request, { params: Promise.resolve({ path: path.slice(1).split("/") }) });
        if (path === "/assistant/threads") await held;
        take(response);
        answered.push(path);
        return response;
      });
      if (name.includes("saved")) page.kept.set("qcai-tutor-pending-submission", "of an earlier session");
      await site.go(createElement("div", null, createElement(TeachingAssistantChat), other?.()));
      await click(page.button("Open teaching assistant"));
      await page.type("", "My question");
      if (address === "/about") await page.submit("");
      if (address === "/search") await page.submit("Search");
      if (address === "/quiz/l1") {
        await page.type("Answer for question 1: P", "x");
        await click(page.button("Save attempt"));
      }
      await until(() => answered.includes(overtakes));
      await page.settle();
      assert.ok(!answered.includes("/assistant/threads"), "it is still on its way");
      finish();
      await until(() => answered.includes("/assistant/threads"));
      await page.settle();
      assert.equal(guests.size, control ? 2 : 1);
      assert.equal(page.location.loads, control ? 1 : 0);
      if (control) return;
      if (address === "/about") assert.match(page.text(), /My question.*Answer\./);
      else assert.equal(page.typed(""), "My question");
      assert.equal(page.kept.has("qcai-tutor-pending-submission"), false, "a question of another session does not stay");
    });
  }
});

test("a page that stays hidden because its load does not come offers to load it again, without its old content", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, undefined, {}, { pathname: "/lessons/l1" });
  await site.go(createElement("p", null, "Note of ANNA"));
  const tick = stillHere(t);
  for (const loads of [1, 3]) {
    await persisted();
    if (loads === 1) {
      await tick(9_999);
      assert.deepEqual([page.location.loads, document.documentElement.hidden], [1, true], "the load can still come");
      await tick(1);
    }
    assert.equal(document.documentElement.hidden, false);
    assert.equal(page.text(), "This page has to be loaded again.Load the page");
    const button = page.button("Load the page");
    assert.equal(button.attributes["aria-describedby"], "load-again");
    assert.ok(focused.node === button);
    await click(button);
    await click(button);
    assert.equal(page.location.loads, loads + 1, "one load at a time");
    await act(async () => { window.dispatchEvent(new Event("popstate")); });
    assert.equal(page.location.loads, loads + 1, "none by itself after the first one");
    page.kept.set("qcai-session-changed-at", String(loads));
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    await tick(20_000);
    await site.go(createElement("p", null, "Note of ANNA"));
    assert.doesNotMatch(page.text(), /ANNA/);
    assert.equal(document.documentElement.hidden, false);
    // The reader goes to another page, and the browser shows this one once more.
    leave();
    page.location.loads = 3;
  }
});

// From here on: an account whose session is over on the server while its cookies stay. The API then answers for the guest.
const AG = `${A}; ${G}`;
const nobodyElse = guest("guest-00000001");
const NEUTRAL = "This page has to be loaded again.Load the page";
const heldAnswers = () => {
  const waiting: Array<{ path: string; give: (answer: Response) => void }> = [];
  return { waiting, answer: ({ path }: Request) => new Promise<Response>((give) => waiting.push({ path, give })) };
};
const submissionOf = (title: string) => ({ id: 1, title, project_title: "P", created_at: "2026-12-01T10:00:00Z", solution_summary: "", ai_recommendations: [], review_count: 0, status: "retracted", average_peer_score: null });
const reviewFor = (title: string) => ({ submission_id: 2, title, project_title: "P", author_handle: "h", solution_summary: "", implementation_notes: "", rubric: [] });
const projects = () => createElement(ProjectsStudio, { initialCatalog: [], pageRead: { id: "r", readAt: Date.now() } });

test("two reads of a page between which the session ends show nothing of either learner, whichever is answered first", async (t) => {
  for (const visit of ["navigate", "reload"]) {
    for (const first of [0, 1]) {
      await t.test(`${visit}, ${first ? "the guest's" : "the account's"} answer first`, async (inner) => {
        const site = tab(inner);
        const { waiting, answer } = heldAnswers();
        const page = await open(inner, site.page, (request) => (request.path === "/auth/me" ? json(nobodyElse) : answer(request)), {}, { cookie: AG, pathname: "/projects", visit, asks: true });
        await site.go(projects());
        assert.deepEqual(waiting.map(({ path }) => path), ["/projects/my-submissions", "/projects/review-queue"]);
        const bodies = [json([submissionOf("Work of ANNA")]), json([reviewFor("Review of the GUEST")])];
        for (const index of [first, 1 - first]) {
          await act(async () => waiting[index].give(bodies[index]));
          assert.doesNotMatch(page.text(), /ANNA|GUEST/);
          await page.settle();
          assert.doesNotMatch(page.text(), /ANNA|GUEST/);
        }
        assert.deepEqual([page.location.loads, page.location.clears, page.document.cookie], [1, ["POST a1"], G]);
        await ended(site, page);
      });
    }
  }
});

// Each function of lib/api.ts that asks the API for something, with the request that it makes. The list is made by a call of
// each export, so a new one cannot be forgotten.
async function requestsOf(t: TestContext) {
  const page = await open(t, null, undefined, {}, { cookie: G });
  const names = Object.keys(api).filter((name) => typeof api[name as keyof typeof api] === "function" && !name.endsWith("ApiBaseUrl"));
  const found: Array<{ name: string; method: string; path: string; run: () => Promise<unknown> }> = [];
  for (const name of names) {
    const run = () => (api[name as keyof typeof api] as unknown as (...args: unknown[]) => Promise<unknown>)("a", "b");
    let request: Request | undefined;
    t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
      request ??= { method: options.method ?? "GET", path: new URL(url, "http://localhost").pathname.replace("/api/backend", "") };
      return json({}, 403);
    });
    await run().catch(() => null);
    assert.ok(request, `${name} makes a request`);
    found.push({ name, run, ...request });
  }
  await page.close();
  return found;
}
// Who may ask, as the API itself has it for each of its routes.
const policies = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../api/app/core/authorization.py"), "utf8");
const isPublic = (method: string, path: string) => {
  const rows = [...policies.matchAll(/\("([A-Z]+)", "([^"]+)"\): _p\((\w+)/g)];
  const row = rows.find(([, verb, route]) => verb === method && new RegExp(`^${route.replace(/\{\w+\}/g, "[^/]+")}$`).test(path));
  assert.ok(row, `the API has a route for ${method} ${path}`);
  return row[3] === "PUBLIC";
};

test("each read of a learner's data in lib/api.ts is given to a page only after the API has named the account, and a public one or a guest's asks nothing more", async (t) => {
  let all: Awaited<ReturnType<typeof requestsOf>> = [];
  await t.test("the list", async (inner) => { all = await requestsOf(inner); });
  const reads = all.filter(({ method, path }) => method === "GET" && path !== "/auth/me");
  const personal = reads.filter(({ method, path }) => !isPublic(method, path));
  // Each request for data in the source belongs to one of these functions.
  const source = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../src/lib/api.ts"), "utf8");
  const calls = [...source.matchAll(/apiFetch(?:<[^\n]*?>)?\(\s*[`"][^`"]+[`"]([\s\S]{0,20})/g)].filter(([, rest]) => !/^\s*,\s*\{\s*method/.test(rest));
  assert.equal(calls.length, reads.length + 1, "and /auth/me");
  assert.ok(personal.length >= 13, `${personal.length}`);
  for (const { name } of reads) {
    const own = personal.some((item) => item.name === name);
    const run = () => (api[name as keyof typeof api] as unknown as (...args: unknown[]) => Promise<unknown>)("a", "b");
    await t.test(`${name}, a guest`, async (inner) => {
      const page = await open(inner, tab(inner).page, () => json({ is: "GUEST" }), {}, { cookie: G });
      assert.deepEqual(await run(), { is: "GUEST" });
      assert.equal(page.location.reads, 0);
    });
    await t.test(`${name}, an account`, async (inner) => {
      const held = heldBody();
      const page = await open(inner, tab(inner).page, () => held.response, {}, { cookie: AG });
      let given = false;
      const work = run().then((value) => { given = true; return value; });
      await pause(30);
      assert.equal(page.location.reads, 0, "not before the whole answer is here");
      held.ends({ is: "ANNA" });
      await pause(0);
      assert.equal(given, !own);
      assert.deepEqual(await work, { is: "ANNA" });
      assert.equal(page.location.reads, own ? 1 : 0);
    });
    if (!own) continue;
    for (const [who, me] of [["a guest", nobodyElse], ["the demo learner", { user_id: "demo-learner", auth_provider: "demo" }], ["nobody", null]] as const) {
      await t.test(`${name}, and then ${who} is named`, async (inner) => {
        const page = await open(inner, tab(inner).page, ({ path }) => (path === "/auth/me" ? answerMe(read(me)) : json({ is: "GUEST" })), {}, { cookie: AG, asks: true });
        await act(async () => { await assert.rejects(run(), /not used/); });
        await page.settle();
        assert.deepEqual([page.location.loads, page.location.clears.length, page.text()], [1, 1, NEUTRAL]);
      });
    }
  }
});

test("a 401 for a learner's data or for who is signed in ends an account's page, and no other failure does", async (t) => {
  const refusal = (status: number) => () => json({ detail: "No." }, status);
  for (const [name, run, answer, ends] of [
    ["a read, 401", () => api.fetchLessonNotes("l1"), refusal(401), true],
    ["who is signed in, 401", () => api.fetchMe(), refusal(401), true],
    ["a save, 401", () => api.createLessonNote("l1", "n"), refusal(401), true],
    ["a read, 401 without its body", () => api.fetchLessonNotes("l1"), () => heldBody(401).response, true],
    ["wrong password at the sign-in", () => api.loginAccount("anna@example.test", "p"), refusal(401), false],
    ["wrong password at the delete", () => api.deleteAccount("p"), refusal(401), false],
    ["a public read, 401", () => api.fetchCourseOverview(), refusal(401), false],
    ["a read, 403", () => api.fetchLearnerRecord(), refusal(403), false],
    ["who is signed in, 403", () => api.fetchMe(), refusal(403), false],
    ["the review queue, 409", () => api.fetchProjectReviewQueue(), refusal(409), false],
    ["a read, 503", () => api.fetchLessonNotes("l1"), refusal(503), false],
    ["who is signed in, 503", () => api.fetchMe(), refusal(503), false],
    ["a read, no network", () => api.fetchLessonNotes("l1"), lost, false],
    ["who is signed in, no network", () => api.fetchMe(), lost, false],
  ] as const) {
    for (const cookie of [AG, G]) {
      await t.test(`${name}, ${cookie === G ? "a guest" : "an account"}`, async (inner) => {
        const site = tab(inner);
        const page = await open(inner, site.page, answer, {}, { cookie, pathname: "/lessons/l1", asks: true });
        site.client().setQueryData(["notes", "l1"], "HERE");
        const over = ends && cookie === AG;
        if (cookie === G && /without its body/.test(name)) return;
        await act(async () => { await assert.rejects(run()); });
        await page.settle();
        assert.deepEqual([page.location.loads, page.location.clears.length, site.client().getQueryData(["notes", "l1"])], over ? [1, 1, undefined] : [0, 0, "HERE"]);
      });
    }
  }
});

test("an ended account with one failing read is one load, and then an ordinary guest who can also write", async (t) => {
  let turn = 0;
  const sent: string[] = [];
  const answer = ({ method, path }: Request) => {
    if (method !== "GET") { sent.push(path); return json({ id: 1 }); }
    if (path === "/auth/me") return json(nobodyElse);
    // The queue fails once on each page.
    if (path === "/projects/review-queue") return (turn += 1) % 2 ? json({}, 503) : json([reviewFor("Review of the GUEST")]);
    return json([submissionOf("Work of the GUEST")]);
  };
  let site = tab(t);
  let page = await open(t, site.page, answer, {}, { cookie: AG, pathname: "/projects", asks: true });
  await site.go(projects());
  await act(() => pause(1_300));
  assert.equal(page.location.loads, 1);
  for (let visit = 0; visit < 3; visit += 1) {
    site = tab(t);
    page = await newPage(page, site.page, { asks: true });
    await site.go(projects());
    await act(() => pause(1_300));
    assert.match(page.text(), /Work of the GUEST.*Review of the GUEST/);
    assert.deepEqual([page.location.loads, page.location.clears.length, page.location.reads], [0, 0, 0]);
  }
  const headers: Array<string | null> = [];
  const { fetch } = globalThis;
  t.mock.method(globalThis, "fetch", (url: string, options: RequestInit) => { headers.push(new Headers(options.headers).get("x-qcai-csrf")); return fetch(url, options); });
  await api.createLessonNote("l1", "n");
  assert.deepEqual([sent, headers], [["/content/lessons/l1/notes"], ["g1"]]);
});

const endSession = (page: Page) => act(async () => { await assert.rejects(api.fetchLessonNotes("l1")); await page.settle(); });
test("an account whose cookies stay leaves a neutral page that loads only by its button, whatever else happens", async (t) => {
  for (const [name, clear] of [
    ["refused", () => new Response(null, { status: 403 })], ["failed", () => json({}, 500)], ["no network", lost],
    ["no answer", () => new Promise<Response>(() => undefined)], ["an answer without effect", () => new Response(null, { status: 204 })],
  ] as const) {
    await t.test(name, async (inner) => {
      const site = tab(inner);
      let works = false;
      const done = () => { document.cookie = G; return new Response(null, { status: 204 }); };
      const page = await open(inner, site.page, () => json(nobodyElse), {}, { cookie: AG, pathname: "/lessons/l1", asks: true, onLine: name !== "no network", clear: () => (works ? done() : clear()) });
      await site.go(createElement("p", null, "Note of ANNA"));
      if (name === "no answer") {
        const wait = globalThis.setTimeout;
        Object.assign(globalThis, { setTimeout: (run: () => void, ms: number) => wait(run, ms === 10_000 ? 5 : ms) });
        await endSession(page);
        Object.assign(globalThis, { setTimeout: wait });
      } else {
        await endSession(page);
      }
      const neutral = (clears: number) => {
        assert.deepEqual([page.text(), document.documentElement.hidden, page.location.loads, page.location.clears.length], [NEUTRAL, false, 0, clears]);
        assert.equal(focused.node?.textContent, "Load the page");
      };
      neutral(1);
      for (const event of ["focus", "popstate", "storage", "visibilitychange"]) {
        await act(async () => { (event === "visibilitychange" ? document : window).dispatchEvent(new Event(event)); });
      }
      await connection(page, false);
      await connection(page, true);
      await persisted();
      leave();
      await persisted();
      await page.settle();
      neutral(1);
      if (name !== "no answer") {
        await click(page.button("Load the page"));
        await page.settle();
        neutral(2);
      }
      works = true;
      await click(page.button("Load the page"));
      await page.settle();
      assert.deepEqual([page.location.loads, page.document.cookie], [1, G]);
    });
  }
});

test("an ended account whose cookies the API has taken away itself, or another sign-in has replaced, is one load by itself", async (t) => {
  for (const [name, cookie] of [["taken away", G], ["replaced", `qcai_auth_csrf=b1; ${G}`]]) {
    await t.test(name, async (inner) => {
      const site = tab(inner);
      const page = await open(inner, site.page, () => { document.cookie = cookie; return json({ error: "local_session_ended" }, 401); }, {}, { cookie: AG, asks: true });
      await act(async () => { await assert.rejects(fetchMe()); });
      assert.equal(page.location.loads, 1);
      // The load does not come.
      await act(async () => { window.dispatchEvent(new Event("popstate")); });
      for (const event of ["focus", "popstate", "storage"]) await act(async () => { window.dispatchEvent(new Event(event)); });
      await connection(page, false);
      await connection(page, true);
      await persisted();
      leave();
      await persisted();
      await connection(page, true);
      assert.deepEqual([page.location.loads, page.location.clears, page.document.cookie, page.text()], [1, [], cookie, NEUTRAL]);
      await click(page.button("Load the page"));
      assert.deepEqual([page.location.loads, page.location.clears], [2, []]);
    });
  }
});

test("an answer about the cookies of an ended account that comes after the wait starts no load", async (t) => {
  const site = tab(t);
  const held = heldAnswer();
  const page = await open(t, site.page, () => json(nobodyElse), {}, { cookie: AG, asks: true, clear: () => held.answer });
  const { setTimeout: wait } = globalThis;
  Object.assign(globalThis, { setTimeout: (run: () => void, ms: number) => wait(run, ms === 10_000 ? 5 : ms) });
  await endSession(page);
  Object.assign(globalThis, { setTimeout: wait });
  assert.equal(page.text(), NEUTRAL);
  page.document.cookie = G;
  held.give(new Response(null, { status: 204 }));
  await page.settle();
  assert.equal(page.location.loads, 0);
  await click(page.button("Load the page"));
  assert.deepEqual([page.location.loads, page.location.clears.length], [1, 1]);
});

test("a sign-in in another tab before the cookies of an ended account are taken away stays", async (t) => {
  const site = tab(t);
  const page = await open(t, site.page, () => json(nobodyElse), {}, {
    cookie: AG, asks: true, clear: () => { document.cookie = `qcai_auth_csrf=b1; ${G}`; return new Response(null, { status: 403 }); },
  });
  await endSession(page);
  assert.deepEqual([page.location.loads, page.document.cookie], [1, `qcai_auth_csrf=b1; ${G}`]);
});

test("answers that arrive together share one question whose they are, and a later one asks again", async (t) => {
  const site = tab(t);
  const asked: Array<() => void> = [];
  const page = await open(t, site.page, ({ path }) => (path === "/auth/me" ? new Promise((resolve) => asked.push(() => resolve(json(learner("anna"))))) : json([])), {}, { cookie: A, asks: true });
  const given: string[] = [];
  const reads = [api.fetchAdaptivePath, api.fetchSkillGapReport, api.fetchLearningDashboard, api.fetchCourseProgress].map((run) => run().then(() => given.push("early")));
  await until(() => asked.length > 0);
  await page.settle();
  assert.equal(asked.length, 1);
  // The question that is on its way was asked before this answer was here.
  const later = api.fetchTutorThreads().then(() => given.push("late"));
  await until(() => asked.length > 1);
  asked[0]();
  await Promise.all(reads);
  await page.settle();
  assert.deepEqual(given, ["early", "early", "early", "early"]);
  asked[1]();
  await later;
  assert.deepEqual([asked.length, page.location.loads], [2, 0]);
});

test("a read and the question whose it is share one limit, and a status that is known stays known without its body", async (t) => {
  const turns = () => act(async () => { for (let turn = 0; turn < 20; turn += 1) await Promise.resolve(); });
  for (const status of [200, 409]) {
    await t.test(`${status}`, async (inner) => {
      const site = tab(inner);
      const held = heldBody(status);
      await open(inner, site.page, ({ path }) => (path === "/auth/me" ? new Promise<Response>(() => undefined) : held.response), {}, { cookie: A, asks: true });
      const tick = stillHere(inner);
      let error: Error | undefined;
      void api.fetchProjectReviewQueue().catch((reason: Error) => { error = reason; });
      await turns();
      await tick(14_000);
      if (status === 200) held.ends([]);
      await turns();
      await tick(999);
      await turns();
      assert.equal(error, undefined);
      await tick(1);
      await turns();
      const failed = error as Error | undefined;
      const retry = site.client().getDefaultOptions().queries?.retry as (count: number, reason: Error) => boolean;
      assert.ok(failed);
      assert.deepEqual([failed.constructor.name, (failed as { status?: number }).status, retry(0, failed)], status === 200 ? ["TimedOutError", undefined, true] : ["ApiError", 409, false]);
    });
  }
});

test("the answer to a save is shown only to the learner who made it, and a check that fails does not say that it was refused", async (t) => {
  const later = () => json({ detail: "Later." }, 429);
  const anna = () => json(learner("anna"));
  for (const [name, checks, said, loads] of [
    ["the session has ended", [() => json(nobodyElse)], /not used/, 1],
    ["no answer to the check", [later, later], /^Error: We could not confirm that this worked/, 0],
    ["a final refusal of the check", [() => json({ detail: "No." }, 403)], /^Error: We could not confirm that this worked/, 0],
    ["no answer to the check at first", [later, anna], /^sent$/, 0],
    ["no network for the check at first", [lost, anna], /^sent$/, 0],
    ["no answer at first, and then the session has ended", [later, () => json(nobodyElse)], /not used/, 1],
    ["the same learner", [anna], /^sent$/, 0],
  ] as const) {
    for (const [what, run] of [["a note", () => api.createLessonNote("l1", "n")], ["a tutor turn", () => chatWithTeachingAssistant({ message: "Q" }, "key")]] as const) {
      await t.test(`${what}, ${name}`, async (inner) => {
        const sent: string[] = [];
        const page = await open(inner, tab(inner).page, ({ path }) => {
          if (path === "/auth/me") return checks[page.location.reads - 1]();
          sent.push(path);
          return json({ id: 1 });
        }, {}, { cookie: AG, asks: true });
        let result = "";
        await act(async () => { result = await run().then(() => "sent", String); });
        await page.settle();
        assert.match(result, said);
        assert.deepEqual([page.location.loads, page.location.reads, sent.length], [loads, checks.length, 1]);
        if (loads) return;
        await api.postAnalyticsEvent("x");
        assert.equal(page.location.reads, checks.length, "nobody sees the answer to an event");
      });
    }
  }
});

test("a save and the read after it show the new note, and a failed refresh of the same learner keeps what is typed", async (t) => {
  const site = tab(t);
  const notes = [{ id: 1, body: "First note", lesson_slug: "l1", created_at: "2026-12-01T10:00:00Z" }];
  let me = () => json(learner("anna"));
  const page = await open(t, site.page, ({ method, path }) => {
    if (path === "/auth/me") return me();
    if (method === "POST" && path.endsWith("/notes")) notes.unshift({ ...notes[0], id: 2, body: "Second note" });
    return json(path.endsWith("/notes") && method === "GET" ? notes : {});
  }, {}, { cookie: AG, pathname: "/lessons/l1", asks: true });
  site.client().setDefaultOptions({ queries: { ...site.client().getDefaultOptions().queries, retryDelay: 1 } });
  await site.go(createElement(NotesPanel, { lessonSlug: "l1" }));
  await until(() => page.text().includes("First note"));
  await page.type("Lesson note", "Second note");
  await page.submit("Save note");
  await until(() => page.text().includes("Second note"));
  assert.match(page.text(), /Second note.*First note/);
  await page.type("Lesson note", "Not saved yet");
  me = () => json({}, 503);
  await act(async () => { await site.client().invalidateQueries({ queryKey: ["notes", "l1"] }); });
  await page.settle();
  assert.match(page.text(), /Try again.*Second note.*First note|Second note.*First note.*Try again/);
  assert.deepEqual([page.typed("Lesson note"), page.location.loads], ["Not saved yet", 0]);
});

const EARLIER = "Earlier words of ANNA";
test("the conversation of an ended account goes neither into the next question nor into the storage, and a failed check sends nothing", async (t) => {
  for (const visit of ["navigate", "reload"]) {
    for (const waiting of [false, true]) {
      for (const keys of ["uuidv7", undefined]) {
        for (const then of ["the session ends", "the session ended before", "the check fails", "the same learner"] as const) {
          await t.test(`${visit}, ${waiting ? "a" : "no"} waiting question, ${keys ? "with" : "without"} keys, ${then}`, async (inner) => {
            const site = tab(inner);
            let me = () => json(then === "the session ended before" ? nobodyElse : learner("anna"));
            const sent: string[] = [];
            const page = await open(inner, site.page, ({ path }) => {
              if (path === "/auth/me") return me();
              if (path === "/assistant/chat") return json({ detail: "This conversation was not found." }, 404);
              return json(({
                "/assistant/threads": [{ id: "t1" }], "/health": { tutor_submission_keys: keys },
                "/assistant/threads/t1": { id: "t1", messages: [{ id: "m1", role: "user", content: EARLIER, created_at: "2026-12-01T10:00:00Z" }] },
              } as Record<string, unknown>)[path] ?? {});
            }, {}, { cookie: AG, pathname: "/lessons/l1", visit, asks: true });
            const { fetch } = globalThis;
            inner.mock.method(globalThis, "fetch", (url: string, options: RequestInit) => { if (url.endsWith("/assistant/chat")) sent.push(String(options.body)); return fetch(url, options); });
            const writes: string[] = [];
            if (waiting) beginSubmission(page.storage, await submissionOwner(learner("anna")), { message: "Waiting question" });
            const setItem = page.storage.setItem;
            Object.assign(page.storage, { setItem(key: string, value: string) { if (key === "qcai-tutor-pending-submission") writes.push(value); setItem(key, value); } });
            await site.go(createElement(TeachingAssistantChat));
            await click(page.button("Open teaching assistant"));
            if (then === "the session ended before") {
              await until(() => page.location.loads > 0);
              assert.doesNotMatch(page.text(), /ANNA/, "never shown");
              assert.deepEqual([sent, writes, page.kept.has("qcai-tutor-pending-submission")], [[], [], false]);
              return;
            }
            await until(() => page.text().includes(EARLIER));
            await page.settle();
            if (then === "the session ends") me = () => json(nobodyElse);
            if (then === "the check fails") me = () => json({}, 503);
            await page.type("", "Next question");
            await page.submit("");
            await until(() => page.location.loads > 0 || /could not check|API request failed|was not found/.test(page.text()));
            await page.settle();
            if (then === "the same learner") {
              // What the server refuses was anna's own question with her own conversation.
              assert.equal(sent.length, 1);
              assert.ok(sent[0].includes(EARLIER));
              assert.equal(page.location.loads, 0);
              me = () => json(nobodyElse);
              await act(async () => { await assert.rejects(fetchMe(), /not used/); });
              await page.settle();
              assert.deepEqual([page.text(), page.kept.has("qcai-tutor-pending-submission")], [NEUTRAL, false], "and nothing of it stays for the next learner");
              return;
            }
            assert.deepEqual([sent, writes], [[], []]);
            if (then === "the check fails") {
              assert.equal(page.typed(""), "Next question", "it can be sent again");
              assert.equal(page.location.loads, 0);
            } else {
              assert.deepEqual([page.text(), page.location.loads, page.kept.has("qcai-tutor-pending-submission")], [NEUTRAL, 1, false]);
            }
          });
        }
      }
    }
  }
});

test("a paused review after a server-only session end withholds the answer and is never replayed as a guest", async (t) => {
  t.after(() => onlineManager.setOnline(true));
  onlineManager.setOnline(true);
  const site = tab(t);
  const check = heldAnswers();
  const writes: string[] = [];
  let expired = false;
  const page = await open(t, site.page, (request) => {
    if (request.path === "/auth/me") return expired ? check.answer(request) : json(learner("reviewer"));
    if (request.method === "POST") {
      writes.push(request.path);
      // An older API can take this write. Only the API can prevent it.
      return json({ id: 7 });
    }
    return json(request.path === "/projects/review-queue"
      ? [{ ...reviewFor("Review target"), rubric: [{ id: "clarity", label: "Clarity", description: "" }] }]
      : []);
  }, {}, { cookie: AG, pathname: "/projects", asks: true });
  await site.go(projects());
  await until(() => page.text().includes("Review target") && site.client().isFetching() === 0);
  await act(async () => onlineManager.setOnline(false));
  await page.type("Peer review feedback", "Explain the comparison group.");
  await click(page.button("Submit review"));
  await until(() => page.text().includes("Waiting for a connection to send your review"));
  const attempt = site.client().getMutationCache().find({ mutationKey: ["peer-review"] });
  assert.ok(attempt?.state.isPaused);
  assert.deepEqual(writes, []);

  // No readable cookie changed, so the browser first learns of the expiry after the write.
  expired = true;
  assert.equal(page.document.cookie, AG);
  await act(async () => onlineManager.setOnline(true));
  await until(() => check.waiting.length > 0);
  assert.deepEqual(writes, ["/projects/reviews"]);
  assert.equal(attempt.state.data, undefined);
  assert.doesNotMatch(page.text(), /Your review was sent/);
  await act(async () => check.waiting[0].give(json(nobodyElse)));
  await until(() => page.location.loads === 1);
  assert.deepEqual([page.location.loads, page.location.clears, page.document.cookie], [1, ["POST a1"], G]);
  await ended(site, page);

  // The shared timer of a second identity check must not dispatch on a retired page.
  await act(async () => {
    for (let step = 0; step < 100 && attempt.state.status === "pending"; step += 1) await pause(20);
    onlineManager.setOnline(false);
    onlineManager.setOnline(true);
  });
  await page.settle();
  assert.equal(attempt.state.status, "error");
  assert.equal(attempt.state.data, undefined);
  assert.doesNotMatch(page.text(), /Review target|Explain the comparison|Your review was sent/);
  assert.equal(check.waiting.length, 1);
  assert.deepEqual(writes, ["/projects/reviews"]);
});
