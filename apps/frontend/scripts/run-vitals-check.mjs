// Phase 11 slice 11-C (plan C4; design E6a; PD-109, PD-113): the browser check of the strict web-vitals reporter on a
// local production build. Two documents of the lesson page, opened at phone width:
//   A. a hard load, two in-app (soft) navigations, hide, show, one interaction, hide: every sample is the document
//      load's (route template and phone form factor of the load), no sample has a dropped navigation type, and each
//      metric has exactly one id;
//   B. a hard load, hide, show, a layout shift, a resize to desktop width (across 768 px), hide: CLS is sent again
//      under the same id with a larger value and still the phone form factor.
// Every sample carries the audited build id and reaches the API, which must accept it. "Hide" and "show" are a
// visibilitychange with the document's visibility overridden; a real tab switch is not exercised, and the record says
// so. One JSON record, written inside --out only.
//
// Usage: node ./scripts/run-vitals-check.mjs --base-url http://localhost:3000 --api-url http://127.0.0.1:8000
//          --out <dir> --commit <ci-sha | sha> [--env ci|local] [--report-only]
// Exit 0 when the check passes (or with --report-only), 1 when it fails, 2 on a usage or start-up error.

import { fileURLToPath } from "node:url";

import { checkApiSlugs, judgeVitalsCheck, parseAuditArgs, recordHeader, sourceDigestOfCheckout, writeReport } from "./audit-lib.mjs";
import { API_SLUGS, NOT_AUDITED, routeFor, THEME_STORAGE_KEY, VIEWPORTS } from "./a11y-routes.mjs";
import { launchAuditChrome, renderedCheck } from "./audit-browser.mjs";

const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));
// The page both documents load, opened at phone width (the form factor every sample must keep), and the API path the
// reporter posts to.
const VITALS_ROUTE = "/lessons/[slug]";
const VITALS_PATH = "/analytics/public-web-vitals";
const QUIET_MS = 1500;
const SOFT_LINKS = ['footer a[href="/modules"]', 'footer a[href="/syllabus"]'];

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function openDocument(browser, options, entry) {
  const context = await browser.createBrowserContext();
  const page = await context.newPage();
  await page.setViewport({ ...VIEWPORTS.phone });
  await page.evaluateOnNewDocument((key) => {
    try {
      window.localStorage.setItem(key, "dark");
    } catch {
      // Storage refused: the theme does not matter to this check.
    }
  }, THEME_STORAGE_KEY);
  const samples = [];
  const failedResponses = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname.endsWith(VITALS_PATH)) {
      let body = null;
      try {
        body = JSON.parse(request.postData() ?? "null");
      } catch {
        body = { unparsable: true };
      }
      samples.push({ request, body, status: null });
    }
  });
  page.on("response", (response) => {
    const sample = samples.find((item) => item.request === response.request());
    if (sample) {
      sample.status = response.status();
    } else if (response.status() >= 400) {
      failedResponses.push({ method: response.request().method(), url: response.url(), status: response.status() });
    }
  });
  const response = await page.goto(new URL(entry.path, options.base).toString(), { waitUntil: "load", timeout: 90000 });
  await pause(QUIET_MS);
  const opened = { context, page, status: response?.status() ?? 0, failedResponses };
  const rendered = await renderedCheck(page, { theme: "dark", ...opened }, entry.expect, { siteOrigin: options.base, apiOrigin: options.api });
  return { ...opened, samples, rendered };
}

