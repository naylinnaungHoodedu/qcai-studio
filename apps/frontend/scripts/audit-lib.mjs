// Phase 11 slice 11-C (design E8, E10; plan C1): the pure part of the browser audits. No browser is imported here, so
// every rule below is unit-tested on fixtures (tests/audit-tooling.integration.test.ts) and the runners only collect.
//
// What it decides:
// - requireLocalBase: the audits run against localhost or 127.0.0.1 only, never a deployed host (plan fence 2).
// - median: the lab metrics are the median of exactly RUNS (five) runs, the flow's INP of FLOW_RUNS (three); fewer is
//   refused, never averaged.
// - judgeMetrics: the lab budget (PD-107): CLS < 0.1, LCP < 2500 ms, TBT < 200 ms (the INP proxy); a run without a value
//   fails. LCP and TBT are provisional (D-06); CLS is the plan's value used as a lab bound. A lab result is never AC-11-1
//   evidence (plan C7, fence 3).
// - hostBenchmark, lcpDetail, labRunProblems: what the lab records of its host and of each run's LCP (lead findings
//   L81-1, L81-2): the host's benchmark index before any page, and each run's index, CPU multiplier and LCP detail.
// - checkRendered: a cell counts only when its page rendered as expected: the status, the exact h1, no not-found page,
//   no "Unavailable" page, no error boundary, and no failed API response it does not list. A 429 or a 5xx is never
//   allowed, so no rate limit or server error can shape an audited page (plan C1, F22).
// - summarizeAxe: the axe gate (PD-108): a critical violation fails; a missing or unrendered cell fails; every critical
//   incomplete is listed and needs a disposition; every color-contrast incomplete must map to a named token pair; serious
//   and lower are reported. A summary with no critical violation is never "zero critical accessibility issues" (plan F9,
//   F10, fence 3): axe cannot judge contrast on gradients or a missing captions track.
// - recordEntry: what a record keeps of an axe result: rule, impact, tags, node count and selectors; never page text or
//   html.
// - sourceDigest: an informational digest of the audited sources (LF-normalised text, raw bytes for binary files). It
//   never decides a page state (PD-111).

import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export const LOCAL_HOSTS = Object.freeze(["localhost", "127.0.0.1"]);

export function requireLocalBase(value) {
  let url;
  try {
    url = new URL(String(value));
  } catch {
    throw new Error(`Not a base URL: ${value}`);
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error(`Refusing ${url.protocol} base URL: only http or https on localhost or 127.0.0.1.`);
  }
  if (url.username || url.password) {
    throw new Error("Refusing a base URL with credentials.");
  }
  if (!LOCAL_HOSTS.includes(url.hostname)) {
    throw new Error(
      `Refusing ${url.hostname}: the browser audits run only against localhost or 127.0.0.1, never a deployed host.`,
    );
  }
  return url.origin;
}

// PD-107 amendment (lead finding L81-2; the lead's decision, provisional, D-06): the navigation audits (CLS, LCP and TBT
// on mobile and desktop) judge the median of five runs. Five of the 27 second-mode runs that L81-2 recorded came from
// Lantern's ordering alone (a script evaluation that began before the observed LCP), which no page fix removes; with
// five runs a cell needs three such runs, not two, to move its median. The bounds are unchanged; the runtime-error
// replacement scales with the runs (RUNTIME_ERROR_REPLACEMENTS, one per three runs: the writer's second-round review,
// sweep-01). The flow keeps three runs (FLOW_RUNS): Lantern does not simulate its INP.
export const RUNS = 5;
export const FLOW_RUNS = 3;

export function median(values, runs = RUNS) {
  if (!Array.isArray(values) || values.length !== runs) {
    throw new Error(`The median needs exactly ${runs} runs; got ${Array.isArray(values) ? values.length : "none"}.`);
  }
  if (values.some((value) => typeof value !== "number" || !Number.isFinite(value))) {
    throw new Error("Every run must give a finite number.");
  }
  return [...values].sort((left, right) => left - right)[Math.floor(runs / 2)];
}

// PD-107. "below" is strict: a median equal to the bound is not within it.
export const LAB_BUDGET = Object.freeze({
  cls: Object.freeze({ audit: "cumulative-layout-shift", below: 0.1, unit: "", provisional: false }),
  lcp: Object.freeze({ audit: "largest-contentful-paint", below: 2500, unit: "ms", provisional: true }),
  tbt: Object.freeze({ audit: "total-blocking-time", below: 200, unit: "ms", provisional: true }),
});

// runs: one object per Lighthouse run, { cls, lcp, tbt } numeric values. A run that lacks a value fails the metric.
// Codex's assessment of the median of five (PR #81 review of be39203): a median can pass with two runs over the bound,
// so each metric also counts its runs at or over the bound (atOrOver) of the runs with a value (measured); no run is
// dropped.
export function judgeMetrics(runs) {
  /** @type {Record<string, { median: number | null, below: number, provisional: boolean, within: boolean, atOrOver: number, measured: number }>} */
  const metrics = {};
  const failures = [];
  for (const [name, budget] of Object.entries(LAB_BUDGET)) {
    const values = (runs ?? []).map((run) => run?.[name]);
    const finite = values.filter((value) => typeof value === "number" && Number.isFinite(value));
    const atOrOver = finite.filter((value) => !(value < budget.below)).length;
    const measured = finite.length;
    if (values.length !== RUNS || values.some((value) => typeof value !== "number" || !Number.isFinite(value))) {
      metrics[name] = { median: null, below: budget.below, provisional: budget.provisional, within: false, atOrOver, measured };
      failures.push(`${name}: ${RUNS} runs with a value are needed; got ${values.filter(Number.isFinite).length}`);
      continue;
    }
    const value = median(values);
    const within = value < budget.below;
    metrics[name] = { median: value, below: budget.below, provisional: budget.provisional, within, atOrOver, measured };
    if (!within) {
      failures.push(`${name}: median ${value}${budget.unit} is not below ${budget.below}${budget.unit}`);
    }
  }
  return { metrics, failures, ok: failures.length === 0 };
}

export const NEVER_ALLOWED = (status) => status === 429 || status >= 500;

// Problems with the route list itself: an allowed failure that is a 429 or a 5xx, a served route without a status and an
// h1, an unserved route that does not expect the not-found page, a template listed twice.
export function routeListProblems(routes) {
  const problems = [];
  const seen = new Set();
  for (const entry of routes) {
    if (seen.has(entry.template)) {
      problems.push(`${entry.template}: listed twice`);
    }
    seen.add(entry.template);
    const expect = entry.expect ?? {};
    if (entry.served) {
      if (expect.status !== 200 || typeof expect.h1 !== "string" || !expect.h1.trim()) {
        problems.push(`${entry.template}: a served route needs status 200 and its exact h1`);
      }
    } else if (expect.notFound !== true) {
      problems.push(`${entry.template}: an unserved route must expect the not-found page`);
    }
    for (const failure of expect.apiFailures ?? []) {
      if (!failure || typeof failure.method !== "string" || typeof failure.path !== "string"
          || !Number.isInteger(failure.status) || failure.status < 400) {
        problems.push(`${entry.template}: an allowed API failure needs a method, a path and a 4xx status`);
      } else if (NEVER_ALLOWED(failure.status)) {
        problems.push(`${entry.template}: ${failure.method} ${failure.path} ${failure.status} can never be allowed`);
      }
    }
  }
  return problems;
}

function pathOf(url) {
  try {
    return new URL(url).pathname;
  } catch {
    return String(url);
  }
}

function isApiResponse(url, origins) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (origins.apiOrigin && parsed.origin === origins.apiOrigin) {
    return true;
  }
  return (!origins.siteOrigin || parsed.origin === origins.siteOrigin) && parsed.pathname.startsWith("/api/backend/");
}

// observed: { status, h1s, notFoundPanel, pageErrorPanel, errorBoundary, failedResponses: [{ method, url, status }] }.
// origins: { siteOrigin, apiOrigin }. Returns { ok, problems }; a cell that is not ok is failed, never counted.
export function checkRendered(expect, observed, origins = {}) {
  const problems = [];
  const h1s = (observed?.h1s ?? []).map((text) => String(text).replace(/\s+/g, " ").trim());
  if (expect?.notFound) {
    if (observed?.status !== 404 && !observed?.notFoundPanel) {
      problems.push(`not the not-found page (status ${observed?.status})`);
    }
  } else {
    if (observed?.status !== expect?.status) {
      problems.push(`status ${observed?.status}, expected ${expect?.status}`);
    }
    if (observed?.notFoundPanel) {
      problems.push("the not-found page rendered");
    }
    if (observed?.pageErrorPanel) {
      problems.push("an Unavailable page rendered");
    }
    if (observed?.errorBoundary || h1s.includes("The page could not be loaded")) {
      problems.push("the error boundary rendered");
    }
    if (!h1s.includes(expect?.h1)) {
      problems.push(`missing the h1 marker ${JSON.stringify(expect?.h1)}`);
    }
  }
  const allowed = expect?.apiFailures ?? [];
  for (const failure of observed?.failedResponses ?? []) {
    if (!isApiResponse(failure.url, origins)) {
      continue;
    }
    const path = pathOf(failure.url);
    const listed = allowed.some((entry) => entry.method === failure.method && entry.path === path && entry.status === failure.status);
    if (NEVER_ALLOWED(failure.status) || !listed) {
      problems.push(`API ${failure.method} ${path} answered ${failure.status}`);
    }
  }
  return { ok: problems.length === 0, problems };
}

function selectorOf(node) {
  const target = node?.target;
  if (!Array.isArray(target)) {
    return String(target ?? "");
  }
  return target.map((part) => (Array.isArray(part) ? part.join(" >>> ") : String(part))).join(" ");
}

// The part of an axe result a record keeps (E10): never node.html, failureSummary or check messages, which hold page text.
export function recordEntry(result) {
  const nodes = Array.isArray(result?.nodes) ? result.nodes : [];
  return {
    rule: String(result?.id ?? ""),
    impact: result?.impact ?? null,
    tags: [...(result?.tags ?? [])].map(String).sort(),
    nodeCount: nodes.length,
    selectors: nodes.map(selectorOf),
  };
}

export function cellKey(cell) {
  return `${cell.route} | ${cell.theme} | ${cell.viewport} | ${cell.state}`;
}

const IMPACTS = ["critical", "serious", "moderate", "minor"];

