// Phase 11 slice 11-C (plan C2): the browser side shared by the axe runner, the user flow and the keyboard walk.
// Chrome is the installed one (chrome-launcher finds it, or CHROME_PATH names it); nothing is downloaded. puppeteer-core
// connects to it. Every launch carries the resolver rule that sends the production hosts nowhere (design E9), so a
// hard-coded preconnect or a missed fallback cannot reach production. The site's CSP is never relaxed: axe is injected
// by a DevTools evaluation, and no runner asks DevTools to bypass the page CSP.
//
// Each cell is a fresh browser context (signed out, empty storage). The theme is written to localStorage before any
// document loads, because the layout applies it before the first paint (plan F20). Interception answers only the
// requests a state names, with synthetic data: no model call, no licensed text, no real media.

import { createRequire } from "node:module";

import * as chromeLauncher from "chrome-launcher";
import puppeteer from "puppeteer-core";
import { pageFunctions } from "lighthouse/core/lib/page-functions.js";

import { AXE_TAGS, CHROME_FLAGS, FOCUS_WITHIN_DEPTH, checkRendered, focusWithinIndicator } from "./audit-lib.mjs";
import { ERROR_BOUNDARY_H1, NOT_FOUND_H1, THEME_STORAGE_KEY, VIEWPORTS } from "./a11y-routes.mjs";

const require = createRequire(import.meta.url);
const AXE_SOURCE = require("axe-core").source;
export const AXE_VERSION = require("axe-core/package.json").version;

export async function launchAuditChrome() {
  const chrome = await chromeLauncher.launch({ chromeFlags: [...CHROME_FLAGS] });
  const browser = await puppeteer.connect({ browserURL: `http://127.0.0.1:${chrome.port}`, defaultViewport: null });
  const version = await browser.version();
  return {
    chrome,
    browser,
    version,
    async close() {
      await browser.disconnect().catch(() => undefined);
      await chrome.kill();
    },
  };
}

// Lead finding N81-2 (CPU_CALIBRATION in audit-lib.mjs): the host CPU, read with Lighthouse's own benchmark (the page
// function Lighthouse evaluates before each navigation for lhr.environment.benchmarkIndex), `count` times in one blank
// page of a fresh context of the audit browser, before any lab page is opened.
export async function measureBenchmarkIndex(browser, count) {
  const context = await browser.createBrowserContext();
  try {
    const page = await context.newPage();
    const readings = [];
    for (let reading = 0; reading < count; reading += 1) {
      readings.push(await page.evaluate(pageFunctions.computeBenchmarkIndex));
    }
    return readings;
  } finally {
    await context.close().catch(() => undefined);
  }
}

// A state's request handlers: each returns null (not mine), { hold: true } (never answered) or { respond } (synthetic).
export const SYNTHETIC_CHAT_REPLY = Object.freeze({
  answer:
    "Synthetic audit answer [1] [2]. It stands in for a tutor reply so the chat's answer state can be audited without a model call.",
  citations: [
    {
      chunk_id: "audit-chunk-1",
      span_id: null,
      source_title: "Synthetic audit source one",
      source_kind: "document",
      section_title: "Synthetic section one",
      excerpt: "Synthetic excerpt one.",
      timestamp_label: null,
      provisional: false,
    },
    {
      chunk_id: "audit-chunk-2",
      span_id: null,
      source_title: "Synthetic audit source two",
      source_kind: "document",
      section_title: "Synthetic section two",
      excerpt: "Synthetic excerpt two.",
      timestamp_label: null,
      provisional: true,
    },
  ],
  retrieval_mode: "synthetic",
  provider: "anthropic",
  model: "synthetic-audit-model",
  grounded: true,
  thread_id: null,
  turn_id: null,
  decision: "answer",
  decision_reason: null,
  evidence: {
    panel_schema: "evidence-panel-v1",
    decision: "answer",
    labels: ["lexically_screened"],
    degraded: ["citations_provisional"],
    spans: [
      { span_id: `span-${"a".repeat(64)}`, label: "Synthetic passage one", resolvable: false },
      { span_id: `span-${"b".repeat(64)}`, label: "Synthetic passage two", resolvable: false },
    ],
    verdict: "no-verdict",
    conflicts: null,
  },
});

