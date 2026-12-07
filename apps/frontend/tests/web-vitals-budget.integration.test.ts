// Phase 11 slice 11-C (plan C6; SC-11C-12; F17, F19; PD-113): the /status budget view and what /status says CI runs.
//
// The budget reader is its own module (lib/api.ts keeps its export list), reads one deployed build only, and never shows
// "within budget" for an incomplete window or a cell without enough samples. The page's claims about the browser checks
// are held to the frontend-browser job in ci.yml and to the runners' own thresholds.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { LAB_BUDGET, PRESETS, RUNS } from "../scripts/audit-lib.mjs";
import { LAB_PAGES } from "../scripts/a11y-routes.mjs";
import {
  BROWSER_CHECKS_IN_CI,
  LAB_METRIC_BUDGETS,
  LAB_PRESETS,
  LAB_RUNS,
  PERFORMANCE_THRESHOLDS,
  STATUS_CHANNELS,
} from "../src/lib/operations-governance";
import {
  BUDGET_REVALIDATE_SECONDS,
  budgetVerdict,
  budgetView,
  cutDecimals,
  FIELD_MIN_SAMPLES,
  FIELD_WINDOW_DAYS,
  fieldBuild,
  parseWebVitalBudget,
  type WebVitalBudgetCell,
} from "../src/lib/web-vitals-budget";

const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(TEST_DIR, "../../..");
const read = (path: string) => readFileSync(resolve(REPO_ROOT, path), "utf8").replace(/\r\n/g, "\n");
const BUILD = "95336ed886c620d9a639ef0250daa99c1fcf1549";
const PASSED = /\bpass(ed|es)?\b/i;

function cell(metric: string, form: string, overrides: Partial<WebVitalBudgetCell> = {}) {
  const budgets: Record<string, [string, string, boolean, number]> = {
    CLS: ["0.1", "score", false, 0.05],
    INP: ["200", "ms", true, 120],
    LCP: ["2500", "ms", true, 1800],
  };
  const [below, unit, provisional, value] = budgets[metric];
  return {
    metric_name: metric,
    form_factor: form,
    sample_count: 240,
    p75_value: value,
    p75_below: below,
    unit,
    provisional,
    enough_samples: true,
    within_budget: true,
    daily: [{ day_start: "2026-12-01T00:00:00Z", sample_count: 20, p75_value: value }],
    ...overrides,
  };
}

function defaultCells() {
  return ["CLS", "INP", "LCP"].flatMap((metric) => ["desktop", "mobile"].map((form) => cell(metric, form)));
}

// The route's answer (PublicWebVitalBudgetRead), extra fields included.
function answer(overrides: Record<string, unknown> = {}, cells: unknown[] = defaultCells()) {
  return {
    status: "ok",
    build: BUILD,
    statistic: "p75",
    window_days: 14,
    required_window_days: 14,
    window_start: "2026-11-20T00:00:00Z",
    window_end: "2026-12-04T00:00:00Z",
    days_with_samples: 14,
    window_complete: true,
    min_samples: 200,
    provisional: true,
    passes: true,
    cells,
    ...overrides,
  };
}

function viewStrings(view: ReturnType<typeof budgetView>): string[] {
  return [view.heading, view.summary, ...view.rules, ...view.rows.flatMap((row) => Object.values(row))];
}

test("the field build is a deployed 40-hex commit only: a CI build, unknown, empty or none has no field window", () => {
  assert.equal(fieldBuild(BUILD), BUILD);
  for (const raw of [`ci-${BUILD}`, "unknown", "", undefined, null, BUILD.toUpperCase(), BUILD.slice(1), `${BUILD}0`]) {
    assert.equal(fieldBuild(raw), null, String(raw));
  }
});

test("the reader takes the route's answer for its build and refuses another build or shape", () => {
  const parsed = parseWebVitalBudget(answer(), BUILD);
  assert.ok(parsed);
  assert.equal(parsed.cells.length, 6);
  assert.deepEqual(Object.keys(parsed.cells[0]).sort(), [
    "enough_samples", "form_factor", "metric_name", "p75_below", "p75_value", "provisional", "sample_count", "unit", "within_budget",
  ]);
  assert.equal(parseWebVitalBudget(answer({ build: "0".repeat(40) }), BUILD), null);
  assert.equal(parseWebVitalBudget(answer({ window_complete: "yes" }), BUILD), null);
  assert.equal(parseWebVitalBudget(answer({ cells: null }), BUILD), null);
  assert.equal(parseWebVitalBudget(answer({}, [cell("CLS", "mobile", { p75_value: Number.NaN })]), BUILD), null);
  assert.equal(parseWebVitalBudget(answer({}, [{ ...cell("CLS", "mobile"), provisional: undefined }]), BUILD), null);
  assert.equal(parseWebVitalBudget([], BUILD), null);
  // A cell with no samples has no p75; that is a shape the route answers.
  assert.ok(parseWebVitalBudget(answer({}, [cell("CLS", "mobile", { sample_count: 0, p75_value: null, enough_samples: false, within_budget: false })]), BUILD));
});

