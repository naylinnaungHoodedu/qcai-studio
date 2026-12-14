import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  checkDispositions,
  CONTRAST_PAIRS,
  DISPOSITION_FIELDS,
  DISPOSITION_MAX_AGE_DAYS,
  DISPOSITIONS_PATH,
  DISPOSITIONS_SCHEMA,
  fileSha256,
  FIXED_DISPOSITIONS,
  judgeContrast,
  lighthouseRunProblems,
  lighthouseRunValues,
  LOAD_MEASUREMENTS,
  loadMeasurements,
  MANUAL_RECORD_DIR,
  namesAiWriter,
  NEVER_DISPOSITIONED,
  openCriticalItems,
  replaceableRun,
  replacedRun,
  RUNS,
  RUNTIME_ERROR_REPLACEMENTS,
  summarizeAxe,
} from "../scripts/audit-lib.mjs";
import { expectedAxeCells } from "../scripts/a11y-routes.mjs";

// Phase 11 slice 11-C (plan C10; PD-108, DI-184, DI-187): the gate is on. Every critical incomplete needs a live
// disposition from docs/accessibility/dispositions_v1.json. A disposition names the source files its decision rests on
// and expires when one of them changes or after 90 days. An AI-written entry can only say "open: DI-n"; "not applicable"
// needs a committed human record; video-caption can only be "open: DI-184"; color-contrast is never dispositioned.

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "../../..");
const read = (path: string) => readFileSync(resolve(HERE, "..", path), "utf8").replace(/\r\n/g, "\n");
const COMMIT = "a".repeat(40);
const CHAT = "apps/frontend/src/components/teaching-assistant-chat.tsx";
const PANEL = "apps/frontend/src/components/video-panel.tsx";
const CHAT_SHA = fileSha256(CHAT, Buffer.from("export const chat = 1;\n"));
const PANEL_SHA = fileSha256(PANEL, Buffer.from("export const panel = 1;\n"));
const RECORD = `${MANUAL_RECORD_DIR}2026-12-07_keyboard.md`;

type Entry = Record<string, unknown>;

function entry(extra: Entry = {}): Entry {
  return {
    rule: "aria-valid-attr-value",
    route: "/",
    state: "page",
    selectors: ["button.assistant-launcher"],
    reason: "open: DI-187",
    reviewer_role: "build agent (AI); not a human review",
    reviewer_kind: "ai",
    date: "2026-12-07",
    audited_commit: COMMIT,
    files: [{ path: CHAT, sha256: CHAT_SHA }],
    ...extra,
  };
}

function file(...dispositions: Entry[]) {
  return { schema: DISPOSITIONS_SCHEMA, dispositions };
}

function context(extra: Record<string, unknown> = {}) {
  return {
    today: "2026-12-07",
    digests: new Map([[CHAT, CHAT_SHA], [PANEL, PANEL_SHA]]),
    manualRecords: new Set<string>(),
    cells: expectedAxeCells(),
    ...extra,
  };
}

function kinds(result: { problems: { kind: string }[] }) {
  return result.problems.map((problem) => problem.kind);
}

function incompleteCells(rule: string, route: string, state: string) {
  return expectedAxeCells().map((expected) => ({
    ...expected,
    rendered: { ok: true, problems: [] },
    violations: [],
    incomplete: expected.route === route && expected.state === state
      ? [{ id: rule, impact: "critical", tags: ["wcag2a"], nodes: [{ target: ["button.assistant-launcher"] }] }]
      : [],
  }));
}

test("a valid open disposition is live and covers its critical incomplete in every theme and viewport", () => {
  const checked = checkDispositions(file(entry()), context());
  assert.deepEqual(checked.problems, []);
  assert.equal(checked.live.length, 1);
  const cells = incompleteCells("aria-valid-attr-value", "/", "page");
  assert.equal(summarizeAxe(cells, { expected: expectedAxeCells() }).ok, false);
  const gated = summarizeAxe(cells, { expected: expectedAxeCells(), dispositions: checked.live });
  assert.equal(gated.ok, true, gated.failures.join("\n"));
  assert.equal(gated.criticalIncompletes.length, 4);
  // An open disposition is not a resolution: it is listed as an open critical-severity item.
  assert.deepEqual(openCriticalItems(gated), [{ rule: "aria-valid-attr-value", route: "/", state: "page", reason: "open: DI-187", cells: 4, nodes: 4,
    selectors: ["button.assistant-launcher"] }]);
});

test("the dispositions file has its schema, exactly the known fields and well-formed values", () => {
  assert.deepEqual(kinds(checkDispositions({ schema: "other", dispositions: [] }, context())), ["schema"]);
  assert.deepEqual(kinds(checkDispositions({ schema: DISPOSITIONS_SCHEMA }, context())), ["schema"]);
  assert.deepEqual(kinds(checkDispositions(file(entry({ extra: 1 })), context())), ["field"]);
  for (const field of DISPOSITION_FIELDS.filter((name) => name !== "human_record")) {
    const missing = entry();
    delete missing[field];
    assert.ok(kinds(checkDispositions(file(missing), context())).includes("field"), field);
  }
  const malformed: [Entry, string][] = [
    [{ audited_commit: "abc123" }, "field"],
    [{ audited_commit: `ci-${COMMIT}` }, "field"],
    [{ date: "2026-13-01" }, "field"],
    [{ date: "07/12/2026" }, "field"],
    [{ date: "2026-12-08" }, "field"],
    [{ reviewer_role: "" }, "field"],
    [{ reviewer_role: "reviewer@example.org" }, "field"],
    [{ files: [] }, "field"],
    [{ files: [{ path: CHAT }] }, "field"],
    [{ files: [{ path: CHAT, sha256: "f".repeat(63) }] }, "field"],
    [{ route: "/nowhere" }, "cell"],
    [{ route: "/builder", state: "quiz answered" }, "cell"],
  ];
  for (const [change, kind] of malformed) {
    const checked = checkDispositions(file(entry(change)), context());
    assert.deepEqual(kinds(checked), [kind], JSON.stringify(change));
    assert.deepEqual(checked.live, [], JSON.stringify(change));
  }
  // One decision per rule, route and state.
  const twice = checkDispositions(file(entry(), entry({ reason: "open: DI-185" })), context());
  assert.deepEqual(kinds(twice), ["duplicate"]);
  assert.equal(twice.live.length, 1);
});

