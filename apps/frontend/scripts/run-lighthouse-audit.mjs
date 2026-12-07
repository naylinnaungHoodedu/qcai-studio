// Lighthouse lab audit (Phase 11 slice 11-C, design E8, plan C2): the seven lab pages of scripts/a11y-routes.mjs, three
// runs each on the mobile default and the desktop preset, judged on the median. Modes: "full" (all four categories
// against THRESHOLDS), "a11y" (the accessibility category only) and "metrics" (the PD-107 lab metrics CLS < 0.1,
// LCP < 2500 ms and TBT < 200 ms, and the accessibility score against THRESHOLDS; one run yields both; the performance
// score is recorded, not judged). A lab result is supporting evidence only, never AC-11-1 (CT-10 is the field p75;
// plan C7, fence 3).
//
// Usage: node ./scripts/run-lighthouse-audit.mjs [--mode=full|a11y|metrics] --base-url http://localhost:3000
//          --api-url http://127.0.0.1:8000 --out <dir> --commit <ci-sha | sha> [--env ci|local] [--report-only]
// Before the runs each page is visited once and must render as a11y-routes.mjs expects; after each run Lighthouse's
// final URL and document status are compared. Exit 0 when every page passes (or with --report-only), 1 on a failure,
// 2 on a usage or start-up error. --base-url defaults to --baseUrl, LIGHTHOUSE_BASE_URL or http://127.0.0.1:3000, and
// must be local.
// Runner noise (lead finding N81-2; audit-lib.mjs): before any page the runner's CPU is read and the mobile preset's
// CPU multiplier calibrated to it (calibrateCpu); each run's applied multiplier is checked and kept with the index
// Lighthouse measured for it. In metrics mode a clean first set with a median at or over a bound gets one fresh set
// (needsConfirmation), kept beside the first in the record.

import { createRequire } from "node:module";
import { fileURLToPath, URL } from "node:url";

import lighthouse from "lighthouse";
import desktopConfig from "lighthouse/core/config/desktop-config.js";

import {
  calibrateCpu,
  checkApiSlugs,
  CPU_CALIBRATION,
  LAB_BUDGET,
  needsConfirmation,
  parseAuditArgs,
  takeFlag,
  PRESETS,
  recordHeader,
  replaceableRun,
  RUNS,
  sourceDigestOfCheckout,
  summarizeLighthouse,
  writeReport,
} from "./audit-lib.mjs";
import { API_SLUGS, LAB_PAGES, NOT_AUDITED, ROUTES } from "./a11y-routes.mjs";
import { launchAuditChrome, measureBenchmarkIndex, openCell, renderedCheck } from "./audit-browser.mjs";

const require = createRequire(import.meta.url);
const LIGHTHOUSE_VERSION = require("lighthouse/package.json").version;
const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));
const DEFAULT_BASE_URL = process.env.LIGHTHOUSE_BASE_URL || "http://127.0.0.1:3000";
const DEFAULT_PAGES = [...LAB_PAGES];

const THRESHOLDS = {
  "/": { performance: 0.8, accessibility: 0.95, "best-practices": 0.9, seo: 0.9 },
  "/modules": { performance: 0.8, accessibility: 0.95, "best-practices": 0.9, seo: 0.9 },
  "/lessons/nisq-reality-overview": { performance: 0.75, accessibility: 0.95, "best-practices": 0.9, seo: null },
  "/builder": { performance: 0.7, accessibility: 0.95, "best-practices": 0.9, seo: null },
  "/account": { performance: 0.8, accessibility: 0.95, "best-practices": 0.9, seo: null },
  "/support": { performance: 0.8, accessibility: 0.95, "best-practices": 0.9, seo: 0.9 },
  // Added with the seventh lab page; only the repository accessibility threshold (test-strategy.md) is set for it.
  "/status": { performance: null, accessibility: 0.95, "best-practices": null, seo: null },
};

function readArg(flag) {
  const inline = process.argv.find((value) => value.startsWith(`${flag}=`));
  if (inline) {
    return inline.slice(flag.length + 1);
  }
  const index = process.argv.indexOf(flag);
  if (index === -1 || index === process.argv.length - 1) {
    return null;
  }
  return process.argv[index + 1];
}

function resolveMode() {
  return readArg("--mode") || "full";
}

function categoriesFor(mode) {
  if (mode === "a11y") {
    return ["accessibility"];
  }
  return mode === "metrics" ? ["performance", "accessibility"] : ["performance", "accessibility", "best-practices", "seo"];
}

