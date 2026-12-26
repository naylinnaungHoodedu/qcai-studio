import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";

import React from "react";
import type { ReactElement, ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { SearchPageView } from "../src/components/search-page";

// The search page says which of its states it is in: not started, searching, found, nothing found or failed. The page
// itself runs here: its hooks are replaced by a store that outlives a render, its handlers are called from the element
// tree, and only fetch is a stand-in.
type Props = Record<string, unknown> & { children?: ReactNode };
type Reply = { status?: number; body?: unknown; headers?: Record<string, string> };

const RESULT = (title: string) => ({
  chunk_id: title, title, source_title: "Notes", source_kind: "document", excerpt: "An excerpt.", score: 1, lesson_slug: null, timestamp_label: null,
});
const NOT_STARTED = "Run a search to surface source-grounded evidence.";
const settle = () => new Promise((done) => setTimeout(done, 10));

function elementsOf(node: ReactNode): Array<ReactElement<Props>> {
  if (Array.isArray(node)) {
    return node.flatMap(elementsOf);
  }
  return React.isValidElement<Props>(node) ? [node, ...elementsOf(node.props.children)] : [];
}

const textOf = (node: ReactNode) =>
  renderToStaticMarkup(React.createElement("div", null, node)).replace(/<[^>]+>/g, "").replaceAll("&#x27;", "'").replaceAll("&quot;", '"').trim();

function mountPage(t: TestContext) {
  const cells: unknown[] = [];
  let cursor = 0;
  const cell = (initial: unknown) => {
    const index = cursor++;
    if (index === cells.length) {
      cells.push(typeof initial === "function" ? initial() : initial);
    }
    return index;
  };
  t.mock.method(React, "useState", ((initial: unknown) => {
    const index = cell(initial);
    return [cells[index], (next: unknown) => {
      cells[index] = typeof next === "function" ? next(cells[index]) : next;
    }];
  }) as typeof React.useState);
  t.mock.method(React, "useRef", ((initial: unknown) => cells[cell({ current: initial })]) as typeof React.useRef);

  const asked: string[] = [];
  const replies: Array<(reply: Reply) => void> = [];
  t.mock.method(globalThis, "fetch", (async (input: unknown) => {
    const url = new URL(String(input), "http://127.0.0.1");
    if (!url.pathname.endsWith("/search")) {
      return Response.json({});
    }
    asked.push(url.searchParams.get("query") ?? "");
    return new Promise<Response>((answer) => {
      replies.push(({ status = 200, body = [], headers }) => answer(Response.json(body, { status, headers })));
    });
  }) as typeof fetch);

  const render = () => {
    cursor = 0;
    return SearchPageView();
  };
  const elements = () => elementsOf(render());
  const button = (label: string) => elements().find((element) => element.type === "button" && textOf(element).startsWith(label))?.props;
  const click = async (label: string) => {
    const found = button(label);
    assert.ok(found, `there is a button "${label}"`);
    if (found.type === "submit") {
      const form = elements().find((element) => element.type === "form");
      (form?.props.onSubmit as (event: unknown) => void)({ preventDefault() {} });
    } else {
      (found.onClick as () => void)();
    }
    await settle();
  };
  return {
    asked,
    button,
    click,
    write(value: string) {
      const box = elements().find((element) => element.type === "textarea");
      (box?.props.onChange as (event: unknown) => void)({ target: { value } });
    },
    box: () => elements().find((element) => element.type === "textarea")?.props.value,
    async reply(reply: Reply) {
      replies.shift()?.(reply);
      await settle();
    },
    // The one live region of the page, and everything that is on it.
    live() {
      const regions = elements().filter((element) => element.props.role === "status" || element.props.role === "alert" || element.props["aria-live"]);
      assert.equal(regions.length, 1, "one live region, in every state");
      assert.equal(regions[0].props.role, "status");
      return textOf(regions[0]);
    },
    refs: () =>
      elements()
        .filter((element) => element.props.ref)
        .map((element) => ({ label: textOf(element), ref: element.props.ref as { current: unknown } })),
    text: () => textOf(render()),
    markup: () => renderToStaticMarkup(render()),
  };
}

test("before the first search the page says how to start, and announces nothing", (t) => {
  const page = mountPage(t);
  assert.equal(page.live(), "");
  assert.ok(page.text().includes(NOT_STARTED));
  assert.equal(page.button("Try again"), undefined);
});

test("while a search runs the page says so, and starts no second one", async (t) => {
  const page = mountPage(t);
  await page.click("Search");
  assert.equal(page.live(), "Searching for “QUBO logistics”...");
  assert.ok(!page.text().includes(NOT_STARTED), "the page no longer says that no search has run");
  await page.click("Searching...");
  await page.click("quantum vision");
  assert.deepEqual(page.asked, ["QUBO logistics"], "one request");
  assert.equal(page.box(), "QUBO logistics", "an example that starts nothing changes nothing");
  // A disabled button loses the keyboard's focus.
  for (const label of ["Searching...", "quantum vision"]) {
    assert.ok(!page.button(label)?.disabled, `${label} keeps the focus`);
    assert.equal(page.button(label)?.["aria-disabled"], true, label);
  }
  await page.reply({ body: [RESULT("First"), RESULT("Second")] });
  assert.equal(page.live(), "2 results for “QUBO logistics”.");
  assert.ok(page.text().includes("First") && page.text().includes("Second"));
  assert.equal(page.button("Search")?.["aria-disabled"], false);
  await page.click("quantum vision");
  await page.reply({ body: [RESULT("Third")] });
  assert.equal(page.live(), "1 result for “quantum vision”.");
});

test("a search that finds nothing names its own query, as text and cut to a readable length", async (t) => {
  const page = mountPage(t);
  page.write("  <b>no\n\nsuch</b>   thing ");
  await page.click("Search");
  page.write("something else");
  await page.reply({ body: [] });
  assert.match(page.markup(), /Nothing found for <bdi>“&lt;b&gt;no such&lt;\/b&gt; thing”<\/bdi>\. Try other words, or one of the examples\./);
  assert.ok(!page.text().includes(NOT_STARTED));
  assert.equal(page.button("Try again"), undefined);
  page.write("é🙂".repeat(200));
  await page.click("Search");
  await page.reply({ body: [] });
  const shown = page.live().match(/“(.*)”/)?.[1] ?? "";
  assert.equal(shown, `${"é🙂".repeat(40)}…`, "80 characters, none cut in half");
});

test("a failed search is announced, is not an empty result, and can be tried again", async (t) => {
  const page = mountPage(t);
  await page.click("Search");
  await page.reply({ status: 500, body: { detail: "Internal failure text" } });
  assert.equal(page.live(), "The search for “QUBO logistics” did not finish. Please try again.");
  assert.doesNotMatch(page.text(), /Internal failure text|Nothing found|Run a search/);
  page.write("another query");
  await page.click("Try again");
  await page.click("Try again");
  assert.deepEqual(page.asked, ["QUBO logistics", "QUBO logistics"], "the failed search runs once more");
  assert.equal(page.box(), "another query", "the text in the box stays");
  assert.equal(page.live(), "Searching for “QUBO logistics”...");
  assert.equal(page.button("Try again")?.["aria-disabled"], true, "the button stays, so the focus does");
  await page.reply({ status: 429, headers: { "retry-after": "30" } });
  assert.equal(page.live(), "The search for “QUBO logistics” did not finish. Too many requests right now. Wait about 30 seconds and try again.");
  await page.click("Try again");
  await page.reply({ body: [RESULT("First")] });
  assert.equal(page.live(), "1 result for “QUBO logistics”.");
  assert.equal(page.button("Try again"), undefined);
});

test("a search that is too long says so in plain words, and offers no second try that cannot succeed", async (t) => {
  const page = mountPage(t);
  page.write("x".repeat(501));
  await page.click("Search");
  await page.reply({ status: 422, body: { detail: [{ loc: ["query", "query"], msg: "String should have at most 500 characters" }] } });
  assert.ok(page.live().endsWith("…” did not finish. It was not accepted. A search can have at most 500 characters."), page.live());
  assert.doesNotMatch(page.text(), /query\.query|String should/);
  assert.equal(page.button("Try again"), undefined);
});

test("a key held down on a button sends nothing again, and a new press does", async (t) => {
  const page = mountPage(t);
  await page.click("Search");
  await page.reply({ status: 429 });
  for (const label of ["Search", "quantum vision", "Try again"]) {
    const press = page.button(label)?.onKeyDown as ((event: unknown) => void) | undefined;
    assert.ok(press, `${label} looks at its keys`);
    let stopped = 0;
    const preventDefault = () => (stopped += 1);
    press({ repeat: false, key: "Enter", target: { tagName: "BUTTON" }, preventDefault });
    press({ repeat: true, key: "Tab", target: { tagName: "BUTTON" }, preventDefault });
    assert.equal(stopped, 0, `${label}: a new press and the Tab key work`);
    press({ repeat: true, key: "Enter", target: { tagName: "BUTTON" }, preventDefault });
    assert.equal(stopped, 1, `${label}: a held Enter is stopped`);
  }
});

test("a failed search keeps the results on the page and says which search they are from", async (t) => {
  const page = mountPage(t);
  await page.click("Search");
  await page.reply({ body: [RESULT("First")] });
  await page.click("quantum vision");
  await page.reply({ status: 503 });
  assert.equal(
    page.live(),
    "The search for “quantum vision” did not finish. Please try again. The results below are from your search for “QUBO logistics”.",
  );
  assert.ok(page.text().includes("First"));
  // After an empty answer there is nothing below to speak of.
  await page.click("Search");
  await page.reply({ body: [] });
  await page.click("Search");
  await page.reply({ status: 503 });
  assert.equal(page.live(), "The search for “quantum vision” did not finish. Please try again.");
});

test("while a new search runs, the results on the page are named as those of the earlier one", async (t) => {
  const page = mountPage(t);
  await page.click("Search");
  await page.reply({ body: [RESULT("First")] });
  await page.click("quantum vision");
  assert.equal(page.live(), "Searching for “quantum vision”... The results below are from your search for “QUBO logistics”.");
  assert.ok(page.text().includes("First"));
  await page.reply({ body: [] });
  await page.click("Search");
  assert.equal(page.live(), "Searching for “quantum vision”...", "nothing is below");
});

test("a second try that is refused moves the focus from the leaving button to the query, and only then", async (t) => {
  for (const [focused, status, moves] of [[true, 422, 1], [true, 503, 0], [false, 422, 0]] as const) {
    await t.test(`focus on the button: ${focused}, answer ${status}`, async (inner) => {
      const page = mountPage(inner);
      page.write("x".repeat(501));
      await page.click("Search");
      await page.reply({ status: 503 });
      const button = {};
      let moved = 0;
      const refOf = (label: string) => {
        const found = page.refs().find((item) => item.label.startsWith(label));
        assert.ok(found, `${label} has a ref`);
        return found.ref;
      };
      refOf("Try again").current = button;
      refOf("xxx").current = { focus: () => (moved += 1) };
      Object.defineProperty(globalThis, "document", { configurable: true, value: { activeElement: focused ? button : {}, cookie: "" } });
      try {
        await page.click("Try again");
        await page.reply({ status });
        assert.equal(moved, moves);
        assert.equal(page.button("Try again") === undefined, status === 422, "only a refusal takes the button away");
      } finally {
        Reflect.deleteProperty(globalThis, "document");
      }
    });
  }
});

test("a finished second try moves the focus from the leaving button to the results, and only then", async (t) => {
  for (const [focused, moves] of [[true, 1], [false, 0]] as const) {
    await t.test(`focus on the button: ${focused}`, async (inner) => {
      const page = mountPage(inner);
      let moved = 0;
      await page.click("Search");
      await page.reply({ status: 500 });
      const button = {};
      const refs = (label: string) => {
        const found = page.refs().find((item) => item.label.startsWith(label));
        assert.ok(found, `${label} has a ref`);
        return found.ref;
      };
      refs("Try again").current = button;
      refs("Search results").current = { focus: () => (moved += 1) };
      Object.defineProperty(globalThis, "document", { configurable: true, value: { activeElement: focused ? button : {}, cookie: "" } });
      try {
        await page.click("Try again");
        await page.reply({ status: 500 });
        assert.equal(moved, 0, "a try that fails again leaves the focus on the button");
        await page.click("Try again");
        await page.reply({ body: [RESULT("First")] });
        assert.equal(moved, moves);
      } finally {
        Reflect.deleteProperty(globalThis, "document");
      }
    });
  }
});