test("a cell is within budget only with a complete window and enough samples", () => {
  const within = cell("CLS", "mobile");
  assert.equal(budgetVerdict(within, true), "within budget");
  assert.equal(budgetVerdict(within, false), "not enough samples");
  const above = cell("CLS", "mobile", { p75_value: 0.104, within_budget: false });
  assert.equal(budgetVerdict(above, true), "not within budget");
  assert.equal(budgetVerdict(above, false), "not within budget");
  const few = cell("LCP", "desktop", { sample_count: 199, enough_samples: false, within_budget: false });
  assert.equal(budgetVerdict(few, true), "not enough samples");
  const none = cell("INP", "mobile", { sample_count: 0, p75_value: null, enough_samples: false, within_budget: false });
  assert.equal(budgetVerdict(none, true), "not enough samples");
});

test("a shown p75 is cut, never rounded up, so it never crosses the budget the verdict compares", () => {
  assert.equal(cutDecimals(0.09999, 4), "0.0999");
  assert.equal(cutDecimals(0.1, 4), "0.1");
  assert.equal(cutDecimals(0.104, 4), "0.104");
  assert.equal(cutDecimals(2499.96, 1), "2499.9");
  assert.equal(cutDecimals(2312.399999976158, 1), "2312.3");
  assert.equal(cutDecimals(200, 1), "200");
  assert.equal(cutDecimals(1e-7, 4), "0");
  for (const [below, places] of [[0.1, 4], [2500, 1], [200, 1]] as const) {
    for (let step = 1; step <= 2000; step += 1) {
      const lower = below - step * below * 1e-6;
      const higher = below + step * below * 1e-6;
      assert.ok(Number(cutDecimals(lower, places)) < below, `${lower}`);
      assert.ok(Number(cutDecimals(higher, places)) >= below, `${higher}`);
    }
    assert.ok(Number(cutDecimals(below, places)) >= below);
  }
});

test("a CI or unknown build shows no field window and still states the rules", () => {
  for (const raw of [`ci-${BUILD}`, "unknown", undefined]) {
    const view = budgetView(raw, null);
    assert.equal(view.state, "no field window");
    assert.equal(view.heading, "No field window for this build");
    assert.deepEqual(view.rows, []);
    const rules = view.rules.join(" ");
    assert.match(rules, /window of 14 days, each holding samples, and at least 200 samples for each metric on each of phone and desktop/);
    assert.match(rules, /One build is judged/);
    assert.match(rules, /document loads only/);
    assert.match(rules, /PD-113/);
    assert.match(rules, /cut, never rounded up/);
  }
  const unavailable = budgetView(BUILD, null);
  assert.equal(unavailable.state, "unavailable");
  assert.match(unavailable.summary, /could not be read/);
});

test("a read budget shows each metric and form factor with samples, p75, budget, provisional flag, window and verdict", () => {
  const complete = budgetView(BUILD, parseWebVitalBudget(answer(), BUILD));
  assert.equal(complete.state, "read");
  assert.equal(complete.heading, `Field budget for build ${BUILD.slice(0, 12)}`);
  assert.match(complete.summary, /14 of the last 14 days hold samples of this build; the window is complete/);
  assert.deepEqual(complete.rows.map((row) => `${row.metric} ${row.formFactor}`), [
    "CLS desktop", "CLS mobile", "INP desktop", "INP mobile", "LCP desktop", "LCP mobile",
  ]);
  const lcp = complete.rows.find((row) => row.key === "LCP-mobile");
  assert.deepEqual(lcp, {
    key: "LCP-mobile", metric: "LCP", formFactor: "mobile", samples: "240", p75: "1800 ms", budget: "below 2500 ms",
    provisional: "yes", windowComplete: "yes", verdict: "within budget",
  });
  assert.equal(complete.rows.find((row) => row.key === "CLS-mobile")?.provisional, "no");
  assert.equal(complete.rows.find((row) => row.key === "CLS-mobile")?.budget, "below 0.1");

  const cells = defaultCells().map((item) => (item.metric_name === "CLS" && item.form_factor === "mobile" ? { ...item, p75_value: 0.104, within_budget: false } : item));
  const incomplete = budgetView(BUILD, parseWebVitalBudget(answer({ window_complete: false, days_with_samples: 9 }, cells), BUILD));
  assert.match(incomplete.summary, /9 of the last 14 days hold samples of this build; the window is not complete/);
  assert.ok(incomplete.rows.every((row) => row.windowComplete === "no" && row.verdict !== "within budget"));
  assert.equal(incomplete.rows.find((row) => row.key === "CLS-mobile")?.verdict, "not within budget");
  assert.equal(incomplete.rows.find((row) => row.key === "CLS-mobile")?.p75, "0.104");
  assert.equal(incomplete.rows.find((row) => row.key === "LCP-mobile")?.verdict, "not enough samples");
  const oneDay = budgetView(BUILD, parseWebVitalBudget(answer({ window_complete: false, days_with_samples: 1 }), BUILD));
  assert.match(oneDay.summary, /^1 of the last 14 days holds samples of this build; the window is not complete\./);

  for (const view of [complete, incomplete, budgetView(undefined, null), budgetView(BUILD, null)]) {
    for (const text of viewStrings(view)) {
      assert.doesNotMatch(text, PASSED, text);
    }
  }
});

