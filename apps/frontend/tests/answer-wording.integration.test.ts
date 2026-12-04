import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

// R-16 containment still applies to quoted answers and abstentions. The Claude tutor has a distinct response label.
const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../src");
const read = (path: string) => readFileSync(resolve(SRC, path), "utf8");

const ANSWER_SURFACES = [
  "components/qa-panel.tsx",
  "components/teaching-assistant-chat.tsx",
  // Phase 3 (task 3.8): the evidence panel labels a contained answer and must never call it grounded.
  "components/evidence-panel.tsx",
  "lib/evidence-panel.ts",
  "lib/public-status.ts",
  "lib/public-course.ts",
  "app/opengraph-image.tsx",
];

test("only the Claude tutor label and its description use grounded on answer surfaces", () => {
  for (const path of ANSWER_SURFACES) {
    let source = read(path);
    if (path === "components/teaching-assistant-chat.tsx") {
      source = source.replace('const AI_GENERATED_LABEL = "Grounded AI response";', "");
    } else if (path === "lib/public-status.ts" || path === "lib/public-course.ts") {
      source = source.replace(/an answer written by Claude, labelled \\"Grounded AI response\\"/, "");
    }
    assert.doesNotMatch(source, /grounded/i, path);
  }
});

test("public descriptions do not promise grounded, cited or model-generated Q&A", () => {
  const about = read("app/about/page.tsx");
  // The whole page, not one phrase: the 2026-11-18 review found a card that the narrower check missed.
  for (const claim of [/grounded Q&?A/i, /grounded intelligence/i, /grounded lexical/i, /citation-first/i, /GPT-[0-9.]+/i, /LangChain/i]) {
    assert.doesNotMatch(about, claim, String(claim));
  }
  assert.doesNotMatch(read("app/opengraph-image.tsx"), /cited Q&/i);
});

test("a withheld history answer is shown as a muted notice", () => {
  assert.match(read("components/qa-panel.tsx"), /item\.withdrawn \? "muted"/);
});