test("a disposition expires when a listed file changes or is gone, and after 90 days", () => {
  const changed = checkDispositions(file(entry()), context({ digests: new Map([[CHAT, fileSha256(CHAT, Buffer.from("changed\n"))]]) }));
  assert.deepEqual(kinds(changed), ["expired-file"]);
  assert.deepEqual(changed.live, []);
  assert.match(changed.problems[0].message, /teaching-assistant-chat\.tsx changed since the decision/);
  const gone = checkDispositions(file(entry()), context({ digests: new Map() }));
  assert.deepEqual(kinds(gone), ["missing-file"]);
  assert.deepEqual(gone.live, []);
  // Every listed file counts: one unchanged file does not keep the entry alive.
  const both = entry({ files: [{ path: CHAT, sha256: CHAT_SHA }, { path: PANEL, sha256: fileSha256(PANEL, Buffer.from("old\n")) }] });
  assert.deepEqual(kinds(checkDispositions(file(both), context())), ["expired-file"]);
  // The digest is of the text with CRLF turned into LF, so a Windows checkout and the runner agree.
  assert.equal(fileSha256(CHAT, Buffer.from("export const chat = 1;\r\n")), CHAT_SHA);
  // Age: day 90 is live, day 91 is expired.
  assert.equal(DISPOSITION_MAX_AGE_DAYS, 90);
  assert.deepEqual(checkDispositions(file(entry()), context({ today: "2027-03-07" })).problems, []);
  const old = checkDispositions(file(entry()), context({ today: "2027-03-08" }));
  assert.deepEqual(kinds(old), ["expired-age"]);
  assert.deepEqual(old.live, []);
  // An expired entry leaves its incomplete without a disposition, so the gate fails on both.
  const gated = summarizeAxe(incompleteCells("aria-valid-attr-value", "/", "page"), { expected: expectedAxeCells(), dispositions: old.live });
  assert.equal(gated.ok, false);
});

test("'not applicable' needs a committed human record; an AI-written entry can only say 'open: DI-n'", () => {
  // A human's decision (L81-4: reviewer_kind "human"), resting on a committed human record of the audited commit.
  const notApplicable = entry({ reason: "not applicable: the controlled panel is mounted only when expanded",
    reviewer_role: "accessibility reviewer", reviewer_kind: "human" });
  const ofAudited = new Map([[RECORD, COMMIT]]);
  assert.deepEqual(kinds(checkDispositions(file(notApplicable), context())), ["record"]);
  assert.deepEqual(kinds(checkDispositions(file({ ...notApplicable, human_record: RECORD }), context())), ["record"]);
  assert.deepEqual(kinds(checkDispositions(file({ ...notApplicable, human_record: `${MANUAL_RECORD_DIR}TEMPLATE.md` }),
    context({ manualRecords: new Map([[`${MANUAL_RECORD_DIR}TEMPLATE.md`, COMMIT]]) }))), ["record"]);
  assert.deepEqual(kinds(checkDispositions(file({ ...notApplicable, human_record: "docs/elsewhere/record.md" }),
    context({ manualRecords: new Map([["docs/elsewhere/record.md", COMMIT]]) }))), ["record"]);
  const recorded = checkDispositions(file({ ...notApplicable, human_record: RECORD }), context({ manualRecords: ofAudited }));
  assert.deepEqual(recorded.problems, []);
  assert.equal(recorded.live.length, 1);
  // The record must be of the audited commit: a record of another commit, or one whose commit is unknown, is refused.
  assert.deepEqual(kinds(checkDispositions(file({ ...notApplicable, human_record: RECORD }),
    context({ manualRecords: new Map([[RECORD, "b".repeat(40)]]) }))), ["record"]);
  assert.deepEqual(kinds(checkDispositions(file({ ...notApplicable, human_record: RECORD }), context({ manualRecords: new Set([RECORD]) }))), ["record"]);
  // The same decision written by an AI is refused, whatever record it names: an AI-written entry is "open: DI-n" only.
  const byAgent = { ...notApplicable, reviewer_role: "build agent (AI); not a human review", reviewer_kind: "ai", human_record: RECORD };
  assert.deepEqual(kinds(checkDispositions(file(byAgent), context({ manualRecords: ofAudited }))), ["reason"]);
  assert.deepEqual(kinds(checkDispositions(file(entry()), context())), []);
  // Any other reason is refused, with or without a record.
  for (const reason of ["resolved", "fixed in C10", "open: DI-", "open: DI-12a", "Open: DI-187", "not applicable:", "not applicable"]) {
    const checked = checkDispositions(file(entry({ reason, human_record: RECORD })), context({ manualRecords: new Set([RECORD]) }));
    assert.deepEqual(kinds(checked), ["reason"], reason);
  }
});

