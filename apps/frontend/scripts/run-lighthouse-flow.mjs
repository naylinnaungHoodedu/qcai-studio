// Phase 11 slice 11-C (design E8, plan C2): the Lighthouse user flow. On the lesson page, each listed step is one
// timespan around one click; INP is judged on the median of three runs per preset, < 200 ms (PD-107, provisional:
// D-06). A run without an INP value fails its step. A run whose load ends in a runtime error alone is replaced by one
// more, once per preset, before any step is timed, and stays in the record; any other runtime error is a failure
// (FE-10). The nav toggle runs at phone width only, where it is shown. The only allowed skip is chapter seek, printed
// with its reason, while the page has no chapter control (plan F23); if chapters appear, the skip fails and the step
// must run. One JSON record, written inside --out only.
//
// Usage: node ./scripts/run-lighthouse-flow.mjs --base-url http://localhost:3000 --api-url http://127.0.0.1:8000
//          --out <dir> --commit <ci-sha | sha> [--env ci|local] [--report-only]
// Exit 0 when every step passes (or with --report-only), 1 on a failure, 2 on a usage or start-up error.
// A lab INP is never AC-11-1 evidence (CT-10 is the field p75; plan C7, fence 3).
// Lead finding L81-1: Lighthouse's simulated throttling applies no CPU slowdown inside a timespan
// (lighthouse/core/lib/emulation.js throttle() acts only for the devtools method), so each step's INP is the host's own,
// unthrottled, on both presets; the record says so. Each run keeps the benchmark index Lighthouse measured for its
// navigation, so a slow host can be told from a slow page.

import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

import { startFlow } from "lighthouse";
import desktopConfig from "lighthouse/core/config/desktop-config.js";

import {
  ALLOWED_FLOW_SKIPS,
  checkApiSlugs,
  checkRendered,
  FLOW_INP_BELOW,
  FLOW_RUNTIME_ERROR_REPLACEMENTS,
  FLOW_STEPS,
  flowLoadRun,
  judgeFlow,
  labStartPage,
  parseAuditArgs,
  PRESETS,
  FLOW_RUNS,
  recordHeader,
  replaceableRun,
  replacedRun,
  sourceDigestOfCheckout,
  writeReport,
} from "./audit-lib.mjs";
import { API_SLUGS, FLOW_ROUTE, NOT_AUDITED, routeFor } from "./a11y-routes.mjs";
import { isShown, launchAuditChrome, observePage } from "./audit-browser.mjs";

const require = createRequire(import.meta.url);
const LIGHTHOUSE_VERSION = require("lighthouse/package.json").version;
const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));
const INP_AUDIT = "interaction-to-next-paint";

