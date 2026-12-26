// Phase 11 slice 11-C (plan C11; PD-111, PD-112; E10, F17): the dated CI record and the accessibility page. The record
// builder joins the frontend-browser job's six reports into YYYY-MM-DD_<sha7>_ci.json; a committed record must be a
// green run's, dated, complete and byte for byte what its sibling's sha256 says (which catches an accidental edit
// only); src/lib/accessibility-audits.ts is what the summary script writes; the page compares the audited commit with
// the build's id and the record's date with the time of the request, renders the record and never its own literals,
// and says what is not done. Plan C12: a human keyboard record counts only with every field and row filled, the
// template never counts, the repository holds none yet, and the page says so.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { LAB_PAGES, NOT_AUDITED, STATES, THEMES, expectedAxeCells, expectedWalkCells, servedRoutes } from "../scripts/a11y-routes.mjs";
import {
  AXE_TAGS,
  MANUAL_CHECKS,
  MANUAL_FIELDS,
  MANUAL_RECORD_DIR,
  MANUAL_TEMPLATE,
  PRESETS,
  checkManualRecord,
  expectedFlowSteps,
  manualRecordSet,
  summarizeManualRecord,
} from "../scripts/audit-lib.mjs";
import {
  AXE_VERSION,
  RECORD_ARTIFACT,
  RECORD_DIR,
  RECORD_REPORTS,
  SOURCE_SCHEMA,
  SOURCE_SUFFIX,
  SUMMARY_PATH,
  buildRecord,
  checkRecord,
  checkSource,
  committedRecords,
  recordName,
  serializeRecord,
  sha256Hex,
  summarySource,
} from "../scripts/audit-record.mjs";
import AccessibilityPage from "../src/app/accessibility/page";
import StatusPage from "../src/app/status/page";
import { AccessibilityRecordView } from "../src/components/accessibility-record";
import { ACCESSIBILITY_AUDIT_RECORD, ACCESSIBILITY_MANUAL_RECORDS } from "../src/lib/accessibility-audits";
import {
  ACCESSIBILITY_NOT_DONE,
  RECORD_MAX_AGE_DAYS,
  describeRecordBuild,
  recordAgeDays,
  recordIsOld,
  type AccessibilityAuditRecord,
  type AccessibilityManualRecord,
} from "../src/lib/accessibility-record";
import * as OPERATIONS_GOVERNANCE from "../src/lib/operations-governance";
import * as PRIVACY_DISCLOSURES from "../src/lib/privacy-disclosures";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, "../../..");
// Lead finding L81-7: a CRLF checkout (core.autocrlf) reads as LF, as fileSha256 and the other modules read.
const read = (path: string) => readFileSync(resolve(REPO_ROOT, path), "utf8").replace(/\r\n/g, "\n");

const COMMIT = "0123456789abcdef0123456789abcdef01234567";
const CHECKOUT = "89abcdef0123456789abcdef0123456789abcdef";
const DIGEST = "ab".repeat(32);
const RUN = { id: "4711", attempt: "1", result: "success" };

// A record as JSON.parse gives it: the tests edit records freely.
type Loose = ReturnType<typeof JSON.parse>;

function header(tool: string, toolVersion: string) {
  return {
    tool,
    date: "2031-01-02T03:04:05.000Z",
    commit: `ci-${COMMIT}`,
    env: "ci",
    chrome: "Chrome/158.0.8127.88",
    toolVersion,
    sourceDigest: DIGEST,
    sourceDigestNote: "informational only; it never decides a page state",
    notAudited: [...NOT_AUDITED],
    reportOnly: false,
    ok: true,
    failures: [] as string[],
  };
}

// Six reports as a green run of the job writes them, with the fields the record reads.
// The mobile runs' simulated LCP: one at 2499.6 ms, below the bound though it rounds to 2500, and one at or over it.
const MOBILE_LCP = [1173.8397, 2499.6, 1173.8397, 2642.59, 1173.8397];
// The writer's second-round review (code-3, sweep-03): the fixture is one the runner can write. A cell with a replaced
// run counts the attempts after it (run 2 replaced: 1, 3, 4, 5, 6), and the LCP in the first paint is the count of runs
// whose observed LCP is their observed FCP (on mobile, all but the run over the LCP bound).
const attemptsOf = (page: string, preset: string) => (page === LAB_PAGES[0] && preset === "mobile" ? [1, 3, 4, 5, 6]
  : page === LAB_PAGES[2] && preset === "desktop" ? [1, 2, 4, 5, 6] : [1, 2, 3, 4, 5]);
const OUTSIDE_FIRST_PAINT = 3;