// Lead finding L81-4 (PR #81): who wrote a decision is a field of its own, never read from free text.
test("every disposition declares reviewer_kind human or ai, and a role that names an AI writer is never declared human", () => {
  assert.ok(DISPOSITION_FIELDS.includes("reviewer_kind"));
  const missing = entry();
  delete missing.reviewer_kind;
  assert.deepEqual(kinds(checkDispositions(file(missing), context())), ["field"]);
  for (const kind of ["", "robot", "AI", "Human", null, 1]) {
    assert.deepEqual(kinds(checkDispositions(file(entry({ reviewer_kind: kind })), context())), ["field"], String(kind));
  }
  for (const role of ["build agent (AI); not a human review", "an AI reviewer", "review agent, plan C10",
    // The writer's pre-push review (l81-2): the AI writers this repository's reviews name, and an LLM.
    "Codex reviewer", "Claude, the lead's second reader", "GPT reviewer", "LLM reviewer", "a large language model", "review agents"]) {
    assert.deepEqual(kinds(checkDispositions(file(entry({ reviewer_role: role, reviewer_kind: "human" })), context())), ["field"], role);
  }
  for (const role of ["accessibility reviewer", "QC+AI Studio owner", "QC + AI accessibility lead"]) {
    // The product's own name names no AI writer (l81-2): its owner may declare a human review.
    const human = checkDispositions(file(entry({ reviewer_role: role, reviewer_kind: "human" })), context());
    assert.deepEqual(human.problems, [], role);
    assert.equal(human.live.length, 1, role);
  }
  // With the product's name taken out, an AI writer is still named.
  assert.deepEqual(kinds(checkDispositions(file(entry({ reviewer_role: "QC+AI build agent", reviewer_kind: "human" })), context())), ["field"]);
  assert.equal(namesAiWriter("QC+AI Studio owner"), false);
  assert.equal(namesAiWriter("Claimant"), false);
  assert.equal(namesAiWriter("Codexes"), false);
  // The writer's second-round review (code-2): the listed names in their other spellings and plurals.
  for (const role of ["ChatGPT reviewer", "GPT4 reviewer", "GPT-4o reviewer", "language-model reviewer", "a large-language-model", "two AIs",
    // The writer's third-round review (code3-01): the plurals of LLM and "language model" too.
    "two LLMs", "language models reviewer"]) {
    assert.equal(namesAiWriter(role), true, role);
  }
  for (const role of ["accessibility lead", "the owner's second reader", "curriculum reviewer"]) {
    assert.equal(namesAiWriter(role), false, role);
  }
});

// Lead finding L81-3 (PR #81): a disposition names the exact axe targets it covers. The review's probe: two new nodes of the
// same rule, route and state, which the rule, route and state alone let through.
test("a disposition covers only the axe targets it lists: any other node of a matched incomplete fails, and every disposition lists them (L81-3)", () => {
  const support = checkDispositions(file(entry({ route: "/support" })), context());
  assert.deepEqual(support.problems, []);
  const probe = expectedAxeCells().map((expected) => ({
    ...expected,
    rendered: { ok: true, problems: [] },
    violations: [],
    incomplete: expected.route === "/support" && expected.state === "page"
      ? [{ id: "aria-valid-attr-value", impact: "critical", tags: ["wcag2a"],
        nodes: [{ target: ["button.assistant-launcher"] }, { target: ["#new-disclosure-toggle"] }, { target: [".site-footer button"] }] }]
      : [],
  }));
  const gated = summarizeAxe(probe, { expected: expectedAxeCells(), dispositions: support.live });
  assert.equal(gated.ok, false);
  const supportCells = expectedAxeCells().filter((cell) => cell.route === "/support" && cell.state === "page").length;
  assert.equal(supportCells, 4);
  for (const selector of ["#new-disclosure-toggle", ".site-footer button"]) {
    const named = gated.failures.filter((failure) => failure.endsWith(`: critical incomplete aria-valid-attr-value: node ${selector} has no disposition`));
    assert.equal(named.length, supportCells, selector);
  }
  assert.equal(gated.failures.length, 2 * supportCells, gated.failures.join("\n"));
  // Listing every target covers the cell; a disposition never covers its node on another route and state.
  const all = checkDispositions(file(entry({ route: "/support", selectors: ["button.assistant-launcher", "#new-disclosure-toggle", ".site-footer button"] })), context());
  assert.deepEqual(all.problems, []);
  const covered = summarizeAxe(probe, { expected: expectedAxeCells(), dispositions: all.live });
  assert.equal(covered.ok, true, covered.failures.join("\n"));
  const elsewhere = summarizeAxe(incompleteCells("aria-valid-attr-value", "/", "page"), { expected: expectedAxeCells(), dispositions: all.live });
  assert.equal(elsewhere.ok, false);
  assert.ok(elsewhere.failures.every((failure) => failure.endsWith(": critical incomplete aria-valid-attr-value has no disposition")), elsewhere.failures.join("\n"));
  // A disposition without its selectors, or with a malformed list, is refused.
  assert.ok(DISPOSITION_FIELDS.includes("selectors"));
  const missing = entry();
  delete missing.selectors;
  assert.deepEqual(kinds(checkDispositions(file(missing), context())), ["field"]);
  for (const selectors of [[], [""], [" button.assistant-launcher"], ["button.assistant-launcher", "button.assistant-launcher"], [1], "button.assistant-launcher", null]) {
    assert.deepEqual(kinds(checkDispositions(file(entry({ selectors })), context())), ["field"], JSON.stringify(selectors));
  }
});

