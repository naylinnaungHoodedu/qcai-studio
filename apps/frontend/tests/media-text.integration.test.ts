import assert from "node:assert/strict";
import test from "node:test";

import {
  NO_TRANSCRIPT_NOTE,
  OUTLINE_HEADING,
  TRANSCRIPT_EXCERPTS_HEADING,
  TRANSCRIPT_EXCERPTS_NOTE,
  mediaTextView,
} from "../src/lib/media-text";
import type { TranscriptState, TranscriptStatus, VideoChapter } from "../src/lib/types";

// Phase 11 slice 11-B (design E12; R-17 "transcript-or-nothing"; SC-11B-18): the video panel shows times, excerpts and
// seek buttons only for chapters the API validated against a transcript file. This is the behaviour table of every state.
function chapter(status: TranscriptStatus, overrides: Partial<VideoChapter> = {}): VideoChapter {
  return {
    id: `c-${status}-${overrides.id ?? "1"}`,
    title: "A chapter title",
    timestamp_start: 12,
    timestamp_end: 71,
    summary: "A chapter summary.",
    transcript_excerpt: "An excerpt.",
    transcript_status: status,
    ...overrides,
  };
}

const V1_NOTE = "No transcript or caption track is available for this video in the app.";

test("the V-1 note is kept verbatim for every state except aligned", () => {
  assert.equal(NO_TRANSCRIPT_NOTE, V1_NOTE);
  assert.equal(TRANSCRIPT_EXCERPTS_NOTE, "Transcript excerpts are shown for this video. No caption track is available in the app.");
  assert.equal(OUTLINE_HEADING, "Outline (not a transcript)");
  assert.equal(TRANSCRIPT_EXCERPTS_HEADING, "Transcript excerpts");
});

type Row = [string, TranscriptState | null | undefined, VideoChapter[], ReturnType<typeof mediaTextView>];

const ROWS: Row[] = [
  ["aligned", "aligned_transcript", [chapter("aligned_transcript"), chapter("aligned_transcript", { id: "2" })],
    { note: TRANSCRIPT_EXCERPTS_NOTE, heading: "Transcript excerpts", showTimes: true, showExcerpts: true, seek: true }],
  ["author note", "author_note", [chapter("author_note", { transcript_excerpt: null })],
    { note: V1_NOTE, heading: "Outline (not a transcript)", showTimes: true, showExcerpts: false, seek: false }],
  ["legacy curated (no state)", undefined, [chapter("curated_chapter_summary")],
    { note: V1_NOTE, heading: "Outline (not a transcript)", showTimes: false, showExcerpts: false, seek: false }],
  ["legacy curated (state none)", "none", [chapter("curated_chapter_summary")],
    { note: V1_NOTE, heading: "Outline (not a transcript)", showTimes: false, showExcerpts: false, seek: false }],
  ["chapter_summary_only", null, [chapter("chapter_summary_only")],
    { note: V1_NOTE, heading: "Outline (not a transcript)", showTimes: false, showExcerpts: false, seek: false }],
  ["one unverified chapter among aligned ones", "aligned_transcript", [chapter("aligned_transcript"), chapter("curated_chapter_summary", { id: "2" })],
    { note: V1_NOTE, heading: "Outline (not a transcript)", showTimes: false, showExcerpts: false, seek: false }],
  ["aligned chapters without an aligned state", "none", [chapter("aligned_transcript")],
    { note: V1_NOTE, heading: "Outline (not a transcript)", showTimes: false, showExcerpts: false, seek: false }],
  ["author-note chapters with an aligned state", "aligned_transcript", [chapter("author_note")],
    { note: V1_NOTE, heading: "Outline (not a transcript)", showTimes: false, showExcerpts: false, seek: false }],
  ["an unknown status", "aligned_transcript", [chapter("outline_unaligned" as TranscriptStatus)],
    { note: V1_NOTE, heading: "Outline (not a transcript)", showTimes: false, showExcerpts: false, seek: false }],
  ["no chapters", "none", [], { note: V1_NOTE, heading: null, showTimes: false, showExcerpts: false, seek: false }],
  ["no chapters, aligned state", "aligned_transcript", [], { note: V1_NOTE, heading: null, showTimes: false, showExcerpts: false, seek: false }],
];

for (const [name, state, chapters, expected] of ROWS) {
  test(`media-text view: ${name}`, () => {
    assert.deepEqual(mediaTextView(state, chapters), expected);
  });
}

test("legacy chapters that carry times and excerpts get no timed or excerpted view", () => {
  // Under TRANSCRIPT_POLICY=legacy the API body still carries the curated times and excerpts; the page hides them.
  const legacy = [chapter("curated_chapter_summary", { transcript_excerpt: "A curated excerpt.", timestamp_start: 71 })];
  const view = mediaTextView(undefined, legacy);
  assert.equal(view.showTimes || view.showExcerpts || view.seek, false);
});

test("only an all-aligned list with an aligned state seeks (every, never some)", () => {
  for (const status of ["chapter_summary_only", "curated_chapter_summary", "author_note"] as TranscriptStatus[]) {
    const mixed = [chapter("aligned_transcript"), chapter(status, { id: "2" })];
    assert.equal(mediaTextView("aligned_transcript", mixed).seek, false, status);
    assert.equal(mediaTextView("aligned_transcript", mixed).showExcerpts, false, status);
  }
  assert.equal(mediaTextView("author_note", [chapter("author_note")]).seek, false);
});