function formatScore(value) {
  return Math.round(value * 100);
}

function documentStatus(lhr) {
  const items = lhr.audits["network-requests"]?.details?.items ?? [];
  const document = items.find((item) => item.resourceType === "Document" && item.url === lhr.finalDisplayedUrl) ?? items[0];
  return typeof document?.statusCode === "number" ? document.statusCode : null;
}

async function runOnce(port, targetUrl, preset, categories, multiplier) {
  const flags = {
    port,
    logLevel: "error",
    onlyCategories: categories,
    onlyAudits: ["network-requests"],
    output: "json",
    // N81-2: the mobile preset's CPU multiplier is the calibrated one; Lighthouse merges it into its mobile throttling and
    // keeps the network values. The desktop preset keeps its config's 1x.
    ...(preset === "mobile" ? { throttling: { cpuSlowdownMultiplier: multiplier } } : {}),
  };
  const result = await lighthouse(targetUrl, flags, preset === "desktop" ? desktopConfig : undefined);
  if (!result) {
    return { problems: ["Lighthouse did not return a result"] };
  }
  const { lhr } = result;
  const problems = [];
  if (lhr.runtimeError) {
    problems.push(`runtime error ${lhr.runtimeError.code}`);
  }
  if (lhr.finalDisplayedUrl !== targetUrl) {
    problems.push(`final URL ${lhr.finalDisplayedUrl}`);
  }
  const status = documentStatus(lhr);
  if (status !== 200) {
    problems.push(`document status ${status}`);
  }
  const applied = lhr.configSettings?.throttling?.cpuSlowdownMultiplier ?? null;
  const expected = preset === "mobile" ? multiplier : 1;
  if (applied !== expected) {
    problems.push(`CPU multiplier ${applied}, expected ${expected}`);
  }
  const scores = Object.fromEntries(categories.map((category) => [category, lhr.categories[category]?.score ?? null]));
  const metrics = Object.fromEntries(
    Object.entries(LAB_BUDGET).map(([name, budget]) => [name, lhr.audits[budget.audit]?.numericValue ?? null]),
  );
  return {
    run: { ...metrics, benchmarkIndex: lhr.environment?.benchmarkIndex ?? null, cpuSlowdownMultiplier: applied, scores, finalUrl: lhr.finalDisplayedUrl, status },
    problems,
  };
}

// One set of RUNS measured runs of a page and preset into `result` ({ runs, replaced, problems }): the first set, or the
// confirmation set of N81-2's rule 2.
async function measureSet(port, targetUrl, preset, categories, multiplier, result, label) {
  // Plan C10 (replaceableRun): a run that ends in a runtime error alone has no measurement and is replaced once per
  // set; it stays in the record and the log. Every other run counts as it is.
  for (let attempt = 1; attempt <= RUNS + result.replaced.length; attempt += 1) {
    const once = await runOnce(port, targetUrl, preset, categories, multiplier);
    if (replaceableRun(once.problems, result.replaced.length)) {
      result.replaced.push({ run: attempt, problem: once.problems[0] });
      console.log(`${new URL(targetUrl).pathname} (${preset}), ${label}: run ${attempt} ended in ${once.problems[0]} with no measurement; one more run replaces it`);
      continue;
    }
    result.problems.push(...once.problems.map((problem) => `run ${attempt}: ${problem}`));
    if (once.run) {
      result.runs.push(once.run);
    }
  }
}

