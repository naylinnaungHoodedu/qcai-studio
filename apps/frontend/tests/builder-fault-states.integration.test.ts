import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import type { TestContext } from "node:test";
import { fileURLToPath } from "node:url";

import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Children, createElement } from "react";
import type { ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import jsxRuntime from "react/jsx-runtime";

import { BuilderFeed, BuilderMetrics, BuilderStudio } from "../src/components/builder-studio";
import { newPageRead } from "../src/lib/page-read";
import type { BuilderFeedItem, BuilderProfile, BuilderScenario } from "../src/lib/types";

// While a read of the builder's page fails, the page says so. It never says that there are no maps, no badges or 0
// points; it keeps what it had read before, with a note; and each failed list has a way to try again.
const SCENARIO: BuilderScenario = {
  slug: "one", title: "First circuit", domain: "Routing", summary: "A summary.", unlock_order: 1, points_reward: 150,
  nodes: [{ id: "n", label: "Encode", description: "Encode it.", color: "#123" }],
  slots: [{ id: "s", label: "Step 1", description: "Begin.", x: 8, y: 30 }], connections: [], unlocked: true, completed: true, best_completion_percent: 100,
};
const PROFILE: BuilderProfile = {
  user_id: "learner", total_points: 120, current_streak: 3, completion_percent: 50, completed_scenarios: 1, unlocked_scenarios: 1, badges: ["First badge"],
  next_challenge_slug: null,
};
const MAP: BuilderFeedItem = {
  id: 1, public_handle: "handle-1", scenario_slug: "one", scenario_title: "A shared map", caption: "", completion_percent: 100, created_at: "2026-12-01T12:00:00Z",
};
const NAMES = ["builder-scenarios", "builder-profile", "builder-feed"] as const;
type Name = (typeof NAMES)[number];
const NO_CLAIM = /No shared maps yet|No scenario available|Complete and share maps to unlock|This deployment has not/;
const ZERO = /(?<![\d.])0(?!\d)/;

type Start = { scenarios?: BuilderScenario[] | null; profile?: BuilderProfile | null; feed?: BuilderFeedItem[] | null };

function openBuilder({ scenarios = null, profile = null, feed = null }: Start = {}) {
  const pageRead = newPageRead();
  // As in the browser once its own read has failed: showing the page again starts no new read by itself.
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, retry: false, retryOnMount: false, refetchOnMount: false } } });
  const show = (node: ReactNode) => renderToStaticMarkup(createElement(QueryClientProvider, { client }, node));
  // The first answers of the two personal reads, which the open page makes.
  if (scenarios) client.setQueryData(["builder-scenarios", pageRead.id], scenarios);
  if (profile) client.setQueryData(["builder-profile", pageRead.id], profile);
  const studio = () => show(createElement(BuilderStudio, { feed: createElement(BuilderFeed, { initialFeed: feed, pageRead }), pageRead }));
  const metrics = () => show(createElement(BuilderMetrics, { pageRead }));
  studio();
  const query = (name: Name) => {
    const found = client.getQueryCache().find({ queryKey: [name, pageRead.id] });
    assert.ok(found, name);
    return found;
  };
  return {
    studio,
    metrics,
    query,
    async fail(...names: Name[]) {
      for (const name of names) {
        await client.prefetchQuery({ queryKey: [name, pageRead.id], queryFn: () => Promise.reject(new Error("Internal failure text")), staleTime: 0 });
        assert.equal(query(name).state.status, "error", name);
      }
    },
  };
}

const plain = (markup: string) =>
  markup.replace(/<[^>]+>/g, " ").replaceAll("&#x27;", "'").replaceAll("&quot;", '"').replace(/\s+/g, " ").trim();
// What the read notes' live regions say; the workbench's own region is not one of them.
const said = (markup: string) =>
  [...markup.matchAll(/<p([^>]*) role="status">([^<]*)<\/p>/g)].filter((match) => !match[1].includes("builder-workbench-status")).map((match) => match[2]);