function pathOf(request) {
  try {
    return new URL(request.url()).pathname;
  } catch {
    return "";
  }
}

const json = (status, body) => ({ respond: { status, contentType: "application/json", body: JSON.stringify(body) } });

export function chatReplyHandler(request) {
  return request.method() === "POST" && pathOf(request).endsWith("/assistant/chat") ? json(200, SYNTHETIC_CHAT_REPLY) : null;
}

export function supportErrorHandler(request) {
  return request.method() === "POST" && pathOf(request).endsWith("/support/requests")
    ? json(422, { detail: "Synthetic audit refusal: the support request was not sent." })
    : null;
}

// The lesson video's range probe and media request (video-panel.tsx): held (preparing), 206 (ready; the media request
// that follows is held, so no decode error ends the state) or 503 (error). With a release promise (plan C7's layout
// check), the answer that ends "preparing" waits for it, so the change of state happens when the runner chooses.
export function videoHandler(mode, release = null) {
  let probed = false;
  const answer = (respond) => (release ? { deferred: release.then(() => respond) } : { respond });
  return (request) => {
    if (!pathOf(request).startsWith("/api/backend/source-assets/")) {
      return null;
    }
    if (mode === "preparing") {
      return { hold: true };
    }
    if (mode === "error") {
      return answer({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "Synthetic audit outage." }) });
    }
    if (!probed && (request.headers().range ?? "") === "bytes=0-1023") {
      probed = true;
      return answer({
        status: 206,
        headers: { "Content-Range": "bytes 0-1023/1048576", "Accept-Ranges": "bytes" },
        contentType: "video/mp4",
        body: Buffer.alloc(1024),
      });
    }
    return { hold: true };
  };
}

export function handlersForState(state) {
  if (!state) {
    return [];
  }
  if (state.video) {
    return [videoHandler(state.video)];
  }
  if (state.name === "chat open, one answer") {
    return [chatReplyHandler];
  }
  if (state.name === "support form with errors") {
    return [supportErrorHandler];
  }
  return [];
}

async function settle(page, timeout = 15000) {
  await page.waitForNetworkIdle({ idleTime: 500, timeout }).catch(() => undefined);
}

// Opens one cell: a fresh context, the viewport, the theme before load, the state's interception; collects every failed
// response that was not synthetic. Returns { context, page, status, failedResponses }.
export async function openCell(browser, { base, path, theme, viewport, handlers = [], width, rootFontSize }) {
  const context = await browser.createBrowserContext();
  const page = await context.newPage();
  // Plan C7: the layout check opens a preset at another width (the preset's mobile and touch flags kept).
  await page.setViewport({ ...VIEWPORTS[viewport], ...(width ? { width } : {}) });
  await page.evaluateOnNewDocument(
    (key, value) => {
      try {
        window.localStorage.setItem(key, value);
      } catch {
        // Storage refused: the page keeps its default theme, and the record would show it.
      }
    },
    THEME_STORAGE_KEY,
    theme,
  );
  if (rootFontSize) {
    // Plan C7: a larger root font, as a reader's browser setting gives it, set on <html> as soon as it exists, before the
    // stylesheets apply (through the CSSOM, so the site's CSP is untouched).
    await page.evaluateOnNewDocument((size) => {
      const apply = () => {
        if (!document.documentElement) {
          return false;
        }
        document.documentElement.style.fontSize = size;
        return true;
      };
      if (!apply()) {
        new MutationObserver((_, observer) => {
          if (apply()) {
            observer.disconnect();
          }
        }).observe(document, { childList: true });
      }
    }, rootFontSize);
  }
  const failedResponses = [];
  const synthetic = new WeakSet();
  page.on("response", (response) => {
    if (response.status() >= 400 && !synthetic.has(response.request())) {
      failedResponses.push({ method: response.request().method(), url: response.url(), status: response.status() });
    }
  });
  if (handlers.length) {
    await page.setRequestInterception(true);
    page.on("request", (request) => {
      if (request.isInterceptResolutionHandled()) {
        return;
      }
      for (const handler of handlers) {
        const action = handler(request);
        if (action) {
          synthetic.add(request);
          if (action.respond) {
            void request.respond(action.respond);
          } else if (action.deferred) {
            void action.deferred.then((respond) => request.respond(respond)).catch(() => undefined);
          }
          return;
        }
      }
      void request.continue();
    });
  }
  const response = await page.goto(new URL(path, base).toString(), { waitUntil: "load", timeout: 90000 });
  await settle(page);
  return { context, page, status: response?.status() ?? 0, failedResponses };
}

