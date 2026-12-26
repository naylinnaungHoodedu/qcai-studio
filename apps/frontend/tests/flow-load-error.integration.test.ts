import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import type { TestContext } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { FLOW_ROUTE, routeFor } from "../scripts/a11y-routes.mjs";
import { flowLoadRun, replaceableRun } from "../scripts/audit-lib.mjs";

// FE-10: the flow's "load" step is a Lighthouse navigation, and its runtime error counts. The real runner runs here in
// its own process; Lighthouse and Chrome are stand-ins that a loader hook puts in their place, so neither is started.
const RUNNER = resolve(dirname(fileURLToPath(import.meta.url)), "../scripts/run-lighthouse-flow.mjs");
const NO_NAVSTART = { runtimeError: { code: "NO_NAVSTART" } };
const LCP = { "largest-contentful-paint": { numericValue: 2750 } };

const H1 = (routeFor(FLOW_ROUTE).expect as { h1: string }).h1;

type Load = { runtimeError?: { code: string }; audits?: Record<string, unknown> };
type FlowRecord = {
  ok: boolean;
  failures: string[];
  measured: { name: string; preset: string; inp: (number | null)[] }[];
  replaced: { preset: string; run: number; problem: string; values: { benchmarkIndex: number; lcp: number | null } }[];
  benchmark: { preset: string; run: number; benchmarkIndex: number | null }[];
};

// Runs in the runner's process. loads: the load step's result of each attempt, in order; after them every load is fine.
const STAND_INS = (loads: Load[], h1s: string[]) => `
import { registerHooks } from "node:module";
globalThis.fetch = async () => new Response("{}");
globalThis.STUB = { loads: ${JSON.stringify(loads)}, attempts: 0, clicks: 0 };
const modules = {
  "lighthouse": \`
    export async function startFlow(page) {
      const attempt = STUB.attempts++;
      const load = STUB.loads[attempt] ?? {};
      const steps = [];
      return {
        async navigate(url, { name }) { page.answer(url); steps.push({ name, lhr: { environment: { benchmarkIndex: 1000 + attempt }, audits: {}, ...load } }); },
        async startTimespan({ name }) { steps.push({ name, lhr: { audits: { "interaction-to-next-paint": { numericValue: 100 + attempt } } } }); },
        async endTimespan() {},
        async createFlowResult() { return { steps: [...steps] }; },
      };
    }\`,
  "lighthouse/core/config/desktop-config.js": "export default {};",
  "./audit-browser.mjs": \`
    const page = () => {
      let onResponse;
      return {
        on: (_event, listener) => { onResponse = listener; },
        answer: (url) => onResponse({ url: () => url, status: () => 200, request: () => ({ isNavigationRequest: () => true, method: () => "GET" }) }),
        click: async () => {},
      };
    };
    export const isShown = async (_page, selector) => !selector.includes("transcript");
    export const observePage = async () => ({ h1s: ${JSON.stringify(h1s)}, notFoundPanel: false, pageErrorPanel: false, errorBoundary: false });
    export const launchAuditChrome = async () => ({ version: "stand-in", close: async () => {}, browser: { createBrowserContext: async () => ({ newPage: async () => page(), close: async () => {} }) } });\`,
};
const wait = globalThis.setTimeout;
globalThis.setTimeout = (done) => wait(done, 0);
registerHooks({
  resolve: (specifier, context, next) => specifier in modules
    ? { url: "data:text/javascript," + encodeURIComponent(modules[specifier]), format: "module", shortCircuit: true }
    : next(specifier, context),
});
`;

