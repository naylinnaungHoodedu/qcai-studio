import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

import { BuilderMetricGrid, BuilderMetrics } from "../src/components/builder-studio";
import { ListPlaceholder, PAGE_LOADING_VARIANTS, PageErrorState, PageLoadingState } from "../src/components/page-state";
import { VIDEO_STREAM_MESSAGES, VideoStatusSlot, type VideoStreamMessage, type VideoStreamState } from "../src/components/video-status-slot";

// Phase 11 slice 11-C (plan C7; design E7; F12, F13): layout stability. The video's status is one persistent slot sized
// by every message; the video box has its ratio before the metadata loads; the page keeps the footer out of the first
// view while it streams; the modules page has a loading state shaped like its first block, and every other top-level
// route but the lessons the generic one (a lesson renders in one go: R81-03, P2-12-D-47); and each client-filled list
// keeps a placeholder's space while its query has no data. The layout check (run-layout-check.mjs)
// measures the slot in a browser; audit-tooling.integration.test.ts holds its judge.

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8").replace(/\r\n/g, "\n");
const PANEL = read("components/video-panel.tsx");
const CSS = read("app/globals.css");

function cssBlocks(css: string): Array<{ selector: string; body: string }> {
  return [...css.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((match) => ({ selector: match[1].trim(), body: match[2] }));
}

function ruleFor(selector: string): string {
  const found = cssBlocks(CSS).filter((block) => block.selector.split(",").map((part) => part.trim()).includes(selector));
  assert.ok(found.length > 0, `a rule for ${selector}`);
  return found.map((block) => block.body).join("\n");
}

const STATES: Array<[VideoStreamState, VideoStreamMessage]> = [
  ["preparing", "preparing"],
  ["ready", "ready"],
  ["error", "loadError"],
  ["error", "playbackError"],
];

function slot(state: VideoStreamState, message: VideoStreamMessage): string {
  return renderToStaticMarkup(
    createElement(VideoStatusSlot, { state, message, assetUrl: "/source-assets/x.mp4", videoTitle: "Lesson video", onRetry: () => undefined }),
  );
}

function sizers(markup: string): string[] {
  return [...markup.matchAll(/<p aria-hidden="true" class="video-status-sizer">([\s\S]*?)<\/p>/g)].map((match) => match[1]);
}

test("the video slot renders the same sizers in every state, one per message, beside one visible status line", () => {
  const first = sizers(slot("preparing", "preparing"));
  assert.equal(first.length, Object.keys(VIDEO_STREAM_MESSAGES).length);
  for (const text of Object.values(VIDEO_STREAM_MESSAGES)) {
    assert.ok(first.some((sizer) => sizer.includes(text.replace(/'/g, "&#x27;"))), text);
  }
  for (const [state, message] of STATES) {
    const markup = slot(state, message);
    assert.deepEqual(sizers(markup), first, `${state} ${message}`);
    assert.match(markup, new RegExp(`^<div class="video-status-banner video-status-slot ${state}">`));
    const visible = [...markup.matchAll(/<p class="video-status-message" role="status">([\s\S]*?)<\/p>/g)];
    assert.equal(visible.length, 1);
    // The visible line has the same markup as that message's sizer, so the two take one height.
    assert.equal(visible[0][1], first[Object.keys(VIDEO_STREAM_MESSAGES).indexOf(message)]);
    // The sizers sit in the same grid cell as the line, before it.
    assert.ok(markup.indexOf('<div class="video-status-messages">') < markup.indexOf("video-status-sizer"));
    assert.ok(markup.lastIndexOf("video-status-sizer") < markup.indexOf('class="video-status-message"'));
  }
});

test("the slot's buttons keep their space in every state, hidden and inert only while the video is ready", () => {
  for (const [state, message] of STATES) {
    const markup = slot(state, message);
    const actions = markup.match(/<div class="button-row video-status-actions([^"]*)"([^>]*)>/);
    assert.ok(actions, `${state}: the button row is rendered`);
    assert.match(markup, />Retry video<span class="sr-only">: Lesson video<\/span><\/button>/);
    assert.match(markup, /href="\/source-assets\/x\.mp4"[^>]*>Open video file<span class="sr-only">: Lesson video \(new tab\)<\/span><\/a>/);
    if (state === "ready") {
      assert.equal(actions[1], " is-hidden");
      assert.match(actions[2], /\binert=""/);
    } else {
      assert.equal(actions[1], "");
      assert.doesNotMatch(actions[2], /inert/);
    }
  }
});

test("the panel sets only keys of the message map, never a message text, and renders the slot once", () => {
  const calls = [...PANEL.matchAll(/setStreamMessage\(([^)]*)\)/g)].map((match) => match[1].trim());
  assert.ok(calls.length >= 4, "every state change sets its message");
  for (const argument of calls) {
    const key = argument.match(/^"(\w+)"$/)?.[1];
    assert.ok(key && key in VIDEO_STREAM_MESSAGES, argument);
  }
  assert.match(PANEL, /useState<VideoStreamMessage>\("preparing"\)/);
  for (const text of Object.values(VIDEO_STREAM_MESSAGES)) {
    assert.ok(!PANEL.includes(text), `the panel holds no message text: ${text}`);
  }
  assert.doesNotMatch(PANEL, /couldn't load|playback problem|Loading the lesson video|Video ready to play/);
  assert.equal(PANEL.split("<VideoStatusSlot").length - 1, 1);
  assert.ok(PANEL.indexOf("<VideoStatusSlot") < PANEL.indexOf("<video"), "the slot is above the video");
  // No state renders a second status or a separate ready indicator.
  assert.doesNotMatch(PANEL, /video-ready-indicator|showStreamRecoveryControls|video-status-banner/);
});

test("the video box has its 16:9 ratio before the metadata loads", () => {
  const video = PANEL.slice(PANEL.indexOf("<video"), PANEL.indexOf(">", PANEL.indexOf("ref={videoRef}")));
  assert.match(video, /\bwidth=\{1280\}/);
  assert.match(video, /\bheight=\{720\}/);
  const rule = ruleFor(".lesson-video");
  assert.match(rule, /aspect-ratio:\s*16\s*\/\s*9;/);
  assert.match(rule, /height:\s*auto;/);
});

test("the slot's messages share one grid cell, and its sizers and hidden buttons keep their space", () => {
  assert.match(ruleFor(".video-status-messages"), /display:\s*grid;/);
  assert.match(ruleFor(".video-status-messages > p"), /grid-area:\s*1\s*\/\s*1;/);
  assert.match(ruleFor(".video-status-sizer"), /visibility:\s*hidden;/);
  assert.match(ruleFor(".video-status-actions.is-hidden"), /visibility:\s*hidden;/);
  for (const selector of [".video-status-sizer", ".video-status-actions.is-hidden", ".video-status-messages > p"]) {
    assert.doesNotMatch(ruleFor(selector), /display:\s*none|height:|position:\s*absolute/, selector);
  }
  // The footer stays out of the first view while the page streams in.
  assert.match(ruleFor("#main-content"), /min-height:\s*100svh;/);
});

test("the modules page has a loading state shaped like its first block, and every other route but the lessons the generic one", () => {
  assert.deepEqual([...PAGE_LOADING_VARIANTS], ["page", "modules"]);
  // R81-03 (P2-12-D-47; Codex's D-47 navigation recheck): the root and lesson loading files are gone, and the modules
  // hub's is the only loading file left. Every other page but a lesson takes the generic state from the shell's
  // boundary, keyed by its top-level folder (lesson-first-response.integration.test.ts tests the key).
  const loadingFiles = (dir: string): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
      entry.isDirectory() ? loadingFiles(resolve(dir, entry.name)) : entry.name === "loading.tsx" ? [resolve(dir, entry.name)] : [],
    );
  assert.deepEqual(loadingFiles(resolve(SRC, "app")), [resolve(SRC, "app/modules/loading.tsx")]);
  const modulesLoading = read("app/modules/loading.tsx");
  assert.match(modulesLoading, /import \{ PageLoadingState \} from "@\/components\/page-state";/);
  assert.ok(modulesLoading.includes('<PageLoadingState variant="modules" />'));
  const boundary = read("components/route-loading-boundary.tsx");
  assert.ok(boundary.includes("<Suspense key={key} fallback={<PageLoadingState />}>"));
  assert.equal(boundary.match(/<PageLoadingState\b[^>]*>/g)?.length, 1);
  assert.ok(read("components/app-shell.tsx").includes("<RouteLoadingBoundary>{children}</RouteLoadingBoundary>"));
  const firstBlock = (markup: string) => markup.match(/^<div[^>]*role="status"[^>]*><span class="sr-only">[^<]*<\/span><(\w+) class="([^"]*)"/)?.slice(1);
  const modulesPage = read("app/modules/page.tsx");
  assert.ok(modulesPage.indexOf('<section className="hero about-hero">') > 0);
  assert.deepEqual(firstBlock(renderToStaticMarkup(createElement(PageLoadingState, { variant: "modules" }))), ["section", "hero about-hero loading-shell"]);
  assert.deepEqual(firstBlock(renderToStaticMarkup(createElement(PageLoadingState))), ["section", "section-block loading-shell"]);
  assert.doesNotMatch(CSS, /loading-card-video|loading-line-pill|loading-line-button/);
  // Every variant is one live, busy region with its text alternative, as the root loading state always was.
  for (const variant of PAGE_LOADING_VARIANTS) {
    const markup = renderToStaticMarkup(createElement(PageLoadingState, { variant }));
    assert.match(markup, new RegExp(`^<div class="page-stack page-loading page-loading--${variant}" aria-busy="true" aria-live="polite" role="status"><span class="sr-only">Loading page content.</span>`));
  }
});

// Each client-filled list: [component, query, placeholder label]. The dashboard is not listed: its three queries start
// from the server's data (initialData), so no list of it is filled on the client.
const LISTS: Array<[string, string, string]> = [
  ["components/notes-panel.tsx", "notesQuery", "Loading saved notes..."],
  ["components/qa-panel.tsx", "historyQuery", "Loading recent questions..."],
  ["components/arena-panel.tsx", "leaderboardQuery", "Loading the leaderboard..."],
  ["components/learning-dashboard.tsx", "pathQuery", "Loading your next steps..."],
  ["components/learning-dashboard.tsx", "gapQuery", "Loading this report..."],
  ["components/learning-dashboard.tsx", "progressQuery", "Loading your notes and quiz history..."],
  ["components/projects-studio.tsx", "catalogQuery", "Loading the project catalog..."],
  ["components/projects-studio.tsx", "submissionsQuery", "Loading your submissions..."],
  ["components/projects-studio.tsx", "queueQuery", "Loading the review queue..."],
  ["components/builder-studio.tsx", "scenariosQuery", "Loading scenarios..."],
  ["components/builder-studio.tsx", "scenariosQuery", "Loading the concepts..."],
  ["components/builder-studio.tsx", "profileQuery", "Loading badges..."],
  ["components/builder-studio.tsx", "feedQuery", "Loading shared maps..."],
];

test("each client-filled list keeps a placeholder's space while its query has no data, never beside an empty state", () => {
  for (const [path, query, label] of LISTS) {
    const source = read(path);
    const branch = `{${query}.isLoading ? <ListPlaceholder label="${label}" /> : null}`;
    assert.equal(source.split(branch).length - 1, 1, `${path}: ${query}`);
    assert.match(source, /import \{ ListPlaceholder \} from "@\/components\/page-state";/);
  }
  // No loading line is stacked above the items any more.
  for (const path of new Set(LISTS.map(([file]) => file))) {
    assert.doesNotMatch(read(path), /isLoading \? <p className="muted">Loading/, path);
  }
  // An empty state shows only once the query has answered.
  assert.match(read("components/arena-panel.tsx"), /\{!leaderboardQuery\.isLoading && !sortedLeaderboard\.length \? \(/);
  const builder = read("components/builder-studio.tsx");
  assert.match(builder, /\{!profileQuery\.isLoading && !profileQuery\.data\?\.badges\.length \? /);
  assert.match(builder, /\{!feedQuery\.isLoading && !feedQuery\.data\?\.length \? \(/);
  assert.equal(renderToStaticMarkup(createElement(ListPlaceholder, { label: "Loading x..." })), '<div class="list-placeholder"><p class="muted">Loading x...</p></div>');
  assert.match(ruleFor(".list-placeholder"), /min-height:\s*160px;/);
  // What stands below these does not move when the answer comes, at any width. Measured with the API's own scenarios.
  for (const [list, heights] of [
    ["builder-scenario-list", [251, 272, 293, 314, 550, 750, 827]], ["builder-node-tray", [481, 563, 461, 570, 583]],
    ["builder-badge-row", [34]], ["analytics-band", [235, 486, 737, 800]],
  ] as const) {
    const found = [...CSS.matchAll(new RegExp(`\\.${list} > \\.list-placeholder \\{\\s*min-height: (\\d+)px;`, "g"))].map((match) => Number(match[1]));
    assert.deepEqual(found, heights, list);
  }
  assert.deepEqual(CSS.match(/\.module-insights:empty \{\s*min-height: calc\(var\(--cards-ahead, 0\) \* \d+px\);/g)?.length, 2);
  assert.match(read("components/learning-dashboard.tsx"), /style=\{dashboardQuery\.isLoading \? \(\{ "--cards-ahead": course\.modules\.length \}/);
  // The narrower rows of the heat map start at the same width as its placeholder's.
  assert.match(CSS, /@media \(max-width: 980px\) \{[^@]*\.heatmap-grid:empty \{\s*aspect-ratio: 12 \/ 8;/);
});

// Plan C10, lab INP (PD-107): CI's Chrome runs with --disable-gpu, so the display compositor draws in software. On the
// lesson page, each frame after the theme toggle or the tutor launcher re-filtered the sticky header's backdrop blur and
// re-blended the fixed page overlay, which was most of each click's INP (measured with the CI flags). The stylesheet
// declares neither; the header is near-opaque in both themes, so what scrolls under it no longer shows through unblurred.
test("no backdrop filter and no blended page overlay, and the sticky header is near-opaque in both themes", () => {
  const css = CSS.replace(/\/\*[\s\S]*?\*\//g, "");
  assert.doesNotMatch(css, /backdrop-filter\s*:/);
  assert.doesNotMatch(css, /mix-blend-mode\s*:/);
  const alpha = (body: string) => Number(body.match(/background: rgba\(\d+, \d+, \d+, (\d*\.?\d+)\);/)?.[1]);
  const dark = cssBlocks(CSS).find((block) => block.selector === ".site-header");
  const light = cssBlocks(CSS).find((block) => block.selector === ':root[data-theme="light"] .site-header');
  assert.ok(dark && light);
  assert.ok(alpha(dark.body) >= 0.95, `dark header alpha ${alpha(dark.body)}`);
  assert.ok(alpha(light.body) >= 0.95, `light header alpha ${alpha(light.body)}`);
});

// Lead finding L81-2 (the lead's decision, option b): a hard load of /, /builder and /modules paints the page's
// LCP element from the shell. The page component does not suspend: its static part, the LCP element among it, renders
// at once. Each part that waits for the API is an async component of its own inside a Suspense boundary, so it streams
// in later without holding the page back; its fallback keeps its place. An API failure shows the page's error inside
// that boundary. Each page keeps the shell's loading state for soft navigations (the loading-state test above). The lesson page is not listed: its LCP element is the lesson's own text from the API, and
// since R81-03 it renders in one go, with no loading state (SC-11C-33).
const SHELL_PAGES: Array<[string, string]> = [
  ["app/page.tsx", "Learn QC+AI through the realities of superconducting hardware and hybrid system design."],
  ["app/modules/page.tsx", "Study the QC+AI path before you commit to the full platform."],
  ["app/builder/page.tsx", "Construct dependency graphs as puzzle circuits."],
];

type Jsx = ts.JsxElement | ts.JsxSelfClosingElement;

function nodesOf(root: ts.Node): ts.Node[] {
  const found: ts.Node[] = [];
  const visit = (node: ts.Node) => {
    found.push(node);
    ts.forEachChild(node, visit);
  };
  ts.forEachChild(root, visit);
  return found;
}

const hasModifier = (node: ts.Node, kind: ts.SyntaxKind) =>
  ts.canHaveModifiers(node) && (ts.getModifiers(node) ?? []).some((modifier) => modifier.kind === kind);

function jsxTag(node: ts.Node): string | null {
  if (ts.isJsxElement(node)) {
    return node.openingElement.tagName.getText();
  }
  return ts.isJsxSelfClosingElement(node) ? node.tagName.getText() : null;
}

function jsxAttribute(node: Jsx, name: string): ts.JsxAttribute | undefined {
  const attributes = ts.isJsxElement(node) ? node.openingElement.attributes : node.attributes;
  return attributes.properties.find((property): property is ts.JsxAttribute => ts.isJsxAttribute(property) && property.name.getText() === name);
}

// A page file's parts: its default export (the page component), its other function declarations and its data components
// (the async function components it declares).
function pageParts(path: string) {
  const file = ts.createSourceFile(path, read(path), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const functions = file.statements.filter(ts.isFunctionDeclaration);
  const page = functions.find((fn) => hasModifier(fn, ts.SyntaxKind.DefaultKeyword));
  assert.ok(page, `${path}: a default export function`);
  const data = new Set(
    functions
      .filter((fn) => fn !== page && fn.name && /^[A-Z]/.test(fn.name.text) && hasModifier(fn, ts.SyntaxKind.AsyncKeyword))
      .map((fn) => fn.name!.text),
  );
  return { file, page, functions, data };
}

// The Suspense boundaries around a node, nearest first: "content" when the node is among a boundary's children, "fallback"
// when it is in the boundary's fallback.
function boundariesAround(node: ts.Node): Array<{ boundary: ts.JsxElement; role: "content" | "fallback" }> {
  const found: Array<{ boundary: ts.JsxElement; role: "content" | "fallback" }> = [];
  for (let parent = node.parent; parent; parent = parent.parent) {
    if (ts.isJsxElement(parent) && jsxTag(parent) === "Suspense") {
      const opening = parent.openingElement;
      found.push({ boundary: parent, role: node.getStart() >= opening.getStart() && node.getEnd() <= opening.getEnd() ? "fallback" : "content" });
    }
  }
  return found;
}

function suspenseBoundaries(root: ts.Node): ts.JsxElement[] {
  return nodesOf(root).filter((node): node is ts.JsxElement => ts.isJsxElement(node) && jsxTag(node) === "Suspense");
}

// The root tag of a fallback ({<Frame ... />}) or of a returned element.
function rootTag(expression: ts.Node | undefined): string | null {
  let node = expression;
  while (node && (ts.isJsxExpression(node) || ts.isParenthesizedExpression(node))) {
    node = node.expression;
  }
  return node ? jsxTag(node) : null;
}

test("a hard load paints the LCP element from the shell: the page does not suspend, and each API part waits in its own Suspense boundary (L81-2)", () => {
  for (const [path, lcpText] of SHELL_PAGES) {
    const { file, page, data } = pageParts(path);
    // The page component is not async and awaits nothing: its static part renders at once.
    assert.ok(!hasModifier(page, ts.SyntaxKind.AsyncKeyword), `${path}: the page component is async`);
    assert.ok(!nodesOf(page).some(ts.isAwaitExpression), `${path}: the page component awaits`);
    assert.match(read(path), /import \{[^}]*\bSuspense\b[^}]*\} from "react";/, path);
    // The LCP element is the page component's own markup, in no boundary.
    const texts = nodesOf(file).filter((node) => ts.isJsxText(node) && node.getText().replace(/\s+/g, " ").includes(lcpText));
    assert.equal(texts.length, 1, `${path}: the LCP element's text`);
    assert.ok(nodesOf(page).includes(texts[0]), `${path}: the LCP element is not the page component's own markup`);
    assert.deepEqual(boundariesAround(texts[0]).map((entry) => entry.role), [], `${path}: the LCP element waits in a boundary`);
    // Each data component is rendered, and only as a boundary's content, never in a fallback.
    assert.ok(data.size > 0, `${path}: no API part of its own`);
    for (const name of data) {
      const uses = nodesOf(file).filter((node) => jsxTag(node) === name);
      assert.ok(uses.length > 0, `${path}: ${name} is not rendered`);
      for (const use of uses) {
        const around = boundariesAround(use);
        assert.ok(around.length > 0, `${path}: ${name} waits in no Suspense boundary`);
        assert.ok(around.every((entry) => entry.role === "content"), `${path}: ${name} is in a fallback`);
        const own = around[0].boundary.children.map((child) => jsxTag(child)).filter((tag): tag is string => Boolean(tag));
        assert.deepEqual(own, [name], `${path}: ${name} does not wait in a boundary of its own`);
      }
    }
    // Every boundary has a fallback that renders something.
    for (const boundary of suspenseBoundaries(file)) {
      const fallback = jsxAttribute(boundary, "fallback")?.initializer;
      assert.ok(fallback && !/^\{\s*(?:null|undefined)\s*\}$/.test(fallback.getText()), `${path}: a boundary without a fallback`);
    }
  }
});

test("the account page waits for no API: it reads nothing, and its LCP element is its own markup in no boundary (L81-2)", () => {
  const { file, page } = pageParts("app/account/page.tsx");
  assert.doesNotMatch(read("app/account/page.tsx"), /@\/lib\/api"|\bfetch|\bSuspense\b/);
  assert.deepEqual(nodesOf(file).filter(ts.isAwaitExpression).map((node) => node.getText()), ["await searchParams"], "only the address");
  const texts = nodesOf(page).filter((node) => ts.isJsxText(node) && node.getText().includes("Local account actions continue to use server-side sessions"));
  assert.equal(texts.length, 1);
});

test("an API part in the page's first block keeps its frame while it waits: its fallback is the frame its data component fills (L81-2)", () => {
  // The first block is the hero: the home page's start link and course footprint, and the modules hub's figures and
  // metrics (the builder's metric cards are a client component's: the next test). A part further down, or the last part
  // of its page, replaces a placeholder with nothing in the first view below it.
  const counted: Record<string, number> = {};
  for (const path of ["app/page.tsx", "app/modules/page.tsx"]) {
    const { page, functions, data } = pageParts(path);
    const firstBlock = nodesOf(page).find((node) => jsxTag(node) === "section");
    assert.ok(firstBlock, `${path}: a first section`);
    counted[path] = 0;
    for (const boundary of suspenseBoundaries(firstBlock)) {
      const frame = rootTag(jsxAttribute(boundary, "fallback")?.initializer);
      const [part] = boundary.children.map((child) => jsxTag(child)).filter((tag): tag is string => Boolean(tag));
      assert.ok(part && data.has(part), `${path}: a first-block boundary around ${part}`);
      const component = functions.find((fn) => fn.name?.text === part);
      const returned = nodesOf(component!).filter(ts.isReturnStatement).map((statement) => statement.expression);
      const tags = returned.filter((expression) => expression && expression.kind !== ts.SyntaxKind.NullKeyword).map(rootTag);
      assert.ok(tags.length > 0, `${path}: ${part} renders nothing`);
      for (const tag of tags) {
        assert.equal(tag, frame, `${path}: ${part} renders ${tag}, its fallback ${frame}`);
      }
      counted[path] += 1;
    }
  }
  assert.deepEqual(counted, { "app/page.tsx": 2, "app/modules/page.tsx": 2 });
});

// React writes a finished boundary into the shell only while the shell stays under 12,800 bytes (progressiveChunkSize);
// a larger one is sent after the shell and shown by a script, which is how the old pages' content arrived. The home page
// and the modules hub are larger than that, so the sections after their hero are a boundary of their own: the route's
// loading boundary then holds only the hero and is written into the shell. (Account and builder pages are small enough.)
test("on the home page and the modules hub the sections after the hero are one boundary of their own, so the hero is written into the shell (L81-2)", () => {
  for (const path of ["app/page.tsx", "app/modules/page.tsx"]) {
    const { page } = pageParts(path);
    const returned = nodesOf(page).find(ts.isReturnStatement)?.expression;
    let root: ts.Node | undefined = returned;
    while (root && ts.isParenthesizedExpression(root)) {
      root = root.expression;
    }
    assert.ok(root && ts.isJsxElement(root) && jsxTag(root) === "div", `${path}: the page renders one div`);
    const blocks = (root as ts.JsxElement).children.filter((child) => jsxTag(child) !== null) as Jsx[];
    assert.deepEqual(blocks.map((block) => jsxTag(block)), ["section", "Suspense"], path);
    assert.equal(jsxAttribute(blocks[1], "fallback")?.initializer?.getText(), "{<PageLoadingState />}", path);
  }
});

test("an API failure shows the page's error inside its data boundary, as a section heading that is announced (L81-2)", () => {
  const ERRORS: Array<[string, string]> = [
    ["app/page.tsx", "Course overview is temporarily unavailable"],
    ["app/modules/page.tsx", "The curriculum hub could not be loaded"],
  ];
  for (const [path, title] of ERRORS) {
    const { file, data } = pageParts(path);
    const errors = nodesOf(file).filter((node): node is Jsx => jsxTag(node) === "PageErrorState");
    assert.equal(errors.length, 1, path);
    assert.equal(jsxAttribute(errors[0], "title")?.initializer?.getText(), `"${title}"`, path);
    assert.equal(jsxAttribute(errors[0], "level")?.initializer?.getText(), '"section"', path);
    let owner: ts.Node | undefined = errors[0].parent;
    while (owner && !ts.isFunctionDeclaration(owner)) {
      owner = owner.parent;
    }
    assert.ok(owner && ts.isFunctionDeclaration(owner) && data.has(owner.name?.text ?? ""), `${path}: the error is not a data component's`);
  }
  // Inside a page the error is a section with an h2, announced when it streams in; as the page itself it keeps its h1.
  assert.equal(
    renderToStaticMarkup(createElement(PageErrorState, { title: "T", detail: "D", level: "section" })),
    '<section class="section-block" role="alert"><p class="eyebrow">Unavailable</p><h2>T</h2><p class="hero-text">D</p></section>',
  );
  assert.equal(
    renderToStaticMarkup(createElement(PageErrorState, { title: "T", detail: "D" })),
    '<section class="section-block"><p class="eyebrow">Unavailable</p><h1>T</h1><p class="hero-text">D</p></section>',
  );
});

test("the builder's hero cards read the studio's own queries, and before the values the cards are the same (L81-2)", () => {
  const studio = read("components/builder-studio.tsx");
  // One card grid. BuilderMetrics fills it from the queries the studio invalidates when a map is scored or shared.
  assert.equal(studio.split('className="builder-metric-grid"').length - 1, 1);
  const metrics = studio.match(/export function BuilderMetrics\([\s\S]*?\n\}\n/)?.[0] ?? "";
  assert.match(metrics, /useQuery\(\{\s*queryKey: \["builder-profile", pageRead\.id\],\s*queryFn: fetchBuilderProfile,\s*\}\)/);
  assert.match(metrics, /useQuery\(\{\s*queryKey: \["builder-scenarios", pageRead\.id\],\s*queryFn: fetchBuilderScenarios,\s*\}\)/);
  assert.match(metrics, /return \(\s*<BuilderMetricGrid\b/);
  const skeleton = (markup: string) => markup.replace(/>[^<]+</g, "><");
  const pending = renderToStaticMarkup(createElement(BuilderMetricGrid, {}));
  const filled = renderToStaticMarkup(createElement(BuilderMetricGrid, { points: 120, streak: 3, percent: 50, solved: 2, total: 4 }));
  assert.equal(skeleton(pending), skeleton(filled));
  assert.equal((pending.match(/<strong>–/g) ?? []).length, 3);
  assert.match(filled, /<strong>120<\/strong>/);
  assert.match(filled, /<strong>50%<\/strong><p>2 of 4 scenarios fully solved\.<\/p>/);
  assert.match(pending, /<strong>–%<\/strong><p>– of – scenarios fully solved\.<\/p>/);
  // The first paint has them, with no value.
  const first = renderToStaticMarkup(createElement(QueryClientProvider, { client: new QueryClient() }, createElement(BuilderMetrics, { pageRead: { id: "r", readAt: 0 } })));
  assert.equal(first, pending);
});