async function main() {
  const mode = resolveMode();
  if (!["full", "a11y", "metrics"].includes(mode)) {
    console.error(`Unknown mode ${mode}.`);
    process.exit(2);
  }
  let options;
  try {
    const withoutMode = takeFlag(process.argv.slice(2), "mode").rest;
    const legacyBase = takeFlag(withoutMode, "baseUrl");
    const argv = legacyBase.rest;
    if (!argv.some((value) => value === "--base-url" || value.startsWith("--base-url="))) {
      argv.push("--base-url", legacyBase.value || DEFAULT_BASE_URL);
    }
    options = parseAuditArgs(argv);
  } catch (error) {
    console.error(error instanceof Error ? error.message : error);
    process.exit(2);
  }
  const categories = categoriesFor(mode);
  await checkApiSlugs(options.api, API_SLUGS);
  const launched = await launchAuditChrome();
  const port = Number(new URL(launched.browser.wsEndpoint()).port);
  const results = [];
  let calibration = null;
  try {
    // N81-2: the runner's CPU before any page; an index that cannot be read stops the runner (exit 2).
    calibration = calibrateCpu(await measureBenchmarkIndex(launched.browser, CPU_CALIBRATION.readings));
    console.log(`benchmarkIndex ${calibration.index} (readings ${calibration.readings.join(", ")}): mobile CPU multiplier ${calibration.multiplier}`);
    for (const page of DEFAULT_PAGES) {
      const entry = ROUTES.find((candidate) => candidate.path === page);
      const opened = await openCell(launched.browser, { base: options.base, path: page, theme: "dark", viewport: "desktop" });
      let rendered;
      try {
        rendered = await renderedCheck(opened.page, { theme: "dark", ...opened }, entry.expect, { siteOrigin: options.base, apiOrigin: options.api });
      } finally {
        await opened.context.close().catch(() => undefined);
      }
      for (const preset of PRESETS) {
        const targetUrl = new URL(page, options.base).toString();
        const result = { page, preset, rendered, runs: [], replaced: [], problems: rendered.ok ? [] : rendered.problems.map((problem) => `did not render: ${problem}`), confirmation: null };
        if (rendered.ok) {
          await measureSet(port, targetUrl, preset, categories, calibration.multiplier, result, "first set");
          // N81-2, rule 2: one fresh set when a clean, complete first set puts a median at or over its bound; the breach
          // fails only when the fresh set repeats it (judgeLabResult). Both sets stay in the record.
          if (mode === "metrics" && needsConfirmation(result)) {
            result.confirmation = { runs: [], replaced: [], problems: [] };
            console.log(`${page} (${preset}): a median is at or over its bound; one fresh set of ${RUNS} runs is measured`);
            await measureSet(port, targetUrl, preset, categories, calibration.multiplier, result.confirmation, "confirmation set");
          }
        }
        results.push(result);
        const last = result.runs.at(-1);
        const summary = categories.map((category) => `${category} ${formatScore(last?.scores?.[category] ?? 0)}`).join(" | ");
        console.log(`${page} (${preset}): ${summary}${mode === "a11y" ? "" : ` | CLS ${last?.cls} LCP ${last?.lcp} TBT ${last?.tbt}`} (last of ${result.runs.length} runs)`);
        if (result.confirmation) {
          const values = (name) => result.confirmation.runs.map((run) => run[name]).join(", ");
          console.log(`${page} (${preset}) confirmation set: CLS ${values("cls")} | LCP ${values("lcp")} | TBT ${values("tbt")}`);
        }
      }
    }
  } finally {
    await launched.close();
  }
  // In metrics mode only the accessibility score is judged beside the PD-107 metrics (plan C10's gate list); the
  // performance score is recorded.
  const thresholds = Object.fromEntries(DEFAULT_PAGES.map((page) => [
    page,
    Object.fromEntries(categories.map((category) => [
      category,
      mode === "metrics" && category !== "accessibility" ? null : THRESHOLDS[page]?.[category] ?? null,
    ])),
  ]));
  const summary = summarizeLighthouse(results, { pages: DEFAULT_PAGES, thresholds, metrics: mode === "metrics" });
  const record = {
    ...recordHeader({
      tool: "lighthouse",
      commit: options.commit,
      env: options.env,
      chrome: launched.version,
      toolVersion: LIGHTHOUSE_VERSION,
      digest: sourceDigestOfCheckout(REPO_ROOT),
      notAudited: NOT_AUDITED,
    }),
    mode,
    runs: RUNS,
    presets: [...PRESETS],
    budget: mode === "metrics" ? LAB_BUDGET : null,
    budgetNote: mode === "metrics"
      ? "PD-107 lab bounds; LCP and TBT provisional (D-06). A lab result is never AC-11-1 evidence."
      : "Category scores only; the PD-107 lab metrics are judged in metrics mode.",
    // N81-2: the runner's benchmark readings, their median and the mobile CPU multiplier every mobile run applied.
    calibration,
    reportOnly: options.reportOnly,
    ok: summary.ok,
    failures: summary.failures,
    pages: summary.pages,
    results,
  };
  const written = writeReport(options.out, `lighthouse-${mode}.json`, record);
  console.log(`\nLighthouse ${LIGHTHOUSE_VERSION} on ${launched.version}: record ${written}`);
  if (summary.failures.length) {
    console.error("\nLighthouse audit failures:");
    for (const failure of summary.failures) {
      console.error(`- ${failure}`);
    }
  }
  process.exit(summary.ok || options.reportOnly ? 0 : 1);
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : error);
  process.exit(2);
});
