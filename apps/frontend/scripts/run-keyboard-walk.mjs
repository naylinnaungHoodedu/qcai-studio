// Phase 11 slice 11-C (plan C2, C12): the scripted keyboard walk. Every served route on desktop and phone, and each
// interaction state on its own viewport, in one theme: Tab from the top of the page until focus leaves the page's
// controls or wraps to its first stop, recording each stop's role, accessible name, focus indicator, geometry and
// whether it is covered (entirely covered fails, WCAG 2.4.11; partly covered is recorded with what covers it); a cycle
// that does not pass the first stop is a trap. On the chat states the walk also closes
// the chat with Escape and with the close button and records whether focus returns to the launcher. One JSON record,
// written inside --out only.
//
// Usage: node ./scripts/run-keyboard-walk.mjs --base-url http://localhost:3000 --api-url http://127.0.0.1:8000
//          --out <dir> --commit <ci-sha | sha> [--env ci|local] [--report-only]
// Exit 0 when every walk passes (or with --report-only), 1 when one fails, 2 on a usage or start-up error.
// A scripted walk is never a person's keyboard record (plan fence 3, C12; DI-185).

import { fileURLToPath } from "node:url";

import { checkApiSlugs, judgeKeyboardWalk, parseAuditArgs, recordHeader, sourceDigestOfCheckout, writeReport } from "./audit-lib.mjs";
import {
  API_SLUGS,
  expectedWalkCells,
  FOCUS_RETURN_STATES,
  NOT_AUDITED,
  routeFor,
  STATES,
  VIEWPORTS,
  WALK_THEME,
} from "./a11y-routes.mjs";
import { applyState, describeFocus, handlersForState, launchAuditChrome, openCell, renderedCheck } from "./audit-browser.mjs";

const REPO_ROOT = fileURLToPath(new URL("../../../", import.meta.url));
export const MAX_STOPS = 600;

// Tab until focus leaves the page's controls (the body) or wraps to the first stop. A first Tab that lands on the body
// (focus was on an element that has since gone, so the next stop is past the end of the document) starts again from
// the top, as the browser does on the next Tab. Focus moving between the built-in controls of one element (a video's
// play, timeline and volume) stays on that element and is one stop. Any other revisit is a cycle that never reaches
// the first stop: a trap.
async function walkTabOrder(page) {
  const stops = [];
  const seen = new Map();
  let firstId = null;
  let lastId = null;
  let restarted = false;
  for (let count = 0; count < MAX_STOPS; count += 1) {
    await page.keyboard.press("Tab");
    const stop = await describeFocus(page);
    if (stop.atBody) {
      if (firstId === null && !restarted) {
        restarted = true;
        continue;
      }
      return { stops, ended: true, trap: false, restarted, end: "focus left the page's controls" };
    }
    if (stop.id === lastId) {
      continue;
    }
    lastId = stop.id;
    if (seen.has(stop.id)) {
      if (stop.id === firstId) {
        return { stops, ended: true, trap: false, restarted, end: "wrapped to the first stop" };
      }
      return { stops, ended: false, trap: true, restarted, end: `returned to stop ${seen.get(stop.id) + 1} without passing the first stop` };
    }
    if (firstId === null) {
      firstId = stop.id;
    }
    seen.set(stop.id, stops.length);
    const kept = { ...stop };
    delete kept.id;
    delete kept.atBody;
    stops.push(kept);
  }
  return { stops, ended: false, trap: false, restarted, end: `stopped after ${MAX_STOPS} Tab presses` };
}

async function launcherFocused(page) {
  await new Promise((resolve) => setTimeout(resolve, 300));
  return page.evaluate(() => Boolean(document.activeElement?.matches?.(".assistant-launcher")));
}

