import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  LESSON_DOCUMENTS_HEADING,
  LESSON_MEDIA_EMPTY_NOTE,
  LESSON_VIDEOS_HEADING,
  WITHHELD_SOURCES_NOTE,
  assetKindLabel,
  corpusCardNote,
  countCourseMedia,
  courseFootprintNote,
  groupLessonMedia,
} from "../src/lib/course-media";
import type { SourceAsset } from "../src/lib/types";

// Post-release review of V-1 (V1-R1-02): the AI-generated videos are companion learning resources, never "source assets"
// or a corpus that shapes the curriculum, and every place that lists a video renders its AI-generated label.
const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const source = (path: string) => readFileSync(resolve(TEST_DIR, "../src", path), "utf8");

function video(id: string): SourceAsset {
  return { id, title: id, kind: "video", filename: `${id}.mp4`, ai_generated: true };
}

function documentAsset(id: string): SourceAsset {
  return { id, title: id, kind: "document", filename: `${id}.docx` };
}

const FOURTEEN_VIDEOS = Array.from({ length: 14 }, (_, index) => video(`v${index}`));

test("the home footprint never calls videos source assets or invents a document synthesis", () => {
  const note = courseFootprintNote(FOURTEEN_VIDEOS);
  assert.equal(
    note,
    "Source documents are withheld until their rights review is complete. 14 AI-generated companion videos accompany the lessons as learning resources, not sources.",
  );
  assert.doesNotMatch(note, /source assets|curated document synthesis/);
  assert.equal(courseFootprintNote([]), WITHHELD_SOURCES_NOTE);
  assert.equal(
    courseFootprintNote([documentAsset("d1"), video("v1")]),
    "1 source document is published. 1 AI-generated companion video accompanies the lessons as learning resources, not sources.",
  );
});

test("the about corpus card counts source documents only", () => {
  const counts = countCourseMedia(FOURTEEN_VIDEOS);
  assert.deepEqual(counts, { documents: 0, videos: 14 });
  const note = corpusCardNote(counts);
  assert.equal(
    note,
    "No source document is published yet. 14 AI-generated companion videos accompany the lessons as learning resources, not sources.",
  );
  assert.doesNotMatch(note, /videos shape/);
  assert.equal(corpusCardNote({ documents: 2, videos: 0 }), "2 source documents shape the public curriculum.");
});

test("a video is labelled an AI-generated companion video", () => {
  assert.equal(assetKindLabel(video("v")), "AI-generated companion video");
  assert.equal(assetKindLabel(documentAsset("d")), "document");
});

test("every page that lists a video asset renders its AI-generated label", () => {
  for (const path of ["app/lessons/[slug]/page.tsx", "app/syllabus/page.tsx", "components/video-panel.tsx"]) {
    assert.match(source(path), /mediaDisclosure\(/, path);
  }
  const lesson = source("app/lessons/[slug]/page.tsx");
  assert.match(lesson, /primarySourceReferences\(asset\)/);
  assert.match(source("app/syllabus/page.tsx"), /supplementalAssets\.map\(\(asset\) => \{\s*const disclosure = mediaDisclosure\(asset\);/);
});

test("the home and about pages no longer describe videos as sources", () => {
  const home = source("app/(home)/page.tsx");
  const about = source("app/about/page.tsx");
  assert.match(home, /courseFootprintNote\(course\.source_assets\)/);
  assert.doesNotMatch(home, /source assets, including|curated document synthesis/);
  assert.match(about, /corpusCardNote\(mediaCounts\)/);
  assert.doesNotMatch(about, /videos shape the public curriculum|\|\| 8/);
});

test("no public page presents the videos as lecture material or as indexed video chapters (V1-R3-02)", () => {
  // Since V-1 the only lecture media served are the AI-generated companion videos: learning resources, never sources, and
  // never in the search index (lexical_index.py: video chapter summaries are never entries).
  for (const path of ["app/(home)/page.tsx", "app/about/page.tsx", "components/search-page.tsx"]) {
    assert.doesNotMatch(source(path), /lecture (material|assets|media)|video chapters/i, path);
  }
  assert.match(source("app/(home)/page.tsx"), /AI-generated companion videos are learning resources, not sources\./);
  assert.match(source("app/about/page.tsx"), /AI-generated companion videos accompany the lessons as learning resources, not sources\./);
  assert.match(source("components/search-page.tsx"), /Videos are not indexed\./);
});

test("the about card says sources are withheld when the API sends no asset or fails, and counts no fallback (V1-R2-02)", () => {
  const counts = countCourseMedia([]);
  assert.deepEqual(counts, { documents: 0, videos: 0 });
  assert.equal(corpusCardNote(counts), WITHHELD_SOURCES_NOTE);
  assert.equal(corpusCardNote(countCourseMedia(null)), WITHHELD_SOURCES_NOTE);
  const about = source("app/about/page.tsx");
  assert.doesNotMatch(about, /FALLBACK_SOURCE_ASSETS/);
  assert.doesNotMatch(about, /Quantum Computing and Artificial Intelligence 2026\.mp4/);
  assert.doesNotMatch(about, /kind: "document"|kind: "video"/);
  assert.match(about, /const sourceAssets = course\?\.source_assets \?\? \[\];/);
});

test("the lesson downloads panel lists documents and AI-generated videos under separate headings (V1-R2-01)", () => {
  const { groups } = groupLessonMedia([video("v1"), documentAsset("d1"), video("v2")]);
  assert.deepEqual(
    groups.map((group) => [group.heading, group.assets.map((asset) => asset.id)]),
    [
      [LESSON_DOCUMENTS_HEADING, ["d1"]],
      [LESSON_VIDEOS_HEADING, ["v1", "v2"]],
    ],
  );
  assert.deepEqual(groupLessonMedia(FOURTEEN_VIDEOS).groups.map((group) => group.kind), ["video"]);
  assert.deepEqual(groupLessonMedia([]).groups, []);
  assert.doesNotMatch(LESSON_VIDEOS_HEADING, /source asset/i);
  assert.doesNotMatch(LESSON_MEDIA_EMPTY_NOTE, /source asset/i);
  const lesson = source("app/lessons/[slug]/page.tsx");
  assert.doesNotMatch(lesson, /Source assets|No source asset/);
});
