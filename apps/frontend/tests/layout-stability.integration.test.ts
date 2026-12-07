import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { ListPlaceholder, PAGE_LOADING_VARIANTS, PageLoadingState } from "../src/components/page-state";
import { VIDEO_STREAM_MESSAGES, VideoStatusSlot, type VideoStreamMessage, type VideoStreamState } from "../src/components/video-status-slot";

// Phase 11 slice 11-C (plan C7; design E7; F12, F13): layout stability. The video's status is one persistent slot sized
// by every message; the video box has its ratio before the metadata loads; the page keeps the footer out of the first
// view while it streams; the lesson and modules pages have loading states shaped like their first block; and each
// client-filled list keeps a placeholder's space while its query has no data. The layout check (run-layout-check.mjs)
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

test("the lesson and modules pages have loading states whose first block is their page's first block", () => {
  assert.deepEqual([...PAGE_LOADING_VARIANTS], ["page", "lesson", "modules"]);
  const files = { lesson: "app/lessons/[slug]/loading.tsx", modules: "app/modules/loading.tsx", page: "app/loading.tsx" } as const;
  for (const [variant, path] of Object.entries(files)) {
    assert.ok(existsSync(resolve(SRC, path)), path);
    const source = read(path);
    assert.match(source, /import \{ PageLoadingState \} from "@\/components\/page-state";/);
    assert.ok(source.includes(variant === "page" ? "<PageLoadingState />" : `<PageLoadingState variant="${variant}" />`), path);
  }
  const firstBlock = (markup: string) => markup.match(/^<div[^>]*role="status"[^>]*><span class="sr-only">[^<]*<\/span><(\w+) class="([^"]*)"/)?.slice(1);
  const lessonPage = read("app/lessons/[slug]/page.tsx");
  const modulesPage = read("app/modules/page.tsx");
  assert.ok(lessonPage.indexOf('<section className="section-block">') < lessonPage.indexOf("<VideoPanel"));
  assert.ok(modulesPage.indexOf('<section className="hero about-hero">') > 0);
  assert.deepEqual(firstBlock(renderToStaticMarkup(createElement(PageLoadingState, { variant: "lesson" }))), ["section", "section-block loading-shell"]);
  assert.deepEqual(firstBlock(renderToStaticMarkup(createElement(PageLoadingState, { variant: "modules" }))), ["section", "hero about-hero loading-shell"]);
  const lesson = renderToStaticMarkup(createElement(PageLoadingState, { variant: "lesson" }));
  assert.match(lesson, /<div class="lesson-layout-grid"><section class="panel loading-shell"><div class="loading-line loading-line-short"><\/div><div class="loading-card loading-card-video"><\/div>/);
  assert.match(ruleFor(".loading-card-video"), /aspect-ratio:\s*16\s*\/\s*9;/);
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
  ["components/projects-studio.tsx", "catalogQuery", "Loading the project catalog..."],
  ["components/projects-studio.tsx", "submissionsQuery", "Loading your submissions..."],
  ["components/projects-studio.tsx", "queueQuery", "Loading the review queue..."],
  ["components/builder-studio.tsx", "scenariosQuery", "Loading scenarios..."],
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
  const dashboard = read("components/learning-dashboard.tsx");
  for (const query of ["dashboardQuery", "pathQuery", "gapQuery"]) {
    assert.match(dashboard, new RegExp(`const ${query} = useQuery\\(\\{[^}]*initialData: initial\\w+,`), query);
  }
  assert.equal(renderToStaticMarkup(createElement(ListPlaceholder, { label: "Loading x..." })), '<div class="list-placeholder"><p class="muted">Loading x...</p></div>');
  assert.match(ruleFor(".list-placeholder"), /min-height:\s*160px;/);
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
