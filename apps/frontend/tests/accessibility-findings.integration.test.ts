import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import type { ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import AboutPage from "../src/app/about/page";
import PrivacyPage from "../src/app/privacy/page";
import SupportPage from "../src/app/support/page";
import { BuilderStudio } from "../src/components/builder-studio";
import { SiteFooter } from "../src/components/site-footer";
import { newPageRead } from "../src/lib/page-read";
import type { BuilderScenario } from "../src/lib/types";

// DI-189: the accessibility findings that slice 11-C left outside its files (Phase 11 spec section 13, findings 7, 10,
// 14 and 15). axe reports the first one only at a width where the table scrolls, and none of the others.

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = resolve(HERE, "../src");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8").replace(/\r\n/g, "\n");
const COMPONENTS = readdirSync(SRC, { recursive: true, encoding: "utf8" })
  .map((path) => path.replace(/\\/g, "/"))
  .filter((path) => path.endsWith(".tsx"));

// answers: what the open page has read, by the query's name.
const markupOf = (node: ReactNode, answers: Record<string, unknown> = {}) => {
  const client = new QueryClient();
  for (const [name, answer] of Object.entries(answers)) client.setQueryDefaults([name], { initialData: answer });
  return renderToStaticMarkup(createElement(QueryClientProvider, { client }, node));
};
const textOf = (html: string) => html.replace(/<[^>]+>/g, "").replace(/&amp;/g, "&").replace(/\s+/g, " ").trim();

test("every wide table sits in a named region that the keyboard can scroll", () => {
  // The rendered privacy page: one region per table, named as the heading above it.
  const markup = markupOf(createElement(PrivacyPage));
  const wraps = [...markup.matchAll(/<h2>([^<]+)<\/h2>(?:(?!<h2>)[\s\S])*?<div class="panel-table-wrap"([^>]*)>\s*<table/g)];
  assert.deepEqual(wraps.map((match) => match[1]), ["Retention schedule", "Cookie inventory", "Browser storage"]);
  assert.equal(markup.match(/<table/g)?.length, wraps.length, "no table outside a region");
  for (const [, heading, attributes] of wraps) {
    assert.equal(attributes, ` role="region" aria-label="${heading}" tabindex="0"`, heading);
  }
  // The same on every other page, and a visible focus ring for the region.
  let regions = 0;
  for (const path of COMPONENTS) {
    for (const [tag] of read(path).matchAll(/<div className="panel-table-wrap"[^>]*>/g)) {
      assert.match(tag, /role="region" aria-label="[^"]+" tabIndex=\{0\}/, path);
      regions += 1;
    }
  }
  assert.ok(regions >= 6);
  assert.match(read("app/globals.css"), /\.panel-table-wrap:focus-visible \{\n\s+outline: \d+px solid/);
});

test("every link that opens a new tab says so, after its visible words", async (t) => {
  const offline = t.mock.method(globalThis, "fetch", async () => new Response("{}", { status: 503 }));
  const pages: Array<[string, ReactNode, string[]]> = [
    ["the about page", await AboutPage(), ["Inspect GitHub"]],
    ["the support page", createElement(SupportPage), ["Inspect GitHub"]],
    ["the footer", createElement(SiteFooter), ["GitHub repository"]],
  ];
  offline.mock.restore();
  for (const [name, node, visible] of pages) {
    const links = [...markupOf(node).matchAll(/<a\b([^>]*)>([\s\S]*?)<\/a>/g)].filter((match) => /target=/.test(match[1]));
    assert.deepEqual(links.map((match) => textOf(match[2])), visible.map((words) => `${words} (new tab)`), name);
    for (const [, attributes, content] of links) {
      // The words are the link's content, so its name keeps what a learner sees; an aria-label would replace it.
      assert.doesNotMatch(attributes, /aria-label/, name);
      assert.match(content, /<span class="sr-only"> \(new tab\)<\/span>$/, name);
    }
  }
  // The same for every link in the source, and nothing opens a tab without a link.
  let links = 0;
  for (const path of COMPONENTS) {
    const source = read(path);
    const opened = [...source.matchAll(/<(a|Link)\b(?:(?!>\n|">)[\s\S])*?target=[\s\S]*?<\/\1>/g)];
    assert.equal(opened.length, source.match(/\btarget=/g)?.length ?? 0, `${path}: each target is a link's`);
    for (const [link] of opened) {
      assert.match(link, /\(new tab\)[`"}]*<\/span>\s*<\/(?:a|Link)>$/, path);
      links += 1;
    }
    assert.doesNotMatch(source, /window\.open\(/, path);
  }
  assert.ok(links >= 4);
});

test("a builder slot's name has one full stop after each part", () => {
  const slot = (id: string, description: string) => ({ id, label: `Step ${id}`, description, x: 0, y: 0 });
  const scenario: BuilderScenario = {
    slug: "scenario", title: "Scenario", domain: "Routing", summary: "", unlock_order: 1, points_reward: 100, nodes: [], connections: [],
    slots: [slot("1", "Capture the raw problem state."), slot("2", "Read the state")],
    unlocked: true, completed: false, best_completion_percent: 0,
  };
  const pageRead = newPageRead();
  const markup = markupOf(createElement(BuilderStudio, { feed: null, pageRead }), { "builder-scenarios": [scenario] });
  assert.deepEqual([...markup.matchAll(/ aria-label="(Step [^"]*)"/g)].map((match) => match[1]), [
    "Step 1. Capture the raw problem state. Drop a concept here.",
    "Step 2. Read the state. Drop a concept here.",
  ]);
  // The shipped descriptions end with a full stop of their own, which the name repeated.
  const service = readFileSync(resolve(HERE, "../../api/app/services/microlearning.py"), "utf8");
  const slots = [...service.matchAll(/"slots": \[([\s\S]*?)\n        \],/g)].flatMap((match) => [...match[1].matchAll(/"description": "([^"]+)"/g)]);
  assert.ok(slots.length >= 15 && slots.every(([, description]) => /[^.]\.$/.test(description)));
});