export async function observePage(page) {
  return page.evaluate(
    (notFoundH1, errorH1) => {
      const text = (element) => (element.textContent || "").replace(/\s+/g, " ").trim();
      const h1s = [...document.querySelectorAll("h1")].map(text);
      return {
        h1s,
        notFoundPanel: Boolean(document.querySelector(".not-found-panel")) || h1s.includes(notFoundH1),
        pageErrorPanel: [...document.querySelectorAll(".section-block > .eyebrow")].some((element) => text(element) === "Unavailable"),
        errorBoundary: h1s.includes(errorH1),
        theme: document.documentElement.dataset.theme ?? null,
      };
    },
    NOT_FOUND_H1,
    ERROR_BOUNDARY_H1,
  );
}

export async function renderedCheck(page, cell, expect, origins) {
  const observed = { ...(await observePage(page)), status: cell.status, failedResponses: cell.failedResponses };
  const verdict = checkRendered(expect, observed, origins);
  if (observed.theme !== null && cell.theme && observed.theme !== cell.theme) {
    verdict.ok = false;
    verdict.problems.push(`theme ${observed.theme}, expected ${cell.theme}`);
  }
  return verdict;
}

async function clickAndWait(page, selector, waitFor) {
  await page.waitForSelector(selector, { visible: true, timeout: 20000 });
  await page.click(selector);
  if (waitFor) {
    await page.waitForSelector(waitFor, { timeout: 20000 });
  }
  await settle(page, 5000);
}

// Sets a named state on an open page. Throws when the state cannot be reached, which fails the cell.
export async function applyState(page, state) {
  switch (state.name) {
    case "chat open, empty":
    case "chat open on phone":
      await clickAndWait(page, ".assistant-launcher", "#teaching-assistant-panel");
      return;
    case "chat open, one answer":
      await clickAndWait(page, ".assistant-launcher", "#teaching-assistant-panel");
      await page.type("#assistant-message", "Synthetic audit question about NISQ constraints.");
      await page.click(".assistant-compose button[type=submit]");
      await page.waitForSelector(".assistant-transcript .assistant-citation-list", { timeout: 20000 });
      await settle(page, 5000);
      return;
    case "builder node selected":
      await clickAndWait(page, ".builder-node-tray .builder-node", ".builder-node-tray .builder-node.is-selected");
      return;
    case "quiz answered": {
      await page.waitForSelector(".quiz-card input[type=radio]", { visible: true, timeout: 20000 });
      await page.click(".quiz-card input[type=radio]");
      await page.waitForFunction(() => [...document.querySelectorAll(".button-row .primary-button")]
        .some((button) => button.textContent?.trim() === "Save attempt" && !button.hasAttribute("disabled")), { timeout: 20000 });
      await page.evaluate(() => {
        const button = [...document.querySelectorAll(".button-row .primary-button")].find((item) => item.textContent?.trim() === "Save attempt");
        (button instanceof HTMLButtonElement ? button : null)?.click();
      });
      await page.waitForSelector(".quiz-result", { timeout: 20000 });
      await settle(page, 5000);
      return;
    }
    case "support form with errors":
      await page.waitForSelector(".support-intake-form", { visible: true, timeout: 20000 });
      await page.type(".support-intake-form input[name=name]", "audit-runner");
      await page.type(".support-intake-form input[name=email]", "audit-runner@example.test");
      await page.type(".support-intake-form textarea[name=message]", "Synthetic audit message; the runner refuses it before it reaches the API.");
      await page.click(".support-intake-form button[type=submit]");
      await page.waitForSelector(".support-intake-form .error-banner", { timeout: 20000 });
      return;
    case "nav open on phone":
      await clickAndWait(page, ".site-nav-toggle", ".site-nav-toggle[aria-expanded=true]");
      return;
    case "lesson video preparing":
      await page.waitForSelector(".video-status-slot.preparing", { timeout: 20000 });
      return;
    case "lesson video ready":
      await page.waitForSelector(".video-status-slot.ready", { timeout: 20000 });
      return;
    case "lesson video error":
      await page.waitForSelector(".video-status-slot.error", { timeout: 20000 });
      return;
    default:
      throw new Error(`Unknown state ${state.name}.`);
  }
}

