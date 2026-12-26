// Phase 11 slice 11-C (plan C11; PD-111, PD-112; E10, F17): the dated CI record. The frontend-browser job's two parts
// each write their reports; the frontend-browser-record job joins them into one small JSON named
// YYYY-MM-DD_<sha7>_ci.json, prints its sha256 and keeps it 90 days as the browser-audit-record artifact. One such
// artifact, of the last green run before a pull request, is committed byte for byte under docs/accessibility/audits/
// with a <name>.source.json sibling (run id, sha256, informational source digest). The sibling's sha256 catches an
// accidental edit only: both files can be rewritten together. Authenticity rests on the run's artifact, which a
// reviewer compares with the job log before merge and which cannot be re-checked after 90 days. A record cannot name
// its own commit; it names the audited one.
import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { NOT_AUDITED, STATES, THEMES, VIEWPORTS, LAB_PAGES, expectedAxeCells, expectedWalkCells, servedRoutes } from "./a11y-routes.mjs";
import { CPU_CALIBRATION, MANUAL_RECORD_DIR, MANUAL_TEMPLATE, PRESETS, checkManualRecord, expectedFlowSteps, summarizeManualRecord } from "./audit-lib.mjs";

export const RECORD_SCHEMA = "qcai.accessibility.ci_record.v1";
export const SOURCE_SCHEMA = "qcai.accessibility.ci_record_source.v1";
export const RECORD_DIR = "docs/accessibility/audits/";
export const RECORD_ARTIFACT = "browser-audit-record";
export const RECORD_NAME = /^(\d{4}-\d{2}-\d{2})_([0-9a-f]{7})_ci\.json$/;
export const SOURCE_SUFFIX = ".source.json";
export const AXE_VERSION = "4.14.0";
// PD-111: a record older than this is labelled so on the page; its artifact can no longer be fetched.
export const RECORD_MAX_AGE_DAYS = 90;

// The reports the job writes, by file name: the tool each report's header names and the part that writes it.
export const RECORD_REPORTS = Object.freeze([
  Object.freeze({ file: "lighthouse-metrics.json", tool: "lighthouse", part: "lab" }),
  Object.freeze({ file: "lighthouse-flow.json", tool: "lighthouse-flow", part: "lab" }),
  Object.freeze({ file: "vitals-check.json", tool: "vitals-check", part: "lab" }),
  Object.freeze({ file: "layout-check.json", tool: "layout-check", part: "lab" }),
  Object.freeze({ file: "axe.json", tool: "axe-core", part: "a11y" }),
  Object.freeze({ file: "keyboard-walk.json", tool: "keyboard-walk", part: "a11y" }),
]);

const HEX40 = /^[0-9a-f]{40}$/;
const HEX64 = /^[0-9a-f]{64}$/;
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;
const IMPACTS = Object.freeze(["critical", "serious", "moderate", "minor"]);

// The six report files below a directory, by name. Each may occur once: two copies would make the record ambiguous.
export function collectReports(directory) {
  const wanted = new Set(RECORD_REPORTS.map((entry) => entry.file));
  const found = {};
  const walk = (current) => {
    for (const entry of readdirSync(current, { withFileTypes: true })) {
      const path = join(current, entry.name);
      if (entry.isDirectory()) {
        walk(path);
      } else if (entry.isFile() && wanted.has(entry.name)) {
        if (found[entry.name] !== undefined) {
          throw new Error(`${entry.name} occurs twice below ${directory}.`);
        }
        found[entry.name] = readFileSync(path);
      }
    }
  };
  walk(directory);
  return found;
}