test("the stated window and sample rule is the shipped package's", () => {
  const configPackage = read("apps/api/app/core/config_package.py");
  const shipped = /^DEFAULT_PACKAGE_PATH = PACKAGE_DIRECTORY \/ "(v\d+\.json)"$/m.exec(configPackage)?.[1];
  assert.ok(shipped);
  const vitals = JSON.parse(read(`apps/api/app/config_package/${shipped}`)).operations.vitals;
  assert.equal(vitals.window_days, FIELD_WINDOW_DAYS);
  assert.equal(vitals.min_samples, FIELD_MIN_SAMPLES);
  assert.deepEqual(Object.keys(vitals.budgets).sort(), ["CLS", "INP", "LCP"]);
  assert.deepEqual([...vitals.form_factors].sort(), ["desktop", "mobile"]);
});

test("the budget reader is its own server-side fetch, cached 300 s, outside lib/api.ts", () => {
  const reader = read("apps/frontend/src/lib/web-vitals-budget.ts");
  const api = read("apps/frontend/src/lib/api.ts");
  assert.equal(BUDGET_REVALIDATE_SECONDS, 300);
  assert.match(reader, /import \{ getApiBaseUrl \} from "@\/lib\/api";/);
  assert.match(reader, /fetch\(`\$\{getApiBaseUrl\(\)\}\/analytics\/public-web-vitals\/budget\?build=\$\{build\}`, \{\n\s+next: \{ revalidate: BUDGET_REVALIDATE_SECONDS \},\n\s+\}\)/);
  assert.doesNotMatch(reader, /no-store/);
  assert.doesNotMatch(api, /public-web-vitals\/budget|fetchPublicWebVitalsBudget/);
});

test("/status reads the budget for its own build, labels the old summary mixed and never says passed", () => {
  const page = read("apps/frontend/src/app/status/page.tsx");
  assert.match(page, /from "@\/lib\/web-vitals-budget";/);
  assert.match(page, /const BUILD_SHA = process\.env\.NEXT_PUBLIC_BUILD_SHA;/);
  assert.match(page, /build === null \? Promise\.resolve\(null\) : fetchPublicWebVitalsBudget\(build\)/);
  for (const column of ["Metric", "Form factor", "Samples", "p75", "Budget (p75)", "Provisional", "Window complete", "Verdict"]) {
    assert.ok(page.includes(`<th scope="col">${column}</th>`), column);
  }
  for (const field of ["row.samples", "row.p75", "row.budget", "row.provisional", "row.windowComplete", "row.verdict"]) {
    assert.ok(page.includes(`{${field}}`), field);
  }
  // A table wider than a phone scrolls in its wrap: each wrap is a named region the keyboard reaches (axe
  // scrollable-region-focusable, measured serious at phone width in CI run 47456372246), with the accent ring.
  const wraps = page.match(/<div className="panel-table-wrap"[^>]*>/g) ?? [];
  assert.equal(wraps.length, 3);
  for (const wrap of wraps) {
    assert.match(wrap, / role="region" aria-label="[^"]+" tabIndex=\{0\}>$/, wrap);
  }
  assert.match(read("apps/frontend/src/app/globals.css"), /\.panel-table-wrap:focus-visible \{\n {2}outline: 3px solid var\(--accent\);\n {2}outline-offset: 3px;\n\}/);
  assert.match(page, /<h2>All samples: a mixed summary, not judged<\/h2>/);
  assert.match(page, /It is not judged against the budget\./);
  assert.doesNotMatch(page, /Lighthouse-based browser checks now cover/);
  assert.doesNotMatch(page, PASSED);
  assert.doesNotMatch(page, /monitored_paths/);
  assert.doesNotMatch(read("apps/frontend/src/lib/types.ts"), /monitored_paths/);
  assert.match(read("apps/frontend/src/lib/types.ts"), /monitored_routes: string\[\];/);
  const telemetry = STATUS_CHANNELS.find((item) => item.title === "Browser telemetry");
  assert.ok(telemetry);
  assert.match(telemetry.detail, /one deployed build is judged against the field budget; the all-samples summary is shown as mixed and is not judged/);
});

