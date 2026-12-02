// P2-12-D-18 (grounded only): the Teaching Assistant labels an answer Claude wrote, the proxy waits long enough for
// the API's bounded Claude call only while the API reports the grounded tutor, and the privacy page names Anthropic as
// the processor of the question text and the matched course passages, saying exactly which identifiers are removed.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  CLAUDE_TUTOR_STATUS_TTL_MS,
  claudeTutorReportedGrounded,
  resetClaudeTutorStatus,
} from "../src/lib/claude-tutor-status";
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

test("with the tutor off the chat's welcome and waiting copy are what they were before P2-12-D-18", () => {
  const chat = read("components/teaching-assistant-chat.tsx");
  assert.match(
    chat,
    /"Welcome to QC\+AI Studio\. Ask about quantum computing, course modules, or a specific concept and I will help from the course materials\.",/,
  );
  assert.match(chat, /<p>Checking the course sources\.\.\.<\/p>/);
  assert.doesNotMatch(chat, /half a minute/);
});

test("the composer says before the first send what is sent to Anthropic, what is removed and what is not", () => {
  const chat = read("components/teaching-assistant-chat.tsx");
  const note = chat.match(/id="assistant-compose-note">([\s\S]*?)<\/p>/)?.[1] ?? "";
  assert.match(note, /^\s*Ask me about qubits, gates, algorithms, or our course materials\. I cite approved course evidence/);
  assert.match(note, /When the tutor requests an AI answer, it sends your question and matching course passages to Anthropic/);
  assert.match(note, /With ebook excerpts off, source passages come only from authored lessons/);
  assert.match(note, /With excerpts on, Anthropic may also receive a matching excerpt from an enabled book, including the book title and PDF page/);
  assert.match(note, /Your account details are never sent/);
  assert.match(note, /email addresses, phone numbers, IP addresses, credentials in web addresses and common API keys or tokens in a question are removed before it is sent/);
  assert.match(note, /please leave names and other personal details out of your questions/);
  // It no longer promises what the server cannot guarantee for free text.
  assert.doesNotMatch(note, /Your name, email and account id are never sent/);
  assert.match(note, /\{AI_GENERATED_LABEL\}/);
});

test("the proxy waits 45 s for a tutor turn only while the API reports the grounded tutor, and still posts it once", () => {
  const route = read("app/api/backend/[...path]/route.ts");
  assert.match(route, /const TUTOR_TURN_UPSTREAM_TIMEOUT_MS = 45000;/);
  assert.match(route, /const TUTOR_TURN_PATHS = new Set\(\["\/assistant\/chat", "\/tutor\/turns"\]\);/);
  assert.match(
    route,
    /if \(TUTOR_TURN_PATHS\.has\(path\) && \(await claudeTutorReportedGrounded\(API_BASE_URL\)\)\) \{\s*return TUTOR_TURN_UPSTREAM_TIMEOUT_MS;/,
  );
  assert.match(route, /const DEFAULT_UPSTREAM_TIMEOUT_MS = 8000;/);
  // Only the source-asset GET/HEAD and the web-vitals POST are retried.
  const attempts = route.match(/function resolveMaxUpstreamAttempts[\s\S]*?\n\}/)?.[0] ?? "";
  assert.doesNotMatch(attempts, /assistant|tutor/);
  // A route module exports its handlers only.
  assert.doesNotMatch(route, /export (async )?function (?!GET|HEAD|POST|PUT|PATCH|DELETE)/);
});

test("the grounded report comes from the API's /health, is cached for a minute, and is off when absent or unreachable", async () => {
  const originalFetch = global.fetch;
  const requested: string[] = [];
  let body: Record<string, unknown> = { status: "ok" };
  let fail = false;
  global.fetch = async (input) => {
    requested.push(String(input));
    if (fail) {
      throw new TypeError("fetch failed");
    }
    return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
  };
  try {
    resetClaudeTutorStatus();
    // Off (the field absent): not grounded, so a tutor turn keeps the default timeout.
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", 1000), false);
    assert.deepEqual(requested, ["http://api.test/health"]);
    // Cached within the minute.
    body = { status: "ok", claude_tutor: "grounded" };
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", 1000 + CLAUDE_TUTOR_STATUS_TTL_MS - 1), false);
    assert.equal(requested.length, 1);
    // Read again after it.
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", 1000 + CLAUDE_TUTOR_STATUS_TTL_MS), true);
    assert.equal(requested.length, 2);
    // A failed read keeps the last report; with none, the tutor is taken as not grounded.
    fail = true;
    const failedAt = 1000 + 3 * CLAUDE_TUTOR_STATUS_TTL_MS;
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", failedAt), true);
    assert.equal(requested.length, 3);
    // A failed read is cached for the TTL too: the next turns within it make no read and keep the last report.
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", failedAt + 1), true);
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", failedAt + CLAUDE_TUTOR_STATUS_TTL_MS - 1), true);
    assert.equal(requested.length, 3);
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", failedAt + CLAUDE_TUTOR_STATUS_TTL_MS), true);
    assert.equal(requested.length, 4);
    // With no report yet, a failure takes the tutor as not grounded, and two calls within the TTL make one read.
    resetClaudeTutorStatus();
    requested.length = 0;
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", 0), false);
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", CLAUDE_TUTOR_STATUS_TTL_MS - 1), false);
    assert.equal(requested.length, 1);
    // Once /health answers again, the next read after the TTL sees it.
    fail = false;
    assert.equal(await claudeTutorReportedGrounded("http://api.test/", CLAUDE_TUTOR_STATUS_TTL_MS), true);
    assert.equal(requested.length, 2);
  } finally {
    global.fetch = originalFetch;
    resetClaudeTutorStatus();
  }
});

