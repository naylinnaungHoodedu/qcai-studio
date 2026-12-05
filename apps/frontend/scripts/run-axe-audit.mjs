// Phase 11 slice 11-C (design E10, plan C2): the axe-core audit of every served route in both themes on desktop and
// phone, and of each interaction state in both themes. One JSON record per run, written inside --out only (PD-108).
//
// Usage: node ./scripts/run-axe-audit.mjs --base-url http://localhost:3000 --api-url http://127.0.0.1:8000
//          --out <dir> --commit <ci-sha | sha> [--env ci|local] [--report-only]
// Exit 0 when the summary passes (or with --report-only), 1 when it fails, 2 on a usage or start-up error.
// A summary with no critical violation is never "zero critical accessibility issues" (plan fence 3).

import { fileURLToPath } from "node:url";

import { AXE_TAGS, checkApiSlugs, parseAuditArgs, recordHeader, sourceDigestOfCheckout, summarizeAxe, writeReport } from "./audit-lib.mjs";
import { API_SLUGS, expectedAxeCells, NOT_AUDITED, routeFor, servedRoutes, STATES, THEMES, unservedRoutes, VIEWPORTS } from "./a11y-routes.mjs";
import { applyState, AXE_VERSION, handlersForState, launchAuditChrome, openCell, renderedCheck, runAxe } from "./audit-browser.mjs";

const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));

async function auditCell(browser, options, cell) {
  const entry = routeFor(cell.route);
  const state = STATES.find((item) => item.name === cell.state) ?? null;
  const origins = { siteOrigin: options.base, apiOrigin: options.api };
  const opened = await openCell(browser, { base: options.base, path: entry.path, theme: cell.theme, viewport: cell.viewport, handlers: handlersForState(state) });
  const result = { ...cell, status: opened.status };
  try {
    let rendered = await renderedCheck(opened.page, { ...cell, ...opened }, entry.expect, origins);
    if (rendered.ok && state) {
      try {
        await applyState(opened.page, state);
      } catch (error) {
        rendered = { ok: false, problems: [`the state could not be set: ${error instanceof Error ? error.message.split("\n")[0] : error}`] };
      }
      if (rendered.ok) {
        rendered = await renderedCheck(opened.page, { ...cell, ...opened }, entry.expect, origins);
      }
    }
    result.rendered = rendered;
    if (rendered.ok) {
      const axe = await runAxe(opened.page);
      result.axeVersion = axe.version;
      result.violations = axe.violations;
      result.incomplete = axe.incomplete;
    }
  } finally {
    await opened.context.close().catch(() => undefined);
  }
  return result;
}

async function checkUnserved(browser, options) {
  const checks = [];
  for (const entry of unservedRoutes()) {
    const opened = await openCell(browser, { base: options.base, path: entry.path, theme: THEMES[0], viewport: "desktop" });
    try {
      const rendered = await renderedCheck(opened.page, { theme: THEMES[0], ...opened }, entry.expect, { siteOrigin: options.base, apiOrigin: options.api });
      checks.push({ route: entry.template, reason: entry.reason, status: opened.status, rendered });
    } finally {
      await opened.context.close().catch(() => undefined);
    }
  }
  return checks;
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
  const cells = [];
  let unserved = [];
  try {
    for (const expected of expectedAxeCells()) {
      const result = await auditCell(launched.browser, options, expected);
      cells.push(result);
      const verdict = result.rendered?.ok ? `${result.violations.length} violations, ${result.incomplete.length} incomplete` : `NOT RENDERED: ${result.rendered?.problems.join("; ")}`;
      console.log(`${expected.route} | ${expected.theme} | ${expected.viewport} | ${expected.state}: ${verdict}`);
    }
    unserved = await checkUnserved(launched.browser, options);
  } finally {
    await launched.close();
  }
  // Dispositions and contrast pairs are empty until the gate is turned on (plan C10): every critical incomplete and
  // every color-contrast incomplete is then a listed failure, reported here.
  const summary = summarizeAxe(cells, { expected: expectedAxeCells(), dispositions: [], contrastPairs: [] });
  for (const check of unserved) {
    if (!check.rendered.ok) {
      summary.ok = false;
      summary.failures.push(`${check.route}: ${check.rendered.problems.join("; ")}`);
    }
  }
  const record = {
    ...recordHeader({
      tool: "axe-core",
      commit: options.commit,
      env: options.env,
      chrome: launched.version,
      toolVersion: AXE_VERSION,
      digest: sourceDigestOfCheckout(REPO_ROOT),
      notAudited: NOT_AUDITED,
    }),
    tags: [...AXE_TAGS],
    themes: [...THEMES],
    viewports: Object.fromEntries(Object.entries(VIEWPORTS).map(([name, size]) => [name, `${size.width}x${size.height}`])),
    routes: servedRoutes().map((entry) => ({ template: entry.template, path: entry.path })),
    states: STATES.map((state) => ({ name: state.name, route: state.route, viewport: state.viewport })),
    unserved: unserved.map((check) => ({ route: check.route, reason: check.reason, ok: check.rendered.ok, problems: check.rendered.problems })),
    reportOnly: options.reportOnly,
    ok: summary.ok,
    failures: summary.failures,
    cells: summary.cells,
    counts: summary.counts,
    serious: summary.serious,
    criticalIncompletes: summary.criticalIncompletes,
    contrastIncompletes: summary.contrastIncompletes,
    entries: summary.entries,
  };
  const written = writeReport(options.out, "axe.json", record);
  console.log(`\naxe ${AXE_VERSION} on ${launched.version}: ${summary.cells.audited} of ${summary.cells.expected} cells audited; ` +
    `violations ${JSON.stringify(summary.counts.violations)}; incomplete ${JSON.stringify(summary.counts.incomplete)}; record ${written}`);
  if (!summary.ok) {
    console.error(`\naxe audit failures (${summary.failures.length}):`);
    for (const failure of summary.failures.slice(0, 200)) {
      console.error(`- ${failure}`);
    }
  }
  process.exit(summary.ok || options.reportOnly ? 0 : 1);
}

main().catch((error) => {
  console.error(error instanceof Error ? error.stack ?? error.message : error);
  process.exit(2);
});