// Closes the open chat with Escape (focus in the message field), reopens it from the launcher with Enter and closes it
// with the close button; after each close, focus must be on the launcher (plan F15, C8).
async function checkFocusReturn(page) {
  const checks = [];
  try {
    await page.focus("#assistant-message");
    await page.keyboard.press("Escape");
    checks.push({ closedBy: "Escape", returned: await launcherFocused(page) });
  } catch (error) {
    checks.push({ closedBy: "Escape", returned: false, problem: error instanceof Error ? error.message.split("\n")[0] : String(error) });
  }
  try {
    await page.focus(".assistant-launcher");
    await page.keyboard.press("Enter");
    await page.waitForSelector(".assistant-close-button", { visible: true, timeout: 10000 });
    await page.focus(".assistant-close-button");
    await page.keyboard.press("Enter");
    checks.push({ closedBy: "close button", returned: await launcherFocused(page) });
  } catch (error) {
    checks.push({ closedBy: "close button", returned: false, problem: error instanceof Error ? error.message.split("\n")[0] : String(error) });
  }
  return checks;
}

async function walkCell(browser, options, cell) {
  const entry = routeFor(cell.route);
  const state = STATES.find((item) => item.name === cell.state) ?? null;
  const origins = { siteOrigin: options.base, apiOrigin: options.api };
  const opened = await openCell(browser, { base: options.base, path: entry.path, theme: WALK_THEME, viewport: cell.viewport, handlers: handlersForState(state) });
  const result = { ...cell, theme: WALK_THEME, status: opened.status };
  try {
    let rendered = await renderedCheck(opened.page, { theme: WALK_THEME, ...opened }, entry.expect, origins);
    if (rendered.ok && state) {
      try {
        await applyState(opened.page, state);
      } catch (error) {
        rendered = { ok: false, problems: [`the state could not be set: ${error instanceof Error ? error.message.split("\n")[0] : error}`] };
      }
      if (rendered.ok) {
        rendered = await renderedCheck(opened.page, { theme: WALK_THEME, ...opened }, entry.expect, origins);
      }
    }
    result.rendered = rendered;
    if (rendered.ok) {
      if (!state) {
        // A plain page starts from the top of the document, as a keyboard user arriving there does.
        await opened.page.evaluate(() => {
          (document.activeElement instanceof HTMLElement ? document.activeElement : null)?.blur();
          window.scrollTo(0, 0);
        });
      }
      Object.assign(result, await walkTabOrder(opened.page));
      if (FOCUS_RETURN_STATES.includes(cell.state)) {
        result.focusReturn = await checkFocusReturn(opened.page);
      }
    }
  } finally {
    await opened.context.close().catch(() => undefined);
  }
  return result;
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
  const walks = [];
  try {
    for (const cell of expectedWalkCells()) {
      const walk = await walkCell(launched.browser, options, cell);
      walks.push(walk);
      const verdict = walk.rendered?.ok
        ? `${walk.stops.length} stops, ${walk.trap ? "TRAP" : walk.end}${walk.focusReturn ? `, focus return ${JSON.stringify(walk.focusReturn.map((item) => item.returned))}` : ""}`
        : `NOT RENDERED: ${walk.rendered?.problems.join("; ")}`;
      console.log(`${cell.route} | ${cell.state} | ${cell.viewport}: ${verdict}`);
    }
  } finally {
    await launched.close();
  }
  const summary = judgeKeyboardWalk(walks, expectedWalkCells(), { focusReturnStates: [...FOCUS_RETURN_STATES] });
  const record = {
    ...recordHeader({
      tool: "keyboard-walk",
      commit: options.commit,
      env: options.env,
      chrome: launched.version,
      toolVersion: "scripted",
      digest: sourceDigestOfCheckout(REPO_ROOT),
      notAudited: [
        ...NOT_AUDITED,
        "a person's keyboard, screen reader or zoom pass: a scripted walk is never a human record (DI-185)",
      ],
    }),
    theme: WALK_THEME,
    viewports: Object.fromEntries(Object.entries(VIEWPORTS).map(([name, size]) => [name, `${size.width}x${size.height}`])),
    maxStops: MAX_STOPS,
    reportOnly: options.reportOnly,
    ok: summary.ok,
    failures: summary.failures,
    walks,
  };
  const written = writeReport(options.out, "keyboard-walk.json", record);
  console.log(`\nkeyboard walk on ${launched.version}: ${walks.length} walks; ${summary.failures.length} failures; record ${written}`);
  if (!summary.ok) {
    console.error(`\nkeyboard walk failures (${summary.failures.length}):`);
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
