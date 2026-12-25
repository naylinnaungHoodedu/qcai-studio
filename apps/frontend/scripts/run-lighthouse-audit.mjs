// Lighthouse lab audit (Phase 11 slice 11-C, design E8, plan C2): the seven lab pages of scripts/a11y-routes.mjs, RUNS
// (five) runs each on the mobile preset and the desktop preset, judged on the median. Modes: "full" (all four categories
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
// Lead findings L81-1 and L81-2 (audit-lib.mjs): in the full and metrics modes (calibratesCpu), before any page the
// host's benchmark index is read from three navigations of /health; the mobile preset's CPU multiplier is calibrated
// from it (calibrateCpu), and a host outside the calibration band stops the runner (exit 2). The a11y mode scores the
// accessibility category alone on Lighthouse's own mobile preset and calibrates nothing. Each run keeps the index
// Lighthouse measured for it, the CPU multiplier it applied and its LCP detail (lcpDetail), and the log prints them run
// by run.

import { createRequire } from "node:module";
import { cpus } from "node:os";
import { fileURLToPath, URL } from "node:url";

import lighthouse from "lighthouse";
import * as constants from "lighthouse/core/config/constants.js";
import desktopConfig from "lighthouse/core/config/desktop-config.js";
import { Audit } from "lighthouse/core/audits/audit.js";
import { LanternLargestContentfulPaint } from "lighthouse/core/computed/metrics/lantern-largest-contentful-paint.js";

import {
  assessmentLines,
  calibrateCpu,
  calibratesCpu,
  checkApiSlugs,
  CPU_CALIBRATION,
  LAB_BUDGET,
  LAB_DETAIL_AUDITS,
  labStartPage,
  lanternScriptEvaluations,
  lighthouseRunProblems,
  lighthouseRunValues,
  parseAuditArgs,
  takeFlag,
  PRESETS,
  recordHeader,
  replaceableRun,
  replacedRun,
  RUNS,
  sourceDigestOfCheckout,
  summarizeLighthouse,
  writeReport,
} from "./audit-lib.mjs";
import { API_SLUGS, LAB_PAGES, NOT_AUDITED, ROUTES } from "./a11y-routes.mjs";
import { launchAuditChrome, openCell, renderedCheck } from "./audit-browser.mjs";

const require = createRequire(import.meta.url);
const LIGHTHOUSE_VERSION = require("lighthouse/package.json").version;
const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));
const DEFAULT_BASE_URL = process.env.LIGHTHOUSE_BASE_URL || "http://127.0.0.1:3000";
const DEFAULT_PAGES = [...LAB_PAGES];
// The host the lab ran on, as Node sees it: recorded beside its benchmark index (L81-1).
const HOST = { cpu: cpus()[0]?.model ?? null, cores: cpus().length };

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

// L81-1: the host's benchmark index as Lighthouse measures it at the start of a navigation, CPU_CALIBRATION.samples
// times, before any lab page. /health is no lab page, so no lab page is warmed by it.
async function calibrationIndexes(port, url) {
  const indexes = [];
  for (let sample = 0; sample < CPU_CALIBRATION.samples; sample += 1) {
    const result = await lighthouse(url, { port, logLevel: "error", output: "json", onlyAudits: ["network-requests"], blankPage: labStartPage(url) });
    indexes.push(result?.lhr?.environment?.benchmarkIndex ?? null);
  }
  return indexes;
}

// L81-1: Lighthouse's mobile preset (mobileSlow4G) with the host's calibrated CPU multiplier.
function mobileConfig(multiplier) {
  return { extends: "lighthouse:default", settings: { throttling: { ...constants.throttling.mobileSlow4G, cpuSlowdownMultiplier: multiplier } } };
}

// L81-2: how many script evaluations Lantern's own LCP estimate counted in this run: its optimistic and pessimistic
// graphs, computed from the run's trace and devtools log as Lighthouse's metrics audit computes them. A count that
// cannot be read is null, and a judged run without it fails (labRunProblems).
async function lanternLcpScripts(artifacts) {
  try {
    const context = { computedCache: new Map(), settings: artifacts.settings };
    const lantern = await LanternLargestContentfulPaint.request(Audit.makeMetricComputationDataInput(artifacts, context), context);
    return lanternScriptEvaluations([lantern.optimisticGraph, lantern.pessimisticGraph])?.length ?? null;
  } catch (error) {
    console.log(`Lantern's LCP graphs could not be read: ${error instanceof Error ? error.message : error}`);
    return null;
  }
}

const wholeMs = (value) => (typeof value === "number" && Number.isFinite(value) ? Math.round(value) : "-");

