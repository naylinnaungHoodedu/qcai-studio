// P2-12-D-18 (grounded only): the Teaching Assistant labels an answer Claude wrote, the proxy waits long enough for
// the API's bounded Claude call, and the privacy page names Anthropic as the processor of the question text and the
// matched course passages, with no identity sent.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { PRIVACY_IMPLEMENTATION_NOTES, RETENTION_SCHEDULE } from "../src/lib/privacy-disclosures";

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8");

test("the chat labels a live or stored Claude answer and only that", () => {
  const chat = read("components/teaching-assistant-chat.tsx");
  assert.match(chat, /const AI_GENERATED_LABEL = "AI-generated answer \(Claude\)";/);
  assert.match(chat, /aiGenerated: response\.provider === "anthropic",/);
  assert.match(chat, /aiGenerated: message\.generated_by === "anthropic",/);
  assert.match(chat, /\{message\.aiGenerated \? <p className="assistant-ai-label">\{AI_GENERATED_LABEL\}<\/p> : null\}/);
  // The answer stays plain text in a paragraph (no markdown rendering, no HTML injection).
  assert.match(chat, /<p>\{message\.content\}<\/p>/);
  assert.doesNotMatch(chat, /dangerouslySetInnerHTML/);
  const types = read("lib/types.ts");
  assert.match(types, /generated_by\?: "anthropic" \| null;/);
});

test("the composer says before the first send what is sent to Anthropic and what is not", () => {
  const chat = read("components/teaching-assistant-chat.tsx");
  const note = chat.match(/id="assistant-compose-note">([\s\S]*?)<\/p>/)?.[1] ?? "";
  assert.match(note, /your question and those passages are sent to Anthropic/);
  assert.match(note, /Your name, email and account id are never sent\./);
  assert.match(note, /\{AI_GENERATED_LABEL\}/);
});

test("the proxy waits 45 s for a tutor turn and still posts it once", () => {
  const route = read("app/api/backend/[...path]/route.ts");
  assert.match(route, /const TUTOR_TURN_UPSTREAM_TIMEOUT_MS = 45000;/);
  assert.match(route, /const TUTOR_TURN_PATHS = new Set\(\["\/assistant\/chat", "\/tutor\/turns"\]\);/);
  assert.match(route, /if \(TUTOR_TURN_PATHS\.has\(path\)\) \{\s*return TUTOR_TURN_UPSTREAM_TIMEOUT_MS;/);
  assert.match(route, /const DEFAULT_UPSTREAM_TIMEOUT_MS = 8000;/);
  // Only the source-asset GET/HEAD and the web-vitals POST are retried.
  const attempts = route.match(/function resolveMaxUpstreamAttempts[\s\S]*?\n\}/)?.[0] ?? "";
  assert.doesNotMatch(attempts, /assistant|tutor/);
});

test("the privacy page names Anthropic as the processor of the question text and passages, never the identity", () => {
  const entry = RETENTION_SCHEDULE.find((item) => item.dataClass === "Teaching Assistant (AI)");
  assert.ok(entry);
  assert.match(entry.personalData, /Only while AI-generated answers are switched on/);
  assert.match(entry.personalData, /the text of your question/);
  assert.match(entry.personalData, /course passages that matched it are sent to Anthropic, which processes them as our processor/);
  assert.match(entry.personalData, /No name, email, account id, thread id, progress or other history is sent\./);
  assert.match(entry.retention, /data processing addendum/);
  assert.ok(PRIVACY_IMPLEMENTATION_NOTES.some((note) => /Anthropic's Claude/.test(note)));
  assert.ok(!PRIVACY_IMPLEMENTATION_NOTES.some((note) => /AI integrations/.test(note)));
  const page = read("app/privacy/page.tsx");
  assert.match(page, /Anthropic \(the Claude API\) processes, as our processor/);
  assert.match(page, /no name, email or account id is sent/);
});