function runFlow(t: TestContext, loads: Load[], h1s = [H1]) {
  const out = mkdtempSync(join(tmpdir(), "qcai-flow-"));
  t.after(() => rmSync(out, { recursive: true, force: true }));
  const hooks = `data:text/javascript,${encodeURIComponent(STAND_INS(loads, h1s))}`;
  const run = spawnSync(process.execPath, [
    "--import", hooks, "--input-type=module", "--eval", `process.argv.splice(1, 0, "runner"); await import(${JSON.stringify(pathToFileURL(RUNNER).href)});`, "--",
    "--base-url", "http://127.0.0.1:3000", "--api-url", "http://127.0.0.1:8000", "--out", out, "--commit", "0".repeat(40), "--env", "local",
  ], { encoding: "utf8", env: { ...process.env, NODE_OPTIONS: "" } });
  assert.ok(run.status === 0 || run.status === 1, run.stderr);
  const record = JSON.parse(readFileSync(join(out, "lighthouse-flow.json"), "utf8")) as FlowRecord;
  assert.equal(run.status, record.ok ? 0 : 1);
  return { record, log: run.stdout };
}
const inpOf = (record: FlowRecord, preset: string) => record.measured.find((step) => step.name === "theme toggle" && step.preset === preset)?.inp;

test("a flow whose loads are fine passes, with three runs per preset and nothing replaced", (t) => {
  const { record } = runFlow(t, []);
  assert.deepEqual(record.failures, []);
  assert.deepEqual(record.replaced, []);
  assert.deepEqual(record.benchmark.map((run) => run.run), [1, 2, 3, 1, 2, 3]);
  assert.deepEqual(record.benchmark.map((run) => run.benchmarkIndex), [1000, 1001, 1002, 1003, 1004, 1005]);
});

test("a runtime error of the load step alone is replaced by one more run, before any step is timed, and recorded", (t) => {
  const { record, log } = runFlow(t, [{}, NO_NAVSTART]);
  assert.deepEqual(record.failures, []);
  assert.equal(record.replaced.length, 1);
  const [{ preset, run, problem, values }] = record.replaced;
  assert.deepEqual({ preset, run, problem }, { preset: "mobile", run: 2, problem: "runtime error NO_NAVSTART" });
  assert.equal(values.benchmarkIndex, 1001, "the replaced run keeps its own values");
  // The run after it has the next number, and the replaced run gives no INP.
  assert.deepEqual(record.benchmark.filter((item) => item.preset === "mobile").map((item) => item.run), [1, 3, 4]);
  assert.deepEqual(inpOf(record, "mobile"), [100, 102, 103]);
  assert.match(log, /mobile run 2 ended in runtime error NO_NAVSTART with no load measurement; one more run replaces it/);
});

test("each preset has one replacement for its three runs; a second runtime error is a named failure", (t) => {
  const { record } = runFlow(t, [NO_NAVSTART, NO_NAVSTART, {}, {}, NO_NAVSTART]);
  assert.deepEqual(record.failures, ["mobile run 2: load: runtime error NO_NAVSTART"]);
  assert.deepEqual(record.replaced.map((item) => [item.preset, item.run]), [["mobile", 1], ["desktop", 1]]);
  assert.deepEqual(inpOf(record, "mobile"), [101, 102, 103], "the run that counts keeps its measured steps");
});

test("a load with a runtime error and a measurement is never replaced", (t) => {
  const { record } = runFlow(t, [{ ...NO_NAVSTART, audits: LCP }]);
  assert.deepEqual(record.failures, ["mobile run 1: load: runtime error NO_NAVSTART"]);
  assert.deepEqual(record.replaced, []);
});

test("a runtime error beside a page that did not render is never replaced, and both are named", (t) => {
  const { record } = runFlow(t, [NO_NAVSTART], ["Another page"]);
  assert.deepEqual(record.replaced, []);
  const first = record.failures.filter((failure) => failure.startsWith("mobile run 1: "));
  assert.equal(first.length, 2);
  assert.match(first[0], /did not render: missing the h1 marker/);
  assert.equal(first[1], "mobile run 1: load: runtime error NO_NAVSTART");
});

test("a flow without a result of its load step is a problem that no further run replaces", () => {
  const load = flowLoadRun(undefined);
  assert.deepEqual(load.own, ["no result"]);
  assert.equal(replaceableRun(load, 0), false);
});