const FAILED = {
  "builder-scenarios": "The scenarios could not be loaded.",
  "builder-profile": "Your points and badges could not be loaded.",
  "builder-feed": "The shared maps could not be loaded.",
};
const KEPT = {
  "builder-scenarios": "The scenarios could not be updated. You see the last ones that were loaded.",
  "builder-profile": "Your points and badges could not be updated. You see the last ones that were loaded.",
  "builder-feed": "The shared maps could not be updated. You see the last ones that were loaded.",
};

test("while the first reads run, and once they have an answer, no read note says anything", async () => {
  for (const start of [{}, { scenarios: [SCENARIO], profile: PROFILE, feed: [MAP] }]) {
    const page = openBuilder(start);
    assert.deepEqual(said(page.studio()), ["", "", ""], "the live regions are there, and empty");
    assert.doesNotMatch(page.studio(), /Try again/);
  }
  const loading = openBuilder();
  assert.doesNotMatch(plain(loading.metrics()), ZERO, "no zero for a value that is still on its way");
  assert.match(plain(loading.studio()), /– bonus points.*– placed/);
});

test("a confirmed empty answer is still shown as one", () => {
  const page = openBuilder({ scenarios: [], profile: { ...PROFILE, total_points: 0, current_streak: 0, completion_percent: 0, completed_scenarios: 0, badges: [] }, feed: [] });
  const studio = plain(page.studio());
  assert.match(studio, /No scenario available yet/);
  assert.match(studio, /Complete and share maps to unlock badges\./);
  assert.match(studio, /No shared maps yet/);
  assert.match(plain(page.metrics()), /Total points 0 .*Current streak 0 .*progress 0% 0 of 0 scenarios fully solved\./);
});

test("a failed read is no empty list and no zero: the page says what could not be loaded, and unknown values are unknown", async () => {
  const page = openBuilder();
  await page.fail(...NAMES);
  const markup = page.studio();
  const studio = plain(markup);
  assert.deepEqual(said(markup), NAMES.map((name) => FAILED[name]));
  assert.doesNotMatch(studio, NO_CLAIM);
  assert.doesNotMatch(studio, /Loading|Internal failure text/);
  assert.doesNotMatch(studio.replace("Keyboard", ""), ZERO);
  assert.match(studio, /Workbench Scenarios not loaded Unknown Bonus points: unknown/);
  assert.match(studio, /Steps: unknown/);
  assert.match(studio, /The circuit appears here once the scenarios are loaded\./);
  // One way to try again per list, and one where the circuit would be.
  assert.equal(markup.match(/>Try again</g)?.length, 4);
  const metrics = plain(page.metrics());
  assert.doesNotMatch(metrics, ZERO);
  assert.match(metrics, /Total points Unknown Your points could not be loaded\. Try again under Badge rack\. Current streak Unknown Your streak could not be loaded\. Try again under Badge rack\. Course builder progress Unknown Solved: unknown\. Scenarios: unknown\.$/);
});

test("one failed read hides nothing of the others", async () => {
  const page = openBuilder({ scenarios: [SCENARIO, { ...SCENARIO, slug: "two", title: "Second" }], feed: [MAP] });
  await page.fail("builder-profile");
  const markup = page.studio();
  assert.deepEqual(said(markup), ["", FAILED["builder-profile"], ""]);
  assert.match(plain(markup), /First circuit.*150 bonus points.*0 \/ 1 placed.*A shared map/);
  assert.match(plain(page.metrics()), /Solved: unknown\. Scenarios: 2\.$/);
});

test("what was read before stays on the page when a later read fails, with a note", async () => {
  const page = openBuilder({ scenarios: [SCENARIO], profile: PROFILE, feed: [MAP] });
  await page.fail(...NAMES);
  const markup = page.studio();
  assert.deepEqual(said(markup), NAMES.map((name) => KEPT[name]));
  assert.match(plain(markup), /First circuit.*150 bonus points.*First badge.*A shared map/);
  assert.equal(markup.match(/>Try again</g)?.length, 3);
  assert.match(
    plain(page.metrics()),
    /Total points 120 The last value that was loaded\..*Current streak 3 The last value that was loaded\..*progress 50% Last loaded: 1 of 1 scenarios solved\.$/,
  );
});