test("video-caption can only be 'open: DI-184' and color-contrast is never dispositioned", () => {
  assert.deepEqual(FIXED_DISPOSITIONS, { "video-caption": "open: DI-184" });
  const caption = (extra: Entry) => entry({ rule: "video-caption", route: "/lessons/[slug]", state: "lesson video ready",
    files: [{ path: PANEL, sha256: PANEL_SHA }], ...extra });
  const open = checkDispositions(file(caption({ reason: "open: DI-184" })), context());
  assert.deepEqual(open.problems, []);
  assert.deepEqual(kinds(checkDispositions(file(caption({ reason: "open: DI-187" })), context())), ["reason"]);
  // Not resolved by a disposition, in any wording: only captions or the owner's ruling close DI-184.
  for (const reason of ["resolved", "resolved: captions supplied", "closed: DI-184", "open: DI-184 (resolved)"]) {
    assert.deepEqual(kinds(checkDispositions(file(caption({ reason })), context())), ["reason"], reason);
  }
  assert.deepEqual(kinds(checkDispositions(file(caption({ reason: "not applicable: no speech", human_record: RECORD })),
    context({ manualRecords: new Set([RECORD]) }))), ["reason"]);
  // The caption gap stays an open critical-severity item in the summary.
  const gated = summarizeAxe(incompleteCells("video-caption", "/lessons/[slug]", "lesson video ready"),
    { expected: expectedAxeCells(), dispositions: open.live });
  assert.equal(gated.ok, true, gated.failures.join("\n"));
  assert.deepEqual(openCriticalItems(gated), [
    { rule: "video-caption", route: "/lessons/[slug]", state: "lesson video ready", reason: "open: DI-184", cells: 2, nodes: 2,
      selectors: ["button.assistant-launcher"] },
  ]);
  assert.deepEqual([...NEVER_DISPOSITIONED], ["color-contrast"]);
  assert.deepEqual(kinds(checkDispositions(file(entry({ rule: "color-contrast" })), context())), ["rule"]);
});

test("the committed dispositions file holds only well-formed entries on existing files, each an open DI", () => {
  const path = resolve(REPO_ROOT, DISPOSITIONS_PATH);
  const parsed = JSON.parse(readFileSync(path, "utf8"));
  const listed: string[] = parsed.dispositions.flatMap((item: { files: { path: string }[] }) => item.files.map((listedFile) => listedFile.path));
  const digests = new Map(listed.filter((listedPath) => existsSync(resolve(REPO_ROOT, listedPath)))
    .map((listedPath) => [listedPath, fileSha256(listedPath, readFileSync(resolve(REPO_ROOT, listedPath)))]));
  // The clock and the file digests are the job's (a disposition expires in CI, not in every branch's unit tests).
  const newest = parsed.dispositions.map((item: { date: string }) => item.date).sort().at(-1);
  const checked = checkDispositions(parsed, { today: newest, digests, manualRecords: new Set(), cells: expectedAxeCells() });
  assert.deepEqual(checked.problems.filter((problem: { kind: string }) => problem.kind !== "expired-file"), []);
  assert.ok(parsed.dispositions.length > 0);
  for (const item of parsed.dispositions) {
    assert.match(item.reason, /^open: DI-\d+$/, `${item.rule} ${item.route} ${item.state}`);
    assert.equal(item.human_record, undefined);
  }
});

// ---- Computed contrast of color-contrast incompletes (PD-108; SC-11C-25) ---------------------------------------------

const BODY_DARK = "radial-gradient(at 18% 12%, rgba(27, 212, 255, 0.2), rgba(0, 0, 0, 0) 24%), linear-gradient(rgb(3, 7, 17) 0%, rgb(7, 16, 33) 48%, rgb(3, 7, 18) 100%)";

function sample(color: string, layers: { backgroundColor?: string; backgroundImage?: string; opacity?: number; pseudo?: boolean }[], extra: Record<string, unknown> = {}) {
  return {
    color,
    fontSize: 16,
    fontWeight: 400,
    opacity: 1,
    clippedText: false,
    layers: layers.map((layer) => ({
      backgroundColor: layer.backgroundColor ?? "rgba(0, 0, 0, 0)",
      backgroundImage: layer.backgroundImage ?? "none",
      ...(layer.opacity === undefined ? {} : { opacity: layer.opacity }),
      ...(layer.pseudo ? { pseudo: true } : {}),
    })),
    ...extra,
  };
}

function contrastCells(nodes: { selector: string; contrast?: unknown }[]) {
  return expectedAxeCells().map((expected) => ({
    ...expected,
    rendered: { ok: true, problems: [] },
    violations: [],
    incomplete: expected.route === "/" && expected.state === "page" && expected.theme === "dark" && expected.viewport === "desktop"
      ? [{ id: "color-contrast", impact: "serious", tags: ["wcag2aa"], nodes: nodes.map((node) => ({ target: [node.selector], contrast: node.contrast })) }]
      : [],
  }));
}