async function setHidden(page, hidden) {
  await page.evaluate((value) => {
    if (value) {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
      Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
    } else {
      delete document.visibilityState;
      delete document.hidden;
    }
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
  await pause(QUIET_MS);
}

async function softNavigate(page, selector) {
  const before = await page.evaluate(() => ({ documents: performance.getEntriesByType("navigation").length, marker: (window.__qcaiVitalsDocument ??= Math.random()) }));
  await page.click(selector);
  await page.waitForFunction((href) => window.location.pathname === href, { timeout: 30000 }, new URL(await page.$eval(selector, (link) => link.href)).pathname);
  await pause(QUIET_MS);
  const after = await page.evaluate(() => ({ documents: performance.getEntriesByType("navigation").length, marker: window.__qcaiVitalsDocument ?? null }));
  return { selector, path: await page.evaluate(() => window.location.pathname), soft: after.marker === before.marker && after.documents === before.documents };
}

function keep(samples) {
  return samples.map((item) => ({ body: item.body, status: item.status }));
}

async function documentA(browser, options, entry) {
  const opened = await openDocument(browser, options, entry);
  const steps = [];
  try {
    if (opened.rendered.ok) {
      for (const selector of SOFT_LINKS) {
        steps.push({ step: "soft navigation", ...(await softNavigate(opened.page, selector)) });
      }
      await setHidden(opened.page, true);
      steps.push({ step: "hide" });
      await setHidden(opened.page, false);
      steps.push({ step: "show" });
      await opened.page.click(".theme-toggle");
      await pause(QUIET_MS);
      steps.push({ step: "interaction", selector: ".theme-toggle" });
      await setHidden(opened.page, true);
      steps.push({ step: "hide" });
    }
    const softNavigationEntries = await opened.page.evaluate(() => PerformanceObserver.supportedEntryTypes?.includes("soft-navigation") ?? false);
    return { name: "A", rendered: opened.rendered, steps, softNavigationEntries, samples: keep(opened.samples) };
  } finally {
    await opened.context.close().catch(() => undefined);
  }
}

async function documentB(browser, options, entry) {
  const opened = await openDocument(browser, options, entry);
  const steps = [];
  try {
    if (opened.rendered.ok) {
      await setHidden(opened.page, true);
      steps.push({ step: "hide" });
      await setHidden(opened.page, false);
      steps.push({ step: "show" });
      // A shift with no recent input: a block inserted above the content, the page scrolled to the top.
      await opened.page.evaluate(() => {
        window.scrollTo(0, 0);
        const block = document.createElement("div");
        block.style.height = "240px";
        document.querySelector("#main-content")?.prepend(block);
      });
      await pause(QUIET_MS);
      steps.push({ step: "layout shift" });
      // Only the size changes: a change of isMobile or hasTouch makes puppeteer reload the page, which would end the
      // document instead of resizing it (a rotation or a window resize keeps the document).
      await opened.page.setViewport({ ...VIEWPORTS.phone, width: VIEWPORTS.desktop.width, height: VIEWPORTS.desktop.height });
      await pause(QUIET_MS);
      const resized = await opened.page.evaluate(() => ({ width: window.innerWidth, documents: performance.getEntriesByType("navigation").length }));
      steps.push({ step: "resize", width: resized.width, sameDocument: resized.documents === 1 });
      await setHidden(opened.page, true);
      steps.push({ step: "hide" });
    }
    return { name: "B", rendered: opened.rendered, steps, samples: keep(opened.samples) };
  } finally {
    await opened.context.close().catch(() => undefined);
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
  const entry = routeFor(VITALS_ROUTE);
  const launched = await launchAuditChrome();
  const documents = [];
  try {
    documents.push(await documentA(launched.browser, options, entry));
    documents.push(await documentB(launched.browser, options, entry));
  } finally {
    await launched.close();
  }
  const summary = judgeVitalsCheck(documents, { commit: options.commit, route: VITALS_ROUTE, formFactor: "mobile" });
  for (const document of documents) {
    console.log(`document ${document.name}: ${document.samples.length} samples (${document.samples.map((item) => `${item.body?.metric_name}:${item.status}`).join(", ")})`);
  }
  const record = {
    ...recordHeader({
      tool: "vitals-check",
      commit: options.commit,
      env: options.env,
      chrome: launched.version,
      toolVersion: "scripted",
      digest: sourceDigestOfCheckout(REPO_ROOT),
      notAudited: [
        ...NOT_AUDITED,
        "a real tab switch, back-forward-cache restore or browser-reported soft navigation: hide and show are a simulated visibilitychange",
        "field data: a scripted check is never AC-11-1 evidence",
      ],
    }),
    route: VITALS_ROUTE,
    reportOnly: options.reportOnly,
    ok: summary.ok,
    failures: summary.failures,
    documents,
  };
  const written = writeReport(options.out, "vitals-check.json", record);
  console.log(`\nvitals check on ${launched.version}: ${summary.failures.length} failures; record ${written}`);
  if (!summary.ok) {
    console.error(`\nvitals check failures (${summary.failures.length}):`);
    for (const failure of summary.failures) {
      console.error(`- ${failure}`);
    }
  }
  process.exit(summary.ok || options.reportOnly ? 0 : 1);
}

main().catch((error) => {
  console.error(error instanceof Error ? error.stack ?? error.message : error);
  process.exit(2);
});