// Whether a control is on the page and shown (not display:none, not zero-sized, not hidden).
export async function isShown(page, selector) {
  return page.evaluate((query) => {
    const element = document.querySelector(query);
    if (!element) {
      return false;
    }
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== "none" && style.visibility !== "hidden" && rect.width > 0 && rect.height > 0;
  }, selector);
}

// The focused element as one keyboard-walk stop: a page-local id (to see a revisit), a short selector (tag, id and
// classes; no text), the indicator (outline or box shadow while focused) and its geometry, and whether another element
// covers its centre or it lies outside the viewport. It is measured once the page has settled: the site scrolls
// smoothly and the skip link slides in, so the scroll position and the element's box must be unchanged for three
// frames (at most 1.5 s) first. The accessible role and name come from Chrome's accessibility tree. Returns
// { atBody: true } when focus is on the body (it left the page's controls).
export async function describeFocus(page) {
  const handle = await page.evaluateHandle(() => document.activeElement);
  try {
    await page.evaluate(async (element) => {
      if (!element || element === document.body || element === document.documentElement) {
        return;
      }
      const frame = () => new Promise((resolve) => requestAnimationFrame(() => resolve(undefined)));
      const deadline = performance.now() + 1500;
      let last = "";
      let stable = 0;
      while (stable < 3 && performance.now() < deadline) {
        await frame();
        const rect = element.getBoundingClientRect();
        const key = `${window.scrollX},${window.scrollY},${rect.left},${rect.top},${rect.width},${rect.height}`;
        stable = key === last ? stable + 1 : 0;
        last = key;
      }
    }, handle);
    const stop = await page.evaluate((element, depth) => {
      if (!element || element === document.body || element === document.documentElement) {
        return { atBody: true };
      }
      const ids = (window.__qcaiWalkIds ??= { next: 1, map: new WeakMap() });
      if (!ids.map.has(element)) {
        ids.map.set(element, ids.next);
        ids.next += 1;
      }
      const style = getComputedStyle(element);
      const rect = element.getBoundingClientRect();
      const transparent = (color) => color === "transparent" || /rgba\([^)]*,\s*0\)$/.test(color);
      const outlineWidth = Number.parseFloat(style.outlineWidth) || 0;
      const outline = style.outlineStyle !== "none" && outlineWidth > 0 && !transparent(style.outlineColor);
      const shadow = Boolean(style.boxShadow) && style.boxShadow !== "none";
      const sized = rect.width > 0 && rect.height > 0;
      const inView = rect.bottom > 0 && rect.right > 0 && rect.top < window.innerHeight && rect.left < window.innerWidth;
      // WCAG 2.4.11 (AA): focus is obscured when the element is entirely hidden by author content. Five points (the
      // centre and each corner, 1 px inside, clipped to the viewport) are hit-tested: none on the element = entirely
      // covered (fails), some = partly covered (recorded only; 2.4.12 is AAA). A rounded corner is not painted, so a
      // point there would hit what lies beneath (the pill-shaped skip link read as partly covered): each corner point
      // moves inside its curve, r(1 - 1/sqrt 2) further in, with r the larger of the corner's two radii (a percentage
      // taken of the box's width or height), capped at half the box (plan C8).
      const clampX = (value) => Math.min(Math.max(value, 0), window.innerWidth - 1);
      const clampY = (value) => Math.min(Math.max(value, 0), window.innerHeight - 1);
      const length = (value, size) => (value.endsWith("%") ? (Number.parseFloat(value) / 100) * size : Number.parseFloat(value)) || 0;
      const corner = (radii) => {
        const [horizontal, vertical = horizontal] = radii.trim().split(/\s+/);
        const radius = Math.min(Math.max(length(horizontal, rect.width), length(vertical, rect.height)), rect.width / 2, rect.height / 2);
        return 1 + Math.max(0, radius) * (1 - Math.SQRT1_2);
      };
      const topLeft = corner(style.borderTopLeftRadius);
      const topRight = corner(style.borderTopRightRadius);
      const bottomLeft = corner(style.borderBottomLeftRadius);
      const bottomRight = corner(style.borderBottomRightRadius);
      const points = [
        [rect.left + rect.width / 2, rect.top + rect.height / 2],
        [rect.left + topLeft, rect.top + topLeft],
        [rect.right - topRight, rect.top + topRight],
        [rect.left + bottomLeft, rect.bottom - bottomLeft],
        [rect.right - bottomRight, rect.bottom - bottomRight],
      ].map(([x, y]) => document.elementFromPoint(clampX(x), clampY(y)));
      const onElement = (hit) => Boolean(hit) && (hit === element || element.contains(hit) || hit.contains(element));
      const covering = points.find((hit) => hit && !onElement(hit)) ?? null;
      const covered = !points.some(onElement);
      const partlyCovered = !covered && points.some((hit) => !onElement(hit));
      const describe = (node) => `${node.tagName.toLowerCase()}${node.id ? `#${node.id}` : ""}${[...node.classList].slice(0, 3).map((name) => `.${name}`).join("")}`;
      // Plan C8 (F6): when the element draws no indicator, its nearest ancestors (at most `depth`) are listed with
      // what each draws, whether a :focus-within rule that matches it declares that, and whether its box holds the
      // element; focusWithinIndicator (audit-lib.mjs) decides.
      const collectFocusWithin = (rules, into) => {
        for (const rule of rules) {
          if (typeof rule.selectorText === "string" && rule.selectorText.includes(":focus-within")) {
            into.push(rule);
          }
          if (rule.cssRules) {
            collectFocusWithin(rule.cssRules, into);
          }
        }
        return into;
      };
      const focusWithinSelectors = (text) => {
        const parts = [];
        let nesting = 0;
        let start = 0;
        for (let index = 0; index < text.length; index += 1) {
          if (text[index] === "(") {
            nesting += 1;
          } else if (text[index] === ")") {
            nesting -= 1;
          } else if (text[index] === "," && nesting === 0) {
            parts.push(text.slice(start, index));
            start = index + 1;
          }
        }
        parts.push(text.slice(start));
        return parts.map((part) => part.trim()).filter((part) => part.includes(":focus-within"));
      };
      const matchesRule = (node, rule) => focusWithinSelectors(rule.selectorText).some((selector) => {
        try {
          return node.matches(selector);
        } catch {
          return false;
        }
      });
      // A shorthand holding var() leaves its longhands empty in the CSSOM, so the shorthand is read too.
      const declared = (rule, names) => {
        const values = names.map((name) => rule.style.getPropertyValue(name).trim()).filter(Boolean);
        return values.length > 0 && !values.some((value) => value === "none" || value === "0" || value === "0px");
      };
      const ancestorsOf = () => {
        const rules = [];
        for (const sheet of document.styleSheets) {
          try {
            collectFocusWithin(sheet.cssRules, rules);
          } catch {
            // A stylesheet from another origin cannot be read; it declares nothing here.
          }
        }
        const list = [];
        for (let node = element.parentElement; node && node !== document.body && list.length < depth; node = node.parentElement) {
          const computed = getComputedStyle(node);
          const box = node.getBoundingClientRect();
          const matching = rules.filter((rule) => matchesRule(node, rule));
          list.push({
            selector: describe(node),
            outline: computed.outlineStyle !== "none" && (Number.parseFloat(computed.outlineWidth) || 0) > 0 && !transparent(computed.outlineColor),
            shadow: Boolean(computed.boxShadow) && computed.boxShadow !== "none",
            focusWithinOutline: matching.some((rule) => declared(rule, ["outline", "outline-style", "outline-width", "outline-color"])),
            focusWithinShadow: matching.some((rule) => declared(rule, ["box-shadow"])),
            holdsElement: box.left <= rect.left + 1 && box.top <= rect.top + 1 && box.right >= rect.right - 1 && box.bottom >= rect.bottom - 1,
          });
        }
        return list;
      };
      return {
        atBody: false,
        id: ids.map.get(element),
        selector: describe(element),
        indicatorVisible: sized && (outline || shadow),
        ancestors: sized && !(outline || shadow) ? ancestorsOf() : [],
        indicator: {
          outlineStyle: style.outlineStyle,
          outlineWidth,
          outlineColor: style.outlineColor,
          outlineOffset: Number.parseFloat(style.outlineOffset) || 0,
          boxShadow: shadow ? style.boxShadow : null,
        },
        rect: { x: Math.round(rect.left), y: Math.round(rect.top), width: Math.round(rect.width), height: Math.round(rect.height) },
        obscured: !sized || !inView || covered,
        obscuredBecause: !sized ? "no size" : !inView ? "outside the viewport" : covered ? "covered" : null,
        partlyObscured: sized && inView && partlyCovered,
        coveredBy: sized && inView && covering ? describe(covering) : null,
      };
    }, handle, FOCUS_WITHIN_DEPTH);
    if (stop.atBody) {
      return stop;
    }
    const { ancestors, ...described } = stop;
    const ring = focusWithinIndicator(ancestors);
    const node = await page.accessibility.snapshot({ root: handle, interestingOnly: false }).catch(() => null);
    return {
      ...described,
      indicatorVisible: described.indicatorVisible || ring !== null,
      indicatorFrom: described.indicatorVisible ? "element" : ring === null ? null : `${ring} (:focus-within)`,
      role: node?.role ?? null,
      name: node?.name ?? "",
    };
  } finally {
    await handle.dispose().catch(() => undefined);
  }
}

