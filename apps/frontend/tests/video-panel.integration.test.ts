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

test("video panel renders no captions track without a src", () => {
  assert.doesNotMatch(VIDEO_PANEL_SOURCE, /<track(?![^>]*\bsrc=)[^>]*>/);
});

test("authored chapter outlines are labelled as an outline, never as a transcript", () => {
  assert.doesNotMatch(VIDEO_PANEL_SOURCE, />\s*Transcript\s*</);
  assert.match(VIDEO_PANEL_SOURCE, /Outline \(not a transcript\)/);
  assert.match(VIDEO_PANEL_SOURCE, /No transcript or caption track is available for this video in the app\./);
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
