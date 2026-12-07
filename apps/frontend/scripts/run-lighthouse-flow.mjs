// Phase 11 slice 11-C (design E8, plan C2): the Lighthouse user flow. On the lesson page, each listed step is one
// timespan around one click; INP is judged on the median of three runs per preset, < 200 ms (PD-107, provisional: D-06).
// A run without an INP value fails its step. The nav toggle runs at phone width only, where it is shown. The only
// allowed skip is chapter seek, printed with its reason, while the page has no chapter control (plan F23); if chapters
// appear, the skip fails and the step must run. One JSON record, written inside --out only.
//
// Usage: node ./scripts/run-lighthouse-flow.mjs --base-url http://localhost:3000 --api-url http://127.0.0.1:8000
//          --out <dir> --commit <ci-sha | sha> [--env ci|local] [--report-only]
// Exit 0 when every step passes (or with --report-only), 1 on a failure, 2 on a usage or start-up error.
// A lab INP is never AC-11-1 evidence (CT-10 is the field p75; plan C7, fence 3).
// Runner noise (lead finding N81-2; audit-lib.mjs): a step whose complete first set puts its median INP at or over the
// bound is judged again on one fresh set of its preset's runs (breachedFlowSteps, judgeFlow), measured only when the
// preset's first runs had no problem; every run of both sets stays in the record with the benchmark index Lighthouse
// measured for its navigation. The INP is observed, not simulated, so no CPU multiplier applies to it.

import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

import { startFlow } from "lighthouse";
import desktopConfig from "lighthouse/core/config/desktop-config.js";

import {
  ALLOWED_FLOW_SKIPS,
  breachedFlowSteps,
  checkApiSlugs,
  checkRendered,
  FLOW_INP_BELOW,
  FLOW_STEPS,
  judgeFlow,
  parseAuditArgs,
  PRESETS,
  recordHeader,
  RUNS,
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
// rendered check, then one timespan per shown step.
async function runFlowOnce(browser, options, preset, run) {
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
      name: `lesson flow (${preset}, run ${run + 1})`,
      config: preset === "desktop" ? desktopConfig : undefined,
      flags: { logLevel: "error" },
    });
    await flow.navigate(url, { name: "load" });
    const rendered = checkRendered(entry.expect, { ...(await observePage(page)), status, failedResponses },
      { siteOrigin: options.base, apiOrigin: options.api });
    if (!rendered.ok) {
      problems.push(...rendered.problems.map((problem) => `did not render: ${problem}`));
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

// Per step of one preset, from its first set: shown in any run, the INP of each run where it was timed, and the listed
// skip when its control was shown in no run.
function stepsOf(runs, preset) {
  const presetRuns = runs.filter((item) => item.preset === preset && item.set !== 2);
  return FLOW_STEPS.filter((step) => step.presets.includes(preset)).map((step) => {
    const present = presetRuns.some((item) => item.presence[step.name] === true);
    const skipped = !present && step.name in ALLOWED_FLOW_SKIPS ? ALLOWED_FLOW_SKIPS[step.name] : null;
    const inp = presetRuns.filter((item) => step.name in item.inp).map((item) => item.inp[step.name]);
    return { name: step.name, preset, present, skipped, inp };
  });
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
  const confirmations = new Map();
  try {
    for (const preset of PRESETS) {
      for (let run = 0; run < RUNS; run += 1) {
        const once = await runFlowOnce(launched.browser, options, preset, run);
        runs.push({ preset, run: run + 1, ...once });
        console.log(`${preset} run ${run + 1}: INP ${JSON.stringify(once.inp)}${once.problems.length ? `; ${once.problems.join("; ")}` : ""}`);
      }
      // N81-2, rule 2: one fresh set of this preset's runs for its breached steps, after a first set without a problem.
      const toConfirm = breachedFlowSteps(stepsOf(runs, preset));
      if (toConfirm.length && runs.filter((item) => item.preset === preset).every((item) => item.problems.length === 0)) {
        confirmations.set(preset, toConfirm.map((step) => step.name));
        console.log(`${preset}: ${toConfirm.map((step) => step.name).join(", ")} at or over ${FLOW_INP_BELOW} ms; one fresh set of ${RUNS} runs is measured`);
        for (let run = 0; run < RUNS; run += 1) {
          const once = await runFlowOnce(launched.browser, options, preset, RUNS + run);
          runs.push({ preset, run: run + 1, set: 2, ...once });
          console.log(`${preset} confirmation run ${run + 1}: INP ${JSON.stringify(once.inp)}${once.problems.length ? `; ${once.problems.join("; ")}` : ""}`);
        }
      }
    }
  } finally {
    await launched.close();
  }
  // Per step and preset: its first set (stepsOf) and, for a confirmed step, the INP of each fresh run where it was timed.
  const steps = PRESETS.flatMap((preset) => {
    const confirmed = new Set(confirmations.get(preset) ?? []);
    const fresh = runs.filter((item) => item.preset === preset && item.set === 2);
    return stepsOf(runs, preset).map((step) => ({
      ...step,
      confirmInp: confirmed.has(step.name) ? fresh.filter((item) => step.name in item.inp).map((item) => item.inp[step.name]) : null,
    }));
  });
  const summary = judgeFlow(steps);
  const problems = runs.flatMap((item) => item.problems.map((problem) => `${item.preset} ${item.set === 2 ? "confirmation " : ""}run ${item.run}: ${problem}`));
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
    runs: RUNS,
    presets: [...PRESETS],
    inpBelow: FLOW_INP_BELOW,
    budgetNote: "PD-107 lab bound, provisional (D-06). A lab INP is never AC-11-1 evidence.",
    skips: steps.filter((step) => step.skipped).map((step) => ({ name: step.name, preset: step.preset, reason: step.skipped })),
    reportOnly: options.reportOnly,
    ok,
    failures: [...summary.failures, ...problems],
    steps: summary.steps,
    measured: steps,
    // N81-2: every run of both sets with the benchmark index Lighthouse measured for its navigation.
    benchmark: runs.map((item) => ({ preset: item.preset, set: item.set ?? 1, run: item.run, benchmarkIndex: item.benchmarkIndex })),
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