function pause(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// One run of the flow on one preset: a fresh context, Lighthouse's navigation (its emulation and throttling), the
// rendered check and the load's own result, then one timespan per shown step. attempt counts from 1; replacedSoFar is the
// number of runs of this preset that were replaced. A run to replace gives { replaced } alone.
async function runFlowOnce(browser, options, preset, attempt, replacedSoFar) {
  const entry = routeFor(FLOW_ROUTE);
  const url = new URL(entry.path, options.base).toString();
  const context = await browser.createBrowserContext();
  const page = await context.newPage();
  const failedResponses = [];
  let status = 0;
  page.on("response", (response) => {
    if (response.url() === url && response.request().isNavigationRequest()) {
      status = response.status();
    }
    if (response.status() >= 400) {
      failedResponses.push({ method: response.request().method(), url: response.url(), status: response.status() });
    }
  });
  const problems = [];
  const presence = {};
  const timed = [];
  try {
    const flow = await startFlow(page, {
      name: `lesson flow (${preset}, run ${attempt})`,
      config: preset === "desktop" ? desktopConfig : undefined,
      flags: { logLevel: "error", blankPage: labStartPage(url) },
    });
    await flow.navigate(url, { name: "load" });
    const rendered = checkRendered(entry.expect, { ...(await observePage(page)), status, failedResponses },
      { siteOrigin: options.base, apiOrigin: options.api });
    problems.push(...rendered.problems.map((problem) => `did not render: ${problem}`));
    // FE-10: read before any step is timed, so a replaced run never holds an INP and no slow step is measured again.
    const load = flowLoadRun((await flow.createFlowResult()).steps.find((item) => item.name === "load")?.lhr, problems);
    if (replaceableRun(load, replacedSoFar, FLOW_RUNTIME_ERROR_REPLACEMENTS)) {
      return { replaced: replacedRun(attempt, load) };
    }
    problems.push(...load.own.map((problem) => `load: ${problem}`));
    if (!rendered.ok) {
      return { presence, inp: {}, problems, benchmarkIndex: null };
    }
    for (const step of FLOW_STEPS.filter((item) => item.presets.includes(preset))) {
      presence[step.name] = await isShown(page, step.selector);
      if (!presence[step.name]) {
        continue;
      }
      await flow.startTimespan({ name: step.name });
      await page.click(step.selector);
      await pause(1000);
      await flow.endTimespan();
      timed.push(step.name);
      if (step.name === "nav toggle" && (await isShown(page, step.selector))) {
        // Close the menu again outside the timespan, so it covers no later control.
        await page.click(step.selector);
        await pause(300);
      }
    }
    const result = await flow.createFlowResult();
    const inp = {};
    for (const name of timed) {
      const lhr = result.steps.find((item) => item.name === name)?.lhr;
      const value = lhr?.audits?.[INP_AUDIT]?.numericValue;
      inp[name] = typeof value === "number" && Number.isFinite(value) ? value : null;
      if (lhr?.runtimeError) {
        problems.push(`${name}: runtime error ${lhr.runtimeError.code}`);
      }
    }
    return { presence, inp, problems, benchmarkIndex: result.steps[0]?.lhr?.environment?.benchmarkIndex ?? null };
  } finally {
    await context.close().catch(() => undefined);
  }
}

async function main() {
  let options;
  try {
    options = parseAuditArgs(process.argv.slice(2));
  } catch (error) {
    console.error(error instanceof Error ? error.message : error);
    process.exit(2);
  }
  await checkApiSlugs(options.api, API_SLUGS);
  const launched = await launchAuditChrome();
  const runs = [];
  const replaced = [];
  try {
    for (const preset of PRESETS) {
      let attempt = 0;
      let replacedSoFar = 0;
      for (let run = 0; run < FLOW_RUNS; run += 1) {
        attempt += 1;
        let once = await runFlowOnce(launched.browser, options, preset, attempt, replacedSoFar);
        while (once.replaced) {
          replaced.push({ preset, ...once.replaced });
          console.log(`${preset} run ${attempt} ended in ${once.replaced.problem} with no load measurement; one more run replaces it`);
          replacedSoFar += 1;
          attempt += 1;
          once = await runFlowOnce(launched.browser, options, preset, attempt, replacedSoFar);
        }
        runs.push({ preset, run: attempt, ...once });
        console.log(`${preset} run ${attempt}: benchmarkIndex ${once.benchmarkIndex}; INP ${JSON.stringify(once.inp)}${once.problems.length ? `; ${once.problems.join("; ")}` : ""}`);
      }
    }
  } finally {
    await launched.close();
  }
  // Per step and preset: shown in any run, the INP of each run where it was timed, and the listed skip when its control
  // was shown in no run.
  const steps = [];
  for (const step of FLOW_STEPS) {
    for (const preset of step.presets) {
      const presetRuns = runs.filter((item) => item.preset === preset);
      const present = presetRuns.some((item) => item.presence[step.name] === true);
      const skipped = !present && step.name in ALLOWED_FLOW_SKIPS ? ALLOWED_FLOW_SKIPS[step.name] : null;
      const inp = presetRuns.filter((item) => step.name in item.inp).map((item) => item.inp[step.name]);
      steps.push({ name: step.name, preset, present, skipped, inp });
    }
  }
  const summary = judgeFlow(steps);
  const problems = runs.flatMap((item) => item.problems.map((problem) => `${item.preset} run ${item.run}: ${problem}`));
  const ok = summary.ok && problems.length === 0;
  const record = {
    ...recordHeader({
      tool: "lighthouse-flow",
      commit: options.commit,
      env: options.env,
      chrome: launched.version,
      toolVersion: LIGHTHOUSE_VERSION,
      digest: sourceDigestOfCheckout(REPO_ROOT),
      notAudited: NOT_AUDITED,
    }),
    route: FLOW_ROUTE,
    runs: FLOW_RUNS,
    presets: [...PRESETS],
    inpBelow: FLOW_INP_BELOW,
    budgetNote: "PD-107 lab bound, provisional (D-06). A lab INP is never AC-11-1 evidence.",
    skips: steps.filter((step) => step.skipped).map((step) => ({ name: step.name, preset: step.preset, reason: step.skipped })),
    reportOnly: options.reportOnly,
    ok,
    failures: [...summary.failures, ...problems],
    steps: summary.steps,
    measured: steps,
    // FE-10: each replaced run by its attempt, with its runtime error and its own values, as in the lab's record.
    replaced,
    // L81-1: the timespans run unthrottled; each run's benchmark index, from its navigation.
    timespansThrottled: false,
    benchmark: runs.map((item) => ({ preset: item.preset, run: item.run, benchmarkIndex: item.benchmarkIndex })),
  };
  const written = writeReport(options.out, "lighthouse-flow.json", record);
  for (const skip of record.skips) {
    console.log(`skipped ${skip.name} (${skip.preset}): ${skip.reason}`);
  }
  console.log(`\nLighthouse ${LIGHTHOUSE_VERSION} flow on ${launched.version}: record ${written}`);
  if (!ok) {
    console.error("\nflow failures:");
    for (const failure of record.failures) {
      console.error(`- ${failure}`);
    }
  }
  process.exit(ok || options.reportOnly ? 0 : 1);
}

main().catch((error) => {
  console.error(error instanceof Error ? error.stack ?? error.message : error);
  process.exit(2);
});