test("a color-contrast incomplete is judged on its computed contrast: 4.5:1, or 3:1 for large text", () => {
  // The canvas under a transparent root is white.
  assert.equal(Math.round(judgeContrast(sample("rgb(118, 118, 118)", [])).ratio! * 100) / 100, 4.54);
  assert.equal(judgeContrast(sample("rgb(118, 118, 118)", [])).ok, true);
  assert.equal(judgeContrast(sample("rgb(119, 119, 119)", [])).ok, false);
  assert.equal(judgeContrast(sample("rgb(119, 119, 119)", [])).need, 4.5);
  // Large text: 24 px, or 18.66 px at weight 700.
  assert.equal(judgeContrast(sample("rgb(148, 148, 148)", [], { fontSize: 24 })).ok, true);
  assert.equal(judgeContrast(sample("rgb(148, 148, 148)", [], { fontSize: 23.9 })).ok, false);
  assert.equal(judgeContrast(sample("rgb(148, 148, 148)", [], { fontSize: 18.66, fontWeight: 700 })).need, 3);
  assert.equal(judgeContrast(sample("rgb(148, 148, 148)", [], { fontSize: 18.66, fontWeight: 600 })).need, 4.5);
  // Text over the dark page: its own background, the body's tints and its opaque base.
  const onBody = judgeContrast(sample("rgb(242, 247, 255)", [{ backgroundImage: BODY_DARK }]));
  assert.equal(onBody.ok, true);
  // The cyan tint lightens the darkest base sample from about 18:1 to 11.7:1.
  assert.equal(Math.round(onBody.ratio! * 100) / 100, 11.7);
  // Translucent text is composited over each background sample.
  assert.equal(judgeContrast(sample("rgba(242, 247, 255, 0.3)", [{ backgroundImage: BODY_DARK }])).ok, false);
});

test("gradients are sampled as contrast.integration samples them, and the worst sample decides", () => {
  // A linear gradient from black to white under white text: the white end fails.
  const ramp = judgeContrast(sample("rgb(255, 255, 255)", [{ backgroundImage: "linear-gradient(rgb(0, 0, 0), rgb(255, 255, 255))" }]));
  assert.equal(ramp.ok, false);
  assert.equal(Math.round(ramp.ratio! * 100) / 100, 1);
  assert.deepEqual([ramp.darkest, ramp.lightest], [[0, 0, 0], [255, 255, 255]]);
  // A radial tint counts where it is and where it is not: black text on white under a dark tint fails.
  const tint = judgeContrast(sample("rgb(0, 0, 0)", [{ backgroundImage: "radial-gradient(rgba(0, 0, 0, 0.9), rgba(0, 0, 0, 0) 40%)" }]));
  assert.equal(tint.ok, false);
  assert.deepEqual(tint.lightest, [255, 255, 255]);
  // A layer's own colour lies under its images; an element's backgrounds lie over its ancestors'.
  const card = judgeContrast(sample("rgb(13, 27, 46)", [
    { backgroundColor: "rgb(255, 255, 255)", backgroundImage: "linear-gradient(rgba(11, 143, 184, 0.12), rgba(0, 0, 0, 0))" },
    { backgroundImage: BODY_DARK },
  ]));
  assert.equal(card.ok, true);
  assert.deepEqual(card.lightest, [255, 255, 255]);
});

test("a pseudo-element's tint is painted with its opacity over its element and counted where it is and where it is not", () => {
  // Black under a pseudo-element at opacity 0.5 over white: half-black where it is, white where it is not.
  const pseudo = { backgroundImage: "linear-gradient(rgb(0, 0, 0), rgb(0, 0, 0))", opacity: 0.5, pseudo: true };
  const half = judgeContrast(sample("rgb(255, 255, 255)", [pseudo]));
  assert.deepEqual([half.darkest, half.lightest], [[128, 128, 128], [255, 255, 255]]);
  assert.equal(half.ok, false);
  // The same layer as an element's own background covers the whole surface (no white sample is left).
  const own = judgeContrast(sample("rgb(255, 255, 255)", [{ ...pseudo, pseudo: undefined }]));
  assert.deepEqual([own.darkest, own.lightest], [[128, 128, 128], [128, 128, 128]]);
  // Its opacity scales its colour too, and it lies above its element's own background (layers run from the node to the
  // root, a pseudo-element before its element): half black over the element's white, and that white where it is not.
  const tinted = judgeContrast(sample("rgb(0, 0, 0)", [
    { backgroundColor: "rgb(0, 0, 0)", opacity: 0.5, pseudo: true },
    { backgroundColor: "rgb(255, 255, 255)" },
    { backgroundColor: "rgb(0, 0, 255)" },
  ]));
  assert.deepEqual([tinted.darkest, tinted.lightest], [[128, 128, 128], [255, 255, 255]]);
  assert.equal(judgeContrast(sample("rgb(0, 0, 0)", [{ backgroundColor: "rgb(255, 255, 255)", opacity: 2, pseudo: true }])).problem,
    "a background layer has opacity 2");
});

test("a named pair covers a whole compound of the target, and only for the problems it lists", () => {
  const select = { selector: "label:nth-child(1) > select", contrast: sample("rgb(242, 248, 255)", [{ backgroundImage: 'url("chevron.svg")' }]) };
  const translucent = { selector: "select", contrast: sample("rgb(242, 248, 255)", [], { opacity: 0.5 }) };
  const chosen = { selector: ".is-selected > strong", contrast: sample("rgb(0, 0, 0)", [{ backgroundImage: 'url("chevron.svg")' }]) };
  const summary = summarizeAxe(contrastCells([select, translucent, chosen]), { expected: expectedAxeCells(), contrastPairs: CONTRAST_PAIRS });
  assert.equal(summary.contrast.named, 1);
  assert.deepEqual(summary.contrastIncompletes.map((item: { selector: string; pair: string | null }) => [item.selector, item.pair]), [
    ["label:nth-child(1) > select", "select text"],
    ["select", null],
    [".is-selected > strong", null],
  ]);
  assert.deepEqual(summary.failures, [
    "/ | dark | desktop | page: color-contrast incomplete at select maps to no token pair (an ancestor is translucent (opacity 0.5))",
    "/ | dark | desktop | page: color-contrast incomplete at .is-selected > strong maps to no token pair (background layer url cannot be computed)",
  ]);
});