function reports(): Record<string, Record<string, unknown>> {
  const viewports = { desktop: "1366x900", phone: "390x844" };
  const cells = expectedAxeCells().length;
  return {
    "lighthouse-metrics.json": {
      ...header("lighthouse", "13.6.0"),
      mode: "metrics",
      runs: 5,
      presets: [...PRESETS],
      budget: {
        cls: { audit: "cumulative-layout-shift", below: 0.1, unit: "", provisional: false },
        lcp: { audit: "largest-contentful-paint", below: 2500, unit: "ms", provisional: true },
        tbt: { audit: "total-blocking-time", below: 200, unit: "ms", provisional: true },
      },
      // L81-1: the host's benchmark index from the calibration navigations, before any page.
      calibration: { path: "/health", indexes: [1580, 1620, 1600], median: 1600, reference: 1600, multiplier: 4, band: [2, 8],
        host: { cpu: "Test CPU @ 2.00GHz", cores: 4 } },
      pages: LAB_PAGES.flatMap((page) => PRESETS.map((preset) => ({
        page,
        preset,
        metrics: { cls: { median: 0, atOrOver: 0 }, lcp: { median: 1173.8397, atOrOver: preset === "mobile" ? 1 : 0 }, tbt: { median: 56, atOrOver: 0 } },
        lcpInFirstPaint: preset === "mobile" ? 4 : 5,
        categories: { performance: { median: 0.97 }, accessibility: { median: 1 } },
        problems: [],
        // L81-1 and L81-2: each run's host index, applied CPU multiplier and LCP detail; the pre-push review: its attempt
        // and its CLS, LCP and TBT (on mobile one run just below the LCP bound and one over it, the one counted).
        runs: [1590, 1600, 1610, 1620, 1630].map((benchmarkIndex, index) => ({
          attempt: attemptsOf(page, preset)[index], cls: 0, tbt: 56.4,
          benchmarkIndex, cpuSlowdownMultiplier: preset === "mobile" ? 4 : 1, lcp: preset === "mobile" ? MOBILE_LCP[index] : 1173.8397,
          observedLcp: 660.2, lcpElement: "main > h1",
          lcpBreakdown: { ttfb: 41.2, loadDelay: null, loadDuration: null, renderDelay: 618.9 }, serverResponseTime: 38.4,
          fcp: 901.6, observedFcp: preset === "mobile" && index === OUTSIDE_FIRST_PAINT ? 640.4 : 660.2, lanternLcpScripts: index === 1 ? 3 : 0,
        })),
      }))),
      results: LAB_PAGES.flatMap((page) => PRESETS.map((preset) => ({
        page,
        preset,
        replaced: page === LAB_PAGES[0] && preset === "mobile" ? [{ run: 2, problem: "runtime error NO_NAVSTART" }]
          : page === LAB_PAGES[2] && preset === "desktop"
            ? [{ run: 3, problem: "runtime error NO_NAVSTART", values: { cls: null, lcp: null, tbt: null, scores: { performance: null, accessibility: 1 } } }]
            : [],
      }))),
    },
    "lighthouse-flow.json": {
      ...header("lighthouse-flow", "13.6.0"),
      route: "/lessons/[slug]",
      runs: 3,
      presets: [...PRESETS],
      inpBelow: 200,
      steps: expectedFlowSteps().map((step) => ({
        name: step.name,
        preset: step.preset,
        skipped: step.name === "chapter seek" ? "strict serves no chapters (F23)" : null,
        median: step.name === "chapter seek" ? null : 120.4,
        within: true,
      })),
      // L81-1: each run's benchmark index, from its navigation; the timespans run unthrottled.
      timespansThrottled: false,
      benchmark: PRESETS.flatMap((preset) => [1, 2, 3].map((run) => ({ preset, run, benchmarkIndex: 1600 + run }))),
      replaced: [{ preset: "mobile", run: 2, problem: "runtime error NO_NAVSTART", values: { cls: null, lcp: null, tbt: null } }],
    },
    "vitals-check.json": { ...header("vitals-check", "scripted"), route: "/lessons/[slug]", documents: [{}, {}] },
    "layout-check.json": { ...header("layout-check", "scripted"), route: "/lessons/[slug]", theme: "dark", cells: Array.from({ length: 24 }, () => ({})) },
    "axe.json": {
      ...header("axe-core", AXE_VERSION),
      tags: [...AXE_TAGS],
      themes: [...THEMES],
      viewports,
      routes: servedRoutes().map((entry) => ({ template: entry.template, path: entry.path })),
      states: STATES.map((state) => ({ name: state.name, route: state.route, viewport: state.viewport })),
      cells: { expected: cells, audited: cells, failed: [], missing: [] },
      counts: { violations: { critical: 0, serious: 2, moderate: 0, minor: 0 }, incomplete: { critical: 132, serious: 300, moderate: 0, minor: 0 } },
      serious: [
        { cell: "/privacy | dark | phone | page", kind: "violation", rule: "scrollable-region-focusable", impact: "serious", tags: [], nodeCount: 1, selectors: [] },
        { cell: "/privacy | light | phone | page", kind: "violation", rule: "scrollable-region-focusable", impact: "serious", tags: [], nodeCount: 1, selectors: [] },
      ],
      openCritical: [
        { rule: "aria-valid-attr-value", route: "/", state: "page", reason: "open: DI-187", cells: 4, nodes: 4, selectors: ["button.assistant-launcher"] },
        { rule: "aria-valid-attr-value", route: "/about", state: "page", reason: "open: DI-187", cells: 4, nodes: 4, selectors: ["button.assistant-launcher"] },
        { rule: "video-caption", route: "/lessons/[slug]", state: "page", reason: "open: DI-184", cells: 4, nodes: 4, selectors: ["video.lesson-video"] },
      ],
      dispositions: { path: "docs/accessibility/dispositions_v1.json", day: "2031-01-02", live: 39, problems: [], unused: [] },
      contrast: { nodes: 1000, computed: 989, named: 11, failed: 0, pairs: [{ ratio: 4.669016309304205, need: 4.5, nodes: 4 }] },
    },
    "keyboard-walk.json": {
      ...header("keyboard-walk", "scripted"),
      theme: "dark",
      viewports,
      maxStops: 600,
      walks: expectedWalkCells().map((cell) => ({ ...cell, theme: "dark", status: 200, stops: [{}, {}, {}], ended: true, trap: false, restarted: false })),
    },
  };
}

function bytesOf(values: Record<string, Record<string, unknown>>): Record<string, string> {
  return Object.fromEntries(Object.entries(values).map(([name, value]) => [name, `${JSON.stringify(value, null, 2)}\n`]));
}

function greenRecord(): Loose {
  const { record, problems } = buildRecord(bytesOf(reports()), { commit: COMMIT, checkout: CHECKOUT, run: RUN });
  assert.deepEqual(problems, []);
  return record;
}

// What the page reads: the record with its file name and sha256 (as src/lib/accessibility-audits.ts holds it).
function pageRecord(change: (record: Loose) => void = () => undefined): AccessibilityAuditRecord {
  const record = structuredClone(greenRecord());
  change(record);
  const text = serializeRecord(record);
  return { file: recordName(record.date, record.commit), sha256: sha256Hex(text), ...record } as AccessibilityAuditRecord;
}

function render(record: AccessibilityAuditRecord | null, buildSha: string | undefined, now: Date, manual: AccessibilityManualRecord[] = []): string {
  return renderToStaticMarkup(createElement(AccessibilityRecordView, { record, manual, buildSha, now }));
}