test("the privacy page names Anthropic as the processor and says which identifiers are removed and which are not", () => {
  const privacy = read("app/privacy/page.tsx");
  assert.match(privacy, /With ebook excerpts off, source passages come only from authored lessons/);
  assert.match(privacy, /With excerpts on, Anthropic may also receive a matching excerpt from an enabled book, including the book title and PDF page/);
  const entry = RETENTION_SCHEDULE.find((item) => item.dataClass === "Teaching Assistant (AI)");
  assert.ok(entry);
  assert.match(entry.personalData, /When the tutor requests an AI answer/);
  assert.match(entry.personalData, /the text of your question/);
  assert.match(entry.personalData, /With excerpts on, Anthropic may also receive a matching excerpt from an enabled book, including the book title and PDF page/);
  assert.match(entry.personalData, /Your account's name, email and id, your thread id, progress and other history are not sent\./);
  assert.match(
    entry.personalData,
    /Email addresses, phone numbers, IP addresses, web addresses carrying credentials, credential parameters in a web address \(such as token= or password=\) and API keys and access tokens in common formats typed into a question are removed before it is sent/,
  );
  assert.match(entry.personalData, /such as a name, an address written out in words or a key in an unusual format, cannot be removed reliably and are sent as typed/);
  assert.doesNotMatch(entry.personalData, /No name, email/);
  assert.match(entry.retention, /data processing addendum/);
  assert.ok(PRIVACY_IMPLEMENTATION_NOTES.some((note) => /Anthropic's Claude/.test(note)));
  assert.ok(!PRIVACY_IMPLEMENTATION_NOTES.some((note) => /AI integrations/.test(note)));
  const page = read("app/privacy/page.tsx");
  assert.match(page, /Anthropic \(the Claude API\) processes, as our processor/);
  assert.match(page, /Your account&apos;s name, email and id are\s+never sent/);
  assert.match(page, /email addresses, phone numbers, IP addresses, credentials in web addresses and API keys and access\s+tokens in common formats typed into a question are removed/);
  assert.match(page, /such as a name or an address written out in words, are sent as typed/);
  assert.doesNotMatch(page, /no name, email or account id is sent/);
});

test("public copy about Q&A and the tutor is true with AI answers on or off", async () => {
  // While the grounded tutor is on, the Teaching Assistant can deliver an answer Claude wrote; no public page may say
  // that nothing is generated or that the tutor only quotes. Every description names both modes and the label.
  const { GUEST_MODE_NOTES } = await import("../src/lib/public-course");
  const { FEATURE_AVAILABILITY } = await import("../src/lib/public-status");
  const searchAndQa = FEATURE_AVAILABILITY.find((item) => item.title === "Search and Q&A");
  assert.ok(searchAndQa);
  const guestNote = GUEST_MODE_NOTES.find((note) => note.startsWith("Search uses lexical retrieval."));
  assert.ok(guestNote);
  const about = read("app/about/page.tsx");
  for (const text of [searchAndQa.detail, guestNote, about]) {
    assert.doesNotMatch(text, /nothing is generated/i);
    assert.doesNotMatch(text, /no language model generates/i);
    assert.doesNotMatch(text, /does not let a model write answers/i);
    assert.doesNotMatch(text, /Q&A and the tutor (only )?quote/i);
    assert.match(text, /Q&A (only quotes|quotes|answers only by quoting) approved course sources word for word/);
    assert.match(text, /AI answers are switched on/);
    assert.match(text, /AI-generated answer \(Claude\)/);
    assert.match(text, /if ebook excerpts are switched on, matching (?:pages|passages) from whichever of the three approved ebooks are enabled/);
    assert.match(text, /cannot answer/);
    // With AI answers on, the tutor still quotes or says it cannot answer whenever Claude does not answer: the copy is
    // additive ("may instead"), never "except ... then Claude, or cannot answer", which drops the quotations.
    assert.match(text, /The Teaching Assistant does the same; while AI answers are switched on it may instead give an answer written by Claude/);
    assert.doesNotMatch(text, /except while AI answers are switched on/);
  }
  assert.notEqual(searchAndQa.status, "Available, contained");
  assert.match(searchAndQa.detail, /No answer is marked as verified\./);
  // The pages render these shared notes; none restates the old claim in its own copy.
  for (const page of ["app/page.tsx", "app/status/page.tsx", "app/whats-new/page.tsx", "app/modules/page.tsx", "app/syllabus/page.tsx"]) {
    let source = "";
    try {
      source = read(page);
    } catch {
      continue;
    }
    assert.doesNotMatch(source, /nothing is generated|only quote approved course sources/i, page);
  }
});