test("a node whose contrast cannot be computed fails unless a named pair covers it; a computed failure always fails", () => {
  for (const [contrast, problem] of [
    [sample("rgb(0, 0, 0)", [{ backgroundImage: 'url("/hero.png")' }]), "background layer url cannot be computed"],
    [sample("rgb(0, 0, 0)", [{ backgroundImage: "conic-gradient(rgb(0, 0, 0), rgb(255, 255, 255))" }]), "background layer conic-gradient cannot be computed"],
    [sample("rgb(0, 0, 0)", [], { opacity: 0.5 }), "an ancestor is translucent (opacity 0.5)"],
    [sample("rgb(0, 0, 0)", [], { clippedText: true }), "the text is clipped to its background"],
    [sample("color(display-p3 0 0 0)", []), "text colour color(display-p3 0 0 0) does not parse"],
    [{ problem: "the node is inside a frame or a shadow root" }, "the node is inside a frame or a shadow root"],
  ] as const) {
    assert.deepEqual(judgeContrast(contrast), { ok: false, ratio: null, need: null, darkest: null, lightest: null, problem }, problem);
  }
  const image = { selector: ".hero-art > p", contrast: sample("rgb(0, 0, 0)", [{ backgroundImage: 'url("/hero.png")' }]) };
  const unmapped = summarizeAxe(contrastCells([image]), { expected: expectedAxeCells() });
  assert.deepEqual(unmapped.failures, [
    "/ | dark | desktop | page: color-contrast incomplete at .hero-art > p maps to no token pair (background layer url cannot be computed)",
  ]);
  const pairs = [{ name: "hero caption on the hero art", selectors: [".hero-art"] }];
  const named = summarizeAxe(contrastCells([image]), { expected: expectedAxeCells(), contrastPairs: pairs });
  assert.equal(named.ok, true, named.failures.join("\n"));
  assert.deepEqual(named.contrastIncompletes.map((item: { pair: string }) => item.pair), ["hero caption on the hero art"]);
  assert.equal(named.contrast.named, 1);
  // A computed failure is not rescued by a named pair.
  const pale = { selector: ".hero-art > small", contrast: sample("rgb(200, 200, 200)", []) };
  const failed = summarizeAxe(contrastCells([pale]), { expected: expectedAxeCells(), contrastPairs: pairs });
  assert.equal(failed.ok, false);
  assert.match(failed.failures[0], /^\/ \| dark \| desktop \| page: color-contrast incomplete at \.hero-art > small is 1\.67:1 on its computed background \(#ffffff to #ffffff\); it needs 4\.5:1$/);
});

test("passing nodes are tallied as computed pairs, lowest ratio first", () => {
  const nodes = [
    { selector: "h1", contrast: sample("rgb(242, 247, 255)", [{ backgroundImage: BODY_DARK }]) },
    { selector: "h2", contrast: sample("rgb(242, 247, 255)", [{ backgroundImage: BODY_DARK }]) },
    { selector: "p.muted", contrast: sample("rgb(118, 118, 118)", []) },
  ];
  const summary = summarizeAxe(contrastCells(nodes), { expected: expectedAxeCells() });
  assert.equal(summary.ok, true, summary.failures.join("\n"));
  assert.deepEqual({ ...summary.contrast, pairs: undefined }, { nodes: 3, computed: 3, named: 0, failed: 0, pairs: undefined });
  assert.deepEqual(summary.contrast.pairs.map((pair: { foreground: string; nodes: number; need: number }) => [pair.foreground, pair.nodes, pair.need]), [
    ["rgb(118, 118, 118)", 1, 4.5],
    ["rgb(242, 247, 255)", 2, 4.5],
  ]);
  assert.deepEqual(summary.contrastIncompletes, []);
  // The one named pair: the select field's text, for its chevron image only (contrast.integration computes it).
  assert.deepEqual(CONTRAST_PAIRS.map((pair) => [pair.name, [...pair.selectors], [...pair.problems]]), [
    ["select text", ["select"], ["background layer url cannot be computed"]],
  ]);
});

test("the axe runner reads the dispositions file and judges every contrast node it samples in the page", () => {
  const runner = read("scripts/run-axe-audit.mjs");
  assert.match(runner, /const dispositions = dispositionsOfCheckout\(REPO_ROOT, \{ cells: expectedAxeCells\(\) \}\);/);
  assert.match(runner, /summarizeAxe\(cells, \{ expected: expectedAxeCells\(\), dispositions: dispositions\.live, contrastPairs: CONTRAST_PAIRS \}\)/);
  assert.doesNotMatch(runner, /dispositions: \[\]|contrastPairs: \[\]/);
  assert.match(runner, /for \(const problem of dispositions\.problems\) \{\n\s+summary\.ok = false;\n\s+summary\.failures\.push\(problem\.message\);/);
  assert.match(runner, /openCritical,\n/);
  const browser = read("scripts/audit-browser.mjs");
  assert.match(browser, /nodes: item\.nodes\.map\(\(node\) => \(item\.id === "color-contrast" \? \{ target: node\.target, contrast: sampleOf\(node\.target\) \} : \{ target: node\.target \}\)\)/);
  // The sample holds colours and sizes, never page text.
  const sampler = browser.slice(browser.indexOf("const sampleOf"), browser.indexOf("const strip"));
  assert.doesNotMatch(sampler, /textContent|innerText|innerHTML|outerHTML|\.html\b/);
  // A pseudo-element's background is read above its element's own, with its opacity; the fixed page overlays are not.
  assert.match(sampler, /for \(const which of \["::after", "::before"\]\) \{\n\s+const pseudo = getComputedStyle\(node, which\);/);
  assert.match(sampler, /pseudo\.content !== "none" && pseudo\.content !== "normal" && pseudo\.display !== "none" && pseudo\.position !== "fixed" && painted\(pseudo\)/);
  assert.match(sampler, /layers\.push\(\{ backgroundColor: pseudo\.backgroundColor, backgroundImage: pseudo\.backgroundImage, opacity: Number\(pseudo\.opacity\), pseudo: true \}\);\n\s+\}\n\s+\}\n\s+if \(painted\(own\)\) \{/);
  const lib = read("scripts/audit-lib.mjs");
  assert.match(lib, /export function dispositionsOfCheckout\(repoRoot, \{ cells, today = new Date\(\)\.toISOString\(\)\.slice\(0, 10\) \}\)/);
  // Plan C12: only a complete human record counts (manualRecordSet; accessibility-audits.integration.test.ts).
  assert.match(lib, /const manualRecords = manualRecordSet\(tracked\(\[MANUAL_RECORD_DIR\]\)\.map\(/);
});

// ---- The simulation sidebar (findings 2 and 4) ------------------------------------------------------------------------

test("the simulation module list is a named group of toggle buttons, and the wide sidebar scrolls inside the viewport", () => {
  // Finding 4 (axe aria-required-children, critical): a tablist must own tabs; these buttons choose which module's labs
  // the page shows, so they are toggle buttons in a named group.
  const browser = read("src/components/simulation-browser.tsx");
  assert.match(browser, /<div className="simulation-sidebar-list" role="group" aria-label="Simulation modules">/);
  assert.doesNotMatch(browser, /role="tablist"|role="tab"/);
  assert.match(browser, /<button\n\s+aria-pressed=\{module\.slug === activeModule\.slug\}/);
  // Finding 2 (keyboard walk: a stop outside the viewport): the sticky sidebar is no taller than the viewport below its
  // offset and scrolls itself; under 980 px it is in the page flow again.
  const css = read("src/app/globals.css");
  const wide = css.match(/\n\.simulation-sidebar \{\n([^}]*)\}/);
  assert.ok(wide, "the sidebar rule");
  for (const declaration of ["position: sticky;", "top: 102px;", "max-height: calc(100dvh - 116px);", "overflow-y: auto;"]) {
    assert.ok(wide[1].includes(declaration), declaration);
  }
  const narrow = css.match(/\n@media \(max-width: 980px\) \{[\s\S]*?\n {2}\.simulation-sidebar \{\n([^}]*)\}/);
  assert.ok(narrow, "the narrow sidebar rule");
  for (const declaration of ["position: static;", "max-height: none;", "overflow: visible;"]) {
    assert.ok(narrow[1].includes(declaration), declaration);
  }
  assert.equal(css.indexOf("\n@media (max-width: 980px) {") < css.indexOf("\n  .simulation-sidebar {"), true);
});

// ---- Lighthouse runtime errors (finding 9; risk K1) -------------------------------------------------------------------

test("a Lighthouse run that ends in a runtime error alone is replaced, one per three runs, and kept; a measured run never is", () => {
  // The writer's second-round review of PR #81 (sweep-01): PD-107's one replacement per three runs, so two for five.
  assert.equal(RUNTIME_ERROR_REPLACEMENTS, 2);
  assert.equal(RUNTIME_ERROR_REPLACEMENTS, Math.ceil(RUNS / 3));
  const unmeasured = (problems: string[]) => ({ problems, run: { cls: null, lcp: null, tbt: null, scores: { performance: null } } });
  assert.equal(replaceableRun(unmeasured(["runtime error NO_NAVSTART"]), 0), true);
  assert.equal(replaceableRun(unmeasured(["runtime error NO_NAVSTART"]), 1), true, "a second runtime error is replaced too");
  assert.equal(replaceableRun(unmeasured(["runtime error NO_NAVSTART"]), 2), false, "a third runtime error is a failure");
  assert.equal(replaceableRun(unmeasured(["runtime error NO_NAVSTART", "document status 500"]), 0), false);
  assert.equal(replaceableRun(unmeasured(["final URL http://localhost:3000/elsewhere"]), 0), false);
  assert.equal(replaceableRun(unmeasured([]), 0), false, "a run with no problem, whatever its metrics, is never replaced");
  assert.equal(replaceableRun({ problems: ["runtime error NO_NAVSTART"] }, 0), true, "a run with no values at all");
  const runner = read("scripts/run-lighthouse-audit.mjs");
  assert.match(runner, /for \(let attempt = 1; attempt <= RUNS \+ result\.replaced\.length; attempt \+= 1\) \{/);
  // R81-02: the rule reads the whole run, and the replaced run's own values stay in the record.
  assert.match(runner, /if \(replaceableRun\(once, result\.replaced\.length\)\) \{\n\s+result\.replaced\.push\(replacedRun\(attempt, once\)\);\n\s+console\.log\(/);
  // The replaced runs are in the record with the results.
  assert.match(runner, /const result = \{ page, preset, rendered, runs: \[\], replaced: \[\],/);
  assert.match(runner, /\n\s+results,\n\s+\};\n\s+const written = writeReport\(options\.out, `lighthouse-\$\{mode\}\.json`, record\);/);
});

// Codex finding R81-02 (PR #81): a synthetic Lighthouse result, replayed through the runner's parser and the rule.
const NAV_URL = "http://127.0.0.1:3000/account";
function navResult(audits: Record<string, unknown>, performance: number | null = null) {
  return {
    finalDisplayedUrl: NAV_URL,
    runtimeError: { code: "NO_NAVSTART" },
    categories: { performance: { score: performance }, accessibility: { score: 0.97 } },
    audits: {
      "network-requests": { details: { items: [{ url: NAV_URL, resourceType: "Document", statusCode: 200 }] } },
      ...audits,
    },
  };
}
const parse = (lhr: ReturnType<typeof navResult>) => ({
  problems: lighthouseRunProblems(lhr, NAV_URL),
  run: lighthouseRunValues(lhr, ["performance", "accessibility"]),
});

test("a runtime-error run is replaced only when it holds no load measurement; a partial one counts with its values (R81-02)", () => {
  assert.deepEqual([...LOAD_MEASUREMENTS], ["cls", "lcp", "tbt", "fcp", "observedFcp", "observedLcp"]);
  // Codex's case: a runtime error, a matching 200 document, LCP 2750 ms and TBT 214 ms.
  const partial = parse(navResult({
    "largest-contentful-paint": { numericValue: 2750 },
    "total-blocking-time": { numericValue: 214 },
  }));
  assert.deepEqual(partial.problems, ["runtime error NO_NAVSTART"]);
  assert.equal(partial.run.status, 200);
  assert.equal(partial.run.lcp, 2750);
  assert.equal(partial.run.tbt, 214);
  assert.deepEqual(loadMeasurements(partial.run), ["lcp", "tbt"]);
  assert.equal(replaceableRun(partial, 0), false, "a runtime-error run with a measurement is never replaced");
  // The control: the empty NO_NAVSTART run (only the trace-free accessibility score) is replaced.
  const empty = parse(navResult({}));
  assert.deepEqual(empty.problems, ["runtime error NO_NAVSTART"]);
  assert.deepEqual(loadMeasurements(empty.run), []);
  assert.equal(empty.run.scores.accessibility, 0.97, "the replaced run keeps the value a runtime error leaves");
  assert.equal(replaceableRun(empty, 0), true);
  // Each load measurement alone, and the performance score alone, keeps the run from being replaced.
  const alone: [string, Record<string, unknown>, string][] = [
    ["cls", { "cumulative-layout-shift": { numericValue: 0 } }, "cls"],
    ["lcp", { "largest-contentful-paint": { numericValue: 900 } }, "lcp"],
    ["tbt", { "total-blocking-time": { numericValue: 0 } }, "tbt"],
    ["fcp", { metrics: { details: { items: [{ firstContentfulPaint: 800 }] } } }, "fcp"],
    ["observed FCP", { metrics: { details: { items: [{ observedFirstContentfulPaint: 400 }] } } }, "observedFcp"],
    ["observed LCP", { metrics: { details: { items: [{ observedLargestContentfulPaint: 450 }] } } }, "observedLcp"],
  ];
  for (const [label, audits, name] of alone) {
    const once = parse(navResult(audits));
    assert.deepEqual(loadMeasurements(once.run), [name], label);
    assert.equal(replaceableRun(once, 0), false, label);
  }
  const scored = parse(navResult({}, 0.42));
  assert.deepEqual(loadMeasurements(scored.run), ["performance score"]);
  assert.equal(replaceableRun(scored, 0), false, "the performance score is a load measurement");
  // Codex's lab evidence of 2026-12-13 (diagnostic run 47927060058): a desktop lesson attempt with NO_NAVSTART, a 200
  // document, no CLS, LCP or TBT, a null performance score and accessibility 1.0. With its allowance unused it is
  // replaced, and the accessibility score the metrics mode's gate reads survives in its replaced entry; with the
  // allowance used it counts as it is, a failure, its score kept in the runs.
  const lesson = "http://127.0.0.1:3000/lessons/nisq-reality-overview";
  const recorded = {
    finalDisplayedUrl: lesson,
    runtimeError: { code: "NO_NAVSTART" },
    categories: { performance: { score: null }, accessibility: { score: 1 } },
    audits: { "network-requests": { details: { items: [{ url: lesson, resourceType: "Document", statusCode: 200 }] } } },
  };
  const mixed = { problems: lighthouseRunProblems(recorded, lesson), run: lighthouseRunValues(recorded, ["performance", "accessibility"]) };
  assert.deepEqual(mixed.problems, ["runtime error NO_NAVSTART"]);
  assert.deepEqual([mixed.run.cls, mixed.run.lcp, mixed.run.tbt, mixed.run.scores.performance], [null, null, null, null]);
  assert.equal(replaceableRun(mixed, 0), true);
  assert.deepEqual(replacedRun(3, mixed), { run: 3, problem: "runtime error NO_NAVSTART", values: mixed.run });
  assert.equal(replacedRun(3, mixed).values?.scores.accessibility, 1, "the gate's score survives in the record");
  assert.equal(replaceableRun(mixed, RUNTIME_ERROR_REPLACEMENTS), false, "with the allowance used the attempt counts as it is");
  assert.deepEqual(replacedRun(2, { problems: ["runtime error NO_NAVSTART"] }), { run: 2, problem: "runtime error NO_NAVSTART", values: null });
  // A value that is not a finite number is no measurement.
  assert.deepEqual(loadMeasurements({ cls: Number.NaN, lcp: Number.POSITIVE_INFINITY, tbt: "214", scores: { performance: null } }), []);
});