function frontendBrowserJob(): string {
  const ci = read(".github/workflows/ci.yml");
  const start = ci.indexOf("\n  frontend-browser:\n");
  assert.notEqual(start, -1);
  const rest = ci.slice(start + 1);
  const next = rest.slice(1).search(/\n  [a-z][a-z0-9-]*:\n/);
  return next === -1 ? rest : rest.slice(0, next + 1);
}

test("what /status says CI runs is the frontend-browser job's steps", () => {
  const ci = read(".github/workflows/ci.yml");
  const job = frontendBrowserJob();
  assert.equal(BROWSER_CHECKS_IN_CI.job, "frontend-browser");
  assert.match(ci, /^on:\n  push:\n  pull_request:\n/m);
  // The job's header comment, as the page states it.
  const header = ci.slice(0, ci.indexOf("\n  frontend-browser:\n")).split("\n").reverse();
  const comment = header.slice(0, header.findIndex((line) => !line.startsWith("  #"))).reverse().map((line) => line.replace(/^\s*#\s?/, "")).join(" ");
  assert.match(comment, /This job is not a required check/);
  assert.match(job, /http:\/\/localhost:3000/);
  assert.match(job, /DATABASE_URL: sqlite:\/\/\/\$\{\{ runner\.temp \}\}\/audit-api\.db/);
  const runs = job.split("\n").filter((line) => /^\s+run: npm run test:/.test(line));
  assert.equal(runs.length, BROWSER_CHECKS_IN_CI.checks.length);
  for (const check of BROWSER_CHECKS_IN_CI.checks) {
    const line = runs.find((item) => item.includes(`run: npm run ${check.script} -- `));
    assert.ok(line, check.script);
    if (check.mode) {
      assert.ok(line.includes(` --mode=${check.mode} `), check.script);
    }
  }
  for (const line of runs) {
    assert.equal(line.trimEnd().endsWith(" --report-only"), BROWSER_CHECKS_IN_CI.reportOnly, line);
  }
  // Plan C10: no step reports only, so the page says a finding fails the job.
  assert.equal(BROWSER_CHECKS_IN_CI.reportOnly, false);
  const page = read("apps/frontend/src/app/status/page.tsx");
  assert.match(page, /: "A finding fails the job\. The job is not a required check\."\}/);
});

test("the lab thresholds and budgets on /status are the runners' own", () => {
  const runner = read("apps/frontend/scripts/run-lighthouse-audit.mjs");
  const block = runner.slice(runner.indexOf("const THRESHOLDS = {"), runner.indexOf("\n};", runner.indexOf("const THRESHOLDS = {")));
  const value = (text: string) => (text === "null" ? null : Number(text));
  const thresholds = [...block.matchAll(/^ {2}"([^"]+)": \{ performance: ([\d.]+|null), accessibility: ([\d.]+|null), "best-practices": ([\d.]+|null), seo: ([\d.]+|null) \},$/gm)]
    .map((match) => ({ page: match[1], performance: value(match[2]), accessibility: value(match[3]), bestPractices: value(match[4]), seo: value(match[5]) }));
  const sortByPage = <T extends { page: string }>(rows: readonly T[]) => [...rows].sort((left, right) => left.page.localeCompare(right.page));
  assert.deepEqual(sortByPage(PERFORMANCE_THRESHOLDS.map((row) => ({ ...row }))), sortByPage(thresholds));
  assert.deepEqual(PERFORMANCE_THRESHOLDS.map((row) => row.page).sort(), [...LAB_PAGES].sort());
  assert.equal(LAB_RUNS, RUNS);
  assert.deepEqual([...LAB_PRESETS], [...PRESETS]);
  assert.deepEqual(
    LAB_METRIC_BUDGETS.map((item) => ({ ...item })),
    Object.entries(LAB_BUDGET).map(([name, budget]) => ({ metric: name.toUpperCase(), below: budget.below, unit: budget.unit, provisional: budget.provisional })),
  );
});
