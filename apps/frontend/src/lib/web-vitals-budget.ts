// Phase 11 slice 11-C (plan C6; SC-11C-12; design E6c-d; PD-109, PD-113): the /status reader of the field budget.
//
// The budget route judges one deployed build: GET /analytics/public-web-vitals/budget?build=<40 hex>. The page reads it
// on the server through its own fetch, cached for 300 s, so page views never meet the route's per-address limit; this
// module is not lib/api.ts, whose export list is pinned (test_phase8_docs.py, API_EXPORTS_AT_PHASE5). The build is the
// one the page was built from (NEXT_PUBLIC_BUILD_SHA): a CI build ("ci-"), "unknown" or none has no field window.
//
// A cell reads "within budget" only when the window is complete, the cell holds enough samples and the API found its
// p75 strictly below the budget. A cell with enough samples whose p75 is not below reads "not within budget" whether or
// not the window is complete; every other cell reads "not enough samples". The view never states more than that.

import { getApiBaseUrl } from "@/lib/api";

export const DEPLOYED_BUILD_PATTERN = /^[0-9a-f]{40}$/;
export const BUDGET_REVALIDATE_SECONDS = 300;
// The configuration package's rule (operations.vitals: window_days, min_samples), stated while no reading is shown;
// tests/web-vitals-budget.integration.test.ts holds both to the shipped package.
export const FIELD_WINDOW_DAYS = 14;
export const FIELD_MIN_SAMPLES = 200;

export type BudgetVerdict = "within budget" | "not within budget" | "not enough samples";

export type WebVitalBudgetCell = {
  metric_name: string;
  form_factor: string;
  sample_count: number;
  p75_value: number | null;
  p75_below: string;
  unit: string;
  provisional: boolean;
  enough_samples: boolean;
  within_budget: boolean;
};

export type WebVitalBudget = {
  build: string;
  window_days: number;
  required_window_days: number;
  days_with_samples: number;
  window_complete: boolean;
  min_samples: number;
  provisional: boolean;
  cells: WebVitalBudgetCell[];
};

