import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { AssistantCitationList, citationSourceLine, QACitationList, SOURCES_LIST_LABEL } from "../src/components/citation-lists";
import { QAPanel } from "../src/components/qa-panel";
import { VideoPanel } from "../src/components/video-panel";
import type { QAResponse, SourceAsset, VideoChapter } from "../src/lib/types";

// Phase 11 slice 11-C (plan C9; F8, F11, F16): citation cards, the video panel's controls and outline, and the builder's
// slot, read in server render where the component has no router dependency and in source otherwise. Nothing about
// citation content, order or count changes; these tests pin the structure only.

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8").replace(/\r\n/g, "\n");

type Citation = QAResponse["citations"][number];

function citation(chunk: string, section: string, extra: Partial<Citation> = {}): Citation {
  return {
    chunk_id: chunk,
    source_title: "Synthetic source",
    source_kind: "document",
    section_title: section,
    excerpt: `Excerpt of ${chunk}.`,
    ...extra,
  };
}

// Two citations of one section, then a provisional one with a time.
const CITATIONS: Citation[] = [
  citation("c-1", "Section A"),
  citation("c-2", "Section A"),
  citation("c-3", "Section B", { timestamp_label: "02:10", provisional: true }),
];

const textOf = (html: string) => html.replace(/<[^>]+>/g, "").replace(/&amp;/g, "&");

