// Phase 11 slice 11-C (design E8, E10; plan C1): the pure part of the browser audits. No browser is imported here, so
// every rule below is unit-tested on fixtures (tests/audit-tooling.integration.test.ts) and the runners only collect.
//
// What it decides:
// - requireLocalBase: the audits run against localhost or 127.0.0.1 only, never a deployed host (plan fence 2).
// - median: the lab metrics are the median of exactly three runs; fewer is refused, never averaged.
// - judgeMetrics: the lab budget (PD-107): CLS < 0.1, LCP < 2500 ms, TBT < 200 ms (the INP proxy); a run without a value
//   fails. LCP and TBT are provisional (D-06); CLS is the plan's value used as a lab bound. A lab result is never AC-11-1
//   evidence (plan C7, fence 3).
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
import { readFileSync } from "node:fs";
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

export const RUNS = 3;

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
export function judgeMetrics(runs) {
  /** @type {Record<string, { median: number | null, below: number, provisional: boolean, within: boolean }>} */
  const metrics = {};
  const failures = [];
  for (const [name, budget] of Object.entries(LAB_BUDGET)) {
    const values = (runs ?? []).map((run) => run?.[name]);
    if (values.length !== RUNS || values.some((value) => typeof value !== "number" || !Number.isFinite(value))) {
      metrics[name] = { median: null, below: budget.below, provisional: budget.provisional, within: false };
      failures.push(`${name}: ${RUNS} runs with a value are needed; got ${values.filter(Number.isFinite).length}`);
      continue;
    }
    const value = median(values);
    const within = value < budget.below;
    metrics[name] = { median: value, below: budget.below, provisional: budget.provisional, within };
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

function pairFor(selector, contrastPairs) {
  return contrastPairs.find((pair) => (pair.selectors ?? []).some((fragment) => selector.includes(fragment))) ?? null;
}

// cells: [{ route, theme, viewport, state, rendered: { ok, problems }, violations: [axe result], incomplete: [axe result] }]
// options: { expected: [cell keys' parts], dispositions: [{ rule, route, state }], contrastPairs: [{ name, selectors }] }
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
          }
        }
        if (kind === "incomplete" && entry.rule === "color-contrast") {
          for (const selector of entry.selectors) {
            const pair = pairFor(selector, contrastPairs);
            contrastIncompletes.push({ cell: key, selector, pair: pair?.name ?? null });
            if (!pair) {
              failures.push(`${key}: color-contrast incomplete at ${selector} maps to no token pair`);
            }
          }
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
    entries,
  };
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

// entries: [{ path, bytes }]. Sorted by path; each line is the path and the sha256 of its (normalised) bytes.
export function sourceDigest(entries) {
  const lines = [...entries]
    .sort((left, right) => (left.path < right.path ? -1 : left.path > right.path ? 1 : 0))
    .map(({ path, bytes }) => {
      const buffer = Buffer.from(bytes);
      const content = isBinary(path, buffer) ? buffer : Buffer.from(buffer.toString("latin1").replace(/\r\n/g, "\n"), "latin1");
      return `${path}\t${createHash("sha256").update(content).digest("hex")}\n`;
    });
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