/** The deployed commit this page was built from, or null for a CI build, "unknown", an empty value or none. */
export function fieldBuild(raw: string | null | undefined): string | null {
  return typeof raw === "string" && DEPLOYED_BUILD_PATTERN.test(raw) ? raw : null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function parseCell(value: unknown): WebVitalBudgetCell | null {
  if (!isRecord(value)) {
    return null;
  }
  const { metric_name, form_factor, sample_count, p75_value, p75_below, unit, provisional, enough_samples, within_budget } = value;
  if (typeof metric_name !== "string" || typeof form_factor !== "string" || !isCount(sample_count)) {
    return null;
  }
  if (!(p75_value === null || (typeof p75_value === "number" && Number.isFinite(p75_value)))) {
    return null;
  }
  if (typeof p75_below !== "string" || typeof unit !== "string") {
    return null;
  }
  if (typeof provisional !== "boolean" || typeof enough_samples !== "boolean" || typeof within_budget !== "boolean") {
    return null;
  }
  return { metric_name, form_factor, sample_count, p75_value, p75_below, unit, provisional, enough_samples, within_budget };
}

/** The budget answer for `build`, or null when its shape is not the route's or it names another build. */
export function parseWebVitalBudget(body: unknown, build: string): WebVitalBudget | null {
  if (!isRecord(body) || body.build !== build || !Array.isArray(body.cells)) {
    return null;
  }
  const { window_days, required_window_days, days_with_samples, window_complete, min_samples, provisional } = body;
  if (!isCount(window_days) || !isCount(required_window_days) || !isCount(days_with_samples) || !isCount(min_samples)) {
    return null;
  }
  if (typeof window_complete !== "boolean" || typeof provisional !== "boolean") {
    return null;
  }
  const cells = body.cells.map(parseCell);
  if (cells.some((cell) => cell === null)) {
    return null;
  }
  return {
    build,
    window_days,
    required_window_days,
    days_with_samples,
    window_complete,
    min_samples,
    provisional,
    cells: cells as WebVitalBudgetCell[],
  };
}

/** One build's field budget, read on the server and cached for BUDGET_REVALIDATE_SECONDS. Throws when it cannot be read. */
export async function fetchPublicWebVitalsBudget(build: string): Promise<WebVitalBudget> {
  if (!DEPLOYED_BUILD_PATTERN.test(build)) {
    throw new Error("The field budget is read for a deployed build's 40-character commit id only.");
  }
  const response = await fetch(`${getApiBaseUrl()}/analytics/public-web-vitals/budget?build=${build}`, {
    next: { revalidate: BUDGET_REVALIDATE_SECONDS },
  });
  if (!response.ok) {
    throw new Error(`Web-vitals budget request failed: ${response.status}`);
  }
  const budget = parseWebVitalBudget(await response.json(), build);
  if (budget === null) {
    throw new Error("The web-vitals budget answer does not have the expected shape.");
  }
  return budget;
}

/** The verdict one row shows (see the module comment). */
export function budgetVerdict(cell: WebVitalBudgetCell, windowComplete: boolean): BudgetVerdict {
  if (!cell.enough_samples || cell.p75_value === null) {
    return "not enough samples";
  }
  if (!cell.within_budget) {
    return "not within budget";
  }
  return windowComplete ? "within budget" : "not enough samples";
}

/**
 * A value cut (never rounded up) to `places` decimals, so a shown p75 is never at or above a budget it is below: the
 * shortest decimal form of the number, with the digits past `places` dropped.
 */
export function cutDecimals(value: number, places: number): string {
  const text = String(value);
  if (/e/i.test(text)) {
    return Math.abs(value) < 1 ? "0" : text;
  }
  const [whole, fraction = ""] = text.split(".");
  const kept = fraction.slice(0, places).replace(/0+$/, "");
  return kept ? `${whole}.${kept}` : whole;
}

function withUnit(text: string, unit: string): string {
  return unit === "ms" ? `${text} ms` : text;
}

export type BudgetRow = {
  key: string;
  metric: string;
  formFactor: string;
  samples: string;
  p75: string;
  budget: string;
  provisional: string;
  windowComplete: string;
  verdict: BudgetVerdict;
};

export type BudgetView = {
  state: "no field window" | "unavailable" | "read";
  heading: string;
  summary: string;
  rules: string[];
  rows: BudgetRow[];
};

function rules(windowDays: number, minSamples: number): string[] {
  return [
    `A verdict needs a window of ${windowDays} days, each holding samples, and at least ${minSamples} samples for each metric on each of phone and desktop.`,
    "One build is judged: only the samples this build sent count. Samples of other builds, of CI builds and older samples without a build never do.",
    "The p75 covers document loads only: an in-app navigation or a return from the back-forward cache sends no sample, so shifts after an in-app navigation are not in it (PD-113).",
    "A p75 is shown cut, never rounded up; the verdict compares the unrounded value with the budget.",
  ];
}

/** What the /status budget section shows for the build the page was built from and the result of reading it. */
export function budgetView(rawBuild: string | null | undefined, budget: WebVitalBudget | null): BudgetView {
  const build = fieldBuild(rawBuild);
  if (build === null) {
    return {
      state: "no field window",
      heading: "No field window for this build",
      summary:
        "This page was built without a deployed commit id (a CI, local or unknown build), so no field samples are counted for it.",
      rules: rules(FIELD_WINDOW_DAYS, FIELD_MIN_SAMPLES),
      rows: [],
    };
  }
  if (budget === null) {
    return {
      state: "unavailable",
      heading: `Field budget for build ${build.slice(0, 12)}`,
      summary: "The field budget could not be read during this render.",
      rules: rules(FIELD_WINDOW_DAYS, FIELD_MIN_SAMPLES),
      rows: [],
    };
  }
  const complete = budget.window_complete;
  return {
    state: "read",
    heading: `Field budget for build ${build.slice(0, 12)}`,
    summary:
      `${budget.days_with_samples} of the last ${budget.window_days} days ${budget.days_with_samples === 1 ? "holds" : "hold"} samples of this build; the window is ` +
      `${complete ? "complete" : "not complete"}. The API marks this reading provisional.`,
    rules: rules(budget.required_window_days, budget.min_samples),
    rows: budget.cells.map((cell) => ({
      key: `${cell.metric_name}-${cell.form_factor}`,
      metric: cell.metric_name,
      formFactor: cell.form_factor,
      samples: String(cell.sample_count),
      p75: cell.p75_value === null ? "none" : withUnit(cutDecimals(cell.p75_value, cell.unit === "ms" ? 1 : 4), cell.unit),
      budget: `below ${withUnit(cell.p75_below, cell.unit)}`,
      provisional: cell.provisional ? "yes" : "no",
      windowComplete: complete ? "yes" : "no",
      verdict: budgetVerdict(cell, complete),
    })),
  };
}