test("an empty list that could not be read again is unknown, because something may have been added since", async () => {
  const page = openBuilder({ scenarios: [], profile: { ...PROFILE, badges: [] }, feed: [] });
  await page.fail(...NAMES);
  assert.deepEqual(said(page.studio()), [FAILED["builder-scenarios"], KEPT["builder-profile"], FAILED["builder-feed"]]);
  assert.doesNotMatch(plain(page.studio()), NO_CLAIM);
  assert.match(plain(page.metrics()), /Scenarios: unknown\.$/);
});

test("a first read that waits for the network is not an empty list either", (t) => {
  t.after(() => onlineManager.setOnline(true));
  onlineManager.setOnline(false);
  const page = openBuilder();
  assert.deepEqual(said(page.studio()), NAMES.map((name) => FAILED[name]));
  assert.doesNotMatch(plain(page.studio()), NO_CLAIM);
});

// Every button that a render makes, with the handler it got.
function buttonsOf(t: TestContext, render: () => string) {
  const buttons: Array<{ label: string; onClick: (event: unknown) => Promise<void> | void; onKeyDown?: (event: unknown) => void }> = [];
  for (const name of ["jsx", "jsxs"] as const) {
    const make = jsxRuntime[name] as (type: unknown, props: Record<string, unknown>, key?: string) => unknown;
    t.mock.method(jsxRuntime, name, ((type: unknown, props: Record<string, unknown>, key?: string) => {
      if (type === "button") {
        buttons.push({ label: plain(renderToStaticMarkup(createElement("div", null, ...Children.toArray(props.children as ReactNode)))), onClick: props.onClick as never, onKeyDown: props.onKeyDown as never });
      }
      return make(type, props, key);
    }) as never);
  }
  render();
  t.mock.restoreAll();
  return buttons;
}

async function withFocusOn(activeElement: unknown, body: () => unknown) {
  Object.defineProperty(globalThis, "document", { configurable: true, value: { activeElement, cookie: "" } });
  try {
    await body();
  } finally {
    Reflect.deleteProperty(globalThis, "document");
  }
}

