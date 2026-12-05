import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const VIDEO_PANEL_SOURCE = readFileSync(resolve(TEST_DIR, "../src/components/video-panel.tsx"), "utf8");

test("video panel bootstraps lesson media with a tiny byte-range request before attaching the source", () => {
  assert.match(VIDEO_PANEL_SOURCE, /await fetch\(streamUrl,\s*\{/);
  assert.match(VIDEO_PANEL_SOURCE, /method: "GET"/);
  assert.match(VIDEO_PANEL_SOURCE, /Range: "bytes=0-1023"/);
  assert.match(VIDEO_PANEL_SOURCE, /!\[200, 206\]\.includes\(response\.status\)/);
});

// V-1 (owner decisions P2-12-D-14, P2-12-D-15; VERIFIER_RELEASE_PLAN G5): the AI-generated label is visible beside the
// player before playback, authored chapter outlines are never called a transcript, and no empty captions track renders.
const LESSON_PAGE_SOURCE = readFileSync(resolve(TEST_DIR, "../src/app/lessons/[slug]/page.tsx"), "utf8");
// Phase 11 slice 11-B (design E12, SC-11B-18): the panel's note and heading come from lib/media-text.ts.
const MEDIA_TEXT_SOURCE = readFileSync(resolve(TEST_DIR, "../src/lib/media-text.ts"), "utf8");

test("video panel renders no captions track without a src", () => {
  assert.doesNotMatch(VIDEO_PANEL_SOURCE, /<track(?![^>]*\bsrc=)[^>]*>/);
});

test("authored chapter outlines are labelled as an outline, never as a transcript", () => {
  assert.doesNotMatch(VIDEO_PANEL_SOURCE, />\s*Transcript\s*</);
  assert.match(MEDIA_TEXT_SOURCE, /Outline \(not a transcript\)/);
  assert.match(MEDIA_TEXT_SOURCE, /No transcript or caption track is available for this video in the app\./);
  assert.match(VIDEO_PANEL_SOURCE, /mediaTextView\(videoAsset\?\.transcript_state, chapters\)/);
});

test("the media-text note renders once, directly after the video, with and without chapters (G5.3, V1-R3-01; 11-B)", () => {
  // The note's text for each state is media-text.integration.test.ts's behaviour table; here: rendered exactly once, as
  // {view.note}, directly after </video>, with no condition (hasChapters, ?:, &&, a call) wrapping it.
  const note = '<p className="muted">{view.note}</p>';
  const at = VIDEO_PANEL_SOURCE.indexOf(note);
  assert.ok(at > 0, "the note is rendered as its own paragraph");
  assert.equal(VIDEO_PANEL_SOURCE.indexOf(note, at + 1), -1, "the note is rendered once");
  assert.equal(VIDEO_PANEL_SOURCE.split("view.note").length - 1, 1, "view.note is read once");
  const before = VIDEO_PANEL_SOURCE.slice(VIDEO_PANEL_SOURCE.lastIndexOf("</video>", at), at);
  assert.ok(before.startsWith("</video>"), "the note follows the video element");
  assert.doesNotMatch(before.replace(/\{\/\*[\s\S]*?\*\/\}/g, ""), /hasChapters|\?|&&|\(/);
  assert.ok(at < VIDEO_PANEL_SOURCE.indexOf('className="chapter-list"'));
});

test("times, excerpts and seek buttons render only where the media-text view allows them (11-B, SC-11B-18)", () => {
  const stamp = VIDEO_PANEL_SOURCE.indexOf('className="chapter-stamp"');
  assert.ok(stamp > 0 && VIDEO_PANEL_SOURCE.lastIndexOf("{view.showTimes ? (", stamp) > VIDEO_PANEL_SOURCE.lastIndexOf("chapters.map", stamp));
  assert.match(VIDEO_PANEL_SOURCE, /\{view\.showExcerpts && chapter\.transcript_excerpt \? \(/);
  const button = VIDEO_PANEL_SOURCE.indexOf("onClick={() => seekToChapter(chapter)}");
  assert.ok(button > 0 && VIDEO_PANEL_SOURCE.lastIndexOf("{view.seek ? (", button) > VIDEO_PANEL_SOURCE.lastIndexOf("chapters.map", button));
  assert.equal(VIDEO_PANEL_SOURCE.split("seekToChapter(chapter)").length - 1, 1, "one seek control, under view.seek");
  assert.match(VIDEO_PANEL_SOURCE, /<p className="eyebrow">\{view\.heading\}<\/p>/);
  // The highlight exists only on the seek buttons, so it follows the playhead only where the chapters seek (D3-03).
  assert.match(VIDEO_PANEL_SOURCE, /if \(!videoRef\.current \|\| chapters\.length === 0 \|\| !seek\) \{/);
  assert.match(VIDEO_PANEL_SOURCE, /const seek = view\.seek;/);
  // Each companion gets its own validated chapters, never the primary's.
  assert.match(LESSON_PAGE_SOURCE, /chapters=\{lesson\.companion_chapters\?\.\[companion\.id\] \?\? \[\]\}/);
});

test("an outline entry that does not seek shows its time only where times are shown and never an excerpt (11-B, D3-01)", () => {
  // The aside's non-seek branch: from the seek button's end to the end of the list item.
  const button = VIDEO_PANEL_SOURCE.indexOf("onClick={() => seekToChapter(chapter)}");
  const start = VIDEO_PANEL_SOURCE.indexOf(") : (", button);
  const end = VIDEO_PANEL_SOURCE.indexOf("</li>", start);
  assert.ok(button > 0 && start > button && end > start, "the aside's non-seek branch is found");
  const branch = VIDEO_PANEL_SOURCE.slice(start, end);
  assert.match(branch, /<div className="transcript-segment">/);
  // The time only under view.showTimes (an author note's attested bounds), never unconditionally.
  assert.ok(branch.includes('{index + 1}.{view.showTimes ? ` ${formatTimestamp(chapter.timestamp_start)}` : ""}'));
  assert.equal(branch.split("formatTimestamp(").length - 1, 1, "one time, under view.showTimes");
  // The summary only: no excerpt, whatever the view (a legacy body still carries excerpts).
  assert.ok(branch.includes("<p>{chapter.summary}</p>"));
  assert.doesNotMatch(branch, /transcript_excerpt|showExcerpts/);
});

test("only the seek buttons take the pointer cursor (11-B, D3-02)", () => {
  const css = readFileSync(resolve(TEST_DIR, "../src/app/globals.css"), "utf8");
  // Every rule whose selector list names the plain class (the aside's non-seek entry matches it too) sets no cursor.
  const rules = [...css.matchAll(/(^|\n)([^{}\n]*\.transcript-segment[^{}]*)\{([^}]*)\}/g)];
  const plain = rules.filter((rule) => !rule[2].trim().startsWith("button.transcript-segment"));
  assert.ok(plain.length >= 2, "the .transcript-segment rules are found");
  for (const rule of plain) {
    assert.doesNotMatch(rule[3], /cursor/, rule[2].trim());
  }
  assert.match(css, /\nbutton\.transcript-segment \{\s*cursor: pointer;\s*\}/);
});

test("the AI-generated label comes before the video element, as visible text described by the player", () => {
  const label = VIDEO_PANEL_SOURCE.indexOf('className="media-disclosure"');
  const video = VIDEO_PANEL_SOURCE.indexOf("<video");
  assert.ok(label > 0 && video > 0 && label < video, "the label renders before <video>");
  assert.match(VIDEO_PANEL_SOURCE, /mediaDisclosure\(videoAsset\)/);
  assert.match(VIDEO_PANEL_SOURCE, /aria-describedby=\{disclosure \? labelId : undefined\}/);
});

test("the stream error messages no longer promise a transcript", () => {
  assert.doesNotMatch(VIDEO_PANEL_SOURCE, /transcript below/);
});

test("the player's accessible name carries the visible eyebrow, never a hard-coded content type (V1-R2-04)", () => {
  assert.match(VIDEO_PANEL_SOURCE, /aria-label=\{`\$\{eyebrow\}: \$\{videoAsset\.title\}`\}/);
  assert.doesNotMatch(VIDEO_PANEL_SOURCE, /aria-label=\{`Video lesson:/);
});

test("the lesson downloads panel never heads an AI-generated video as a source asset (V1-R2-01)", () => {
  assert.doesNotMatch(LESSON_PAGE_SOURCE, /Source assets/);
  assert.doesNotMatch(LESSON_PAGE_SOURCE, /No source asset for this lesson/);
  assert.match(LESSON_PAGE_SOURCE, /groupLessonMedia\(lesson\.source_assets\)/);
  assert.match(LESSON_PAGE_SOURCE, /LESSON_MEDIA_EMPTY_NOTE/);
});

test("the lesson page renders companion videos and the label with the SHA-256 prefix in the source list", () => {
  assert.match(LESSON_PAGE_SOURCE, /companion_videos/);
  assert.match(LESSON_PAGE_SOURCE, /eyebrow="Documentary"/);
  assert.match(LESSON_PAGE_SOURCE, /mediaDisclosure\(asset\)/);
  assert.match(LESSON_PAGE_SOURCE, /SHA-256 \{sha\}/);
});