// axe on the current document: the four WCAG tags, violations and incompletes only, and only what a record keeps
// (rule, impact, tags, node targets); node html and messages never leave the page.
// Plan C10 (PD-108; SC-11C-25): for each color-contrast incomplete, the computed sample judgeContrast composites (in
// audit-lib.mjs): the node's text colour, size and weight, and the computed background of the node and of each ancestor
// up to the root. Colours and sizes only, never page text.
export async function runAxe(page) {
  await page.evaluate(AXE_SOURCE);
  return page.evaluate(async (tags) => {
    const result = await window.axe.run(document, { runOnly: { type: "tag", values: tags }, resultTypes: ["violations", "incomplete"] });
    const sampleOf = (target) => {
      if (!Array.isArray(target) || target.length !== 1 || typeof target[0] !== "string") {
        return { problem: "the node is inside a frame or a shadow root" };
      }
      const element = document.querySelector(target[0]);
      if (!element) {
        return { problem: "the node was not found again" };
      }
      const style = getComputedStyle(element);
      const layers = [];
      let opacity = 1;
      let clippedText = false;
      const painted = (style) => style.backgroundColor !== "rgba(0, 0, 0, 0)" || style.backgroundImage !== "none";
      for (let node = element; node; node = node.parentElement) {
        const own = getComputedStyle(node);
        opacity *= Number(own.opacity);
        clippedText = clippedText || own.backgroundClip === "text" || own.webkitBackgroundClip === "text";
        // A pseudo-element's background (a card's tint) paints above its element's own background and under the
        // content: it is read here, above that background, with its opacity. A fixed one (the page's pattern overlays,
        // body::before and ::after) is not, as in contrast.integration.
        for (const which of ["::after", "::before"]) {
          const pseudo = getComputedStyle(node, which);
          if (pseudo.content !== "none" && pseudo.content !== "normal" && pseudo.display !== "none" && pseudo.position !== "fixed" && painted(pseudo)) {
            layers.push({ backgroundColor: pseudo.backgroundColor, backgroundImage: pseudo.backgroundImage, opacity: Number(pseudo.opacity), pseudo: true });
          }
        }
        if (painted(own)) {
          layers.push({ backgroundColor: own.backgroundColor, backgroundImage: own.backgroundImage });
        }
      }
      return {
        color: style.webkitTextFillColor || style.color,
        fontSize: Number.parseFloat(style.fontSize),
        fontWeight: Number(style.fontWeight),
        opacity,
        clippedText,
        layers,
      };
    };
    const strip = (items) => items.map((item) => ({
      id: item.id,
      impact: item.impact,
      tags: item.tags,
      nodes: item.nodes.map((node) => (item.id === "color-contrast" ? { target: node.target, contrast: sampleOf(node.target) } : { target: node.target })),
    }));
    return { version: window.axe.version, violations: strip(result.violations), incomplete: strip(result.incomplete) };
  }, [...AXE_TAGS]);
}