test("the tutor's sources are one named ordered list whose [n] is the position, with no role overridden", () => {
  const markup = renderToStaticMarkup(createElement(AssistantCitationList, { citations: CITATIONS, keyPrefix: "m-1" }));
  assert.match(markup, new RegExp(`^<ol aria-label="${SOURCES_LIST_LABEL}" class="assistant-citation-list">`));
  assert.doesNotMatch(markup, /\brole=/);
  const items = [...markup.matchAll(/<li class="assistant-citation"><strong>([^<]*)<\/strong><span>([^<]*)<\/span><\/li>/g)];
  assert.equal(items.length, CITATIONS.length, "one item per citation, nothing added");
  // Two citations of one section keep different positions, in the given order.
  assert.deepEqual(items.map((item) => item[1]), ["[1] Section A", "[2] Section A", "[3] Section B"]);
  assert.equal(items[2][2], "Synthetic source | 02:10 | Provisional citation");
  assert.equal(items[0][2], "Synthetic source");
  // No list when there are no citations.
  for (const empty of [[], null, undefined]) {
    assert.equal(renderToStaticMarkup(createElement(AssistantCitationList, { citations: empty, keyPrefix: "m-2" })), "");
  }
  const chat = read("components/teaching-assistant-chat.tsx");
  assert.match(chat, /<AssistantCitationList citations=\{message\.citations\} keyPrefix=\{message\.id\} \/>/);
  assert.doesNotMatch(chat, /className="assistant-citation/);
  // The list keeps its role: CSS removes the markers only.
  const css = read("app/globals.css");
  assert.match(css, /\.assistant-citation-list \{[^}]*list-style: none;/);
  assert.match(css, /\.citation-list \{[^}]*list-style: none;/);
});

test("the Q&A's sources are a named list of cards with every citation's text, and nothing when there are none", () => {
  const markup = renderToStaticMarkup(createElement(QACitationList, { citations: CITATIONS }));
  assert.match(markup, new RegExp(`^<ul aria-label="${SOURCES_LIST_LABEL}" class="stack citation-list">`));
  const items = [...markup.matchAll(/<li class="citation-card">([\s\S]*?)<\/li>/g)].map((item) => item[1]);
  assert.equal(items.length, CITATIONS.length);
  CITATIONS.forEach((item, index) => {
    assert.equal(
      items[index],
      `<strong>[${index + 1}] ${item.section_title}</strong><p class="muted">${citationSourceLine(item)}</p><p>${item.excerpt}</p>`,
    );
  });
  assert.equal(citationSourceLine(CITATIONS[2]), "Synthetic source | 02:10 | Provisional citation");
  assert.equal(renderToStaticMarkup(createElement(QACitationList, { citations: [] })), "");
  assert.doesNotMatch(read("components/qa-panel.tsx"), /<article/);
});

test("the Q&A panel renders its polite live region before any answer, and the history is a list named by its heading", () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } });
  const markup = renderToStaticMarkup(
    createElement(QueryClientProvider, { client }, createElement(QAPanel, { lessonSlug: "synthetic-lesson", seedQuestions: ["Why?"] })),
  );
  // Present and empty before an answer, after the form: the answer and any error arrive inside it.
  assert.match(markup, /<\/form><div aria-live="polite" class="qa-live"><\/div>/);
  assert.equal(markup.split("aria-live=").length - 1, 1, "one live region in the panel");
  const panel = read("components/qa-panel.tsx");
  const live = panel.indexOf('<div aria-live="polite" className="qa-live">');
  assert.ok(live > 0 && live < panel.indexOf("{error ?") && live < panel.indexOf("{response ? ("), "the error and the answer are inside it");
  assert.doesNotMatch(panel, /className="qa-response" aria-live|aria-live="polite" className="qa-response"/);
  assert.match(panel, /<QACitationList citations=\{response\.citations\} \/>/);
  assert.match(panel, /<h3 id=\{historyHeadingId\}>Your last 5 questions<\/h3>/);
  assert.match(panel, /\{historyQuery\.data\?\.length \? \(\n\s+<ul aria-labelledby=\{historyHeadingId\} className="stack citation-list">\n\s+\{historyQuery\.data\.map\(renderHistoryItem\)\}/);
  assert.match(panel, /function renderHistoryItem\(item: QAHistoryItem\) \{\n\s+return \(\n\s+<li className="citation-card" key=\{item\.id\}>/);
});

test("the lesson's document sections are a list named by the panel's heading, each card headed by an h3", () => {
  const page = read("app/lessons/[slug]/page.tsx");
  assert.match(page, /<h2 id="lesson-document-sections">Document sections used in this lesson<\/h2>/);
  assert.match(
    page,
    /\{lesson\.sections\.length \? \(\n\s+<ul aria-labelledby="lesson-document-sections" className="stack citation-list">\n\s+\{lesson\.sections\.map\(\(section\) => \(\n\s+<li className="citation-card" key=\{section\.id\}>\n\s+<h3>\{section\.heading\}<\/h3>/,
  );
  assert.match(read("app/globals.css"), /\.citation-card h3 \{\s*font-size: 1rem;/);
});

const ALIGNED: VideoChapter[] = [
  { id: "ch-1", title: "Opening", timestamp_start: 0, timestamp_end: 30, summary: "First.", transcript_excerpt: "One.", transcript_status: "aligned_transcript" },
  { id: "ch-2", title: "Middle", timestamp_start: 30, timestamp_end: 60, summary: "Second.", transcript_excerpt: "Two.", transcript_status: "aligned_transcript" },
];

function asset(id: string, title: string): SourceAsset {
  return { id, title, kind: "video", filename: `${id}.mp4`, download_url: `/source-assets/${id}.mp4`, transcript_state: "aligned_transcript" };
}

function panel(eyebrow: string, video: SourceAsset): string {
  return renderToStaticMarkup(createElement(VideoPanel, { chapters: ALIGNED, eyebrow, videoAsset: video }));
}

// The accessible name of each button and link: its text content (no control here carries aria-label).
function controls(markup: string): Array<{ tag: string; attrs: string; name: string }> {
  return [...markup.matchAll(/<(button|a)\b([^>]*)>([\s\S]*?)<\/\1>/g)].map((match) => ({ tag: match[1], attrs: match[2], name: textOf(match[3]).trim() }));
}

test("two video panels on one page never share a control name; each name starts with its visible words", () => {
  const first = panel("Lesson video", asset("primary", "Qubits in practice"));
  const second = panel("Documentary", asset("companion", "The race for qubits"));
  const slotControls = [...controls(first), ...controls(second)].filter((item) => /^(Retry video|Open video file)/.test(item.name));
  assert.deepEqual(
    slotControls.map((item) => item.name),
    [
      "Retry video: Qubits in practice",
      "Open video file: Qubits in practice (new tab)",
      "Retry video: The race for qubits",
      "Open video file: The race for qubits (new tab)",
    ],
  );
  // The visible words come first: everything after them is in the visually hidden span.
  for (const markup of [first, second]) {
    assert.match(markup, />Retry video<span class="sr-only">: [^<]+<\/span><\/button>/);
    assert.match(markup, />Open video file<span class="sr-only">: [^<]+ \(new tab\)<\/span><\/a>/);
    assert.doesNotMatch(markup, /<track/);
  }
  // No link opens a new tab without saying so in its name.
  for (const item of controls(first + second).filter((control) => /target="_blank"/.test(control.attrs))) {
    assert.match(item.name, /\(new tab\)$/, item.name);
  }
  assert.match(read("components/video-panel.tsx"), /videoTitle=\{videoAsset\.title\}/);
});

test("the active chapter is marked by aria-current and a text marker, never by colour alone", () => {
  const markup = panel("Lesson video", asset("primary", "Qubits in practice"));
  const buttons = [...markup.matchAll(/<button([^>]*)class="transcript-segment ([^"]*)"[^>]*>([\s\S]*?)<\/button>/g)];
  assert.equal(buttons.length, 2);
  // The first chapter is active before playback.
  assert.match(buttons[0][1], /aria-current="true"/);
  assert.equal(buttons[0][2].trim(), "is-active");
  assert.match(buttons[0][3], /<span class="transcript-current"> · Current<\/span>/);
  assert.doesNotMatch(buttons[1][0], /aria-current|transcript-current/);
  assert.match(read("components/video-panel.tsx"), /aria-current=\{chapter\.id === activeChapterId \? "true" : undefined\}/);
});

test("the builder's slot is a named group with one explicit Place here button, and no control sits inside a button", () => {
  const builder = read("components/builder-studio.tsx");
  assert.doesNotMatch(builder, /role="button"/);
  const slot = builder.slice(builder.indexOf('role="group"') - 2000, builder.indexOf("</div>", builder.indexOf('role="group"')));
  assert.ok(slot.includes("aria-label={`${slot.label}. ${slotDescription} ${slotStatusText}`}"), "the group's name");
  // The help and the selection message send the keyboard to the slot's button.
  assert.match(builder, /then tab to a step&apos;s Place here button and\n\s+press Enter or Space to place it\./);
  assert.match(builder, /Move to a circuit step's Place here button and press Enter or Space to place it\./);
  assert.match(slot, /role="group"/);
  assert.doesNotMatch(slot, /tabIndex/);
  assert.equal(builder.split(">\n                                Place here\n").length - 1, 1, "one Place here button per slot");
  assert.match(builder, /\{!node \|\| selectedNode \? \(\n\s+<button\n\s+aria-disabled=\{selectedNode \? undefined : true\}/);
  // The placed concept keeps its own remove button, named for what it does.
  assert.match(builder, /\{node\.label\}\n\s+<span className="sr-only">\{`: remove from \$\{slot\.label\}`\}<\/span>/);
  // Drag and drop on the slot still place.
  assert.match(builder, /onDrop=\{\(event\) => \{\n\s+event\.preventDefault\(\);\n\s+const droppedNodeId = event\.dataTransfer\.getData\("text\/plain"\);/);
  // Delete and Backspace still remove; Enter and Space are the buttons' own.
  assert.match(builder, /if \(event\.key === "Delete" \|\| event\.key === "Backspace"\) \{\n\s+if \(placements\[slotId\]\) \{/);
  assert.doesNotMatch(builder.slice(builder.indexOf("function handleSlotKeyDown"), builder.indexOf("function placeSelectedNode")), /"Enter"|" "/);
});
