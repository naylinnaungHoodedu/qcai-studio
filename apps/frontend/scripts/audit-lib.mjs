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

// The Lighthouse lab summary: every lab page on both presets with exactly three runs; per page and preset, the median
// metrics (PD-107) and the median category scores against THRESHOLDS. A page or preset that is missing fails.
export const PRESETS = Object.freeze(["mobile", "desktop"]);

/**
 * @param {any[]} results
 * @param {{ pages: string[], thresholds: Record<string, Record<string, number | null>>, metrics?: boolean }} options
 */
export function summarizeLighthouse(results, { pages, thresholds, metrics: judgeLab = true }) {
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
        problems.push(...lab.failures);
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
      summaries.push({ page, preset, metrics: lab?.metrics ?? null, categories, problems });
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
    } else if (values.length !== RUNS) {
      failures.push(`${label}: ${RUNS} runs are needed; got ${values.length}`);
    } else if (values.some((value) => typeof value !== "number" || !Number.isFinite(value))) {
      failures.push(`${label}: a run has no INP value`);
    } else {
      const value = median(values);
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