export function sha256Hex(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

export function recordName(date, commit) {
  return `${date}_${String(commit).slice(0, 7)}_ci.json`;
}

// The one serialisation of a record: two-space JSON and one final newline, LF only.
export function serializeRecord(record) {
  return `${JSON.stringify(record, null, 2)}\n`;
}

export function isIsoDay(value) {
  if (typeof value !== "string" || !ISO_DAY.test(value)) {
    return false;
  }
  const parsed = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

// A value as measured, or null.
function measured(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function wholeMs(value) {
  return typeof value === "number" && Number.isFinite(value) ? Math.round(value) : null;
}

// L81-1: a lab report's host calibration holds CPU_CALIBRATION.samples positive indexes, their median, the reference and
// the mobile CPU multiplier it gave.
function hostCalibrationOk(calibration) {
  const indexes = calibration?.indexes;
  const positive = (value) => typeof value === "number" && Number.isFinite(value) && value > 0;
  return Array.isArray(indexes) && indexes.length === CPU_CALIBRATION.samples && indexes.every(positive)
    && positive(calibration.median) && positive(calibration.reference) && positive(calibration.multiplier);
}

function count(value) {
  return Array.isArray(value) ? value.length : 0;
}

function impacts(counts) {
  return Object.fromEntries(IMPACTS.map((impact) => [impact, Number(counts?.[impact] ?? 0)]));
}

// Join the six reports into the record. `reports` maps a file name to its bytes (a Buffer or string); `commit` is the
// commit the job names (the pushed commit, or a pull request's head), `checkout` the tree it built (on a pull request
// GitHub's merge of the head into the base), `run` the run id, attempt and the frontend-browser job's result. Returns
// { record, problems }; a record with problems is still written, so a red run's record can be read, and is never
// committed.
export function buildRecord(reports, { commit, checkout, run }) {
  const problems = [];
  const parsed = {};
  const files = [];
  for (const entry of RECORD_REPORTS) {
    const bytes = reports[entry.file];
    if (bytes === undefined) {
      problems.push(`${entry.file}: missing (the ${entry.part} part wrote no report)`);
      continue;
    }
    let report;
    try {
      report = JSON.parse(String(bytes));
    } catch {
      problems.push(`${entry.file}: not JSON`);
      continue;
    }
    if (report.tool !== entry.tool) {
      problems.push(`${entry.file}: tool ${JSON.stringify(report.tool)} is not ${entry.tool}`);
    }
    if (report.commit !== `ci-${commit}`) {
      problems.push(`${entry.file}: commit ${JSON.stringify(report.commit)} is not ci-${commit}`);
    }
    if (report.env !== "ci") {
      problems.push(`${entry.file}: env ${JSON.stringify(report.env)} is not ci`);
    }
    if (report.reportOnly !== false) {
      problems.push(`${entry.file}: written report-only`);
    }
    if (report.ok !== true) {
      problems.push(`${entry.file}: ${count(report.failures)} failure(s)`);
    }
    parsed[entry.file] = report;
    files.push({ file: entry.file, tool: entry.tool, sha256: sha256Hex(bytes), ok: report.ok === true, failures: count(report.failures) });
  }
  if (!HEX40.test(String(commit))) {
    problems.push(`commit ${JSON.stringify(commit)} is not 40 hex characters`);
  }
  if (!HEX40.test(String(checkout))) {
    problems.push(`checkout ${JSON.stringify(checkout)} is not 40 hex characters`);
  }
  if (run?.result !== "success") {
    problems.push(`the frontend-browser job's result is ${JSON.stringify(run?.result)}, not success`);
  }
  const all = Object.values(parsed);
  const dates = all.map((report) => String(report.date ?? "")).filter((date) => !Number.isNaN(Date.parse(date))).sort();
  const date = dates.length ? new Date(dates[0]).toISOString().slice(0, 10) : null;
  if (!date) {
    problems.push("no report carries a date");
  }
  const chromes = [...new Set(all.map((report) => report.chrome))];
  if (chromes.length > 1) {
    problems.push(`the reports name ${chromes.length} browsers: ${chromes.join(", ")}`);
  }
  const digests = [...new Set(all.map((report) => report.sourceDigest))];
  if (digests.length > 1) {
    problems.push(`the reports name ${digests.length} source digests`);
  }
  const notAudited = [...NOT_AUDITED];
  for (const report of all) {
    for (const item of report.notAudited ?? []) {
      if (!notAudited.includes(item)) {
        notAudited.push(item);
      }
    }
  }
  const axe = parsed["axe.json"];
  const lighthouse = parsed["lighthouse-metrics.json"];
  if (lighthouse && !hostCalibrationOk(lighthouse.calibration)) {
    problems.push(`lighthouse-metrics.json: no host calibration (${CPU_CALIBRATION.samples} benchmark indexes, their median, the reference and the CPU multiplier)`);
  }
  const flow = parsed["lighthouse-flow.json"];
  const walk = parsed["keyboard-walk.json"];
  const layout = parsed["layout-check.json"];
  const vitals = parsed["vitals-check.json"];
  const record = {
    schema: RECORD_SCHEMA,
    date,
    commit,
    checkout,
    run: { id: String(run?.id ?? ""), attempt: Number(run?.attempt ?? 0), job_result: String(run?.result ?? "") },
    env: "ci",
    source_digest: digests.length === 1 ? digests[0] : null,
    source_digest_note: "informational only; it never decides a page state",
    chrome: chromes.length === 1 ? chromes[0] : null,
    axe_version: axe?.toolVersion ?? null,
    lighthouse_version: lighthouse?.toolVersion ?? null,
    themes: [...(axe?.themes ?? [])],
    viewports: { ...(axe?.viewports ?? {}) },
    tags: [...(axe?.tags ?? [])],
    routes: (axe?.routes ?? []).map((route) => route.template),
    states: (axe?.states ?? []).map((state) => ({ name: state.name, route: state.route, viewport: state.viewport })),
    not_audited: notAudited,
    reports: files,
    ok: problems.length === 0,
    axe: axe ? {
      cells: { expected: Number(axe.cells?.expected ?? 0), audited: Number(axe.cells?.audited ?? 0) },
      violations: impacts(axe.counts?.violations),
      incomplete: impacts(axe.counts?.incomplete),
      serious: (axe.serious ?? []).map((entry) => ({ cell: entry.cell, rule: entry.rule, nodes: Number(entry.nodeCount ?? 0) })),
      // L81-3: each open item with the axe selectors of its nodes and their count.
      open_critical: (axe.openCritical ?? []).map((item) => ({
        rule: item.rule, route: item.route, state: item.state, reason: item.reason, cells: Number(item.cells ?? 0), nodes: Number(item.nodes ?? 0),
        selectors: [...(item.selectors ?? [])],
      })),
      dispositions: { live: Number(axe.dispositions?.live ?? 0), problems: count(axe.dispositions?.problems), unused: count(axe.dispositions?.unused) },
      contrast: {
        nodes: Number(axe.contrast?.nodes ?? 0),
        computed: Number(axe.contrast?.computed ?? 0),
        named: Number(axe.contrast?.named ?? 0),
        failed: Number(axe.contrast?.failed ?? 0),
        lowest: axe.contrast?.pairs?.[0] ? { ratio: Number(axe.contrast.pairs[0].ratio.toFixed(2)), need: axe.contrast.pairs[0].need } : null,
      },
    } : null,
    lighthouse: lighthouse ? {
      runs: lighthouse.runs,
      presets: [...(lighthouse.presets ?? [])],
      bounds: Object.fromEntries(Object.entries(lighthouse.budget ?? {}).map(([metric, bound]) => [metric, { below: bound.below, provisional: bound.provisional }])),
      pages: (lighthouse.pages ?? []).map((page) => ({
        page: page.page,
        preset: page.preset,
        cls: page.metrics?.cls?.median ?? null,
        lcp_ms: page.metrics?.lcp?.median === undefined || page.metrics?.lcp?.median === null ? null : Math.round(page.metrics.lcp.median),
        tbt_ms: page.metrics?.tbt?.median === undefined || page.metrics?.tbt?.median === null ? null : Math.round(page.metrics.tbt.median),
        performance: page.categories?.performance?.median ?? null,
        accessibility: page.categories?.accessibility?.median ?? null,
        // Codex's assessment (PR #81): per route and preset on this record's host, the runs at or over each bound and
        // the runs whose LCP element painted in the first paint; each counted run is listed below with its values.
        runs_at_or_over: page.metrics ? Object.fromEntries(["cls", "lcp", "tbt"].map((metric) => [metric, page.metrics?.[metric]?.atOrOver ?? null])) : null,
        lcp_in_first_paint: page.lcpInFirstPaint ?? null,
        // L81-1, L81-2: each run's host index, CPU multiplier and LCP detail. The writer's pre-push review: each run by
        // its attempt (l81-1, as replaced_runs numbers its runs), and its CLS, LCP and TBT as measured, unrounded
        // (assess-1, assess-4), so runs_at_or_over is the count of these values at or over each bound.
        runs: (page.runs ?? []).map((run) => ({
          run: Number.isInteger(run.attempt) ? run.attempt : null,
          cls: measured(run.cls),
          lcp_ms: measured(run.lcp),
          tbt_ms: measured(run.tbt),
          benchmark_index: run.benchmarkIndex ?? null,
          cpu_slowdown_multiplier: run.cpuSlowdownMultiplier ?? null,
          observed_lcp_ms: wholeMs(run.observedLcp),
          lcp_element: run.lcpElement ?? null,
          lcp_breakdown_ms: run.lcpBreakdown ? {
            ttfb: wholeMs(run.lcpBreakdown.ttfb),
            load_delay: wholeMs(run.lcpBreakdown.loadDelay),
            load_duration: wholeMs(run.lcpBreakdown.loadDuration),
            render_delay: wholeMs(run.lcpBreakdown.renderDelay),
          } : null,
          server_response_ms: wholeMs(run.serverResponseTime),
          // L81-2: the simulated and observed FCP, and how many script evaluations Lantern's LCP counted.
          fcp_ms: wholeMs(run.fcp),
          observed_fcp_ms: wholeMs(run.observedFcp),
          lantern_lcp_scripts: run.lanternLcpScripts ?? null,
        })),
      })),
      replaced: (lighthouse.results ?? []).reduce((total, result) => total + count(result.replaced), 0),
      // R81-02 (Codex's lab evidence of 2026-12-13): each replaced run, with the category scores it kept; a run replaced
      // before R81-02 kept none (null).
      replaced_runs: (lighthouse.results ?? []).flatMap((result) => (result.replaced ?? []).map((entry) => ({
        page: result.page,
        preset: result.preset,
        run: entry.run ?? null,
        problem: entry.problem ?? null,
        scores: entry.values?.scores ? { ...entry.values.scores } : null,
      }))),
      // L81-1: the host's benchmark indexes from the calibration navigations, their median, the reference, the mobile
      // CPU multiplier they gave and the band it had to lie in.
      calibration: lighthouse.calibration ? {
        path: lighthouse.calibration.path ?? null,
        benchmark_indexes: [...(lighthouse.calibration.indexes ?? [])],
        benchmark_index: lighthouse.calibration.median ?? null,
        reference: lighthouse.calibration.reference ?? null,
        cpu_slowdown_multiplier: lighthouse.calibration.multiplier ?? null,
        band: Array.isArray(lighthouse.calibration.band) ? [...lighthouse.calibration.band] : null,
        host_cpu: lighthouse.calibration.host?.cpu ?? null,
        host_cores: lighthouse.calibration.host?.cores ?? null,
      } : null,
    } : null,
    flow: flow ? {
      route: flow.route,
      inp_below_ms: flow.inpBelow,
      steps: (flow.steps ?? []).map((step) => ({ name: step.name, preset: step.preset, inp_ms: step.median === null || step.median === undefined ? null : Math.round(step.median), skipped: step.skipped ?? null })),
      // L81-1: the timespans run unthrottled; each run's benchmark index.
      timespans_throttled: flow.timespansThrottled ?? null,
      benchmark_indexes: (flow.benchmark ?? []).map((item) => ({ preset: item.preset, run: item.run, benchmark_index: item.benchmarkIndex ?? null })),
      // FE-10: each replaced run by its attempt, as the lab's replaced_runs.
      replaced_runs: (flow.replaced ?? []).map((entry) => ({ preset: entry.preset, run: entry.run ?? null, problem: entry.problem ?? null })),
    } : null,
    keyboard: walk ? {
      theme: walk.theme,
      walks: (walk.walks ?? []).map((entry) => ({ route: entry.route, viewport: entry.viewport, state: entry.state, stops: count(entry.stops), ended: entry.ended === true })),
      failures: count(walk.failures),
    } : null,
    layout: layout ? { cells: count(layout.cells), failures: count(layout.failures) } : null,
    vitals: vitals ? { documents: count(vitals.documents), failures: count(vitals.failures) } : null,
  };
  return { record, problems };
}

function sameList(actual, expected) {
  return Array.isArray(actual) && actual.length === expected.length && actual.every((value, index) => value === expected[index]);
}

function keyOf(cell) {
  return `${cell.route} | ${cell.viewport} | ${cell.state}`;
}

// Every problem of a committed record (plan C11): a malformed, undated or partial record fails. `name` is its file name.
export function checkRecord(record, name) {
  const problems = [];
  if (!record || typeof record !== "object" || Array.isArray(record)) {
    return ["the record is not an object"];
  }
  if (record.schema !== RECORD_SCHEMA) {
    problems.push(`schema ${JSON.stringify(record.schema)} is not ${RECORD_SCHEMA}`);
  }
  if (!isIsoDay(record.date)) {
    problems.push(`date ${JSON.stringify(record.date)} is not an ISO day`);
  }
  if (!HEX40.test(String(record.commit)) || !HEX40.test(String(record.checkout))) {
    problems.push("commit and checkout must each be 40 hex characters");
  }
  const match = RECORD_NAME.exec(String(name));
  if (!match || match[1] !== record.date || match[2] !== String(record.commit).slice(0, 7)) {
    problems.push(`file name ${name} is not ${recordName(record.date, record.commit)}`);
  }
  if (!/^\d+$/.test(String(record.run?.id)) || !(record.run?.attempt >= 1) || record.run?.job_result !== "success") {
    problems.push("the run must name its id and attempt and a frontend-browser result of success");
  }
  if (record.env !== "ci" || record.ok !== true) {
    problems.push("only a green CI run's record is committed");
  }
  if (typeof record.chrome !== "string" || !/^Chrome\/\d/.test(record.chrome)) {
    problems.push("the record names no Chrome version (PD-112)");
  }
  if (!HEX64.test(String(record.source_digest))) {
    problems.push("the record's source digest is not 64 hex characters");
  }
  if (record.axe_version !== AXE_VERSION) {
    problems.push(`axe-core ${JSON.stringify(record.axe_version)} is not ${AXE_VERSION}`);
  }
  if (!sameList(record.themes, [...THEMES])) {
    problems.push(`themes ${JSON.stringify(record.themes)} are not ${THEMES.join(" and ")}`);
  }
  if (!sameList(Object.keys(record.viewports ?? {}), Object.keys(VIEWPORTS))) {
    problems.push("the record does not name both viewports");
  }
  if (!sameList(record.routes, servedRoutes().map((entry) => entry.template))) {
    problems.push("the record does not list every served route");
  }
  const stateKey = (state) => keyOf({ route: state?.route, viewport: state?.viewport, state: state?.name });
  if (!sameList((record.states ?? []).map(stateKey), STATES.map(stateKey))) {
    problems.push("the record does not list every state");
  }
  for (const item of NOT_AUDITED) {
    if (!(record.not_audited ?? []).includes(item)) {
      problems.push(`not_audited lacks: ${item}`);
    }
  }
  const reports = record.reports ?? [];
  if (!sameList(reports.map((entry) => entry.file), RECORD_REPORTS.map((entry) => entry.file))
    || reports.some((entry) => !HEX64.test(String(entry.sha256)) || entry.ok !== true || entry.failures !== 0)) {
    problems.push("the record must list the six reports, each with its sha256 and no failure");
  }
  const axe = record.axe;
  const expectedCells = expectedAxeCells().length;
  if (!axe || axe.cells?.expected !== expectedCells || axe.cells?.audited !== expectedCells) {
    problems.push(`axe must audit all ${expectedCells} cells`);
  } else {
    for (const kind of ["violations", "incomplete"]) {
      if (!IMPACTS.every((impact) => Number.isInteger(axe[kind]?.[impact]) && axe[kind][impact] >= 0)) {
        problems.push(`axe ${kind} must count each impact`);
      }
    }
    if (axe.violations?.critical !== 0) {
      problems.push("a green run has no critical axe violation");
    }
    if (axe.contrast?.failed !== 0 || axe.contrast?.nodes !== axe.contrast?.computed + axe.contrast?.named) {
      problems.push("every contrast node must be computed or named, and none fail");
    }
  }
  const walks = new Set((record.keyboard?.walks ?? []).map(keyOf));
  const missingWalks = expectedWalkCells().filter((cell) => !walks.has(keyOf(cell)));
  if (!record.keyboard || missingWalks.length || record.keyboard.failures !== 0) {
    problems.push(`the keyboard walk must cover every route and state on desktop and phone (missing ${missingWalks.length})`);
  }
  const pages = new Set((record.lighthouse?.pages ?? []).map((page) => `${page.page} | ${page.preset}`));
  const missingPages = LAB_PAGES.flatMap((page) => PRESETS.map((preset) => `${page} | ${preset}`)).filter((key) => !pages.has(key));
  if (!record.lighthouse || missingPages.length) {
    problems.push(`Lighthouse must cover every lab page on both presets (missing ${missingPages.length})`);
  }
  const steps = new Set((record.flow?.steps ?? []).map((step) => `${step.name} | ${step.preset}`));
  if (!record.flow || expectedFlowSteps().some((step) => !steps.has(`${step.name} | ${step.preset}`))) {
    problems.push("the flow must list every step");
  }
  if (!record.layout || !record.vitals) {
    problems.push("the record must hold the layout and vitals checks");
  }
  return problems;
}

// The sibling of a committed record: which run's artifact it is, and the sha256 the job printed for the file.
export function checkSource(source, recordBytes, record) {
  const problems = [];
  if (!source || source.schema !== SOURCE_SCHEMA) {
    return [`the sibling's schema is not ${SOURCE_SCHEMA}`];
  }
  if (source.artifact !== RECORD_ARTIFACT) {
    problems.push(`artifact ${JSON.stringify(source.artifact)} is not ${RECORD_ARTIFACT}`);
  }
  if (String(source.run_id) !== String(record?.run?.id) || Number(source.run_attempt) !== Number(record?.run?.attempt)) {
    problems.push("the sibling names another run than the record");
  }
  if (source.sha256 !== sha256Hex(recordBytes)) {
    problems.push("the record's sha256 is not the sibling's: the file was edited after the run");
  }
  if (!HEX64.test(String(source.source_digest)) || source.source_digest !== record?.source_digest) {
    problems.push("the sibling's source digest is not the record's");
  }
  return problems;
}

// The committed records under docs/accessibility/audits/, each with its sibling and every problem of both. Any other
// file there is a problem too, so a record cannot be committed under another name.
export function committedRecords(repoRoot) {
  const directory = join(repoRoot, RECORD_DIR);
  let names;
  try {
    names = readdirSync(directory).sort();
  } catch {
    return [];
  }
  const entries = [];
  for (const name of names) {
    if (name.endsWith(SOURCE_SUFFIX)) {
      if (!names.includes(name.slice(0, -SOURCE_SUFFIX.length))) {
        entries.push({ name, bytes: null, record: null, problems: [`${name} is a sibling without its record`] });
      }
      continue;
    }
    const bytes = readFileSync(join(directory, name));
    const problems = [];
    let record = null;
    try {
      record = JSON.parse(bytes.toString("utf8"));
    } catch {
      problems.push(`${name} is not JSON`);
    }
    if (record) {
      problems.push(...checkRecord(record, name).map((problem) => `${name}: ${problem}`));
      if (!names.includes(`${name}${SOURCE_SUFFIX}`)) {
        problems.push(`${name}: no ${name}${SOURCE_SUFFIX} beside it`);
      } else {
        let source = null;
        try {
          source = JSON.parse(readFileSync(join(directory, `${name}${SOURCE_SUFFIX}`), "utf8"));
        } catch {
          problems.push(`${name}${SOURCE_SUFFIX} is not JSON`);
        }
        if (source) {
          problems.push(...checkSource(source, bytes, record).map((problem) => `${name}: ${problem}`));
        }
      }
    }
    entries.push({ name, bytes, record, problems });
  }
  return entries;
}

// The newest record: the latest date, then the latest run.
export function newestRecord(entries) {
  const records = entries.filter((entry) => entry.record);
  records.sort((a, b) => a.record.date.localeCompare(b.record.date) || Number(a.record.run.id) - Number(b.record.run.id));
  return records.at(-1) ?? null;
}

// Plan C12: the committed human keyboard records (every file under docs/accessibility/manual/ but the template), each
// with its problems and what the page shows of it.
export function manualRecordsOf(repoRoot) {
  let names;
  try {
    names = readdirSync(join(repoRoot, MANUAL_RECORD_DIR)).sort();
  } catch {
    return [];
  }
  return names.map((name) => `${MANUAL_RECORD_DIR}${name}`).filter((path) => path !== MANUAL_TEMPLATE).map((path) => {
    const text = readFileSync(join(repoRoot, path), "utf8");
    return { path, problems: checkManualRecord(path, text).map((problem) => `${path}: ${problem}`), summary: summarizeManualRecord(path, text) };
  });
}

export const SUMMARY_PATH = "apps/frontend/src/lib/accessibility-audits.ts";

// The text of src/lib/accessibility-audits.ts: the newest record with its file name and sha256, or null when none is
// committed, and the human keyboard records (plan C12). A committed record of either kind with any problem stops it.
export function summarySource(repoRoot) {
  const entries = committedRecords(repoRoot);
  const manual = manualRecordsOf(repoRoot);
  const problems = [...entries.flatMap((entry) => entry.problems), ...manual.flatMap((entry) => entry.problems)];
  if (problems.length) {
    throw new Error(`The committed records have problems:\n- ${problems.join("\n- ")}`);
  }
  const newest = newestRecord(entries);
  const value = newest ? { file: newest.name, sha256: sha256Hex(newest.bytes), ...newest.record } : null;
  return [
    "// Generated by apps/frontend/scripts/build-accessibility-summary.mjs (plan C11; PD-111) from the newest record under",
    "// docs/accessibility/audits/. Do not edit: commit a record, then run `node scripts/build-accessibility-summary.mjs` in",
    "// apps/frontend. tests/accessibility-audits.integration.test.ts checks that this file is what the script writes.",
    'import type { AccessibilityAuditRecord, AccessibilityManualRecord } from "./accessibility-record";',
    "",
    `export const ACCESSIBILITY_AUDIT_RECORD: AccessibilityAuditRecord | null = ${JSON.stringify(value, null, 2)};`,
    "",
    `export const ACCESSIBILITY_MANUAL_RECORDS: AccessibilityManualRecord[] = ${JSON.stringify(manual.map((entry) => entry.summary), null, 2)};`,
    "",
  ].join("\n");
}