async function runOnce(port, targetUrl, preset, categories, mobile) {
  const flags = {
    port,
    logLevel: "error",
    onlyCategories: categories,
    onlyAudits: [...LAB_DETAIL_AUDITS],
    output: "json",
    blankPage: labStartPage(targetUrl),
  };
  const result = await lighthouse(targetUrl, flags, preset === "desktop" ? desktopConfig : mobile);
  if (!result) {
    return { problems: ["Lighthouse did not return a result"] };
  }
  const { lhr } = result;
  // R81-01 (audit-lib.mjs): the document status is the final URL's own Document response, and a run without one fails.
  // R81-02: the run's values come from the same parser the replacement rule's test replays.
  const problems = lighthouseRunProblems(lhr, targetUrl);
  return {
    run: { ...lighthouseRunValues(lhr, categories), lanternLcpScripts: await lanternLcpScripts(result.artifacts) },
    problems,
  };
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
  // The a11y mode's mobile preset is Lighthouse's own (no config); the full and metrics modes calibrate it.
  let mobile;
  try {
    if (calibratesCpu(mode)) {
      // L81-1: an index that cannot be read, or a host outside the calibration band, stops the runner (exit 2).
      const host = calibrateCpu(await calibrationIndexes(port, new URL(CPU_CALIBRATION.path, options.base).toString()));
      calibration = { path: CPU_CALIBRATION.path, ...host, host: HOST };
      mobile = mobileConfig(host.multiplier);
      console.log(`host ${HOST.cpu} (${HOST.cores} cores): benchmarkIndex ${host.indexes.join(", ")} from ${CPU_CALIBRATION.samples} navigations of ${CPU_CALIBRATION.path}; median ${host.median}; `
        + `mobile CPU multiplier ${host.multiplier} (reference ${host.reference}, band [${host.band.join(", ")}])`);
    } else {
      console.log(`${mode} mode: the accessibility score does not depend on the CPU multiplier, so the host is not calibrated and the mobile preset is Lighthouse's own`);
    }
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
        const result = { page, preset, rendered, runs: [], replaced: [], problems: rendered.ok ? [] : rendered.problems.map((problem) => `did not render: ${problem}`) };
        if (rendered.ok) {
          // Plan C10 (replaceableRun): a run that ends in a runtime error alone and holds no load measurement (R81-02)
          // is replaced, up to RUNTIME_ERROR_REPLACEMENTS times (one per three runs; the second-round review, sweep-01);
          // it stays in the record with its own values, and in the log. Every other run counts as it is.
          for (let attempt = 1; attempt <= RUNS + result.replaced.length; attempt += 1) {
            const once = await runOnce(port, new URL(page, options.base).toString(), preset, categories, mobile);
            if (replaceableRun(once, result.replaced.length)) {
              result.replaced.push(replacedRun(attempt, once));
              console.log(`${page} (${preset}): run ${attempt} ended in ${once.problems[0]} with no load measurement; one more run replaces it`);
              continue;
            }
            result.problems.push(...once.problems.map((problem) => `run ${attempt}: ${problem}`));
            if (once.run) {
              // A counted run keeps its attempt, so the summary numbers it as this log does (the pre-push review, l81-1).
              result.runs.push({ ...once.run, attempt });
              const { run } = once;
              const parts = run.lcpBreakdown;
              console.log(`${page} (${preset}) run ${attempt}: benchmarkIndex ${run.benchmarkIndex}, CPU ${run.cpuSlowdownMultiplier}x | CLS ${run.cls} `
                + `FCP ${wholeMs(run.fcp)} (observed ${wholeMs(run.observedFcp)}) LCP ${wholeMs(run.lcp)} (observed ${wholeMs(run.observedLcp)}) TBT ${wholeMs(run.tbt)} `
                + `| Lantern LCP script evaluations ${run.lanternLcpScripts} | LCP element ${run.lcpElement} | TTFB `
                + `${wholeMs(parts?.ttfb)}, load delay ${wholeMs(parts?.loadDelay)}, load ${wholeMs(parts?.loadDuration)}, render delay `
                + `${wholeMs(parts?.renderDelay)} | server response ${wholeMs(run.serverResponseTime)}`);
            }
          }
        }
        results.push(result);
        const last = result.runs.at(-1);
        const summary = categories.map((category) => `${category} ${formatScore(last?.scores?.[category] ?? 0)}`).join(" | ");
        console.log(`${page} (${preset}): ${summary}${mode === "a11y" ? "" : ` | CLS ${last?.cls} LCP ${last?.lcp} TBT ${last?.tbt}`} (last of ${result.runs.length} runs)`);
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
  const summary = summarizeLighthouse(results, { pages: DEFAULT_PAGES, thresholds, metrics: mode === "metrics", cpu: calibration ? { mobile: calibration.multiplier, desktop: 1 } : null });
  // Codex's assessment (PR #81): per route and preset, the runs at or over each bound and the LCP in the first paint,
  // each of the runs that have the value (the writer's pre-push review, assess-2: a missing value is no run below).
  if (mode === "metrics") {
    for (const line of assessmentLines(summary.pages)) {
      console.log(line);
    }
  }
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
    // L81-1: the host's benchmark indexes from the calibration navigations, their median and the host.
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