test("Try again reads the list again, once per wait, and stays until there is an answer", async (t) => {
  const paths = { "builder-scenarios": "/builder/scenarios", "builder-profile": "/builder/profile", "builder-feed": "/builder/feed" };
  const what = { "builder-scenarios": "the scenarios", "builder-profile": "your points and badges", "builder-feed": "the shared maps" };
  const answers = { "builder-scenarios": [SCENARIO], "builder-profile": PROFILE, "builder-feed": [MAP] };
  for (const name of NAMES) {
    await t.test(name, async (inner) => {
      const page = openBuilder();
      await page.fail(...NAMES);
      const retry = buttonsOf(inner, page.studio).filter((button) => button.label === `Try again to load ${what[name]}`);
      assert.equal(retry.length, name === "builder-scenarios" ? 2 : 1);
      const asked: string[] = [];
      const replies: Array<(answer: Response) => void> = [];
      inner.mock.method(globalThis, "fetch", (async (input: unknown) => {
        asked.push(new URL(String(input)).pathname);
        return new Promise<Response>((answer) => replies.push(answer));
      }) as typeof fetch);
      const button = {};
      // The second click is on the list's last button: for the scenarios, the one where the circuit would be.
      const clicks = [retry[0].onClick({ currentTarget: button }), retry[retry.length - 1].onClick({ currentTarget: button })];
      await new Promise((done) => setTimeout(done, 10));
      assert.equal(asked.length, 1, "a second click starts no second read");
      assert.ok(asked[0].endsWith(paths[name]));
      const waiting = page.studio();
      assert.equal(said(waiting)[NAMES.indexOf(name)], `Loading ${what[name]} again...`);
      assert.doesNotMatch(plain(waiting), NO_CLAIM);
      assert.equal(waiting.match(/>Try again</g)?.length, 4, "the button stays, so the focus does");
      assert.doesNotMatch(waiting, /list-placeholder"><p class="muted">Loading/, "nothing pushes the button down");
      assert.doesNotMatch(plain(page.metrics()), ZERO);
      // The answer arrives after both clicks wait for it.
      setTimeout(() => replies[0](Response.json(answers[name])), 0);
      await withFocusOn({}, () => Promise.all(clicks));
      assert.equal(said(page.studio())[NAMES.indexOf(name)], "");
    });
  }
});

test("a second try that succeeds moves the focus from its button, which leaves, to the heading of the part", async (t) => {
  for (const [status, focused, moves] of [[200, true, 1], [200, false, 0], [503, true, 0]] as const) {
    await t.test(`${status}, focus on the button: ${focused}`, async (inner) => {
      const page = openBuilder();
      await page.fail("builder-feed");
      let moved = 0;
      const button = { closest: (selector: string) => (selector === "section" ? { querySelector: (inside: string) => (inside === "h2" ? { focus: () => (moved += 1) } : null) } : null) };
      const retry = buttonsOf(inner, page.studio).find((item) => item.label === "Try again to load the shared maps");
      assert.ok(retry);
      inner.mock.method(globalThis, "fetch", (async () => Response.json([MAP], { status })) as typeof fetch);
      await withFocusOn(focused ? button : {}, () => retry.onClick({ currentTarget: button }));
      assert.equal(moved, moves);
      // The three headings can take the focus from a script, and are no stop of the Tab key.
      assert.equal(page.studio().match(/<h2 tabindex="-1">/g)?.length, 4);
    });
  }
});

test("a key held down on a button sends nothing again, and a new press does", async (t) => {
  const failed = openBuilder();
  await failed.fail(...NAMES);
  const loaded = openBuilder({ scenarios: [SCENARIO], profile: PROFILE, feed: [] });
  const buttons = [...buttonsOf(t, failed.studio), ...buttonsOf(t, loaded.studio)].filter((button) => /^(Try again|Check c|Publish)/.test(button.label));
  assert.deepEqual(buttons.map((button) => button.label).sort(), [
    "Check circuit", "Check circuit", "Check current circuit", "Publish to feed", "Publish to feed",
    "Try again to load the scenarios", "Try again to load the scenarios", "Try again to load the shared maps", "Try again to load your points and badges",
  ]);
  for (const { label, onKeyDown } of buttons) {
    assert.ok(onKeyDown, `${label} looks at its keys`);
    let stopped = 0;
    const preventDefault = () => (stopped += 1);
    onKeyDown({ repeat: false, key: "Enter", target: { tagName: "BUTTON" }, preventDefault });
    onKeyDown({ repeat: true, key: "Tab", target: { tagName: "BUTTON" }, preventDefault });
    assert.equal(stopped, 0, `${label}: a new press and the Tab key work`);
    onKeyDown({ repeat: true, key: "Enter", target: { tagName: "BUTTON" }, preventDefault });
    assert.equal(stopped, 1, `${label}: a held Enter is stopped`);
  }
});

test("a button that sends something is not disabled while it waits, so it keeps the focus, and sends once", () => {
  const markup = openBuilder({ scenarios: [SCENARIO], profile: PROFILE, feed: [] }).studio();
  assert.match(markup, /<button aria-disabled="false" class="primary-button" type="button">Check circuit</);
  assert.match(markup, /<button aria-disabled="false" class="secondary-button" type="button">Publish to feed</);
  const source = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../src/components/builder-studio.tsx"), "utf8");
  assert.doesNotMatch(source, / disabled=\{[^}]*isPending/);
  assert.match(source, /function checkCircuit\(\) \{\s+if \(!selectedScenario \|\| submitMutation\.isPending\) \{\s+return;/);
  assert.match(source, /function shareMap\(\) \{\s+if \([^{]* \|\| shareMutation\.isPending\) \{\s+return;/);
});
