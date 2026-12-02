import assert from "node:assert/strict";
import test from "node:test";

import { OVERVIEW_COURSE_REFERENCES } from "../src/lib/course-references";
import { GENERIC_AI_VIDEO_LABEL, mediaDisclosure, primarySourceReferences, shaPrefix } from "../src/lib/media-disclosure";
import type { SourceAsset } from "../src/lib/types";

// V-1 (W-1 label; owner decisions P2-12-D-14, P2-12-D-15): the server's label wins, a video without one still gets the
// generic AI-video label (fail-safe), and documents or a video declared not AI-generated get none.
function asset(overrides: Partial<SourceAsset> = {}): SourceAsset {
  return { id: "v", title: "A video", kind: "video", filename: "a.mp4", download_url: "/source-assets/by-id/v", ...overrides };
}

test("mediaDisclosure returns the server's label for an AI-generated video", () => {
  const disclosure = "AI-generated video. Narration and some visuals were produced with AI tools and reviewed by people.";
  assert.equal(mediaDisclosure(asset({ ai_generated: true, disclosure })), disclosure);
});

test("mediaDisclosure falls back to the generic label when the server sends none", () => {
  assert.equal(mediaDisclosure(asset({ ai_generated: null })), GENERIC_AI_VIDEO_LABEL);
  assert.equal(mediaDisclosure(asset()), GENERIC_AI_VIDEO_LABEL);
  assert.ok(GENERIC_AI_VIDEO_LABEL.startsWith("AI-generated video."));
  assert.ok(!GENERIC_AI_VIDEO_LABEL.includes("@"));
});

test("mediaDisclosure returns null for a document, a missing asset or a video declared not AI-generated", () => {
  assert.equal(mediaDisclosure(asset({ kind: "document", filename: "a.docx" })), null);
  assert.equal(mediaDisclosure(asset({ ai_generated: false })), null);
  assert.equal(mediaDisclosure(null), null);
});

test("shaPrefix shows the first 12 hex characters of a valid SHA-256 only", () => {
  assert.equal(shaPrefix(asset({ sha256: "7fc4f38f4b9afd2bde1e592783b06a062f078f2a2fa4b9828d2ab650bcae5ce1" })), "7fc4f38f4b9a");
  assert.equal(shaPrefix(asset({ sha256: "not-a-hash" })), null);
  assert.equal(shaPrefix(asset()), null);
});

test("primarySourceReferences lists the named source, else the course's primary sources (G5.2)", () => {
  const named = primarySourceReferences(
    asset({ ai_generated: true, primary_sources: ["Raj et al. (Eds.), X"], primary_sources_basis: "named" }),
  );
  assert.deepEqual(named, { heading: "Primary source it summarises", references: ["Raj et al. (Eds.), X"] });
  const course = primarySourceReferences(asset({ ai_generated: true, primary_sources: ["A", "B"], primary_sources_basis: "course" }));
  assert.deepEqual(course?.references, ["A", "B"]);
  assert.match(course?.heading ?? "", /not stated/);
  // Fail-safe: a video the server sends no references for still points at the course's primary sources.
  assert.deepEqual(primarySourceReferences(asset())?.references, [...OVERVIEW_COURSE_REFERENCES]);
  assert.equal(primarySourceReferences(asset({ kind: "document", filename: "a.docx" })), null);
  assert.equal(primarySourceReferences(asset({ ai_generated: false })), null);
});
