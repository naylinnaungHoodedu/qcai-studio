// Phase 11 slice 11-C (plan C7; design E7; F12): the layout check of the lesson video's status slot on a local
// production build. The lesson page is opened in each of the video's three states (forced by intercepting the range
// probe and media request: held, 206, 503), at 320, 360 and 390 px (the phone preset) and 1280 px (the desktop preset),
// each at the default root font and at 200%. The probe's answer is held until the slot, still "preparing", is scrolled
// to the middle of the viewport, so the change of state happens in view: a shift is reported only for what moves inside
// the viewport. Per cell it records the slot's height and every layout shift since the navigation began, with whether
// the video or the slot is among the shift's sources. The judge (audit-lib.mjs) requires
// one slot height per width and font across the states, and no shift that moves the video or the slot.
// The documentary panel is not exercised (plan F23, DI-192): its two-panel layout is covered by server render only. One
// JSON record, written inside --out only.
//
// Usage: node ./scripts/run-layout-check.mjs --base-url http://localhost:3000 --api-url http://127.0.0.1:8000
//          --out <dir> --commit <ci-sha | sha> [--env ci|local] [--report-only]
// Exit 0 when the check passes (or with --report-only), 1 when it fails, 2 on a usage or start-up error.

import { fileURLToPath } from "node:url";

import {
  checkApiSlugs,
  expectedLayoutCells,
  judgeLayoutCheck,
  parseAuditArgs,
  recordHeader,
  sourceDigestOfCheckout,
  writeReport,
} from "./audit-lib.mjs";
import { API_SLUGS, NOT_AUDITED, routeFor } from "./a11y-routes.mjs";
import { launchAuditChrome, openCell, renderedCheck, videoHandler } from "./audit-browser.mjs";

const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));
const LAYOUT_ROUTE = "/lessons/[slug]";
const THEME = "dark";
const QUIET_MS = 1000;
const PHONE_BELOW = 768;

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// In the page: the first slot's height, the root font, and every layout shift since the navigation began (the observer
// reads the buffered entries), each source marked when it is the video, the slot or inside the slot.
async function measure(page) {
  return page.evaluate(
    () =>
      new Promise((resolve) => {
        const entries = [];
        const observer = new PerformanceObserver((list) => entries.push(...list.getEntries()));
        observer.observe({ type: "layout-shift", buffered: true });
        setTimeout(() => {
          observer.disconnect();
          const describe = (node) => {
            if (!(node instanceof Element)) {
              return { node: node ? node.nodeName : null, videoOrSlot: false };
            }
            const classes = [...node.classList].slice(0, 3).map((name) => `.${name}`).join("");
            return {
              node: `${node.tagName.toLowerCase()}${classes}`,
              videoOrSlot: node.matches("video.lesson-video") || Boolean(node.closest(".video-status-slot")),
            };
          };
          const slot = document.querySelector(".video-status-slot");
          resolve({
            slotHeight: slot ? slot.getBoundingClientRect().height : null,
            rootFontPx: Number.parseFloat(getComputedStyle(document.documentElement).fontSize),
            shifts: entries.map((entry) => ({
              value: entry.value,
              hadRecentInput: entry.hadRecentInput,
              startTime: Math.round(entry.startTime),
              sources: (entry.sources ?? []).map((source) => describe(source.node)),
            })),
          });
        }, 250);
      }),
  );
}

async function runCell(browser, options, entry, expected) {
  let release = () => undefined;
  const released = new Promise((resolve) => {
    release = resolve;
  });
  const opened = await openCell(browser, {
    base: options.base,
    path: entry.path,
    theme: THEME,
    viewport: expected.width < PHONE_BELOW ? "phone" : "desktop",
    width: expected.width,
    rootFontSize: expected.rootFont === "100%" ? undefined : expected.rootFont,
    handlers: [videoHandler(expected.state, released)],
  });
  try {
    const rendered = await renderedCheck(opened.page, { theme: THEME, ...opened }, entry.expect, { siteOrigin: options.base, apiOrigin: options.api });
    const inView = await opened.page
      .waitForSelector(".video-status-slot.preparing", { timeout: 20000 })
      .then((slot) => slot.evaluate((element) => element.scrollIntoView({ block: "center" })))
      .then(() => true)
      .catch(() => false);
    await pause(QUIET_MS);
    release();
    const stateReached = inView && await opened.page
      .waitForSelector(`.video-status-slot.${expected.state}`, { timeout: 20000 })
      .then(() => true)
      .catch(() => false);
    await pause(QUIET_MS);
    return { ...expected, rendered, inView, stateReached, ...(await measure(opened.page)) };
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
  const entry = routeFor(LAYOUT_ROUTE);
  const launched = await launchAuditChrome();
  const cells = [];
  try {
    for (const expected of expectedLayoutCells()) {
      const cell = await runCell(launched.browser, options, entry, expected);
      cells.push(cell);
      console.log(
        `${cell.width} px | root ${cell.rootFont} | ${cell.state}: slot ${cell.slotHeight ?? "none"} px, ${cell.shifts.length} shifts${cell.rendered.ok ? "" : " (not rendered)"}`,
      );
    }
  } finally {
    await launched.close();
  }
  const summary = judgeLayoutCheck(cells);
  const record = {
    ...recordHeader({
      tool: "layout-check",
      commit: options.commit,
      env: options.env,
      chrome: launched.version,
      toolVersion: "scripted",
      digest: sourceDigestOfCheckout(REPO_ROOT),
      notAudited: [
        ...NOT_AUDITED,
        "a real video: the three states are forced by interception; playback and a decode error are not exercised",
        "lab layout only: a scripted check is never AC-11-1 evidence",
      ],
    }),
    route: LAYOUT_ROUTE,
    theme: THEME,
    reportOnly: options.reportOnly,
    ok: summary.ok,
    failures: summary.failures,
    cells,
  };
  const written = writeReport(options.out, "layout-check.json", record);
  console.log(`\nlayout check on ${launched.version}: ${cells.length} cells; ${summary.failures.length} failures; record ${written}`);
  if (!summary.ok) {
    console.error(`\nlayout check failures (${summary.failures.length}):`);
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