function text(markup: string): string {
  return markup
    .replace(/<!-- -->/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/&#x27;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/\s+/g, " ");
}

test("a green run's six reports make a dated record named YYYY-MM-DD_<sha7>_ci.json with no problem", () => {
  const record = greenRecord();
  assert.equal(record.date, "2031-01-02");
  assert.equal(recordName(record.date, record.commit), "2031-01-02_0123456_ci.json");
  assert.deepEqual(checkRecord(record, "2031-01-02_0123456_ci.json"), []);
  assert.equal(record.axe_version, "4.14.0");
  assert.deepEqual(record.themes, ["dark", "light"]);
  assert.equal(record.routes.length, servedRoutes().length);
  assert.equal(record.states.length, STATES.length);
  assert.equal(record.keyboard.walks.length, expectedWalkCells().length);
  assert.deepEqual(record.reports.map((entry: { file: string }) => entry.file), RECORD_REPORTS.map((entry) => entry.file));
  assert.equal(record.reports[4].sha256, sha256Hex(bytesOf(reports())["axe.json"]));
  assert.equal(record.lighthouse.replaced, 2);
  // R81-02: each replaced run is in the record with the category scores it kept (none for a run before R81-02).
  assert.deepEqual(record.lighthouse.replaced_runs, [
    { page: LAB_PAGES[0], preset: "mobile", run: 2, problem: "runtime error NO_NAVSTART", scores: null },
    { page: LAB_PAGES[2], preset: "desktop", run: 3, problem: "runtime error NO_NAVSTART", scores: { performance: null, accessibility: 1 } },
  ]);
  assert.deepEqual(record.axe.contrast.lowest, { ratio: 4.67, need: 4.5 });
  assert.equal(record.source_digest, DIGEST);
  // The day is the earliest report's, in UTC.
  const late = reports();
  late["keyboard-walk.json"].date = "2031-01-01T23:59:59.000Z";
  assert.equal(buildRecord(bytesOf(late), { commit: COMMIT, checkout: CHECKOUT, run: RUN }).record.date, "2031-01-01");
});

test("a malformed, undated or partial record fails", () => {
  const name = "2031-01-02_0123456_ci.json";
  const broken = (change: (record: Loose) => void) => {
    const record = structuredClone(greenRecord());
    change(record);
    return checkRecord(record, name).join("\n");
  };
  assert.deepEqual(checkRecord(null, name), ["the record is not an object"]);
  assert.deepEqual(checkRecord([], name), ["the record is not an object"]);
  assert.match(broken((record) => { record.schema = "qcai.accessibility.ci_record.v0"; }), /schema/);
  assert.match(broken((record) => { record.date = null; }), /is not an ISO day/);
  assert.match(broken((record) => { record.date = "2031-02-30"; }), /is not an ISO day/);
  assert.match(broken((record) => { record.date = "2031-01-03"; }), /file name .* is not 2031-01-03_0123456_ci\.json/);
  assert.match(broken((record) => { record.commit = "0123456"; }), /40 hex/);
  assert.match(broken((record) => { record.run.job_result = "failure"; }), /result of success/);
  assert.match(broken((record) => { record.ok = false; }), /green CI run/);
  assert.match(broken((record) => { record.chrome = null; }), /Chrome version/);
  assert.match(broken((record) => { record.axe_version = "4.13.0"; }), /axe-core "4\.13\.0" is not 4\.14\.0/);
  assert.match(broken((record) => { record.themes = ["dark"]; }), /themes \["dark"\] are not dark and light/);
  assert.match(broken((record) => { record.routes = record.routes.slice(1); }), /every served route/);
  assert.match(broken((record) => { record.states = record.states.slice(1); }), /every state/);
  assert.match(broken((record) => { record.not_audited = record.not_audited.slice(1); }), /not_audited lacks/);
  assert.match(broken((record) => { record.reports = record.reports.slice(1); }), /six reports/);
  assert.match(broken((record) => { record.axe.cells.audited -= 1; }), /axe must audit all/);
  assert.match(broken((record) => { record.axe.incomplete.minor = -1; }), /axe incomplete must count each impact/);
  assert.match(broken((record) => { record.axe.violations.critical = 1; }), /no critical axe violation/);
  assert.match(broken((record) => { record.axe.contrast.named -= 1; }), /every contrast node/);
  assert.match(broken((record) => { record.keyboard.walks = record.keyboard.walks.filter((walk: { viewport: string }) => walk.viewport !== "phone"); }), /keyboard walk must cover every route and state on desktop and phone/);
  assert.match(broken((record) => { record.lighthouse.pages = record.lighthouse.pages.slice(1); }), /every lab page on both presets \(missing 1\)/);
  assert.match(broken((record) => { record.flow.steps = record.flow.steps.slice(1); }), /every step/);
  assert.match(broken((record) => { delete record.layout; }), /layout and vitals/);
  assert.match(broken((record) => { record.source_digest = null; }), /source digest/);
  assert.match(checkRecord(greenRecord(), "2031-01-02_0123456.json").join("\n"), /file name/);
});

test("the builder records each problem of a red or partial run", () => {
  const problems = (change: (values: Record<string, Record<string, unknown>>) => void, run = RUN) => {
    const values = reports();
    change(values);
    return buildRecord(bytesOf(values), { commit: COMMIT, checkout: CHECKOUT, run }).problems.join("\n");
  };
  assert.match(problems((values) => { delete values["keyboard-walk.json"]; }), /keyboard-walk\.json: missing \(the a11y part wrote no report\)/);
  assert.match(problems((values) => { values["axe.json"].ok = false; values["axe.json"].failures = ["x"]; }), /axe\.json: 1 failure\(s\)/);
  assert.match(problems((values) => { values["axe.json"].reportOnly = true; }), /axe\.json: written report-only/);
  assert.match(problems((values) => { values["layout-check.json"].commit = `ci-${CHECKOUT}`; }), /layout-check\.json: commit/);
  assert.match(problems((values) => { values["vitals-check.json"].env = "local"; }), /vitals-check\.json: env "local" is not ci/);
  assert.match(problems((values) => { values["lighthouse-flow.json"].tool = "lighthouse"; }), /lighthouse-flow\.json: tool/);
  assert.match(problems((values) => { values["axe.json"].chrome = "Chrome/159.0.1.2"; }), /2 browsers/);
  assert.match(problems((values) => { values["axe.json"].sourceDigest = "cd".repeat(32); }), /2 source digests/);
  assert.match(problems(() => undefined, { ...RUN, result: "failure" }), /result is "failure", not success/);
  const red = buildRecord(bytesOf(reports()), { commit: COMMIT, checkout: CHECKOUT, run: { ...RUN, result: "failure" } }).record;
  assert.equal(red.ok, false);
  assert.match(checkRecord(red, recordName(red.date, red.commit)).join("\n"), /result of success/);
});

test("the record keeps the lab host's benchmark indexes and each run's index, multiplier and LCP detail, and a lab report without its calibration fails (L81-1, L81-2)", () => {
  const record = greenRecord();
  assert.deepEqual(record.lighthouse.calibration, {
    path: "/health", benchmark_indexes: [1580, 1620, 1600], benchmark_index: 1600, reference: 1600, cpu_slowdown_multiplier: 4,
    band: [2, 8], host_cpu: "Test CPU @ 2.00GHz", host_cores: 4,
  });
  const mobile = record.lighthouse.pages.find((page: { preset: string }) => page.preset === "mobile");
  assert.deepEqual(mobile.runs, [1590, 1600, 1610, 1620, 1630].map((benchmarkIndex, index) => ({
    run: [1, 3, 4, 5, 6][index], cls: 0, lcp_ms: MOBILE_LCP[index], tbt_ms: 56.4,
    benchmark_index: benchmarkIndex, cpu_slowdown_multiplier: 4, observed_lcp_ms: 660, lcp_element: "main > h1",
    lcp_breakdown_ms: { ttfb: 41, load_delay: null, load_duration: null, render_delay: 619 }, server_response_ms: 38,
    fcp_ms: 902, observed_fcp_ms: index === OUTSIDE_FIRST_PAINT ? 640 : 660, lantern_lcp_scripts: index === 1 ? 3 : 0,
  })));
  // The writer's second-round review (code-3): each counted run keeps its attempt, so no attempt is both counted and
  // replaced in a cell, and the record never numbers its runs by position.
  type RecordRun = { run: number; observed_lcp_ms: number | null; observed_fcp_ms: number | null };
  type RecordCell = { page: string; preset: string; runs: RecordRun[]; lcp_in_first_paint: number };
  for (const cell of record.lighthouse.pages as RecordCell[]) {
    const replaced = record.lighthouse.replaced_runs
      .filter((entry: { page: string; preset: string }) => entry.page === cell.page && entry.preset === cell.preset)
      .map((entry: { run: number }) => entry.run);
    assert.deepEqual(cell.runs.map((run) => run.run), attemptsOf(cell.page, cell.preset), `${cell.page} (${cell.preset})`);
    assert.equal(cell.runs.some((run) => replaced.includes(run.run)), false, `${cell.page} (${cell.preset})`);
    // The writer's second-round review (sweep-03): the LCP in the first paint is the record's own runs' count.
    assert.equal(cell.runs.filter((run) => run.observed_lcp_ms !== null && run.observed_lcp_ms === run.observed_fcp_ms).length,
      cell.lcp_in_first_paint, `${cell.page} (${cell.preset})`);
  }
  assert.equal(record.lighthouse.runs, 5);
  assert.equal(record.lighthouse.pages.find((page: { preset: string }) => page.preset === "desktop").runs[0].cpu_slowdown_multiplier, 1);
  // Codex's assessment (PR #81): per route and preset, the runs at or over each bound and the LCP in the first paint.
  assert.deepEqual(mobile.runs_at_or_over, { cls: 0, lcp: 1, tbt: 0 });
  // The writer's pre-push review (assess-1, assess-4): the record's own run values give its counts; 2499.6 ms is kept as
  // measured, below the bound, not rounded to 2500.
  const atOrOver = (runs: { cls: number; lcp_ms: number; tbt_ms: number }[], bound: Record<string, number>) => ({
    cls: runs.filter((run) => run.cls >= bound.cls).length,
    lcp: runs.filter((run) => run.lcp_ms >= bound.lcp).length,
    tbt: runs.filter((run) => run.tbt_ms >= bound.tbt).length,
  });
  const bounds = { cls: record.lighthouse.bounds.cls.below, lcp: record.lighthouse.bounds.lcp.below, tbt: record.lighthouse.bounds.tbt.below };
  assert.deepEqual(atOrOver(mobile.runs, bounds), mobile.runs_at_or_over);
  assert.equal(mobile.runs[1].lcp_ms, 2499.6);
  assert.equal(mobile.lcp_in_first_paint, 4);
  const desktop = record.lighthouse.pages.find((page: { preset: string }) => page.preset === "desktop");
  assert.deepEqual(desktop.runs_at_or_over, { cls: 0, lcp: 0, tbt: 0 });
  assert.equal(desktop.lcp_in_first_paint, 5);
  assert.equal(record.flow.timespans_throttled, false);
  assert.deepEqual(record.flow.benchmark_indexes, PRESETS.flatMap((preset) => [1, 2, 3].map((run) => ({ preset, run, benchmark_index: 1600 + run }))));
  // FE-10: the flow's replaced run is in the record too; reports from before it have none.
  assert.deepEqual(record.flow.replaced_runs, [{ preset: "mobile", run: 2, problem: "runtime error NO_NAVSTART" }]);
  const before = reports();
  delete before["lighthouse-flow.json"].replaced;
  assert.deepEqual(buildRecord(bytesOf(before), { commit: COMMIT, checkout: CHECKOUT, run: RUN }).record.flow?.replaced_runs, []);
  const problems = (change: (values: Record<string, Record<string, unknown>>) => void) => {
    const values = reports();
    change(values);
    const built = buildRecord(bytesOf(values), { commit: COMMIT, checkout: CHECKOUT, run: RUN });
    return { problems: built.problems.join("\n"), ok: built.record.ok };
  };
  const lab = (values: Record<string, Record<string, unknown>>) => values["lighthouse-metrics.json"] as Loose;
  for (const [label, change] of [
    ["no calibration", (values) => { delete lab(values).calibration; }],
    ["two indexes", (values) => { lab(values).calibration.indexes = [1580, 1620]; }],
    ["a zero index", (values) => { lab(values).calibration.indexes = [1580, 0, 1600]; }],
    ["no median", (values) => { lab(values).calibration.median = null; }],
    ["no CPU multiplier", (values) => { lab(values).calibration.multiplier = null; }],
    ["no reference", (values) => { delete lab(values).calibration.reference; }],
  ] as [string, (values: Record<string, Record<string, unknown>>) => void][]) {
    const built = problems(change);
    assert.match(built.problems, /lighthouse-metrics\.json: no host calibration \(3 benchmark indexes, their median, the reference and the CPU multiplier\)/, label);
    assert.equal(built.ok, false, label);
  }
});

test("the record keeps each open critical item's selectors and node count (L81-3)", () => {
  const record = greenRecord();
  assert.deepEqual(record.axe.open_critical[0], {
    rule: "aria-valid-attr-value", route: "/", state: "page", reason: "open: DI-187", cells: 4, nodes: 4, selectors: ["button.assistant-launcher"],
  });
  assert.deepEqual(record.axe.open_critical[2].selectors, ["video.lesson-video"]);
});

test("the CLI writes the dated file below --out, prints its sha256 and exits 1 on a red run", () => {
  const root = mkdtempSync(join(tmpdir(), "qcai-record-"));
  try {
    for (const [name, value] of Object.entries(bytesOf(reports()))) {
      const part = RECORD_REPORTS.find((entry) => entry.file === name)?.part;
      mkdirSync(join(root, "in", String(part)), { recursive: true });
      writeFileSync(join(root, "in", String(part), name), value);
    }
    const cli = resolve(HERE, "../scripts/build-ci-record.mjs");
    const run = (result: string, out: string) => spawnSync(process.execPath, [cli, "--reports", join(root, "in"), "--commit", COMMIT, "--checkout", CHECKOUT,
      "--run-id", RUN.id, "--run-attempt", RUN.attempt, "--result", result, "--out", join(root, out)], { encoding: "utf8" });
    const green = run("success", "green");
    assert.equal(green.status, 0, green.stderr);
    const written = readFileSync(join(root, "green", "2031-01-02_0123456_ci.json"), "utf8");
    assert.equal(green.stdout, `${sha256Hex(written)}  2031-01-02_0123456_ci.json\n`);
    assert.equal(written, serializeRecord(greenRecord()));
    assert.ok(!written.includes("\r"));
    const red = run("failure", "red");
    assert.equal(red.status, 1);
    assert.match(red.stderr, /never committed/);
    assert.equal(JSON.parse(readFileSync(join(root, "red", "2031-01-02_0123456_ci.json"), "utf8")).ok, false);
    // A report in both parts' directories is refused before anything is written.
    writeFileSync(join(root, "in", "lab", "axe.json"), bytesOf(reports())["axe.json"]);
    const twice = run("success", "twice");
    assert.equal(twice.status, 2);
    assert.match(twice.stderr, /axe\.json occurs twice/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a committed record is a green run's, byte for byte what its sibling's sha256 says; an edit of one count is caught", () => {
  for (const entry of committedRecords(REPO_ROOT)) {
    assert.deepEqual(entry.problems, [], entry.name);
  }
  // The same check on a planted record: clean, then with one count edited in the record alone.
  const root = mkdtempSync(join(tmpdir(), "qcai-audits-"));
  try {
    const directory = join(root, RECORD_DIR);
    mkdirSync(directory, { recursive: true });
    const record = greenRecord();
    const name = recordName(record.date, record.commit);
    const bytes = serializeRecord(record);
    const source = { schema: SOURCE_SCHEMA, artifact: RECORD_ARTIFACT, run_id: RUN.id, run_attempt: 1, sha256: sha256Hex(bytes), source_digest: DIGEST };
    writeFileSync(join(directory, name), bytes);
    writeFileSync(join(directory, `${name}${SOURCE_SUFFIX}`), `${JSON.stringify(source, null, 2)}\n`);
    assert.deepEqual(committedRecords(root).map((entry) => entry.problems), [[]]);
    assert.match(summarySource(root), /"file": "2031-01-02_0123456_ci\.json",\n {2}"sha256": "[0-9a-f]{64}",\n {2}"schema"/);
    // Of two records the newest is the summary's: the later date, then the later run.
    const later = { ...record, date: "2031-01-03", run: { ...record.run, id: "4700" } };
    const laterName = recordName(later.date, later.commit);
    const laterBytes = serializeRecord(later);
    writeFileSync(join(directory, laterName), laterBytes);
    writeFileSync(join(directory, `${laterName}${SOURCE_SUFFIX}`), `${JSON.stringify({ ...source, run_id: "4700", sha256: sha256Hex(laterBytes) }, null, 2)}\n`);
    assert.deepEqual(committedRecords(root).map((entry) => entry.problems), [[], []]);
    assert.match(summarySource(root), /"file": "2031-01-03_0123456_ci\.json"/);
    rmSync(join(directory, laterName));
    assert.match(committedRecords(root).map((entry) => entry.problems.join("\n")).join("\n"), /is a sibling without its record/);
    rmSync(join(directory, `${laterName}${SOURCE_SUFFIX}`));
    writeFileSync(join(directory, name), bytes.replace('"serious": 300', '"serious": 299'));
    assert.match(committedRecords(root)[0].problems.join("\n"), /edited after the run/);
    // A committed record with a problem stops the summary.
    assert.throws(() => summarySource(root), /The committed records have problems:\n- 2031-01-02_0123456_ci\.json: the record's sha256 is not the sibling's/);
    assert.match(checkSource({ ...source, run_id: "4712" }, bytes, record).join("\n"), /another run/);
    assert.match(checkSource({ ...source, artifact: "browser-audit-a11y" }, bytes, record).join("\n"), /artifact/);
    assert.match(checkSource({ ...source, source_digest: "cd".repeat(32) }, bytes, record).join("\n"), /source digest/);
    rmSync(join(directory, `${name}${SOURCE_SUFFIX}`));
    assert.match(committedRecords(root)[0].problems.join("\n"), /no .*\.source\.json beside it/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
  // Records and the generated file stay LF in every checkout, so the sha256 is over the artifact's own bytes.
  const attributes = read(".gitattributes");
  assert.match(attributes, /^docs\/accessibility\/audits\/\*\.json text eol=lf$/m);
  assert.match(attributes, /^apps\/frontend\/src\/lib\/accessibility-audits\.ts text eol=lf$/m);
});

test("src/lib/accessibility-audits.ts is what the summary script writes from the newest committed record", () => {
  assert.equal(read(SUMMARY_PATH), summarySource(REPO_ROOT));
  const check = spawnSync(process.execPath, [resolve(HERE, "../scripts/build-accessibility-summary.mjs"), "--check"], { encoding: "utf8" });
  assert.equal(check.status, 0, check.stderr);
  const newest = committedRecords(REPO_ROOT).at(-1);
  if (newest) {
    assert.equal(ACCESSIBILITY_AUDIT_RECORD?.file, newest.name);
  } else {
    assert.equal(ACCESSIBILITY_AUDIT_RECORD, null);
  }
});

test("the page says this build only when the build's id is the audited commit", () => {
  assert.deepEqual(describeRecordBuild(COMMIT, COMMIT), { thisBuild: true, text: `Recorded for this build (commit ${COMMIT}).` });
  for (const build of [`ci-${COMMIT}`, CHECKOUT, COMMIT.toUpperCase(), COMMIT.slice(0, 7), "unknown"]) {
    assert.deepEqual(describeRecordBuild(COMMIT, build), { thisBuild: false, text: `Recorded for commit ${COMMIT}; this build is ${build}.` }, build);
  }
  for (const build of [undefined, "", "  "]) {
    assert.deepEqual(describeRecordBuild(COMMIT, build), { thisBuild: false, text: `Recorded for commit ${COMMIT}; this build is unknown.` });
  }
  const now = new Date("2031-01-05T12:00:00Z");
  assert.match(text(render(pageRecord(), COMMIT, now)), new RegExp(`Recorded for this build \\(commit ${COMMIT}\\)\\.`));
  const other = text(render(pageRecord(), `ci-${COMMIT}`, now));
  assert.match(other, new RegExp(`Recorded for commit ${COMMIT}; this build is ci-${COMMIT}\\.`));
  assert.doesNotMatch(other, /this build \(/);
});

test("a record older than 90 days is labelled so, from the time of the request", () => {
  assert.equal(RECORD_MAX_AGE_DAYS, 90);
  const day90 = new Date("2031-04-02T23:59:59Z");
  const day91 = new Date("2031-04-03T00:00:00Z");
  assert.equal(recordAgeDays("2031-01-02", day90), 90);
  assert.equal(recordAgeDays("2031-01-02", day91), 91);
  assert.equal(recordIsOld("2031-01-02", day90), false);
  assert.equal(recordIsOld("2031-01-02", day91), true);
  assert.doesNotMatch(text(render(pageRecord(), undefined, day90)), /Older than 90 days/);
  const old = text(render(pageRecord(), undefined, day91));
  assert.match(old, /Older than 90 days: the CI run's artifact is gone, so this record can no longer be checked against it\./);
  assert.match(old, /\(91 days ago\)/);
});

test("the page renders the record it is given, never its own dates, commits or counts", () => {
  const now = new Date("2031-01-05T12:00:00Z");
  const first = text(render(pageRecord(), undefined, now));
  for (const expected of [
    "Automated browser checks of 2031-01-02 (3 days ago)",
    `Audited commit: ${COMMIT}`,
    "CI run 4711, attempt 1: the frontend-browser job, whose result was success",
    "Browser: Chrome/158.0.8127.88 (the runner's own, not pinned); axe-core 4.14.0; Lighthouse 13.6.0",
    "Themes: dark and light. Viewports: desktop 1366x900, phone 390x844.",
    `${servedRoutes().length} routes:`,
    `${STATES.length} states:`,
    `${expectedAxeCells().length} of ${expectedAxeCells().length} route, state, theme and viewport cells audited.`,
    "critical: 0 violations, 132 items axe could not decide",
    "serious: 2 violations, 300 items axe could not decide",
    "39 dispositions were live in this run.",
    "aria-valid-attr-value: open: DI-187, on 2 route and state pairs (8 cells)",
    "video-caption: open: DI-184, on 1 route and state pairs (4 cells)",
    "scrollable-region-focusable: /privacy | dark | phone | page; /privacy | light | phone | page",
    "1000 text nodes axe could not decide: 989 computed from the page's own colours, 11 covered by a named pair, 0 below the ratio they need. The lowest computed ratio was 4.67:1 against 4.5:1.",
    `${LAB_PAGES[0]} (mobile): accessibility score 1.00, CLS 0, LCP 1174 ms, TBT 56 ms`,
    "chapter seek (mobile) not run: strict serves no chapters (F23)",
    "theme toggle (desktop) INP 120 ms",
    `${expectedWalkCells().length} walks pressing Tab`,
  ]) {
    assert.ok(first.includes(expected), expected);
  }
  // Another record: every value on the page follows it.
  const changed = pageRecord((record) => {
    record.date = "2032-05-06";
    record.commit = CHECKOUT;
    record.run.id = "9999";
    record.axe.incomplete.serious = 17;
    record.axe.dispositions.live = 3;
  });
  const second = text(render(changed, undefined, new Date("2032-05-08T00:00:00Z")));
  assert.ok(second.includes("Automated browser checks of 2032-05-06 (2 days ago)"));
  assert.ok(second.includes(`Audited commit: ${CHECKOUT}`) && !second.includes(COMMIT));
  assert.ok(second.includes("CI run 9999") && second.includes("serious: 2 violations, 17 items") && second.includes("3 dispositions were live"));
  assert.ok(!second.includes("2031-01-02") && !second.includes("4711"));
  // The page passes the generated record, the build's id and the request time; neither it nor the view holds a date or
  // a commit of its own.
  const page = read("apps/frontend/src/app/accessibility/page.tsx");
  const view = read("apps/frontend/src/components/accessibility-record.tsx");
  assert.match(page, /const BUILD_SHA = process\.env\.NEXT_PUBLIC_BUILD_SHA;/);
  assert.match(page, /<AccessibilityRecordView\n\s+record=\{ACCESSIBILITY_AUDIT_RECORD\}\n\s+manual=\{ACCESSIBILITY_MANUAL_RECORDS\}\n\s+buildSha=\{BUILD_SHA\}\n\s+now=\{new Date\(\)\}\n\s+\/>/);
  for (const source of [page, view]) {
    assert.doesNotMatch(source, /\b\d{4}-\d{2}-\d{2}\b/);
    assert.doesNotMatch(source, /\b[0-9a-f]{7,40}\b/);
  }
  // The undated "Validated" and "Live" claims are gone; the fix log stays as history.
  const governance = read("apps/frontend/src/lib/operations-governance.ts");
  assert.doesNotMatch(governance, /ACCESSIBILITY_VALIDATION_LOG|status: "Validated"/);
  assert.doesNotMatch(page, /Live fix|live public deployment|ACCESSIBILITY_VALIDATION_LOG/);
  assert.match(page, /<span className="eyebrow">Earlier fix<\/span>/);
  assert.match(page, /They are history, not a check of the build you are using\./);
});

test("the page says CI runs the checks only because ci.yml runs them and keeps the dated record", () => {
  const page = read("apps/frontend/src/app/accessibility/page.tsx");
  assert.match(page, /CI runs automated browser checks on each commit: axe-core rules, Lighthouse, a scripted keyboard walk and a\s+layout check\./);
  const ci = read(".github/workflows/ci.yml");
  assert.match(ci, /^on:\n {2}push:\n {2}pull_request:\n/m);
  const job = (name: string) => {
    const start = ci.indexOf(`\n  ${name}:\n`);
    assert.notEqual(start, -1, name);
    const rest = ci.slice(start + 1);
    const next = rest.slice(1).search(/\n {2}[a-z][a-z0-9-]*:\n/);
    return next === -1 ? rest : rest.slice(0, next + 1);
  };
  const browser = job("frontend-browser");
  for (const script of ["test:axe", "test:lighthouse", "test:keyboard", "test:layout", "test:flow"]) {
    assert.match(browser, new RegExp(`run: npm run ${script} -- `), script);
  }
  const record = job("frontend-browser-record");
  assert.match(record, /\n {4}needs: frontend-browser\n {4}if: \$\{\{ !cancelled\(\) \}\}\n/);
  assert.match(record, /name: browser-audit-lab\n {10}path: \$\{\{ runner\.temp \}\}\/browser-audit\/lab\n/);
  assert.match(record, /name: browser-audit-a11y\n {10}path: \$\{\{ runner\.temp \}\}\/browser-audit\/a11y\n/);
  assert.match(record, /run: node scripts\/build-ci-record\.mjs --reports "\$RUNNER_TEMP\/browser-audit" /);
  assert.match(record, /run: sha256sum "\$RUNNER_TEMP"\/browser-audit-record\/\*_ci\.json \|\| true\n/);
  assert.match(record, new RegExp(`name: ${RECORD_ARTIFACT}\\n {10}path: \\$\\{\\{ runner\\.temp \\}\\}/browser-audit-record\\n {10}if-no-files-found: warn\\n {10}retention-days: 90\\n`));
});

test("the page lists what is not done and never says conformant, compliant or passed", () => {
  const now = new Date("2031-01-05T12:00:00Z");
  const page = read("apps/frontend/src/app/accessibility/page.tsx");
  const renders = [render(pageRecord(), undefined, now), render(pageRecord(), COMMIT, new Date("2031-06-01T00:00:00Z")), render(null, undefined, now)];
  for (const markup of renders) {
    const shown = text(markup);
    assert.doesNotMatch(shown, /\b(conformant|conformance|conforms|compliant|compliance|passed|validated)\b/i);
    assert.ok(shown.includes("What is not done"));
    for (const item of ACCESSIBILITY_NOT_DONE) {
      assert.ok(shown.includes(item), item);
    }
  }
  for (const item of NOT_AUDITED) {
    assert.ok(text(renders[0]).includes(item), item);
  }
  assert.match(text(renders[2]), /No CI record is committed for this version\./);
  assert.doesNotMatch(page.replace(/<h1>[^<]*<\/h1>/, ""), /\b(conformant|conformance|conforms|compliant|compliance|passed|validated)\b/i);
  for (const item of ["Screen readers", "A person's keyboard pass", "Captions", "Staging and production", "Firefox and Safari"]) {
    assert.ok(ACCESSIBILITY_NOT_DONE.some((entry) => entry.startsWith(item)), item);
  }
  // The NVDA and VoiceOver follow-up sentence stays.
  assert.match(read("apps/frontend/src/lib/operations-governance.ts"), /full NVDA\/VoiceOver assistive-technology lab pass remains an explicit operational follow-up/);
});

// Lead finding L81-6 (fence 3): the docs guard reads what 11-C wrote in Markdown and ci.yml, not its edits to shared source
// files, where the user-facing text is. Its claim rule, ported from test_phase11_web_quality_docs.py: a claim verb after a
// Phase 11 AC id, before the sentence or cell ends and before the next AC id, unless a negation governs it, it sits in an
// infinitive, after a modal or in an until-clause, or the AC id follows "neither" or "nor".
const AC_ID = /\bAC-11-[1-8]\b/g;
const CLAIM_VERB = /\b(?:passed|met|satisfied|achieved|fulfilled|done|complete|completed|closed|holds|passes)\b/gi;
const SPAN_END = /[.\n|]/;
const VERB_GROUP = String.raw`(?:\s+(?:yet|been|be|fully|ever|always))*\s*$`;
const NOT_A_CLAIM = [
  new RegExp(String.raw`(?:\b(?:not|never|no longer)\b|n't)` + VERB_GROUP, "i"),
  new RegExp(String.raw`\bcannot` + VERB_GROUP, "i"),
  /\bto\s+be\s*$/i,
  /\b(?:will|must|shall|would|should|could|may|might|can)\s+(?:not\s+)?(?:yet\s+)?(?:be|have\s+been)\s*$/i,
  /\buntil\b[^,;:]*$/i,
];
const NEITHER_NOR = /\b(?:neither|nor)\s+$/i;
const CONFORMANCE_WORDS = /\b(?:conformant|compliant|WCAG[- ]conformance)\b/i;

// The first claim that a Phase 11 AC is done, read over whitespace-folded text, or null.
function acClaim(shown: string): string | null {
  const folded = shown.split(/\s+/).filter(Boolean).join(" ");
  const ids = [...folded.matchAll(AC_ID)];
  for (const [index, found] of ids.entries()) {
    const start = found.index ?? 0;
    const after = start + found[0].length;
    if (NEITHER_NOR.test(folded.slice(0, start))) {
      continue;
    }
    const end = SPAN_END.exec(folded.slice(after));
    const stop = Math.min(end ? after + end.index : folded.length, ids[index + 1]?.index ?? folded.length);
    const span = folded.slice(after, stop);
    for (const verb of span.matchAll(CLAIM_VERB)) {
      if (!NOT_A_CLAIM.some((rule) => rule.test(span.slice(0, verb.index)))) {
        return folded.slice(start, after + (verb.index ?? 0) + verb[0].length);
      }
    }
  }
  return null;
}

// What a reader sees of rendered markup, each paragraph, item, cell and heading closed by "|", so that a claim never
// spans two of them (the docs guard ends a span at a table cell's "|").
function shownBlocks(markup: string): string {
  return text(markup.replace(/<\/(?:p|li|td|th|h[1-6]|dt|dd|caption|summary|figcaption)>/g, " | "));
}

// A source file without its comments: what its JSX and its strings can show, in every branch the render did not take.
function withoutComments(source: string): string {
  return source.replace(/\{\/\*[\s\S]*?\*\/\}|\/\*[\s\S]*?\*\//g, " ").replace(/^\s*\/\/.*$/gm, " ");
}

// Every string a module exports, however deep in its arrays and objects.
function exportedStrings(value: unknown): string[] {
  if (typeof value === "string") {
    return [value];
  }
  if (Array.isArray(value)) {
    return value.flatMap(exportedStrings);
  }
  return value !== null && typeof value === "object" ? Object.values(value).flatMap(exportedStrings) : [];
}

test("what /status and /accessibility show, and every governance and privacy string, never says a Phase 11 AC is done nor uses the conformance words (L81-6)", async () => {
  // The ported rule reads the docs guard's cases as the guard does. The claim forms are built at run time: the docs guard
  // reads this new 11-C file whole, and keeps its own forms as data the same way.
  const ac = (n: number) => `AC-11-${n}`;
  for (const claim of [`${ac(1)} is met`, `${ac(3)} passed on every page`, `The lab gate is green, so ${ac(1)} is met and every page is WCAG-conformant.`]) {
    assert.notEqual(acClaim(claim), null, claim);
  }
  for (const statement of [
    "AC-11-1 is not met",
    "AC-11-2 has not yet been met",
    "AC-11-1 cannot be met by a lab run",
    "AC-11-1 is to be met in the field",
    "AC-11-1 will be met only by field data",
    "AC-11-5 stays open until a person's keyboard pass is complete",
    "neither AC-11-1 nor AC-11-2 is met",
    "a scripted check is never AC-11-1 evidence. The run passed.",
  ]) {
    assert.equal(acClaim(statement), null, statement);
  }
  assert.match("every page is WCAG-conformant", CONFORMANCE_WORDS);

  const saved = globalThis.fetch;
  globalThis.fetch = (async () => {
    throw new Error("no network in tests");
  }) as typeof fetch;
  let status = "";
  try {
    status = shownBlocks(renderToStaticMarkup(await StatusPage()));
  } finally {
    globalThis.fetch = saved;
  }
  // The render reaches the lab paragraph, whose last sentence is the one the review planted a claim in.
  assert.ok(status.includes("and the accessibility score against the table."));
  const shown: Array<[string, string]> = [
    ["/status as rendered", status],
    ["/accessibility as rendered", shownBlocks(renderToStaticMarkup(createElement(AccessibilityPage)))],
    ...["apps/frontend/src/app/status/page.tsx", "apps/frontend/src/app/accessibility/page.tsx", "apps/frontend/src/components/accessibility-record.tsx"]
      .map((path): [string, string] => [path, withoutComments(read(path))]),
    ...exportedStrings(OPERATIONS_GOVERNANCE).map((value): [string, string] => ["operations-governance", value]),
    ...exportedStrings(PRIVACY_DISCLOSURES).map((value): [string, string] => ["privacy-disclosures", value]),
    ...exportedStrings([ACCESSIBILITY_AUDIT_RECORD, ACCESSIBILITY_MANUAL_RECORDS, ACCESSIBILITY_NOT_DONE])
      .map((value): [string, string] => ["accessibility record", value]),
  ];
  for (const [where, value] of shown) {
    const claim = acClaim(value);
    assert.equal(claim, null, `${where}: ${claim}`);
    assert.doesNotMatch(value, CONFORMANCE_WORDS, where);
  }
});

// Plan C12 (design E10; DI-185): the template's fields and checks, filled as a person would.
function filledRecord(template: string, change: (text: string) => string = (text) => text): string {
  const filled = template
    .replace(/^- Tester role:$/m, "- Tester role: keyboard-only tester")
    .replace(/^- Device:$/m, "- Device: laptop, 14-inch screen")
    .replace(/^- Browser:$/m, "- Browser: Chrome 158")
    .replace(/^- Date:$/m, "- Date: 2031-01-02")
    .replace(/^- Commit:$/m, `- Commit: ${COMMIT}`)
    .replace(/^\| ([^|]+?) \| \| \| \|$/gm, (_line, check: string) => (check === "Quiz"
      ? `| ${check} | fails | serious | The answer feedback is not announced. |`
      : `| ${check} | works | - | Reached and used with the keyboard. |`));
  return change(filled);
}

test("a human keyboard record counts only with its date, commit, role and every row; the template never counts", () => {
  const template = read(MANUAL_TEMPLATE);
  // The template lists exactly the fields and the checks the rule reads, every one empty.
  assert.deepEqual([...template.matchAll(/^- ([A-Za-z ]+):$/gm)].map((match) => match[1]), [...MANUAL_FIELDS]);
  assert.deepEqual([...template.matchAll(/^\| ([^|]+?) \| \| \| \|$/gm)].map((match) => match[1]), [...MANUAL_CHECKS]);
  assert.ok(MANUAL_CHECKS.includes("NVDA") && MANUAL_CHECKS.includes("VoiceOver") && MANUAL_CHECKS.includes("TalkBack"));
  const path = "docs/accessibility/manual/2031-01-02_0123456.md";
  const filled = filledRecord(template);
  assert.deepEqual(checkManualRecord(path, filled), []);
  assert.deepEqual(summarizeManualRecord(path, filled), {
    file: "2031-01-02_0123456.md",
    date: "2031-01-02",
    commit: COMMIT,
    tester_role: "keyboard-only tester",
    device: "laptop, 14-inch screen",
    browser: "Chrome 158",
    checks: MANUAL_CHECKS.length,
    failing: { critical: 0, serious: 1, moderate: 0, minor: 0 },
  });
  // The template is never a record: not as it is, and not filled in at its own path.
  assert.deepEqual(checkManualRecord(MANUAL_TEMPLATE, template), ["the template is never a record"]);
  assert.deepEqual(checkManualRecord(MANUAL_TEMPLATE, filled), ["the template is never a record"]);
  assert.ok(checkManualRecord(path, template).length >= MANUAL_FIELDS.length + MANUAL_CHECKS.length);
  const refused = (change: (text: string) => string, at = path) => checkManualRecord(at, filledRecord(template, change)).join("\n");
  for (const field of MANUAL_FIELDS) {
    assert.match(refused((text) => text.replace(new RegExp(`^- ${field}: .*$`, "m"), `- ${field}:`)), new RegExp(`field ${field} is empty or missing`));
  }
  assert.match(refused((text) => text.replace(/^- Date: .*$/m, "- Date: 2031-02-30")), /is not a YYYY-MM-DD day/);
  assert.match(refused((text) => text.replace(/^- Commit: .*$/m, "- Commit: 0123456")), /40-character commit id/);
  assert.match(refused((text) => text, "docs/accessibility/manual/2031-01-03_0123456.md"), /the file name is not 2031-01-02_0123456\.md/);
  assert.match(refused((text) => text, "docs/accessibility/manual/record.md"), /is not docs\/accessibility\/manual\/YYYY-MM-DD_<sha7>\.md/);
  assert.match(refused((text) => text.replace(/^\| Builder \|.*\n/m, "")), /row Builder is missing/);
  assert.match(refused((text) => text.replace(/^\| Builder \| works \|/m, "| Builder | |")), /row Builder: the result is not works or fails/);
  assert.match(refused((text) => text.replace(/^\| Builder \| works \|/m, "| Builder | ok |")), /row Builder: the result is not works or fails/);
  assert.match(refused((text) => text.replace("| fails | serious |", "| fails | - |")), /row Quiz: a failing row names its severity/);
  assert.match(refused((text) => text.replace(/^\| Builder \| works \| - \|/m, "| Builder | works | minor |")), /row Builder: a working row has - as its severity/);
  assert.match(refused((text) => text.replace(/^\| Builder \| works \| - \| [^|]+\|/m, "| Builder | works | - | |")), /row Builder: the notes are empty/);
  assert.match(refused((text) => `${text}\n| Builder | works | - | Again. |\n`), /row Builder is given twice/);
  assert.match(refused((text) => text.replace(/^- Device: .*$/m, "- Device: laptop\n- Device: phone")), /field Device is given twice/);
  assert.match(refused((text) => text.replace("Reached and used with the keyboard.", "Ask tester@example.org.")), /e-mail address/);
});

test("the repository holds no filled human record, and the page says there is none for this version", () => {
  const manual = readdirSync(resolve(REPO_ROOT, MANUAL_RECORD_DIR));
  assert.deepEqual(manual, ["TEMPLATE.md"]);
  assert.deepEqual(ACCESSIBILITY_MANUAL_RECORDS, []);
  const now = new Date("2031-01-05T12:00:00Z");
  const none = text(render(pageRecord(), COMMIT, now));
  assert.match(none, /No human keyboard record for this version\./);
  // A valid record of this build is shown in its place; one of another commit is shown beside the sentence.
  const record = summarizeManualRecord("docs/accessibility/manual/2031-01-02_0123456.md", filledRecord(read(MANUAL_TEMPLATE))) as AccessibilityManualRecord;
  const current = text(render(pageRecord(), COMMIT, now, [record]));
  assert.doesNotMatch(current, /No human keyboard record for this version\./);
  assert.match(current, new RegExp(`Human keyboard record of 2031-01-02 for commit ${COMMIT} \\(keyboard-only tester; laptop, 14-inch screen; Chrome 158\\): 1 of ${MANUAL_CHECKS.length} checks fail, 0 of them critical\\.`));
  const other = text(render(pageRecord(), CHECKOUT, now, [record]));
  assert.match(other, /No human keyboard record for this version\./);
  assert.match(other, /Human keyboard record of 2031-01-02 for commit /);
  // The summary lists a complete record, skips the template and refuses an incomplete record.
  const root = mkdtempSync(join(tmpdir(), "qcai-manual-"));
  try {
    const directory = join(root, MANUAL_RECORD_DIR);
    mkdirSync(directory, { recursive: true });
    writeFileSync(join(root, MANUAL_TEMPLATE), read(MANUAL_TEMPLATE));
    assert.match(summarySource(root), /export const ACCESSIBILITY_MANUAL_RECORDS: AccessibilityManualRecord\[\] = \[\];\n$/);
    writeFileSync(join(directory, "2031-01-02_0123456.md"), filledRecord(read(MANUAL_TEMPLATE)));
    assert.match(summarySource(root), /ACCESSIBILITY_MANUAL_RECORDS: AccessibilityManualRecord\[\] = \[\n {2}\{\n {4}"file": "2031-01-02_0123456\.md",/);
    writeFileSync(join(directory, "2031-01-02_0123456.md"), filledRecord(read(MANUAL_TEMPLATE), (text) => text.replace(/^- Device: .*$/m, "- Device:")));
    assert.throws(() => summarySource(root), /docs\/accessibility\/manual\/2031-01-02_0123456\.md: field Device is empty or missing/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("only a valid, tracked human record can stand behind a not-applicable disposition", () => {
  const template = read(MANUAL_TEMPLATE);
  const valid = "docs/accessibility/manual/2031-01-02_0123456.md";
  const records = manualRecordSet([
    { path: MANUAL_TEMPLATE, text: filledRecord(template) },
    { path: valid, text: filledRecord(template) },
    { path: "docs/accessibility/manual/2031-01-02_89abcde.md", text: template },
  ]);
  // L81-4: each valid record with its Commit, which a not-applicable decision must equal.
  assert.deepEqual([...records], [[valid, COMMIT]]);
  const lib = read("apps/frontend/scripts/audit-lib.mjs");
  assert.match(lib, /const manualRecords = manualRecordSet\(tracked\(\[MANUAL_RECORD_DIR\]\)\.map\(\(path\) => \(\{ path, text: readFileSync\(join\(repoRoot, path\), "utf8"\) \}\)\)\);/);
});