// A pair covers a node when one of its selector fragments stands in the node's target as a whole compound or a whole
// run of compounds (".is-selected" is not "select"), and, when the pair lists problems, only a node that cannot be
// computed for one of them.
function standsIn(selector, fragment) {
  const before = (char) => char === undefined || /[\s>+~]/.test(char);
  const after = (char) => char === undefined || /[\s>+~:.#[]/.test(char);
  for (let at = selector.indexOf(fragment); fragment && at !== -1; at = selector.indexOf(fragment, at + 1)) {
    if (before(selector[at - 1]) && after(selector[at + fragment.length])) {
      return true;
    }
  }
  return false;
}

function pairFor(selector, contrastPairs, problem = null) {
  return contrastPairs.find((pair) => (pair.selectors ?? []).some((fragment) => standsIn(selector, fragment))
    && (!Array.isArray(pair.problems) || pair.problems.includes(problem))) ?? null;
}

// --- Computed contrast of a color-contrast incomplete (plan C10; PD-108; SC-11C-25) -------------------------------------
//
// axe reports contrast on gradients and translucent layers as incomplete (F9). The body's own background is a gradient,
// so almost every text node of the site is such an incomplete. For each one the runner reads, in the page, the node's
// computed text colour, size and weight and the computed backgrounds of the node and each ancestor. judgeContrast then
// composites them with the rule contrast.integration uses for the token pairs (plan C8):
// - the page starts white (the canvas under a transparent root);
// - a colour is painted over every sample of the surface below;
// - a linear gradient is sampled at both stops and 50 points between, each sample over the darkest and the lightest
//   sample below;
// - a radial tint is counted both where it is (its first stop over the darkest and lightest samples below) and where
//   it is not;
// - a positioned pseudo-element's background (a card's tint) is painted with its opacity above its element's own
//   background, and counted both where it is and where it is not; the fixed page overlays (body::before and ::after)
//   are not counted, as in contrast.integration;
// - the text, with its own alpha, is composited over each sample.
// The node passes when the lowest ratio is at least 4.5:1, or 3:1 for large text (24 px, or 18.66 px at weight 700).
// An image background, a conic or repeating gradient, text clipped to its background, a translucent ancestor or a
// colour that does not parse cannot be computed: such a node fails unless a named pair covers it.

export const TEXT_CONTRAST = 4.5;
export const LARGE_TEXT_CONTRAST = 3;

// The named pairs for nodes whose contrast cannot be computed: each name is a pair contrast.integration computes from
// globals.css (its test checks every name here), its selectors are the compounds of the axe targets it covers, and its
// problems are the only reasons it covers them for.
export const CONTRAST_PAIRS = Object.freeze([
  // The select chevron is an image layer in the field's right padding (contrast.integration checks where it sits).
  Object.freeze({ name: "select text", selectors: Object.freeze(["select"]), problems: Object.freeze(["background layer url cannot be computed"]) }),
]);

export function parseCssColor(raw) {
  const value = String(raw ?? "").trim().toLowerCase();
  if (value === "transparent") {
    return [0, 0, 0, 0];
  }
  let match = value.match(/^#([0-9a-f]{6})$/);
  if (match) {
    const hex = match[1];
    return [parseInt(hex.slice(0, 2), 16), parseInt(hex.slice(2, 4), 16), parseInt(hex.slice(4, 6), 16), 1];
  }
  match = value.match(/^#([0-9a-f]{3})$/);
  if (match) {
    const [r, g, b] = [...match[1]].map((digit) => parseInt(digit + digit, 16));
    return [r, g, b, 1];
  }
  match = value.match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)$/)
    ?? value.match(/^rgba?\(\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*(?:\/\s*([\d.]+)\s*)?\)$/);
  if (match) {
    return [Number(match[1]), Number(match[2]), Number(match[3]), match[4] === undefined ? 1 : Number(match[4])];
  }
  return null;
}

function splitTopLevel(value) {
  const parts = [];
  let depth = 0;
  let current = "";
  for (const char of value) {
    if (char === "(") {
      depth += 1;
    }
    if (char === ")") {
      depth -= 1;
    }
    if (char === "," && depth === 0) {
      parts.push(current.trim());
      current = "";
    } else {
      current += char;
    }
  }
  if (current.trim()) {
    parts.push(current.trim());
  }
  return parts;
}

function luminanceOf([r, g, b]) {
  const linear = (channel) => {
    const c = channel / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

export function contrastRatio(a, b) {
  const [high, low] = [luminanceOf(a), luminanceOf(b)].sort((x, y) => y - x);
  return (high + 0.05) / (low + 0.05);
}

function overColor([r, g, b, a], under) {
  return [r * a + under[0] * (1 - a), g * a + under[1] * (1 - a), b * a + under[2] * (1 - a)];
}

function surfaceEnds(surface) {
  const sorted = [...surface].sort((a, b) => luminanceOf(a) - luminanceOf(b));
  return [sorted[0], sorted[sorted.length - 1]];
}

function gradientSamples(stops) {
  if (stops.length === 1) {
    return stops;
  }
  const samples = [];
  for (let step = 0; step <= 51; step += 1) {
    const position = (step / 51) * (stops.length - 1);
    const segment = Math.min(Math.floor(position), stops.length - 2);
    const t = position - segment;
    samples.push([0, 1, 2, 3].map((index) => stops[segment][index] + (stops[segment + 1][index] - stops[segment][index]) * t));
  }
  return samples;
}

// Paints one element's computed background (its colour, then its image layers from the last to the first) over the
// surface below. Returns the new surface, or a problem when it cannot be computed.
function paintComputed(backgroundColor, backgroundImage, under, opacity = 1) {
  let surface = under;
  const fade = (stop) => [stop[0], stop[1], stop[2], stop[3] * opacity];
  const parsed = parseCssColor(backgroundColor ?? "transparent");
  if (!parsed) {
    return { problem: `background colour ${backgroundColor} does not parse` };
  }
  const color = fade(parsed);
  if (color[3] > 0) {
    surface = surface.map((sample) => overColor(color, sample));
  }
  const image = String(backgroundImage ?? "none").trim();
  const layers = image === "none" ? [] : splitTopLevel(image);
  for (const layer of [...layers].reverse()) {
    if (layer === "none") {
      continue;
    }
    const gradient = layer.match(/^(linear|radial)-gradient\((.*)\)$/s);
    if (!gradient) {
      return { problem: `background layer ${layer.split("(")[0]} cannot be computed` };
    }
    const stops = splitTopLevel(gradient[2])
      .map((stop) => stop.match(/^(rgba?\([^)]*\)|#[0-9a-f]{3,6}\b|transparent)/i))
      .filter(Boolean)
      .map((match) => parseCssColor(match[1]));
    if (stops.length < 2 || stops.some((stop) => stop === null)) {
      return { problem: `a ${gradient[1]} gradient without two parsable stops` };
    }
    stops.forEach((stop, index) => {
      stops[index] = fade(stop);
    });
    if (gradient[1] === "radial") {
      const tint = stops[0];
      surface = [...surface, ...surfaceEnds(surface).map((sample) => overColor(tint, sample))];
      continue;
    }
    const bases = surfaceEnds(surface);
    surface = gradientSamples(stops).flatMap((sample) => bases.map((base) => overColor(sample, base)));
  }
  return { surface };
}

/**
 * sample: { color, fontSize (px), fontWeight, opacity (the product up the chain), clippedText (background-clip: text),
 * layers: [{ backgroundColor, backgroundImage, opacity?, pseudo? }] from the node to the root, or problem }.
 * @returns {{ ok: boolean, ratio: number | null, need: number | null, darkest: number[] | null, lightest: number[] | null, problem: string | null }}
 */
export function judgeContrast(sample) {
  const fail = (problem) => ({ ok: false, ratio: null, need: null, darkest: null, lightest: null, problem });
  if (!sample || typeof sample !== "object") {
    return fail("no computed sample");
  }
  if (sample.problem) {
    return fail(String(sample.problem));
  }
  if (sample.clippedText) {
    return fail("the text is clipped to its background");
  }
  if (!(sample.opacity === 1)) {
    return fail(`an ancestor is translucent (opacity ${sample.opacity})`);
  }
  const foreground = parseCssColor(sample.color);
  if (!foreground) {
    return fail(`text colour ${sample.color} does not parse`);
  }
  let surface = [[255, 255, 255]];
  for (const layer of [...(sample.layers ?? [])].reverse()) {
    const opacity = layer.opacity === undefined ? 1 : Number(layer.opacity);
    if (!(opacity >= 0 && opacity <= 1)) {
      return fail(`a background layer has opacity ${layer.opacity}`);
    }
    const painted = paintComputed(layer.backgroundColor, layer.backgroundImage, surface, opacity);
    if (painted.problem) {
      return fail(painted.problem);
    }
    // A pseudo-element's layer may cover only part of its element: it is counted where it is and where it is not.
    surface = layer.pseudo ? [...surface, ...painted.surface] : painted.surface;
  }
  const size = Number(sample.fontSize);
  const weight = Number(sample.fontWeight);
  const need = size >= 24 || (size >= 18.66 && weight >= 700) ? LARGE_TEXT_CONTRAST : TEXT_CONTRAST;
  const ratio = Math.min(...surface.map((under) => contrastRatio(overColor(foreground, under), under)));
  const [darkest, lightest] = surfaceEnds(surface).map((color) => color.map((channel) => Math.round(channel)));
  return { ok: ratio >= need, ratio, need, darkest, lightest, problem: null };
}

const hexOf = (color) => `#${color.slice(0, 3).map((channel) => Math.round(channel).toString(16).padStart(2, "0")).join("")}`;

// cells: [{ route, theme, viewport, state, rendered: { ok, problems }, violations: [axe result], incomplete: [axe result] }]
// options: { expected: [cell keys' parts], dispositions: [{ rule, route, state, selectors }], contrastPairs: [{ name, selectors }] }
export function summarizeAxe(cells, options = {}) {
  const expected = options.expected ?? [];
  const dispositions = options.dispositions ?? [];
  const contrastPairs = options.contrastPairs ?? [];
  const failures = [];
  const audited = new Map();
  const failedCells = [];
  for (const cell of cells) {
    const key = cellKey(cell);
    if (!cell.rendered?.ok) {
      failedCells.push({ cell: key, problems: cell.rendered?.problems ?? ["no render check"] });
      failures.push(`${key}: the page did not render as expected (${(cell.rendered?.problems ?? ["no render check"]).join("; ")})`);
      continue;
    }
    audited.set(key, cell);
  }
  const missing = expected.map(cellKey).filter((key) => !audited.has(key));
  for (const key of missing) {
    failures.push(`${key}: no audited cell`);
  }
  const counts = { violations: Object.fromEntries(IMPACTS.map((impact) => [impact, 0])),
    incomplete: Object.fromEntries(IMPACTS.map((impact) => [impact, 0])) };
  const entries = [];
  const criticalIncompletes = [];
  const contrastIncompletes = [];
  const contrast = { nodes: 0, computed: 0, named: 0, failed: 0 };
  const computedPairs = new Map();
  for (const [key, cell] of audited) {
    for (const [kind, results] of [["violations", cell.violations ?? []], ["incomplete", cell.incomplete ?? []]]) {
      for (const result of results) {
        const entry = { cell: key, kind: kind === "violations" ? "violation" : "incomplete", ...recordEntry(result) };
        entries.push(entry);
        if (IMPACTS.includes(entry.impact)) {
          counts[kind][entry.impact] += 1;
        }
        if (kind === "violations" && entry.impact === "critical") {
          failures.push(`${key}: critical violation ${entry.rule}`);
        }
        if (kind === "incomplete" && entry.impact === "critical") {
          const disposition = dispositions.find((item) => item.rule === entry.rule && item.route === cell.route
            && item.state === cell.state) ?? null;
          criticalIncompletes.push({ ...entry, disposition });
          if (!disposition) {
            failures.push(`${key}: critical incomplete ${entry.rule} has no disposition`);
          } else {
            // Lead finding L81-3: a disposition covers only the axe targets it lists; any other node of the same rule,
            // route and state has no disposition of its own.
            const listed = Array.isArray(disposition.selectors) ? disposition.selectors : [];
            for (const selector of new Set(entry.selectors.filter((target) => !listed.includes(target)))) {
              failures.push(`${key}: critical incomplete ${entry.rule}: node ${selector} has no disposition`);
            }
          }
        }
        if (kind === "incomplete" && entry.rule === "color-contrast") {
          // Plan C10: a node with a computed sample is judged on it; a computed failure fails whatever pair is named. A
          // node that cannot be computed passes only when a named pair covers it.
          (Array.isArray(result.nodes) ? result.nodes : []).forEach((node, index) => {
            const selector = entry.selectors[index];
            const judged = node?.contrast === undefined ? null : judgeContrast(node.contrast);
            contrast.nodes += 1;
            if (judged?.ok) {
              contrast.computed += 1;
              const pairKey = `${hexOf(parseCssColor(node.contrast.color))} on ${hexOf(judged.darkest)}..${hexOf(judged.lightest)} needs ${judged.need}`;
              const found = computedPairs.get(pairKey);
              if (found) {
                found.nodes += 1;
                found.ratio = Math.min(found.ratio, judged.ratio);
              } else {
                computedPairs.set(pairKey, { foreground: node.contrast.color, darkest: hexOf(judged.darkest), lightest: hexOf(judged.lightest),
                  need: judged.need, ratio: judged.ratio, nodes: 1 });
              }
              return;
            }
            const computedFailure = judged !== null && judged.problem === null;
            const pair = computedFailure ? null : pairFor(selector, contrastPairs, judged?.problem ?? null);
            contrastIncompletes.push({ cell: key, selector, pair: pair?.name ?? null, ratio: judged?.ratio ?? null, need: judged?.need ?? null,
              problem: judged?.problem ?? (node?.contrast === undefined ? null : "no computed sample") });
            if (pair) {
              contrast.named += 1;
            } else if (computedFailure) {
              contrast.failed += 1;
              failures.push(`${key}: color-contrast incomplete at ${selector} is ${Math.floor(judged.ratio * 100) / 100}:1 on its computed `
                + `background (${hexOf(judged.darkest)} to ${hexOf(judged.lightest)}); it needs ${judged.need}:1`);
            } else {
              contrast.failed += 1;
              failures.push(`${key}: color-contrast incomplete at ${selector} maps to no token pair${judged ? ` (${judged.problem})` : ""}`);
            }
          });
        }
      }
    }
  }
  const serious = entries.filter((entry) => entry.kind === "violation" && entry.impact === "serious");
  return {
    ok: failures.length === 0,
    failures,
    cells: { expected: expected.length, audited: audited.size, failed: failedCells, missing },
    counts,
    serious,
    criticalIncompletes,
    contrastIncompletes,
    // Every computed pair the passing nodes showed: text colour, the darkest and lightest background sample, the bound
    // and the lowest ratio, lowest first.
    contrast: { ...contrast, pairs: [...computedPairs.values()].sort((left, right) => left.ratio - right.ratio) },
    entries,
  };
}

// The critical incompletes whose disposition is open (an "open: DI-n" entry): a disposition lets the gate pass, but it is
// not a resolution, so the runner prints these and the record keeps them as open critical-severity items (plan C10),
// each with the axe selectors of its nodes and their count over its cells (lead finding L81-3).
export function openCriticalItems(summary) {
  const items = [];
  for (const incomplete of summary?.criticalIncompletes ?? []) {
    const reason = incomplete.disposition?.reason;
    if (typeof reason !== "string" || !reason.startsWith("open: ")) {
      continue;
    }
    const route = incomplete.cell.split(" | ")[0];
    const state = incomplete.cell.split(" | ")[3];
    const found = items.find((item) => item.rule === incomplete.rule && item.route === route && item.state === state && item.reason === reason);
    const selectors = Array.isArray(incomplete.selectors) ? incomplete.selectors : [];
    const nodes = Number(incomplete.nodeCount ?? selectors.length);
    if (found) {
      found.cells += 1;
      found.nodes += nodes;
      found.selectors = [...new Set([...found.selectors, ...selectors])].sort();
    } else {
      items.push({ rule: incomplete.rule, route, state, reason, cells: 1, nodes, selectors: [...new Set(selectors)].sort() });
    }
  }
  return items;
}

// --- Dispositions of critical incompletes (plan C10; PD-108, DI-184, DI-187) --------------------------------------------

export const DISPOSITIONS_PATH = "docs/accessibility/dispositions_v1.json";
export const DISPOSITIONS_SCHEMA = "qcai.accessibility.dispositions.v1";
export const DISPOSITION_MAX_AGE_DAYS = 90;
export const MANUAL_RECORD_DIR = "docs/accessibility/manual/";
export const MANUAL_TEMPLATE = `${MANUAL_RECORD_DIR}TEMPLATE.md`;
// human_record is the one optional field: the committed human record a "not applicable" decision rests on.
// selectors (lead finding L81-3) are the exact axe targets the decision covers: a node of a matched incomplete whose target
// is not listed has no disposition. reviewer_kind (lead finding L81-4) says who wrote the decision, "human" or "ai"; it is
// never read from reviewer_role.
export const DISPOSITION_FIELDS = Object.freeze(["rule", "route", "state", "selectors", "reason", "reviewer_role", "reviewer_kind", "date", "audited_commit", "files", "human_record"]);
export const REVIEWER_KINDS = Object.freeze(["human", "ai"]);
// A role that names an AI writer can never be declared human.
// A role that names an AI writer: the words AI, agent, LLM or language model, or an AI writer this repository's reviews
// name (Claude, Codex, GPT). The product's own name (QC+AI) names no writer and is taken out first (the writer's pre-push
// review, l81-2). The rule catches a mislabelled entry; reviewer_kind itself is declared by the entry, not proven.
// The writer's second-round review (code-2): each word in its plural, "language model" with a hyphen too, and GPT in any
// spelling (ChatGPT, GPT4, GPT-4o), so it is matched inside a word.
const AI_ROLE = /\b(?:AIs?|agents?|LLMs?|language[\s-]+models?|Claude|Codex)\b|GPT/i;
const PRODUCT_NAME = /QC\s*\+\s*AI/gi;
export function namesAiWriter(role) {
  return AI_ROLE.test(String(role).replace(PRODUCT_NAME, ""));
}
// A rule whose only allowed disposition is fixed: no caption track is a candidate critical gap (plan F10) that only the
// owner can close (captions supplied, or a written severity ruling).
export const FIXED_DISPOSITIONS = Object.freeze({ "video-caption": "open: DI-184" });
// Contrast incompletes are never dispositioned: each maps to a token pair that contrast.integration computes, or fails.
export const NEVER_DISPOSITIONED = Object.freeze(["color-contrast"]);
const OPEN_REASON = /^open: DI-[1-9][0-9]*$/;
const NOT_APPLICABLE_REASON = /^not applicable: \S/;
const ISO_DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const SHA256_HEX = /^[0-9a-f]{64}$/;
const COMMIT_HEX = /^[0-9a-f]{40}$/;

function dayNumber(value) {
  const match = ISO_DAY.exec(String(value));
  if (!match) {
    return null;
  }
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const time = Date.UTC(year, month - 1, day);
  const back = new Date(time);
  if (back.getUTCFullYear() !== year || back.getUTCMonth() !== month - 1 || back.getUTCDate() !== day) {
    return null;
  }
  return time / 86_400_000;
}

function validRecord(record, manualRecords) {
  return typeof record === "string" && record.startsWith(MANUAL_RECORD_DIR) && record !== MANUAL_TEMPLATE
    && Boolean(manualRecords?.has(record));
}

// --- Human keyboard records (plan C12; design E10; DI-185) ------------------------------------------------------------

// A committed human record is docs/accessibility/manual/YYYY-MM-DD_<sha7>.md, copied from TEMPLATE.md with every field
// and every row filled. The template is never a record, filled or not. No record names a person: the tester is a role,
// and an e-mail address anywhere in the file refuses it.
export const MANUAL_RECORD_NAME = /^docs\/accessibility\/manual\/(\d{4}-\d{2}-\d{2})_([0-9a-f]{7})\.md$/;
export const MANUAL_FIELDS = Object.freeze(["Tester role", "Device", "Browser", "Date", "Commit"]);
export const MANUAL_CHECKS = Object.freeze([
  "Skip link",
  "Site navigation",
  "Theme toggle",
  "Lesson page",
  "Video controls",
  "Outline seek",
  "Chat open, type and close on desktop",
  "Chat open, type and close on phone",
  "Quiz",
  "Builder",
  "Support form errors",
  "Zoom 200% reflow",
  "Zoom 400% reflow",
  "Reduced motion",
  "NVDA",
  "VoiceOver",
  "TalkBack",
]);
export const MANUAL_RESULTS = Object.freeze(["works", "fails"]);
export const MANUAL_SEVERITIES = Object.freeze(["critical", "serious", "moderate", "minor"]);
const EMAIL = /[^\s@<>()|]+@[^\s@<>()|]+\.[A-Za-z]{2,}/;

/**
 * Every problem of one human record; an empty list means it counts.
 * @param {string} path the repository path, e.g. docs/accessibility/manual/2031-01-02_0123456.md
 * @param {string} text the file's text
 * @returns {string[]}
 */
export function checkManualRecord(path, text) {
  if (path === MANUAL_TEMPLATE) {
    return ["the template is never a record"];
  }
  const problems = [];
  const name = MANUAL_RECORD_NAME.exec(String(path));
  if (!name) {
    problems.push(`${path} is not docs/accessibility/manual/YYYY-MM-DD_<sha7>.md`);
  }
  const lines = String(text).split(/\r?\n/);
  const fields = new Map();
  for (const line of lines) {
    const match = /^- ([A-Za-z ]+):(.*)$/.exec(line);
    if (match && MANUAL_FIELDS.includes(match[1])) {
      if (fields.has(match[1])) {
        problems.push(`field ${match[1]} is given twice`);
      }
      fields.set(match[1], match[2].trim());
    }
  }
  for (const field of MANUAL_FIELDS) {
    if (!fields.get(field)) {
      problems.push(`field ${field} is empty or missing`);
    }
  }
  const date = fields.get("Date");
  const commit = fields.get("Commit");
  if (date && dayNumber(date) === null) {
    problems.push(`Date ${date} is not a YYYY-MM-DD day`);
  }
  if (commit && !COMMIT_HEX.test(commit)) {
    problems.push("Commit is not a 40-character commit id");
  }
  if (name && date && commit && (name[1] !== date || name[2] !== commit.slice(0, 7))) {
    problems.push(`the file name is not ${date}_${commit.slice(0, 7)}.md`);
  }
  const rows = new Map();
  for (const line of lines) {
    const match = /^\|(.*)\|\s*$/.exec(line);
    const cells = match ? match[1].split("|").map((cell) => cell.trim()) : null;
    if (!cells || !MANUAL_CHECKS.includes(cells[0])) {
      continue;
    }
    if (rows.has(cells[0])) {
      problems.push(`row ${cells[0]} is given twice`);
    }
    rows.set(cells[0], cells);
  }
  for (const check of MANUAL_CHECKS) {
    const row = rows.get(check);
    if (!row) {
      problems.push(`row ${check} is missing`);
      continue;
    }
    const [, result, severity, notes] = row;
    if (row.length !== 4) {
      problems.push(`row ${check} does not have four cells`);
    } else if (!MANUAL_RESULTS.includes(result)) {
      problems.push(`row ${check}: the result is not works or fails`);
    } else if (result === "fails" && !MANUAL_SEVERITIES.includes(severity)) {
      problems.push(`row ${check}: a failing row names its severity`);
    } else if (result === "works" && severity !== "-") {
      problems.push(`row ${check}: a working row has - as its severity`);
    }
    if (row.length === 4 && !notes) {
      problems.push(`row ${check}: the notes are empty`);
    }
  }
  if (EMAIL.test(String(text))) {
    problems.push("the record holds an e-mail address");
  }
  return problems;
}

// What a valid record says, for the page: its fields and how many rows fail, by severity.
export function summarizeManualRecord(path, text) {
  const fields = new Map();
  for (const line of String(text).split(/\r?\n/)) {
    const match = /^- ([A-Za-z ]+):(.*)$/.exec(line);
    if (match && MANUAL_FIELDS.includes(match[1])) {
      fields.set(match[1], match[2].trim());
    }
  }
  const failing = Object.fromEntries(MANUAL_SEVERITIES.map((severity) => [severity, 0]));
  for (const line of String(text).split(/\r?\n/)) {
    const match = /^\|(.*)\|\s*$/.exec(line);
    const cells = match ? match[1].split("|").map((cell) => cell.trim()) : null;
    if (cells && MANUAL_CHECKS.includes(cells[0]) && cells[1] === "fails") {
      failing[cells[2]] += 1;
    }
  }
  return {
    file: path.slice(MANUAL_RECORD_DIR.length),
    date: fields.get("Date"),
    commit: fields.get("Commit"),
    tester_role: fields.get("Tester role"),
    device: fields.get("Device"),
    browser: fields.get("Browser"),
    checks: MANUAL_CHECKS.length,
    failing,
  };
}

// The human records a "not applicable" disposition may rest on: the valid records among entries [{ path, text }]
// (checkManualRecord; the template is never one), each path with its Commit, which the decision's audited_commit must
// equal (lead finding L81-4).
export function manualRecordSet(entries) {
  return new Map(entries.filter((entry) => checkManualRecord(entry.path, entry.text).length === 0)
    .map((entry) => [entry.path, summarizeManualRecord(entry.path, entry.text).commit]));
}

/**
 * Checks the dispositions file against the checkout and the clock. Only live entries reach summarizeAxe; every problem
 * fails the gate.
 * - doc: the parsed file.
 * - today: the UTC day of the run, YYYY-MM-DD.
 * - digests: path -> fileSha256 of the checkout's file (absent when the file is gone).
 * - manualRecords: the committed human records (plan C12), each path with its Commit.
 * - cells: the expected axe cells; a disposition names one audited route and state.
 * A disposition expires when one of its files changes or is gone, or more than DISPOSITION_MAX_AGE_DAYS after its date.
 * It covers only the axe targets in its selectors (lead finding L81-3).
 * An AI-written entry (reviewer_kind "ai") can only say "open: DI-n"; "not applicable: <why>" is a human's decision
 * (reviewer_kind "human") and needs a committed human record of the audited commit (lead finding L81-4).
 * @returns {{ live: any[], problems: { kind: string, entry: number | null, message: string }[] }}
 */
export function checkDispositions(doc, { today, digests, manualRecords, cells }) {
  const todayNumber = dayNumber(today);
  if (todayNumber === null) {
    throw new Error(`today must be YYYY-MM-DD; got ${today}`);
  }
  const problems = [];
  const live = [];
  if (!doc || typeof doc !== "object" || doc.schema !== DISPOSITIONS_SCHEMA || !Array.isArray(doc.dispositions)) {
    problems.push({ kind: "schema", entry: null, message: `${DISPOSITIONS_PATH}: needs schema ${DISPOSITIONS_SCHEMA} and a dispositions list` });
    return { live, problems };
  }
  const audited = new Set((cells ?? []).map((cell) => `${cell.route} | ${cell.state}`));
  const seen = new Set();
  doc.dispositions.forEach((item, index) => {
    const label = `${DISPOSITIONS_PATH} entry ${index + 1} (${item?.rule} on ${item?.route} | ${item?.state})`;
    const refuse = (kind, message) => problems.push({ kind, entry: index, message: `${label}: ${message}` });
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      refuse("field", "not an object");
      return;
    }
    const unknown = Object.keys(item).filter((key) => !DISPOSITION_FIELDS.includes(key));
    const missing = DISPOSITION_FIELDS.filter((key) => key !== "human_record" && !(key in item));
    if (unknown.length || missing.length) {
      refuse("field", [unknown.length ? `unknown ${unknown.join(", ")}` : "", missing.length ? `missing ${missing.join(", ")}` : ""].filter(Boolean).join("; "));
      return;
    }
    const malformed = [];
    for (const key of ["rule", "route", "state", "reason"]) {
      if (typeof item[key] !== "string" || !item[key].trim()) {
        malformed.push(`${key} must be a non-empty string`);
      }
    }
    const selectors = Array.isArray(item.selectors) ? item.selectors : [];
    if (!selectors.length || new Set(selectors).size !== selectors.length
        || !selectors.every((selector) => typeof selector === "string" && selector.length > 0 && selector.trim() === selector)) {
      malformed.push("selectors must list each axe target the decision covers once, as axe gives it");
    }
    if (typeof item.reviewer_role !== "string" || !item.reviewer_role.trim() || item.reviewer_role.length > 80 || item.reviewer_role.includes("@")) {
      malformed.push("reviewer_role must be a role of 1 to 80 characters, never a name or an address");
    }
    if (!REVIEWER_KINDS.includes(item.reviewer_kind)) {
      malformed.push(`reviewer_kind must be ${REVIEWER_KINDS.map((kind) => `"${kind}"`).join(" or ")}`);
    } else if (item.reviewer_kind === "human" && namesAiWriter(item.reviewer_role)) {
      malformed.push(`reviewer_role names an AI writer, so reviewer_kind must be "ai"`);
    }
    if (!COMMIT_HEX.test(String(item.audited_commit))) {
      malformed.push("audited_commit must be a 40-hex commit");
    }
    const day = dayNumber(item.date);
    if (day === null) {
      malformed.push("date must be a real YYYY-MM-DD day");
    } else if (day > todayNumber) {
      malformed.push(`date ${item.date} is after the run's day ${today}`);
    }
    const files = Array.isArray(item.files) ? item.files : [];
    if (!files.length || !files.every((listed) => listed && typeof listed === "object" && Object.keys(listed).length === 2
        && typeof listed.path === "string" && listed.path.length > 0 && SHA256_HEX.test(String(listed.sha256)))) {
      malformed.push("files must list each source file the decision rests on as { path, sha256 }");
    }
    if (malformed.length) {
      refuse("field", malformed.join("; "));
      return;
    }
    const key = `${item.rule} | ${item.route} | ${item.state}`;
    if (seen.has(key)) {
      refuse("duplicate", "a second decision for the same rule, route and state");
      return;
    }
    seen.add(key);
    if (!audited.has(`${item.route} | ${item.state}`)) {
      refuse("cell", `${item.route} | ${item.state} is not an audited route and state`);
      return;
    }
    if (NEVER_DISPOSITIONED.includes(item.rule)) {
      refuse("rule", `${item.rule} incompletes are never dispositioned: each maps to a token pair or fails (PD-108)`);
      return;
    }
    const fixed = FIXED_DISPOSITIONS[item.rule];
    if (fixed !== undefined) {
      if (item.reason !== fixed) {
        refuse("reason", `${item.rule} can only be "${fixed}"`);
        return;
      }
    } else if (NOT_APPLICABLE_REASON.test(item.reason)) {
      if (item.reviewer_kind !== "human") {
        refuse("reason", 'an AI-written entry (reviewer_kind "ai") can only be "open: DI-n"');
        return;
      }
      if (!validRecord(item.human_record, manualRecords)) {
        refuse("record", `"not applicable" needs a committed human record under ${MANUAL_RECORD_DIR}, not the template (DI-187)`);
        return;
      }
      // L81-4: the human record must be of the audited commit.
      const recordCommit = typeof manualRecords?.get === "function" ? manualRecords.get(item.human_record) : undefined;
      if (recordCommit !== item.audited_commit) {
        refuse("record", `human_record ${item.human_record} is of commit ${recordCommit ?? "unknown"}, not the audited commit ${item.audited_commit}`);
        return;
      }
    } else if (!OPEN_REASON.test(item.reason)) {
      refuse("reason", 'the reason must be "open: DI-n", or "not applicable: <why>" with a human record');
      return;
    }
    if ("human_record" in item && !validRecord(item.human_record, manualRecords)) {
      refuse("record", `human_record ${item.human_record} is not a committed human record`);
      return;
    }
    if (todayNumber - day > DISPOSITION_MAX_AGE_DAYS) {
      refuse("expired-age", `decided ${item.date}, more than ${DISPOSITION_MAX_AGE_DAYS} days before ${today}`);
      return;
    }
    const before = problems.length;
    for (const listed of files) {
      const current = digests?.get(listed.path);
      if (typeof current !== "string") {
        refuse("missing-file", `${listed.path} is not in the checkout`);
      } else if (current !== listed.sha256) {
        refuse("expired-file", `${listed.path} changed since the decision`);
      }
    }
    if (problems.length === before) {
      live.push({ ...item });
    }
  });
  return { live, problems };
}

// The informational source digest (PD-111; plan 11C-CR-05): the paths the page and the audits rest on, read from
// `git ls-files`, without the generated summary. Text files are hashed with CRLF turned into LF, so a Windows checkout
// and the runner agree; binary files are hashed as they are.
export const DIGEST_PREFIXES = Object.freeze(["apps/frontend/src/", "apps/frontend/public/", "apps/frontend/scripts/"]);
export const DIGEST_FILES = Object.freeze([
  "apps/frontend/package.json",
  "apps/frontend/package-lock.json",
  "apps/frontend/next.config.ts",
  "apps/frontend/Dockerfile",
  "docs/accessibility/dispositions_v1.json",
]);
export const DIGEST_EXCLUDED = Object.freeze(["apps/frontend/src/lib/accessibility-audits.ts"]);
const BINARY_SUFFIXES = /\.(?:png|jpe?g|gif|ico|webp|avif|woff2?|ttf|otf|mp4|webm|pdf|zip)$/i;

export function inDigestScope(path) {
  if (DIGEST_EXCLUDED.includes(path)) {
    return false;
  }
  return DIGEST_FILES.includes(path) || DIGEST_PREFIXES.some((prefix) => path.startsWith(prefix));
}

function isBinary(path, bytes) {
  return BINARY_SUFFIXES.test(path) || bytes.subarray(0, 8000).includes(0);
}

// The sha256 of one file as the digest and the dispositions see it: text with CRLF turned into LF, binary as it is.
export function fileSha256(path, bytes) {
  const buffer = Buffer.from(bytes);
  const content = isBinary(path, buffer) ? buffer : Buffer.from(buffer.toString("latin1").replace(/\r\n/g, "\n"), "latin1");
  return createHash("sha256").update(content).digest("hex");
}

// entries: [{ path, bytes }]. Sorted by path; each line is the path and the sha256 of its (normalised) bytes.
export function sourceDigest(entries) {
  const lines = [...entries]
    .sort((left, right) => (left.path < right.path ? -1 : left.path > right.path ? 1 : 0))
    .map(({ path, bytes }) => `${path}\t${fileSha256(path, bytes)}\n`);
  return createHash("sha256").update(lines.join("")).digest("hex");
}

// The digest of the tracked files in scope at repoRoot (runner side; reads files and calls git, no network).
export function sourceDigestOfCheckout(repoRoot) {
  const listed = execFileSync("git", ["ls-files", "-z", "--", "apps/frontend", "docs/accessibility"], { cwd: repoRoot })
    .toString("utf8")
    .split("\0")
    .filter((path) => path && inDigestScope(path));
  return sourceDigest(listed.map((path) => ({ path, bytes: readFileSync(join(repoRoot, path)) })));
}

// The dispositions file checked against the checkout and the run's UTC day (runner side; reads files and calls git, no
// network). Only tracked files count, so an untracked copy can neither keep a decision alive nor stand in for a human
// record. A missing or unreadable file is a schema problem: the gate fails rather than run without it.
export function dispositionsOfCheckout(repoRoot, { cells, today = new Date().toISOString().slice(0, 10) }) {
  let doc = null;
  try {
    doc = JSON.parse(readFileSync(join(repoRoot, DISPOSITIONS_PATH), "utf8"));
  } catch {
    doc = null;
  }
  const tracked = (paths) => (paths.length
    ? execFileSync("git", ["ls-files", "-z", "--", ...paths], { cwd: repoRoot }).toString("utf8").split("\0").filter(Boolean)
    : []);
  const listed = Array.isArray(doc?.dispositions)
    ? [...new Set(doc.dispositions.flatMap((item) => (Array.isArray(item?.files) ? item.files.map((file) => file?.path) : []))
      .filter((path) => typeof path === "string" && path.length > 0 && !path.startsWith("/") && !path.split("/").includes("..")))]
    : [];
  const digests = new Map(tracked(listed).map((path) => [path, fileSha256(path, readFileSync(join(repoRoot, path)))]));
  // Plan C12: a committed human record counts only when it is complete (checkManualRecord).
  const manualRecords = manualRecordSet(tracked([MANUAL_RECORD_DIR]).map((path) => ({ path, text: readFileSync(join(repoRoot, path), "utf8") })));
  return { today, ...checkDispositions(doc, { today, digests, manualRecords, cells }) };
}

// --- Runner support (plan C2) ------------------------------------------------------------------------------------------

// The WCAG tags of the axe audit (PD-108).
export const AXE_TAGS = Object.freeze(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]);

// Design E9: Chrome never resolves the production hosts, so the hard-coded preconnect (app/layout.tsx) and any missed
// API fallback cannot reach production from an audit.
export const RESOLVER_RULE = "MAP qantumlearn.academy ~NOTFOUND, MAP *.qantumlearn.academy ~NOTFOUND";
export const CHROME_FLAGS = Object.freeze(["--headless=new", "--disable-gpu", "--no-sandbox", `--host-resolver-rules=${RESOLVER_RULE}`]);

export const COMMIT_ID = /^(?:ci-)?[0-9a-f]{40}$/;

const AUDIT_FLAGS = Object.freeze(["base-url", "api-url", "out", "commit", "env"]);

// --base-url (required, local), --api-url (required, local), --out (required: the only directory a runner writes),
// --commit (the audited commit: 40-hex or ci-<40-hex>), --env (ci or local), --report-only. A runner may name extra
// valued flags of its own (options.extra); any other flag is refused, so a misspelt flag never passes unnoticed.
/**
 * @param {string[]} argv
 * @param {{ extra?: string[] }} [options]
 */
export function parseAuditArgs(argv, { extra = [] } = {}) {
  const known = new Set([...AUDIT_FLAGS, ...extra]);
  const values = {};
  const flags = new Set();
  for (let index = 0; index < argv.length; index += 1) {
    const argument = argv[index];
    if (!argument.startsWith("--")) {
      throw new Error(`Unexpected argument ${argument}.`);
    }
    const [name, inline] = argument.slice(2).split(/=(.*)/s, 2);
    if (name === "report-only") {
      if (inline !== undefined) {
        throw new Error("--report-only takes no value.");
      }
      flags.add(name);
    } else if (!known.has(name)) {
      throw new Error(`Unknown flag --${name}.`);
    } else if (name in values) {
      throw new Error(`--${name} is given twice.`);
    } else if (inline !== undefined) {
      values[name] = inline;
    } else if (index + 1 < argv.length && !argv[index + 1].startsWith("--")) {
      values[name] = argv[index + 1];
      index += 1;
    } else {
      throw new Error(`--${name} needs a value.`);
    }
  }
  for (const required of ["base-url", "api-url", "out", "commit"]) {
    if (!values[required]) {
      throw new Error(`--${required} is required.`);
    }
  }
  if (!COMMIT_ID.test(values.commit)) {
    throw new Error("--commit must be a 40-hex commit or ci-<40 hex>.");
  }
  const env = values.env ?? "local";
  if (env !== "ci" && env !== "local") {
    throw new Error("--env must be ci or local.");
  }
  return {
    base: requireLocalBase(values["base-url"]),
    api: requireLocalBase(values["api-url"]),
    out: values.out,
    commit: values.commit,
    env,
    extra: Object.fromEntries(extra.filter((name) => name in values).map((name) => [name, values[name]])),
    reportOnly: flags.has("report-only"),
  };
}

// Takes one valued flag (--name value or --name=value) out of argv. Returns { value, rest }; value is null when absent.
export function takeFlag(argv, name) {
  const rest = [];
  let value = null;
  for (let index = 0; index < argv.length; index += 1) {
    const argument = argv[index];
    if (argument === `--${name}`) {
      if (index + 1 >= argv.length || argv[index + 1].startsWith("--")) {
        throw new Error(`--${name} needs a value.`);
      }
      value = argv[index + 1];
      index += 1;
    } else if (argument.startsWith(`--${name}=`)) {
      value = argument.slice(name.length + 3);
    } else {
      rest.push(argument);
    }
  }
  return { value, rest };
}

const REPORT_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]*\.json$/;

// The one way a runner writes: a plain file name inside --out. Returns the written path.
export function writeReport(outDir, name, data) {
  if (!REPORT_NAME.test(name)) {
    throw new Error(`Refusing report name ${name}: a plain file name ending in .json, inside --out.`);
  }
  mkdirSync(outDir, { recursive: true });
  const target = join(outDir, name);
  writeFileSync(target, `${JSON.stringify(data, null, 2)}\n`, "utf8");
  return target;
}

// Before any audit, each seeded slug the route list uses must exist on the API; a missing one stops the run.
export async function checkApiSlugs(apiOrigin, slugs, fetchImpl = fetch) {
  const missing = [];
  for (const slug of slugs) {
    const response = await fetchImpl(new URL(slug.apiPath, apiOrigin).toString(), { cache: "no-store" });
    if (response.status !== 200) {
      missing.push(`${slug.kind} ${slug.slug}: ${response.status}`);
    }
  }
  if (missing.length) {
    throw new Error(`The API does not serve every audited slug, so no page is audited: ${missing.join("; ")}`);
  }
}

// The header every record carries (PD-111, PD-112): what was audited, when, with which tools, and what was not.
export function recordHeader({ tool, commit, env, chrome, toolVersion, digest, notAudited, date = new Date() }) {
  return {
    tool,
    date: date.toISOString(),
    commit,
    env,
    chrome,
    toolVersion,
    sourceDigest: digest ?? null,
    sourceDigestNote: "informational only; it never decides a page state",
    notAudited: [...(notAudited ?? [])],
  };
}

// Plan C10 (finding 9; risk K1): a Lighthouse run that ends in a runtime error alone (NO_NAVSTART, seen in 2 to 4 of 42
// runs on CI runners and in none of 40 local runs) gives no measurement, so it is not a result of the page. One more run
// replaces it, up to RUNTIME_ERROR_REPLACEMENTS times per page and preset; each replaced run is printed and kept in the
// record. A run with a measurement is never replaced, so no metric failure is retried; one runtime error more than the
// allowance, or a runtime error beside any other problem, is a failure.
//
// The writer's second-round review of PR #81 (sweep-01): the allowance is one replacement per three runs, as PD-107 set
// it for three runs, so five runs have two. At the rate Codex's lab evidence of 2026-12-13 recorded (17 runtime errors
// in 380 attempts), one replacement for five runs would fail about 31% of healthy 14-cell jobs (15% at three runs);
// two fail about 4%. A cell whose runs all end in a runtime error still fails, after RUNS + 2 attempts.
//
// Codex finding R81-02 (PR #81): "no measurement" is checked on the run's values, not read from its problems. A run is
// replaceable only when none of its load measurements (LOAD_MEASUREMENTS and the performance score, the values a
// runtime error takes away) is a finite number. A runtime-error run with any of them (say a 200 document, LCP 2750 ms
// and TBT 214 ms) is never replaced: it counts as it is, with its measurements in the record and its runtime error a
// failure. A replaced run's own values stay in the record beside it (the runner's replaced entry), so a value a
// runtime error leaves (an accessibility score) is kept, though no median reads it.
export const RUNTIME_ERROR_REPLACEMENTS = Math.ceil(RUNS / 3);
// FE-10: the flow's load step follows the same rule, one replacement per three runs, so its three runs have one.
export const FLOW_RUNTIME_ERROR_REPLACEMENTS = Math.ceil(FLOW_RUNS / 3);
export const LOAD_MEASUREMENTS = Object.freeze(["cls", "lcp", "tbt", "fcp", "observedFcp", "observedLcp"]);

// The load measurements a run holds, by name; the performance score is "performance score".
export function loadMeasurements(run) {
  const present = LOAD_MEASUREMENTS.filter((name) => finiteOrNull(run?.[name]) !== null);
  if (finiteOrNull(run?.scores?.performance) !== null) {
    present.push("performance score");
  }
  return present;
}

// LAB-01: the page Lighthouse opens before it starts a run's trace (its blankPage setting, about:blank by default). The
// site sends Cross-Origin-Opener-Policy, so a step from about:blank to a page moves to another browser process while
// the trace already runs. When tracing reaches that process too late, navigationStart is lost and the run ends in
// NO_NAVSTART. A small file of the site itself makes the change before the trace starts. Local trial of 2026-12-25:
// 16 of 120 runs lost from about:blank, none of 120 from robots.txt, none of 120 from about:blank without the header.
export function labStartPage(base) {
  return new URL("/robots.txt", base).toString();
}

// The entry a replaced run leaves in the record: its attempt, its runtime error and its own values, so a finite value
// that a configured gate reads (Codex's lab evidence of 2026-12-13: a NO_NAVSTART run with accessibility 1.0) survives.
export function replacedRun(attempt, once) {
  return { run: attempt, problem: once.problems[0], values: once.run ?? null };
}

// once: runOnce's result, { problems, run }.
export function replaceableRun(once, replacedSoFar, allowed = RUNTIME_ERROR_REPLACEMENTS) {
  const problems = once?.problems;
  return replacedSoFar < allowed && Array.isArray(problems) && problems.length === 1
    && /^runtime error [A-Z_]+$/.test(String(problems[0])) && loadMeasurements(once?.run).length === 0;
}

// Codex finding R81-01 (PR #81): a run's document status is its measured navigation's own document response: the
// network entry whose resource type is Document and whose URL is the navigation's document URL (documentUrl). No other
// request (a stylesheet, a redirect hop, a frame's document) stands in for it; a run without that entry has no
// document status (null), and lighthouseRunProblems names it as NO_DOCUMENT_PROBLEM.
export const NO_DOCUMENT_PROBLEM = "no document response for the final URL";

// The URL of the measured navigation's document: Lighthouse's own mainDocumentUrl, which is the URL after any redirect
// and has no fragment, as no network request has one; a report without it gives its final URL without the fragment.
// The writer's pre-push review (r8101-1): the final URL keeps a fragment, so a healthy run of a URL with one matched
// no document. Of several Document entries of that URL the last counts, as Lighthouse's own main resource is the last.
export function documentUrl(lhr) {
  if (typeof lhr?.mainDocumentUrl === "string" && lhr.mainDocumentUrl) {
    return lhr.mainDocumentUrl;
  }
  return typeof lhr?.finalDisplayedUrl === "string" ? lhr.finalDisplayedUrl.split("#")[0] : null;
}

export function documentStatus(lhr) {
  const items = lhr?.audits?.["network-requests"]?.details?.items;
  const url = documentUrl(lhr);
  const document = (Array.isArray(items) ? items : [])
    .filter((item) => item?.resourceType === "Document" && url !== null && item?.url === url)
    .at(-1);
  return typeof document?.statusCode === "number" ? document.statusCode : null;
}

// The problems of one Lighthouse result against the URL it was asked to measure: a runtime error, another final URL,
// another main document, and a document response that is missing (R81-01) or is not 200.
//
// The writer's second-round review of PR #81 (code-1): the measured document must be the target's own. A redirect that
// page script hides (a 307 to another page whose script calls history.replaceState back to the requested URL) leaves
// the final URL equal to the target while the document Lighthouse measured is the other page's; its main document URL
// names that page, so the run fails. The target is compared without its fragment, as no document URL has one. A report
// without a main document URL has only its final URL, which the final-URL check already reads.
export const OTHER_DOCUMENT_PROBLEM = "main document URL";
export function lighthouseRunProblems(lhr, targetUrl) {
  const problems = [];
  if (lhr?.runtimeError) {
    problems.push(`runtime error ${lhr.runtimeError.code}`);
  }
  if (lhr?.finalDisplayedUrl !== targetUrl) {
    problems.push(`final URL ${lhr?.finalDisplayedUrl}`);
  }
  const main = typeof lhr?.mainDocumentUrl === "string" && lhr.mainDocumentUrl ? lhr.mainDocumentUrl : null;
  if (main !== null && main !== String(targetUrl).split("#")[0]) {
    problems.push(`${OTHER_DOCUMENT_PROBLEM} ${main}`);
  }
  const status = documentStatus(lhr);
  if (status === null) {
    problems.push(NO_DOCUMENT_PROBLEM);
  } else if (status !== 200) {
    problems.push(`document status ${status}`);
  }
  return problems;
}

// One Lighthouse result's values as a lab run records them (R81-02: the replacement rule reads these, so the test
// replays the parser the runner uses). A value Lighthouse did not give is null. lanternLcpScripts is the runner's
// (it needs the run's artifacts) and is null here.
export function lighthouseRunValues(lhr, categories) {
  const scores = Object.fromEntries(categories.map((category) => [category, lhr?.categories?.[category]?.score ?? null]));
  // The three PD-107 metrics by name (LAB_BUDGET's keys), so the run's type names them.
  /** @param {"cls" | "lcp" | "tbt"} name @returns {number | null} */
  const metric = (name) => lhr?.audits?.[LAB_BUDGET[name].audit]?.numericValue ?? null;
  return {
    cls: metric("cls"),
    lcp: metric("lcp"),
    tbt: metric("tbt"),
    benchmarkIndex: lhr?.environment?.benchmarkIndex ?? null,
    cpuSlowdownMultiplier: lhr?.configSettings?.throttling?.cpuSlowdownMultiplier ?? null,
    ...lcpDetail(lhr),
    lanternLcpScripts: null,
    scores,
    finalUrl: lhr?.finalDisplayedUrl ?? null,
    status: documentStatus(lhr),
  };
}

// Lead findings L81-1 and L81-2 (PR #81): what the lab records of its host and of each run.
// - L81-1: Lighthouse's simulated throttling multiplies the CPU time it observed on the host by cpuSlowdownMultiplier,
//   so a slower host gives a higher TBT on an unchanged page. Before any page the runner reads the host's benchmark
//   index (Lighthouse's own benchmark, lhr.environment.benchmarkIndex) from CPU_CALIBRATION.samples navigations of
//   CPU_CALIBRATION.path; their median is the host's index. Each run keeps the index Lighthouse measured for it and
//   the CPU multiplier it applied. The mobile multiplier is calibrated to the host (calibrateCpu): m = base x the host's
//   index / reference, so a slower host is slowed less and a faster one more, and the simulated CPU is the same.
//   reference (R) and the band [min, max] are provisional method values that D-06 owns (the PD-107 amendment row).
//   R = 3490.5 is the median of the host indexes of the first three recording-only CI runs at throwaway commit
//   fffb100 on three hosts (run 47921817275, attempts 1-3: 3490.5, 2487.5 and 3559), as it is, by the rule fixed before
//   any of them was read. The band [2, 8] puts the host index in [1745.25, 6981]. A host whose m falls outside the band
//   fails with "host outside the calibration band"; m is never clamped. Desktop stays Lighthouse's desktop preset (1x).
// - L81-2: each run keeps its LCP element's selector (never its text), the LCP breakdown of Lighthouse 13's insight
//   (time to first byte, resource load delay and duration, element render delay; observed, not simulated), the
//   observed LCP and the server response time, so a lab LCP can be traced to the page or to the lab.
export const CPU_CALIBRATION = Object.freeze({ base: 4, samples: 3, path: "/health", reference: 3490.5, min: 2, max: 8 });

/** @param {number[]} indexes */
export function hostBenchmark(indexes) {
  if (!Array.isArray(indexes) || indexes.length !== CPU_CALIBRATION.samples) {
    throw new Error(`The calibration needs exactly ${CPU_CALIBRATION.samples} benchmark indexes; got ${Array.isArray(indexes) ? indexes.length : "none"}.`);
  }
  if (indexes.some((value) => typeof value !== "number" || !Number.isFinite(value) || value <= 0)) {
    throw new Error("Every calibration benchmark index must be a positive finite number.");
  }
  return { indexes: [...indexes], median: median(indexes, CPU_CALIBRATION.samples) };
}

/**
 * The mobile CPU multiplier for this host (lead finding L81-1): base x median(indexes) / reference. A multiplier outside
 * [min, max] is refused, never clamped, so a failure the host causes stays apart from one the page causes.
 * @param {number[]} indexes
 */
export function calibrateCpu(indexes) {
  const host = hostBenchmark(indexes);
  const { base, reference, min, max } = CPU_CALIBRATION;
  const multiplier = (base * host.median) / reference;
  if (!(multiplier >= min && multiplier <= max)) {
    throw new Error(`host outside the calibration band: a benchmark index of ${host.median} gives a CPU multiplier of `
      + `${Math.round(multiplier * 100) / 100}, outside [${min}, ${max}] (reference ${reference})`);
  }
  return { ...host, reference, multiplier, band: [min, max] };
}

// Whether a Lighthouse mode calibrates the host (the writer's pre-push review, l81-4): the full mode scores the
// performance category and the metrics mode judges the PD-107 metrics, both of which depend on the mobile CPU
// multiplier, so both calibrate and refuse a host outside the band. The a11y mode scores the accessibility category
// alone, which does not, so it runs on Lighthouse's own mobile preset on any host and records no calibration.
export function calibratesCpu(mode) {
  return mode === "full" || mode === "metrics";
}

// The audits each lab run needs beside its categories: the document status, the observed metrics, the LCP breakdown
// and the server response time.
export const LAB_DETAIL_AUDITS = Object.freeze(["network-requests", "metrics", "lcp-breakdown-insight", "server-response-time"]);

const finiteOrNull = (value) => (typeof value === "number" && Number.isFinite(value) ? value : null);

// One Lighthouse result's LCP detail. A value Lighthouse did not give is null, never invented.
export function lcpDetail(lhr) {
  const audits = lhr?.audits ?? {};
  const items = Array.isArray(audits["lcp-breakdown-insight"]?.details?.items) ? audits["lcp-breakdown-insight"].details.items : [];
  const table = items.find((item) => item?.type === "table");
  const node = items.find((item) => item?.type === "node");
  const part = (name) => finiteOrNull((Array.isArray(table?.items) ? table.items : []).find((row) => row?.subpart === name)?.duration);
  const observed = Array.isArray(audits.metrics?.details?.items) ? audits.metrics.details.items[0] : undefined;
  return {
    lcpElement: typeof node?.selector === "string" && node.selector ? node.selector : null,
    lcpBreakdown: table ? {
      ttfb: part("timeToFirstByte"),
      loadDelay: part("resourceLoadDelay"),
      loadDuration: part("resourceLoadDuration"),
      renderDelay: part("elementRenderDelay"),
    } : null,
    observedLcp: finiteOrNull(observed?.observedLargestContentfulPaint),
    serverResponseTime: finiteOrNull(audits["server-response-time"]?.numericValue),
    // L81-2: the simulated and the observed FCP, so a run's LCP can be read against its first paint.
    fcp: finiteOrNull(observed?.firstContentfulPaint),
    observedFcp: finiteOrNull(observed?.observedFirstContentfulPaint),
  };
}

/**
 * L81-2: the script requests whose evaluation Lantern's LCP graphs (optimistic and pessimistic) count. Lantern keeps a
 * script's evaluation only when the script finished loading and its first evaluation started before the observed LCP
 * (FirstContentfulPaint.getRenderBlockingNodeData), so a script counted here puts its simulated download and evaluation
 * into the simulated LCP. The document's inline scripts are no script request and are not counted. Without both graphs
 * there is no list (null), never an empty one.
 * @param {any[] | null | undefined} graphs
 * @returns {string[] | null}
 */
export function lanternScriptEvaluations(graphs) {
  if (!Array.isArray(graphs) || !graphs.length || graphs.some((graph) => typeof graph?.traverse !== "function")) {
    return null;
  }
  const counted = new Set();
  for (const graph of graphs) {
    const requested = new Set();
    const evaluated = new Set();
    graph.traverse((node) => {
      if (node?.type === "network" && node.request?.resourceType === "Script") {
        requested.add(node.request.url);
      } else if (node?.type === "cpu") {
        for (const url of node.getEvaluateScriptURLs()) {
          evaluated.add(url);
        }
      }
    });
    for (const url of evaluated) {
      if (requested.has(url)) {
        counted.add(url);
      }
    }
  }
  return [...counted].sort();
}

// What a judged lab run must carry (metrics mode): its host index, its CPU multiplier, its LCP element and the
// breakdown's time to first byte and render delay (a text element has no resource load rows).
export function labRunProblems(run) {
  const positive = (value) => typeof value === "number" && Number.isFinite(value) && value > 0;
  const problems = [];
  if (!positive(run?.benchmarkIndex)) {
    problems.push("no benchmark index");
  }
  if (!positive(run?.cpuSlowdownMultiplier)) {
    problems.push("no CPU multiplier");
  }
  if (typeof run?.lcpElement !== "string" || !run.lcpElement) {
    problems.push("no LCP element");
  }
  if (finiteOrNull(run?.lcpBreakdown?.ttfb) === null || finiteOrNull(run?.lcpBreakdown?.renderDelay) === null) {
    problems.push("no LCP breakdown");
  }
  // L81-2: the simulated and observed FCP and LCP, and how many script evaluations Lantern's LCP counted.
  if ([run?.fcp, run?.observedFcp, run?.lcp, run?.observedLcp].some((value) => finiteOrNull(value) === null)) {
    problems.push("no FCP or LCP (simulated and observed)");
  }
  if (!Number.isInteger(run?.lanternLcpScripts) || run.lanternLcpScripts < 0) {
    problems.push("no count of the script evaluations Lantern's LCP counted");
  }
  return problems;
}

// L81-2: what an LCP breach says of Lantern, run by run. It names the cause; the gate never drops or discounts a run.
function lanternCause(runs) {
  const counted = runs.flatMap((run, index) => (run?.lanternLcpScripts > 0 ? [runNumber(run, index)] : []));
  if (!counted.length) {
    return `Lantern's LCP counted no script evaluation before the observed LCP in any of the ${runs.length} runs`;
  }
  const listed = counted.length === 1 ? `run ${counted[0]}` : `runs ${counted.slice(0, -1).join(", ")} and ${counted.at(-1)}`;
  return `Lantern's LCP counted a script evaluation that started before the observed LCP in ${listed} of the ${runs.length} counted`;
}

// A counted run's number is its attempt, as the runner's log and its problems number it (the writer's pre-push review,
// l81-1: after a replaced run the position in the list is not the attempt). A run without one (a fixture) is numbered by
// its position.
function runNumber(run, index) {
  return Number.isInteger(run?.attempt) && run.attempt > 0 ? run.attempt : index + 1;
}

// Codex's assessment (PR #81): one log line per lab cell with its runs at or over each bound, of the runs that have the
// value, and its runs whose LCP was in the first paint, of the runs counted (the writer's pre-push review, assess-2: a
// run without a value is no run below the bound).
export function assessmentLines(pages) {
  return (pages ?? []).map((cell) => {
    const over = Object.entries(cell.metrics ?? {}).map(([name, metric]) => `${name} ${metric.atOrOver}/${metric.measured} at or over ${metric.below}`).join(", ");
    return `${cell.page} (${cell.preset}): ${over}; LCP in the first paint in ${cell.lcpInFirstPaint}/${(cell.runs ?? []).length} runs`;
  });
}

// The Lighthouse lab summary: every lab page on both presets with exactly RUNS runs; per page and preset, the median
// metrics (PD-107) and the median category scores against THRESHOLDS. A page or preset that is missing fails.
export const PRESETS = Object.freeze(["mobile", "desktop"]);

/**
 * @param {any[]} results
 * @param {{ pages: string[], thresholds: Record<string, Record<string, number | null>>, metrics?: boolean,
 *   cpu?: Record<string, number> | null }} options cpu: the multiplier each preset must have applied (L81-1).
 */
export function summarizeLighthouse(results, { pages, thresholds, metrics: judgeLab = true, cpu = null }) {
  const failures = [];
  const summaries = [];
  for (const page of pages) {
    for (const preset of PRESETS) {
      const result = results.find((item) => item.page === page && item.preset === preset);
      if (!result) {
        failures.push(`${page} (${preset}): no result`);
        continue;
      }
      const problems = [...(result.problems ?? [])];
      if (!Array.isArray(result.runs) || result.runs.length !== RUNS) {
        problems.push(`${RUNS} runs are needed; got ${Array.isArray(result.runs) ? result.runs.length : 0}`);
      }
      const runs = Array.isArray(result.runs) ? result.runs : [];
      const lab = judgeLab ? judgeMetrics(runs) : null;
      if (lab) {
        problems.push(...lab.failures.map((failure) => (failure.startsWith("lcp: median ") ? `${failure}; ${lanternCause(runs)}` : failure)));
        // L81-1, L81-2: a judged run carries its host index, CPU multiplier and LCP detail.
        runs.forEach((run, index) => problems.push(...labRunProblems(run).map((problem) => `run ${runNumber(run, index)}: ${problem}`)));
        // L81-1: each run applied the multiplier its preset was given, the calibrated one on mobile.
        const applied = cpu?.[preset];
        if (typeof applied === "number") {
          runs.forEach((run, index) => {
            if (run?.cpuSlowdownMultiplier !== applied) {
              problems.push(`run ${runNumber(run, index)}: CPU multiplier ${run?.cpuSlowdownMultiplier}, not the calibrated ${applied}`);
            }
          });
        }
      }
      /** @type {Record<string, { median: number | null, threshold: number | null, within: boolean }>} */
      const categories = {};
      for (const [category, threshold] of Object.entries(thresholds[page] ?? {})) {
        const scores = runs.map((run) => run?.scores?.[category]);
        if (!scores.every((score) => typeof score === "number" && Number.isFinite(score)) || scores.length !== RUNS) {
          categories[category] = { median: null, threshold, within: false };
          if (typeof threshold === "number") {
            problems.push(`${category}: ${RUNS} scores are needed`);
          }
          continue;
        }
        const value = median(scores);
        const within = typeof threshold !== "number" || value >= threshold;
        categories[category] = { median: value, threshold, within };
        if (!within) {
          problems.push(`${category} ${Math.round(value * 100)} fell below ${Math.round(threshold * 100)}`);
        }
      }
      summaries.push({
        page,
        preset,
        metrics: lab?.metrics ?? null,
        // Codex's assessment: how many runs painted their LCP element in the first paint (observed LCP equal to the
        // observed FCP), beside the simulated and observed LCP and the LCP element each run keeps below.
        lcpInFirstPaint: runs.filter((run) => finiteOrNull(run?.observedLcp) !== null && run.observedLcp === run?.observedFcp).length,
        categories,
        problems,
        // Each counted run by its attempt, with its three PD-107 values as measured (the writer's pre-push review:
        // assess-1, l81-1), so a count above is checked against the runs it counts.
        runs: runs.map((run, index) => ({
          attempt: runNumber(run, index),
          cls: run?.cls ?? null,
          tbt: run?.tbt ?? null,
          benchmarkIndex: run?.benchmarkIndex ?? null,
          cpuSlowdownMultiplier: run?.cpuSlowdownMultiplier ?? null,
          lcp: run?.lcp ?? null,
          observedLcp: run?.observedLcp ?? null,
          lcpElement: run?.lcpElement ?? null,
          lcpBreakdown: run?.lcpBreakdown ?? null,
          serverResponseTime: run?.serverResponseTime ?? null,
          fcp: run?.fcp ?? null,
          observedFcp: run?.observedFcp ?? null,
          lanternLcpScripts: run?.lanternLcpScripts ?? null,
        })),
      });
      failures.push(...problems.map((problem) => `${page} (${preset}): ${problem}`));
    }
  }
  return { ok: failures.length === 0, failures, pages: summaries };
}

// The user flow (plan C2): a fixed list of steps on the lesson page, each a Lighthouse timespan around one click, run
// three times per preset and judged on the median INP < 200 ms (PD-107, provisional: D-06). A run without an INP value
// fails the step instead of passing. A step runs on the presets where its control is shown (the nav toggle exists only
// at phone widths). The only allowed skip is chapter seek, with the printed reason, and only while the page has no
// chapter control; if chapters appear, the skip itself fails and the step must run.
export const FLOW_INP_BELOW = 200;
export const FLOW_STEPS = Object.freeze([
  Object.freeze({ name: "theme toggle", selector: ".theme-toggle", presets: Object.freeze(["mobile", "desktop"]) }),
  Object.freeze({ name: "chapter seek", selector: ".transcript-list .transcript-segment", presets: Object.freeze(["mobile", "desktop"]) }),
  Object.freeze({ name: "nav toggle", selector: ".site-nav-toggle", presets: Object.freeze(["mobile"]) }),
  Object.freeze({ name: "tutor launcher", selector: ".assistant-launcher", presets: Object.freeze(["mobile", "desktop"]) }),
]);
export const ALLOWED_FLOW_SKIPS = Object.freeze({ "chapter seek": "strict serves no chapters (F23)" });

export function expectedFlowSteps() {
  return FLOW_STEPS.flatMap((step) => step.presets.map((preset) => ({ name: step.name, preset })));
}

// steps: [{ name, preset, present, inp: [one value per run], skipped }]; skipped is the printed reason or null.
/** @param {{ name: string, preset: string, present: boolean, skipped: string | null, inp: (number | null)[] }[]} steps */
export function judgeFlow(steps) {
  const failures = [];
  const judged = [];
  for (const expected of expectedFlowSteps()) {
    const label = `${expected.name} (${expected.preset})`;
    const found = steps.filter((step) => step.name === expected.name && step.preset === expected.preset);
    if (found.length !== 1) {
      failures.push(`${label}: ${found.length} results, expected 1`);
      continue;
    }
    const [step] = found;
    if (step.skipped) {
      if (ALLOWED_FLOW_SKIPS[step.name] !== step.skipped) {
        failures.push(`${label}: skipped without an allowed reason`);
      } else if (step.present !== false) {
        failures.push(`${label}: skipped although its control is present; the step must run`);
      } else {
        judged.push({ ...expected, skipped: step.skipped, median: null, within: null });
      }
      continue;
    }
    const values = Array.isArray(step.inp) ? step.inp : [];
    if (!step.present) {
      failures.push(`${label}: its control is missing`);
    } else if (values.length !== FLOW_RUNS) {
      failures.push(`${label}: ${FLOW_RUNS} runs are needed; got ${values.length}`);
    } else if (values.some((value) => typeof value !== "number" || !Number.isFinite(value))) {
      failures.push(`${label}: a run has no INP value`);
    } else {
      const value = median(values, FLOW_RUNS);
      const within = value < FLOW_INP_BELOW;
      judged.push({ ...expected, skipped: null, median: value, within });
      if (!within) {
        failures.push(`${label}: median INP ${value} ms is not below ${FLOW_INP_BELOW} ms`);
      }
    }
  }
  for (const step of steps) {
    if (!expectedFlowSteps().some((expected) => expected.name === step.name && expected.preset === step.preset)) {
      failures.push(`${step.name} (${step.preset}): not a listed step`);
    }
  }
  return { ok: failures.length === 0, failures, steps: judged };
}

// FE-10: the flow's load step as a run that replaceableRun can judge: its values, and its runtime error beside the
// problems its page already has. A flow without that step's result has no load to judge, which is a problem too.
export function flowLoadRun(lhr, pageProblems = []) {
  const own = lhr ? (lhr.runtimeError ? [`runtime error ${lhr.runtimeError.code}`] : []) : ["no result"];
  return { problems: [...own, ...pageProblems], own, run: lighthouseRunValues(lhr, ["performance"]) };
}

// The scripted keyboard walk (plan C2, C12): per route, state and viewport, the Tab order with each stop's role, name,
// focus-indicator geometry and whether something covers it; whether the walk ended (focus left the page or wrapped to
// its first stop) or was trapped; and, for the chat states, whether focus returns to the launcher after Escape and after
// the close button. A scripted walk is never a person's keyboard record (fence 3).
export const FOCUS_RETURN_CLOSES = Object.freeze(["Escape", "close button"]);
// The steps after which a modal panel must leave no element inert (plan C8, F15).
export const MODAL_STEPS = Object.freeze(["Escape", "close button", "navigate", "resize to 1280 px"]);

// Plan C8 (F6): a text field may show its focus on the box around it instead of on itself. The tutor's compose box does
// so, because the chat ring on the light theme's white field would fall under 3:1, so the ring sits outside the box.
// describeFocus lists the focused element's nearest ancestors (at most FOCUS_WITHIN_DEPTH, nearest first) when the
// element draws no indicator of its own. For each it records:
// - whether it draws an outline or a box shadow now;
// - whether a stylesheet rule with :focus-within that matches it declares that outline or shadow;
// - whether its box holds the element's box.
// The stop's indicator is the first ancestor that passes all three, named by its selector. A ring that an ancestor
// always draws, or one that no :focus-within rule declares, never counts.
export const FOCUS_WITHIN_DEPTH = 3;

/**
 * @param {{ selector: string, outline: boolean, shadow: boolean, focusWithinOutline: boolean,
 *   focusWithinShadow: boolean, holdsElement: boolean }[] | undefined} ancestors
 * @returns {string | null}
 */
export function focusWithinIndicator(ancestors) {
  for (const ancestor of (ancestors ?? []).slice(0, FOCUS_WITHIN_DEPTH)) {
    const drawn = (ancestor.outline && ancestor.focusWithinOutline) || (ancestor.shadow && ancestor.focusWithinShadow);
    if (drawn && ancestor.holdsElement) {
      return ancestor.selector;
    }
  }
  return null;
}

/**
 * @param {any[]} walks
 * @param {{ route: string, viewport: string, state: string }[]} expected
 * @param {{ focusReturnStates?: string[] }} [options]
 */
export function judgeKeyboardWalk(walks, expected, { focusReturnStates = [], modalStates = [] } = {}) {
  const failures = [];
  const walkKey = (item) => `${item.route} | ${item.state} | ${item.viewport}`;
  const keys = new Set(walks.map(walkKey));
  for (const cell of expected) {
    if (!keys.has(walkKey(cell))) {
      failures.push(`${walkKey(cell)}: no walk`);
    }
  }
  for (const walk of walks) {
    const key = walkKey(walk);
    if (!expected.some((cell) => walkKey(cell) === key)) {
      failures.push(`${key}: not an expected walk`);
    }
    if (!walk.rendered?.ok) {
      failures.push(`${key}: the page did not render as expected (${(walk.rendered?.problems ?? ["no render check"]).join("; ")})`);
      continue;
    }
    if (!walk.stops?.length) {
      failures.push(`${key}: no focusable stop`);
    }
    for (const [index, stop] of (walk.stops ?? []).entries()) {
      if (!stop.indicatorVisible) {
        failures.push(`${key}: stop ${index + 1} (${stop.role} "${stop.name}") shows no focus indicator`);
      }
      if (stop.obscured) {
        const where = stop.obscuredBecause === "outside the viewport" ? "is outside the viewport"
          : stop.obscuredBecause === "no size" ? "has no size" : `is covered${stop.coveredBy ? ` by ${stop.coveredBy}` : ""}`;
        failures.push(`${key}: stop ${index + 1} (${stop.role} "${stop.name}") ${where}`);
      }
    }
    if (walk.trap) {
      failures.push(`${key}: focus is trapped`);
    } else if (!walk.ended) {
      failures.push(`${key}: the walk did not end within its stop limit`);
    }
    if (focusReturnStates.includes(walk.state)) {
      const checks = Array.isArray(walk.focusReturn) ? walk.focusReturn : [];
      for (const closedBy of FOCUS_RETURN_CLOSES) {
        const check = checks.find((item) => item.closedBy === closedBy);
        if (!check) {
          failures.push(`${key}: no focus-return check after ${closedBy}`);
        } else if (check.returned !== true) {
          failures.push(`${key}: focus did not return to the launcher after ${closedBy}`);
        }
      }
    }
    if (modalStates.includes(walk.state)) {
      const modal = walk.modal ?? {};
      const open = modal.whileOpen ?? {};
      if (open.modal !== true) {
        failures.push(`${key}: the open panel is not modal`);
      }
      if (open.siblingsInert !== true) {
        failures.push(`${key}: the page behind the modal panel is not inert`);
      }
      if (open.tabStayedInPanel !== true) {
        failures.push(`${key}: Tab reached the page while the panel was modal`);
      }
      const steps = Array.isArray(modal.steps) ? modal.steps : [];
      for (const name of MODAL_STEPS) {
        const step = steps.find((item) => item.step === name);
        if (!step) {
          failures.push(`${key}: no modal check after ${name}`);
        } else if (step.problem) {
          failures.push(`${key}: the modal check after ${name} could not run (${step.problem})`);
        } else if (step.inertLeft !== 0) {
          failures.push(`${key}: ${step.inertLeft} element(s) left inert after ${name}`);
        } else if (FOCUS_RETURN_CLOSES.includes(name) && step.open !== false) {
          failures.push(`${key}: the modal panel stayed open after ${name}`);
        } else if (FOCUS_RETURN_CLOSES.includes(name) && step.returned !== true) {
          failures.push(`${key}: focus did not return to the launcher after ${name}`);
        }
      }
    }
  }
  return { ok: failures.length === 0, failures };
}

// --- The vitals check (plan C4; design E6a; PD-109, PD-113) -----------------------------------------------------------

// The strict sample's fields, as lib/web-vitals.ts builds them; the navigation types the client never sends.
export const STRICT_VITAL_FIELDS = Object.freeze([
  "build_sha", "connection_type", "delta", "form_factor", "metric_id", "metric_name", "navigation_type", "path", "rating", "route", "value",
]);
export const DROPPED_NAVIGATION_TYPES = Object.freeze(["soft-navigation", "back-forward-cache"]);
export const VITALS_DOCUMENTS = Object.freeze(["A", "B"]);

/**
 * The browser check of the reporter: document A (hard load, two in-app navigations, hide, show, interaction, hide) and
 * document B (hard load, hide, show, layout shift, resize across 768 px, hide). Every sample has exactly the strict
 * fields, the audited build, the document's route template as route and path, the form factor of the load, a navigation
 * type that is a document load, and an API answer of 2xx; each metric has one id per document; in A both navigations
 * stayed in the document; in B CLS is sent again with a larger value after the resize.
 * @param {any[]} documents
 * @param {{ commit: string, route: string, formFactor: string }} expected
 */
export function judgeVitalsCheck(documents, { commit, route, formFactor }) {
  const failures = [];
  for (const name of VITALS_DOCUMENTS) {
    const document = documents.find((item) => item.name === name);
    if (!document) {
      failures.push(`document ${name}: missing`);
      continue;
    }
    if (!document.rendered?.ok) {
      failures.push(`document ${name}: the page did not render as expected (${(document.rendered?.problems ?? []).join("; ")})`);
      continue;
    }
    const samples = Array.isArray(document.samples) ? document.samples : [];
    if (samples.length === 0) {
      failures.push(`document ${name}: no sample was sent`);
      continue;
    }
    const ids = new Map();
    samples.forEach((sample, index) => {
      const body = sample.body && typeof sample.body === "object" ? sample.body : {};
      const label = `document ${name}: sample ${index + 1} (${body.metric_name ?? "?"})`;
      if (JSON.stringify(Object.keys(body).sort()) !== JSON.stringify(STRICT_VITAL_FIELDS)) {
        failures.push(`${label}: its fields are not the strict set`);
      }
      if (body.build_sha !== commit) {
        failures.push(`${label}: build ${body.build_sha} is not the audited ${commit}`);
      }
      if (body.route !== route || body.path !== route) {
        failures.push(`${label}: route ${body.route} and path ${body.path}, expected ${route} for both`);
      }
      if (body.form_factor !== formFactor) {
        failures.push(`${label}: form factor ${body.form_factor}, expected the load's ${formFactor}`);
      }
      if (DROPPED_NAVIGATION_TYPES.includes(body.navigation_type)) {
        failures.push(`${label}: navigation type ${body.navigation_type} is not a document load`);
      }
      if (!(typeof sample.status === "number" && sample.status >= 200 && sample.status < 300)) {
        failures.push(`${label}: the API answered ${sample.status}`);
      }
      const seen = ids.get(body.metric_name) ?? new Set();
      seen.add(body.metric_id);
      ids.set(body.metric_name, seen);
    });
    for (const [metricName, seen] of ids) {
      if (seen.size !== 1) {
        failures.push(`document ${name}: ${metricName} was sent under ${seen.size} ids`);
      }
    }
    const steps = Array.isArray(document.steps) ? document.steps : [];
    if (name === "A") {
      const soft = steps.filter((step) => step.step === "soft navigation");
      if (soft.length !== 2 || !soft.every((step) => step.soft === true)) {
        failures.push("document A: the two in-app navigations did not both stay in the document");
      }
    } else {
      const cls = samples.filter((sample) => sample.body?.metric_name === "CLS");
      if (cls.length < 2) {
        failures.push(`document B: CLS was sent ${cls.length} time(s); the shift before the last hide must be sent again`);
      } else if (!(cls[cls.length - 1].body.value > cls[0].body.value)) {
        failures.push("document B: the CLS sent last is not larger than the first");
      }
      if (!steps.some((step) => step.step === "resize" && step.width >= 768 && step.sameDocument === true)) {
        failures.push("document B: no resize across 768 px within the document");
      }
    }
  }
  return { ok: failures.length === 0, failures };
}

// --- The layout check (plan C7; design E7; F12) -------------------------------------------------------------------------

// The lesson video's status slot is measured in its three states, at three phone widths and one desktop width, each at
// the browser's default root font and at twice it. The slot's height must be the same in every state of a width and
// font, and no layout shift may move the video or its slot.
export const LAYOUT_WIDTHS = Object.freeze([320, 360, 390, 1280]);
export const LAYOUT_ROOT_FONTS = Object.freeze(["100%", "200%"]);
export const VIDEO_STATES = Object.freeze(["preparing", "ready", "error"]);
// Heights within this many CSS pixels are equal (layout rounds to 1/64 px).
export const SLOT_HEIGHT_TOLERANCE = 0.05;

export function expectedLayoutCells() {
  return LAYOUT_WIDTHS.flatMap((width) =>
    LAYOUT_ROOT_FONTS.flatMap((rootFont) => VIDEO_STATES.map((state) => ({ width, rootFont, state }))),
  );
}

function layoutCellKey(cell) {
  return `${cell.width} px, root font ${cell.rootFont}, ${cell.state}`;
}

/**
 * Judges the layout check's cells. A cell fails when it is missing, did not render, did not reach its state, has no
 * slot, did not apply its root font (16 px at 100%), or holds a layout shift with the video or the slot among its
 * sources; a width and font fail when their states' slot heights differ.
 * @param {any[]} cells
 */
export function judgeLayoutCheck(cells) {
  const failures = [];
  const found = new Map((cells ?? []).map((cell) => [layoutCellKey(cell), cell]));
  for (const expected of expectedLayoutCells()) {
    const key = layoutCellKey(expected);
    const cell = found.get(key);
    if (!cell) {
      failures.push(`${key}: missing`);
      continue;
    }
    if (!cell.rendered?.ok) {
      failures.push(`${key}: the page did not render (${(cell.rendered?.problems ?? []).join("; ")})`);
      continue;
    }
    if (!cell.stateReached) {
      failures.push(`${key}: the video never reached the state`);
      continue;
    }
    if (typeof cell.slotHeight !== "number" || !(cell.slotHeight > 0)) {
      failures.push(`${key}: no video status slot`);
    }
    const percent = Number.parseFloat(expected.rootFont);
    if (cell.rootFontPx !== (16 * percent) / 100) {
      failures.push(`${key}: the root font is ${cell.rootFontPx} px, not ${(16 * percent) / 100} px`);
    }
    for (const shift of cell.shifts ?? []) {
      if ((shift.sources ?? []).some((source) => source.videoOrSlot)) {
        failures.push(`${key}: a layout shift of ${shift.value} moved the video or its status slot`);
      }
    }
  }
  for (const width of LAYOUT_WIDTHS) {
    for (const rootFont of LAYOUT_ROOT_FONTS) {
      const heights = VIDEO_STATES.map((state) => found.get(layoutCellKey({ width, rootFont, state }))?.slotHeight).filter(
        (height) => typeof height === "number",
      );
      if (heights.length > 1 && Math.max(...heights) - Math.min(...heights) > SLOT_HEIGHT_TOLERANCE) {
        failures.push(`${width} px, root font ${rootFont}: the slot's height differs between states (${heights.join(", ")} px)`);
      }
    }
  }
  return { ok: failures.length === 0, failures };
}
