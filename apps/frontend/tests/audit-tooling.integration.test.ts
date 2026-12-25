import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  ALLOWED_FLOW_SKIPS,
  assessmentLines,
  CHROME_FLAGS,
  checkRendered,
  CPU_CALIBRATION,
  calibrateCpu,
  calibratesCpu,
  documentStatus,
  documentUrl,
  FLOW_RUNS,
  lanternScriptEvaluations,
  DROPPED_NAVIGATION_TYPES,
  expectedFlowSteps,
  expectedLayoutCells,
  FLOW_STEPS,
  FOCUS_WITHIN_DEPTH,
  focusWithinIndicator,
  hostBenchmark,
  inDigestScope,
  judgeFlow,
  judgeKeyboardWalk,
  judgeLayoutCheck,
  judgeMetrics,
  LAB_BUDGET,
  LAB_DETAIL_AUDITS,
  labStartPage,
  LAYOUT_ROOT_FONTS,
  LAYOUT_WIDTHS,
  judgeVitalsCheck,
  lcpDetail,
  lighthouseRunProblems,
  lighthouseRunValues,
  median,
  MODAL_STEPS,
  NO_DOCUMENT_PROBLEM,
  openCriticalItems,
  OTHER_DOCUMENT_PROBLEM,
  parseAuditArgs,
  PRESETS,
  recordEntry,
  recordHeader,
  requireLocalBase,
  routeListProblems,
  RUNS,
  SLOT_HEIGHT_TOLERANCE,
  sourceDigest,
  STRICT_VITAL_FIELDS,
  summarizeAxe,
  summarizeLighthouse,
  takeFlag,
  VIDEO_STATES,
  VITALS_DOCUMENTS,
  writeReport,
} from "../scripts/audit-lib.mjs";
import {
  expectedAxeCells,
  expectedWalkCells,
  FOCUS_RETURN_STATES,
  LAB_PAGES,
  MODAL_STATES,
  ROUTE_TEMPLATES,
  ROUTES,
  servedRoutes,
  STATES,
  THEMES,
  unservedRoutes,
  VIEWPORTS,
} from "../scripts/a11y-routes.mjs";
import { focusSettled } from "../scripts/audit-browser.mjs";
import { buildVitalPayload, DROPPED_NAVIGATION_TYPES as CLIENT_DROPPED_NAVIGATION_TYPES } from "../src/lib/web-vitals";

// Phase 11 slice 11-C (plan C1, C2, C4): the declared audit packages, the one route list, the pure audit library and the
// source contracts of the browser runners.

const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const FRONTEND = resolve(TEST_DIR, "..");
const REPO_ROOT = resolve(FRONTEND, "../..");
const SITE = "http://localhost:3000";
const API = "http://127.0.0.1:8000";

type Expect = { status?: number; h1?: string; notFound?: boolean; apiFailures?: { method: string; path: string; status: number }[] };

function rendered(overrides: Record<string, unknown> = {}) {
  return { status: 200, h1s: ["Privacy policy"], notFoundPanel: false, pageErrorPanel: false, errorBoundary: false, failedResponses: [], ...overrides };
}

const PRIVACY: Expect = { status: 200, h1: "Privacy policy", apiFailures: [] };

function axeResult(id: string, impact: string | null, selectors: string[], extra: Record<string, unknown> = {}) {
  return {
    id,
    impact,
    tags: ["wcag2aa", "wcag2a"],
    help: "help text",
    description: "description text",
    nodes: selectors.map((selector) => ({
      target: [selector],
      html: `<p class="x">Secret page text at ${selector}</p>`,
      failureSummary: "Fix any of the following: Secret page text",
      any: [{ id: "check", message: "Secret page text in a check message", data: { fgColor: "#000" } }],
    })),
    ...extra,
  };
}

type AxeCell = {
  route: string;
  theme: string;
  viewport: string;
  state: string;
  rendered: { ok: boolean; problems: string[] };
  violations: unknown[];
  incomplete: unknown[];
};

function cell(route: string, theme: string, viewport: string, state: string): AxeCell {
  return { route, theme, viewport, state, rendered: { ok: true, problems: [] }, violations: [], incomplete: [] };
}

function fullCells(extra: (made: AxeCell) => void = () => undefined) {
  return expectedAxeCells().map((expected) => {
    const made = cell(expected.route, expected.theme, expected.viewport, expected.state);
    extra(made);
    return made;
  });
}

test("route list equals ROUTE_TEMPLATES of web_vitals_routes.py and the unserved set is exactly /review", () => {
  const server = readFileSync(resolve(REPO_ROOT, "apps/api/app/services/web_vitals_routes.py"), "utf8");
  const block = server.split("ROUTE_TEMPLATES: tuple[str, ...] = (", 2)[1].split("\n)", 1)[0];
  const listed = [...block.matchAll(/^\s+"([^"]+)",$/gm)].map((match) => match[1]);
  assert.equal(listed.length, 27);
  assert.deepEqual([...ROUTE_TEMPLATES], listed);
  assert.deepEqual(ROUTES.map((entry) => entry.template), listed);
  assert.deepEqual(unservedRoutes().map((entry) => entry.template), ["/review"]);
  assert.equal(servedRoutes().length, 26);
  assert.deepEqual(routeListProblems(ROUTES), []);
  // Each representative path belongs to its template, and dynamic segments carry a real slug.
  for (const entry of ROUTES) {
    const parts = entry.template.split("/");
    const path = entry.path.split("/");
    assert.equal(path.length, parts.length, entry.template);
    parts.forEach((part: string, index: number) => assert.ok(part.startsWith("[") ? /^[a-z0-9-]+$/.test(path[index]) : part === path[index], entry.path));
  }
  // The lab pages are the old audit's six and /status; no documentary lesson (plan F23).
  assert.deepEqual([...LAB_PAGES].sort(), ["/", "/account", "/builder", "/lessons/nisq-reality-overview", "/modules", "/status", "/support"]);
  // 26 routes x 2 themes x 2 viewports, plus each state in both themes.
  assert.equal(expectedAxeCells().length, 26 * 2 * 2 + STATES.length * THEMES.length);
  assert.ok(STATES.every((state) => servedRoutes().some((entry) => entry.template === state.route)));
});

test("a wrong status, missing marker, not-found panel, error boundary or unlisted API failure fails the cell", () => {
  const origins = { siteOrigin: SITE, apiOrigin: API };
  assert.deepEqual(checkRendered(PRIVACY, rendered(), origins), { ok: true, problems: [] });
  const broken: [string, Record<string, unknown>][] = [
    ["status 500, expected 200", { status: 500 }],
    ["status 404, expected 200", { status: 404 }],
    ['missing the h1 marker "Privacy policy"', { h1s: ["Privacy"] }],
    ["the not-found page rendered", { notFoundPanel: true, h1s: ["This route does not exist in QC+AI Studio.", "Privacy policy"] }],
    ["an Unavailable page rendered", { pageErrorPanel: true }],
    ["the error boundary rendered", { h1s: ["The page could not be loaded", "Privacy policy"] }],
    ["API GET /api/backend/auth/me answered 401", { failedResponses: [{ method: "GET", url: `${SITE}/api/backend/auth/me`, status: 401 }] }],
    ["API GET /content/course answered 404", { failedResponses: [{ method: "GET", url: `${API}/content/course`, status: 404 }] }],
  ];
  for (const [problem, overrides] of broken) {
    const verdict = checkRendered(PRIVACY, rendered(overrides), origins);
    assert.equal(verdict.ok, false, problem);
    assert.ok(verdict.problems.includes(problem), `${problem}: ${verdict.problems.join(" / ")}`);
  }
  // A listed failure is allowed; a failed response that is neither the site's API proxy nor the API origin is not judged.
  const listed: Expect = { ...PRIVACY, apiFailures: [{ method: "GET", path: "/api/backend/auth/me", status: 401 }] };
  assert.equal(checkRendered(listed, rendered(broken[6][1]), origins).ok, true);
  assert.equal(checkRendered(PRIVACY, rendered({ failedResponses: [{ method: "GET", url: `${SITE}/favicon.ico`, status: 404 }] }), origins).ok, true);
  // The unserved route must be the not-found page: a 404 status, or Next's fallback on a streamed 200.
  const review: Expect = { notFound: true, apiFailures: [] };
  assert.equal(checkRendered(review, rendered({ status: 404, h1s: [] }), origins).ok, true);
  assert.equal(checkRendered(review, rendered({ status: 200, notFoundPanel: true }), origins).ok, true);
  assert.deepEqual(checkRendered(review, rendered({ status: 200, h1s: ["V3 review console"] }), origins).problems, ["not the not-found page (status 200)"]);
});

test("a 429 can never be allowed", () => {
  const origins = { siteOrigin: SITE, apiOrigin: API };
  for (const status of [429, 500, 503]) {
    const allowed: Expect = { ...PRIVACY, apiFailures: [{ method: "POST", path: "/api/backend/search", status }] };
    const observed = rendered({ failedResponses: [{ method: "POST", url: `${SITE}/api/backend/search`, status }] });
    assert.equal(checkRendered(allowed, observed, origins).ok, false, String(status));
    const listed = [{ template: "/privacy", path: "/privacy", served: true, expect: allowed }];
    assert.deepEqual(routeListProblems(listed), [`/privacy: POST /api/backend/search ${status} can never be allowed`]);
  }
  assert.deepEqual(routeListProblems([{ template: "/privacy", served: true, expect: { status: 200, h1: "" } },
    { template: "/review", served: false, expect: {} }, { template: "/review", served: false, expect: { notFound: true } }]), [
    "/privacy: a served route needs status 200 and its exact h1",
    "/review: an unserved route must expect the not-found page",
    "/review: listed twice",
  ]);
});

test("the digest is equal for CRLF and LF input and changes with a runner or dispositions change", () => {
  const files = (runner: string, dispositions: string, eol = "\n") => [
    { path: "apps/frontend/scripts/run-axe-audit.mjs", bytes: Buffer.from(runner.replace(/\n/g, eol)) },
    { path: "docs/accessibility/dispositions_v1.json", bytes: Buffer.from(dispositions.replace(/\n/g, eol)) },
    { path: "apps/frontend/public/icon.png", bytes: Buffer.from([0x89, 0x50, 0x0d, 0x0a, 0x00, 0x0d, 0x0a]) },
  ];
  const base = sourceDigest(files("const a = 1;\nrun();\n", "[]\n"));
  assert.match(base, /^[0-9a-f]{64}$/);
  assert.equal(sourceDigest(files("const a = 1;\nrun();\n", "[]\n", "\r\n")), base);
  assert.equal(sourceDigest([...files("const a = 1;\nrun();\n", "[]\n")].reverse()), base);
  assert.notEqual(sourceDigest(files("const a = 2;\nrun();\n", "[]\n")), base);
  assert.notEqual(sourceDigest(files("const a = 1;\nrun();\n", "[{}]\n")), base);
  // Binary bytes are hashed as they are: a CRLF inside a PNG is not normalised.
  const png = files("const a = 1;\nrun();\n", "[]\n");
  png[2] = { ...png[2], bytes: Buffer.from([0x89, 0x50, 0x0a, 0x00, 0x0a]) };
  assert.notEqual(sourceDigest(png), base);
  // The scope holds the runners, the dispositions and the frontend sources, never the generated summary.
  for (const path of ["apps/frontend/scripts/run-axe-audit.mjs", "docs/accessibility/dispositions_v1.json", "apps/frontend/src/app/globals.css",
    "apps/frontend/package-lock.json", "apps/frontend/Dockerfile", "apps/frontend/next.config.ts"]) {
    assert.ok(inDigestScope(path), path);
  }
  for (const path of ["apps/frontend/src/lib/accessibility-audits.ts", "apps/frontend/tests/theme.integration.test.ts", "apps/api/app/main.py"]) {
    assert.ok(!inDigestScope(path), path);
  }
});

test("every color-contrast incomplete maps to a named token pair", () => {
  const pairs = [{ name: "assistant answer text on the assistant bubble", selectors: [".assistant-bubble--assistant"] }];
  const mapped = fullCells((made) => {
    if (made.route === "/lessons/[slug]" && made.state === "chat open, one answer") {
      made.incomplete = [axeResult("color-contrast", "serious", [".assistant-bubble--assistant > p"])];
    }
  });
  const fine = summarizeAxe(mapped, { expected: expectedAxeCells(), contrastPairs: pairs });
  assert.equal(fine.ok, true, fine.failures.join("\n"));
  assert.deepEqual(fine.contrastIncompletes.map((item) => item.pair), Array(2).fill("assistant answer text on the assistant bubble"));
  const unmapped = fullCells((made) => {
    if (made.route === "/" && made.state === "page" && made.theme === "light" && made.viewport === "desktop") {
      made.incomplete = [axeResult("color-contrast", "serious", [".hero-text"])];
    }
  });
  const verdict = summarizeAxe(unmapped, { expected: expectedAxeCells(), contrastPairs: pairs });
  assert.equal(verdict.ok, false);
  assert.deepEqual(verdict.failures, ["/ | light | desktop | page: color-contrast incomplete at .hero-text maps to no token pair"]);
});

test("base url other than localhost is refused", () => {
  assert.equal(requireLocalBase("http://localhost:3000/"), "http://localhost:3000");
  assert.equal(requireLocalBase("http://127.0.0.1:58300"), "http://127.0.0.1:58300");
  for (const refused of ["https://qantumlearn.academy", "https://api.qantumlearn.academy", "http://localhost.qantumlearn.academy:3000",
    "http://127.0.0.1.nip.io", "http://user:pass@localhost:3000", "file:///etc/hosts", "not a url", "http://10.0.0.5:3000"]) {
    assert.throws(() => requireLocalBase(refused), refused);
  }
});

test("summarizeAxe fails on one critical violation", () => {
  const cells = fullCells((made) => {
    if (made.route === "/support" && made.state === "page" && made.theme === "dark" && made.viewport === "phone") {
      made.violations = [axeResult("button-name", "critical", ["button.menu"])];
    }
  });
  const verdict = summarizeAxe(cells, { expected: expectedAxeCells() });
  assert.equal(verdict.ok, false);
  assert.deepEqual(verdict.failures, ["/support | dark | phone | page: critical violation button-name"]);
  assert.equal(verdict.counts.violations.critical, 1);
});

test("summarizeAxe fails on a missing route x theme x state cell", () => {
  const cells = fullCells();
  const verdict = summarizeAxe(cells.slice(1), { expected: expectedAxeCells() });
  assert.equal(verdict.ok, false);
  assert.deepEqual(verdict.cells.missing, ["/ | dark | desktop | page"]);
  // A cell whose page did not render (a 404, an Unavailable page) is failed and not counted as audited.
  const broken = fullCells((made) => {
    if (made.route === "/lessons/[slug]" && made.state === "page" && made.theme === "dark" && made.viewport === "desktop") {
      made.rendered = { ok: false, problems: ["the not-found page rendered"] };
    }
  });
  const notRendered = summarizeAxe(broken, { expected: expectedAxeCells() });
  assert.equal(notRendered.ok, false);
  assert.equal(notRendered.cells.audited, expectedAxeCells().length - 1);
  assert.deepEqual(notRendered.cells.missing, ["/lessons/[slug] | dark | desktop | page"]);
  assert.ok(notRendered.failures[0].includes("did not render as expected (the not-found page rendered)"));
  assert.equal(summarizeAxe(fullCells(), { expected: expectedAxeCells() }).ok, true);
});

test("summarizeAxe lists every critical incomplete and fails when one has no disposition", () => {
  const cells = fullCells((made) => {
    if (made.route === "/lessons/[slug]" && made.state.startsWith("lesson video")) {
      made.incomplete = [axeResult("video-caption", "critical", ["video.lesson-video"])];
    }
  });
  const open = summarizeAxe(cells, { expected: expectedAxeCells() });
  assert.equal(open.ok, false);
  assert.equal(open.criticalIncompletes.length, 6);
  assert.ok(open.criticalIncompletes.every((item) => item.rule === "video-caption" && item.disposition === null));
  const dispositions = ["lesson video preparing", "lesson video ready", "lesson video error"].map((state) => ({
    rule: "video-caption", route: "/lessons/[slug]", state, selectors: ["video.lesson-video"], reason: "open: DI-184",
  }));
  const dispositioned = summarizeAxe(cells, { expected: expectedAxeCells(), dispositions });
  assert.equal(dispositioned.ok, true, dispositioned.failures.join("\n"));
  assert.equal(dispositioned.criticalIncompletes.length, 6);
  assert.ok(dispositioned.criticalIncompletes.every((item) => item.disposition?.reason === "open: DI-184"));
  const partly = summarizeAxe(cells, { expected: expectedAxeCells(), dispositions: dispositions.slice(1) });
  assert.deepEqual(partly.failures, [
    "/lessons/[slug] | dark | desktop | lesson video preparing: critical incomplete video-caption has no disposition",
    "/lessons/[slug] | light | desktop | lesson video preparing: critical incomplete video-caption has no disposition",
  ]);
});

test("summarizeAxe passes serious-only fixtures and reports them", () => {
  const cells = fullCells((made) => {
    if (made.route === "/builder" && made.state === "page") {
      made.violations = [axeResult("nested-interactive", "serious", ["div.builder-slot"]), axeResult("region", "moderate", ["div.x"])];
    }
  });
  const verdict = summarizeAxe(cells, { expected: expectedAxeCells() });
  assert.equal(verdict.ok, true, verdict.failures.join("\n"));
  assert.equal(verdict.serious.length, 4);
  assert.ok(verdict.serious.every((entry) => entry.rule === "nested-interactive" && entry.impact === "serious"));
  assert.equal(verdict.counts.violations.serious, 4);
  assert.equal(verdict.counts.violations.moderate, 4);
});

test("records hold rule, impact, tags, node count and selector and no page text or html", () => {
  const entry = recordEntry(axeResult("color-contrast", "serious", [".a > p", ".b"]));
  assert.deepEqual(Object.keys(entry).sort(), ["impact", "nodeCount", "rule", "selectors", "tags"]);
  assert.deepEqual(entry, { rule: "color-contrast", impact: "serious", tags: ["wcag2a", "wcag2aa"], nodeCount: 2, selectors: [".a > p", ".b"] });
  const summary = summarizeAxe(fullCells((made) => {
    made.violations = [axeResult("link-name", "serious", ["a.x"])];
    made.incomplete = [axeResult("video-caption", "critical", ["video"])];
  }), { expected: expectedAxeCells(), dispositions: [] });
  const written = JSON.stringify(summary);
  for (const forbidden of ["Secret page text", "<p", "help text", "description text", "fgColor", "failureSummary", "html"]) {
    assert.ok(!written.includes(forbidden), forbidden);
  }
  // A shadow-DOM target is kept as a selector path.
  assert.deepEqual(recordEntry({ id: "x", impact: null, tags: [], nodes: [{ target: [["host", "inner"]] }] }).selectors, ["host >>> inner"]);
});

// PD-107 amendment (L81-2, the lead's decision): the navigation audits judge the median of five runs; the flow keeps three.
test("the navigation audits judge the median of five runs, four or six is refused, and the flow keeps three (PD-107 amendment, L81-2)", () => {
  assert.equal(RUNS, 5);
  assert.equal(FLOW_RUNS, 3);
  assert.equal(median([0.12, 0.02, 0.05, 0.03, 0.2]), 0.05);
  assert.equal(median([2400, 2600, 2500, 2700, 2300]), 2500);
  assert.throws(() => median([0.02, 0.05, 0.01, 0.03]), /exactly 5 runs/);
  assert.throws(() => median([0.02, 0.05, 0.01, 0.03, 0.04, 0.06]), /exactly 5 runs/);
  assert.throws(() => median([0.02, Number.NaN, 0.01, 0.03, 0.04]), /finite/);
  const five = (values: Record<string, number>[]) => values.map((value) => ({ cls: 0.01, lcp: 1800, tbt: 50, ...value }));
  const within = judgeMetrics(five([{ cls: 0.2, lcp: 2600, tbt: 400 }, { cls: 0.02, lcp: 1900, tbt: 60 }, {}, { cls: 0.3 }, { cls: 0.02 }]));
  assert.equal(within.ok, true, within.failures.join("\n"));
  assert.deepEqual(within.metrics.cls, { median: 0.02, below: 0.1, provisional: false, within: true, atOrOver: 2, measured: 5 });
  assert.equal(within.metrics.lcp.provisional, true);
  // Two runs of five above the bound do not set the median; three do. No run is dropped either way.
  assert.equal(judgeMetrics(five([{ lcp: 760 }, { lcp: 2600 }, { lcp: 2700 }, { lcp: 770 }, { lcp: 765 }])).ok, true);
  assert.deepEqual(judgeMetrics(five([{ lcp: 760 }, { lcp: 2600 }, { lcp: 2700 }, { lcp: 2510 }, { lcp: 765 }])).failures,
    ["lcp: median 2510ms is not below 2500ms"]);
  // A median equal to the bound is not below it, and a run without a value fails the metric.
  const atBound = judgeMetrics(five([{ cls: 0.1 }, { cls: 0.1 }, { cls: 0.1 }, { cls: 0.1 }, { cls: 0.1 }]));
  assert.deepEqual(atBound.failures, ["cls: median 0.1 is not below 0.1"]);
  const missing = judgeMetrics([...five([{}, {}, {}, {}]), { cls: 0.01, lcp: 1 }]);
  assert.deepEqual(missing.failures, ["tbt: 5 runs with a value are needed; got 4"]);
  assert.equal(judgeMetrics(five([{}, {}, {}])).ok, false);
  // The flow's INP keeps the median of three per preset, in its judge and in its runner.
  assert.equal(judgeFlow(expectedFlowSteps().map((step: { name: string; preset: string }) => (step.name === "chapter seek"
    ? { ...step, present: false, skipped: "strict serves no chapters (F23)", inp: [] }
    : { ...step, present: true, skipped: null, inp: [120, 130, 140] }))).ok, true);
  const flow = scriptSource("run-lighthouse-flow.mjs");
  assert.match(flow, /for \(let run = 0; run < FLOW_RUNS; run \+= 1\) \{/);
  assert.match(flow, /^ {4}runs: FLOW_RUNS,$/m);
  assert.ok(!/\bRUNS\b/.test(flow.replace(/\bFLOW_RUNS\b/g, "")), "the flow runner uses FLOW_RUNS only");
  const runner = scriptSource("run-lighthouse-audit.mjs");
  assert.match(runner, /^ {4}runs: RUNS,$/m);
});

test("declared versions equal the lock and are exact", () => {
  const manifest = JSON.parse(readFileSync(resolve(FRONTEND, "package.json"), "utf8")) as {
    devDependencies: Record<string, string>; dependencies: Record<string, string>; scripts: Record<string, string>;
  };
  const lock = JSON.parse(readFileSync(resolve(FRONTEND, "package-lock.json"), "utf8")) as {
    packages: Record<string, { version?: string; dev?: boolean; devDependencies?: Record<string, string> }>;
  };
  const approved = { "axe-core": "4.14.0", "puppeteer-core": "25.16.0" };
  for (const [name, version] of Object.entries(approved)) {
    assert.equal(manifest.devDependencies[name], version, name);
    assert.match(manifest.devDependencies[name], /^\d+\.\d+\.\d+$/, name);
    assert.equal(lock.packages[""].devDependencies?.[name], version, name);
    assert.equal(lock.packages[`node_modules/${name}`].version, version, name);
    assert.equal(lock.packages[`node_modules/${name}`].dev, true, name);
    assert.ok(!(name in manifest.dependencies), name);
  }
  // No other package is added: the two approved names (P2-12-D-07) are the only additions to the declared set at the base.
  assert.deepEqual(Object.keys(manifest.devDependencies).sort(), ["@types/node", "@types/react", "@types/react-dom", "axe-core",
    "chrome-launcher", "eslint", "eslint-config-next", "lighthouse", "puppeteer-core", "tsx", "typescript"]);
  assert.deepEqual(lock.packages[""].devDependencies, manifest.devDependencies);
  assert.equal(manifest.scripts["test:axe"], "node ./scripts/run-axe-audit.mjs");
  assert.equal(manifest.scripts["test:flow"], "node ./scripts/run-lighthouse-flow.mjs");
  assert.equal(manifest.scripts["test:keyboard"], "node ./scripts/run-keyboard-walk.mjs");
});

// --- Plan C2: the runners ----------------------------------------------------------------------------------------------

const SCRIPTS = resolve(FRONTEND, "scripts");
const RUNNERS = [
  "run-axe-audit.mjs", "run-lighthouse-audit.mjs", "run-lighthouse-flow.mjs", "run-keyboard-walk.mjs", "run-vitals-check.mjs", "run-layout-check.mjs",
];
const BROWSER_FILES = ["audit-browser.mjs", ...RUNNERS];

// Read with LF line ends, as the runner checks them on any checkout (a Windows checkout may hold CRLF).
function scriptSource(name: string) {
  return readFileSync(resolve(SCRIPTS, name), "utf8").replace(/\r\n/g, "\n");
}

const COMMIT = "ci-" + "a".repeat(40);

test("no runner relaxes the site's CSP, and every browser is launched in one place with the resolver rule", () => {
  for (const name of BROWSER_FILES) {
    const source = scriptSource(name);
    for (const forbidden of ["setBypassCSP", "bypassCSP", "--disable-web-security", "Page.setBypassCSP"]) {
      assert.ok(!source.includes(forbidden), `${name}: ${forbidden}`);
    }
    if (name !== "audit-browser.mjs") {
      assert.ok(!/chromeLauncher|puppeteer\.(?:launch|connect)|from "puppeteer-core"/.test(source), `${name} launches its own browser`);
      assert.match(source, /launchAuditChrome\(\)/, name);
    }
  }
  const browser = scriptSource("audit-browser.mjs");
  assert.match(browser, /chromeLauncher\.launch\(\{ chromeFlags: \[\.\.\.CHROME_FLAGS\] \}\)/);
  // axe is injected by a DevTools evaluation of axe.source, so the page's CSP stays as served.
  assert.match(browser, /require\("axe-core"\)\.source/);
  assert.match(browser, /await page\.evaluate\(AXE_SOURCE\)/);
  assert.match(browser, /runOnly: \{ type: "tag", values: tags \}, resultTypes: \["violations", "incomplete"\]/);
  // The theme is written before any document loads (plan F20).
  assert.match(browser, /evaluateOnNewDocument\(/);
  const rule = CHROME_FLAGS.find((flag: string) => flag.startsWith("--host-resolver-rules="));
  assert.equal(rule, "--host-resolver-rules=MAP qantumlearn.academy ~NOTFOUND, MAP *.qantumlearn.academy ~NOTFOUND");
  assert.ok(CHROME_FLAGS.includes("--headless=new"));
  // Desktop and the 390 x 844 phone are both audited.
  assert.deepEqual(Object.keys(VIEWPORTS), ["desktop", "phone"]);
  assert.equal(`${VIEWPORTS.phone.width}x${VIEWPORTS.phone.height}`, "390x844");
});

test("no runner writes outside --out", () => {
  for (const name of [...BROWSER_FILES, "a11y-routes.mjs"]) {
    const source = scriptSource(name);
    for (const forbidden of ["writeFileSync", "writeFile(", "appendFile", "createWriteStream", "mkdirSync", "rmSync", "unlink", "renameSync", "copyFile"]) {
      assert.ok(!source.includes(forbidden), `${name}: ${forbidden}`);
    }
  }
  for (const name of RUNNERS) {
    const writes = [...scriptSource(name).matchAll(/writeReport\(([^,]+),/g)].map((match) => match[1]);
    assert.deepEqual(writes, ["options.out"], name);
  }
  const out = mkdtempSync(join(tmpdir(), "qcai-audit-"));
  try {
    for (const refused of ["../escape.json", "nested/axe.json", "C:\\\\axe.json", "/tmp/axe.json", "axe.txt", ".hidden.json", ""]) {
      assert.throws(() => writeReport(out, refused, {}), /plain file name/, refused);
    }
    const written = writeReport(join(out, "reports"), "axe.json", { ok: true });
    assert.equal(written, join(out, "reports", "axe.json"));
    assert.deepEqual(readdirSync(out), ["reports"]);
    assert.deepEqual(JSON.parse(readFileSync(written, "utf8")), { ok: true });
  } finally {
    rmSync(out, { recursive: true, force: true });
  }
});

test("the runners take a local base, an api origin, an out directory and the audited commit, and refuse unknown flags", () => {
  const argv = ["--base-url", "http://localhost:3000", "--api-url=http://127.0.0.1:8000", "--out", "reports", "--commit", COMMIT];
  assert.deepEqual(parseAuditArgs(argv), {
    base: "http://localhost:3000", api: "http://127.0.0.1:8000", out: "reports", commit: COMMIT, env: "local", extra: {}, reportOnly: false,
  });
  assert.equal(parseAuditArgs([...argv, "--env", "ci", "--report-only"]).reportOnly, true);
  assert.equal(parseAuditArgs([...argv, "--commit2", "x"].slice(0, -2)).commit, COMMIT);
  const refusals: [string[], RegExp][] = [
    [argv.filter((_, index) => index > 1), /--base-url is required/],
    [argv.slice(0, 5), /--commit is required/],
    [argv.slice(0, 6), /--commit needs a value/],
    [["--base-url", "https://qantumlearn.academy", ...argv.slice(2)], /Refusing qantumlearn\.academy/],
    [[...argv.slice(0, 2), "--api-url", "https://api.qantumlearn.academy", ...argv.slice(3)], /Refusing/],
    [[...argv.slice(0, 5), "--commit", "a".repeat(40).slice(1)], /40-hex/],
    [[...argv, "--env", "production"], /--env must be ci or local/],
    [[...argv, "--bse-url", "http://localhost:3000"], /Unknown flag --bse-url/],
    [[...argv, "--out", "elsewhere"], /given twice/],
    [[...argv, "stray"], /Unexpected argument stray/],
    [[...argv, "--report-only=no"], /takes no value/],
  ];
  for (const [refused, message] of refusals) {
    assert.throws(() => parseAuditArgs(refused), message, refused.join(" "));
  }
  assert.deepEqual(parseAuditArgs([...argv, "--mode", "a11y"], { extra: ["mode"] }).extra, { mode: "a11y" });
  assert.deepEqual(takeFlag(["--mode=a11y", "--out", "x"], "mode"), { value: "a11y", rest: ["--out", "x"] });
  assert.deepEqual(takeFlag(["--out", "x", "--mode", "metrics"], "mode"), { value: "metrics", rest: ["--out", "x"] });
  assert.deepEqual(takeFlag(["--out", "x"], "mode"), { value: null, rest: ["--out", "x"] });
});

// A text LCP element: its breakdown has no resource load delay or duration (Lighthouse 13 leaves those rows out).
const LCP_BREAKDOWN = { ttfb: 40, loadDelay: null, loadDuration: null, renderDelay: 620 };

function labRun(overrides: Record<string, unknown> = {}) {
  return {
    cls: 0.01, lcp: 1800, tbt: 40, benchmarkIndex: 1600, cpuSlowdownMultiplier: 4, lcpElement: "main > h1",
    lcpBreakdown: { ...LCP_BREAKDOWN }, observedLcp: 660, serverResponseTime: 38, fcp: 900, observedFcp: 640, lanternLcpScripts: 0,
    scores: { performance: 0.9, accessibility: 0.97 }, ...overrides,
  };
}

function labResults(pages: string[]) {
  return pages.flatMap((page) => PRESETS.map((preset: string) => ({ page, preset, runs: Array.from({ length: RUNS }, () => labRun()), problems: [] })));
}

test("the Lighthouse summary needs every lab page on mobile and desktop with RUNS runs each", () => {
  const pages = [...LAB_PAGES];
  const thresholds = Object.fromEntries(pages.map((page) => [page, { performance: null, accessibility: 0.95 }]));
  assert.deepEqual([...PRESETS], ["mobile", "desktop"]);
  const fine = summarizeLighthouse(labResults(pages), { pages, thresholds, metrics: true });
  assert.equal(fine.ok, true, fine.failures.join("\n"));
  // The JSON shape a record keeps: one entry per page and preset with the median metrics, the judged categories and
  // what each run recorded of its host and its LCP (L81-1, L81-2).
  assert.equal(fine.pages.length, pages.length * 2);
  assert.deepEqual(Object.keys(fine.pages[0]).sort(), ["categories", "lcpInFirstPaint", "metrics", "page", "preset", "problems", "runs"]);
  assert.deepEqual(fine.pages[0].metrics?.cls, { median: 0.01, below: 0.1, provisional: false, within: true, atOrOver: 0, measured: 5 });
  assert.deepEqual(fine.pages[0].categories.accessibility, { median: 0.97, threshold: 0.95, within: true });
  assert.deepEqual(fine.pages[0].categories.performance, { median: 0.9, threshold: null, within: true });
  // A missing preset fails, whichever it is.
  for (const preset of PRESETS) {
    const without = labResults(pages).filter((result) => !(result.page === "/status" && result.preset === preset));
    assert.deepEqual(summarizeLighthouse(without, { pages, thresholds, metrics: true }).failures, [`/status (${preset}): no result`]);
  }
  // One run, or four, is refused; it is never judged as if it were the median.
  const single = labResults(pages).map((result) => (result.page === "/" && result.preset === "desktop" ? { ...result, runs: [labRun()] } : result));
  const verdict = summarizeLighthouse(single, { pages, thresholds, metrics: true });
  assert.equal(verdict.ok, false);
  assert.ok(verdict.failures.includes("/ (desktop): 5 runs are needed; got 1"), verdict.failures.join("\n"));
  const four = labResults(pages).map((result) => (result.page === "/" && result.preset === "mobile" ? { ...result, runs: result.runs.slice(1) } : result));
  assert.ok(summarizeLighthouse(four, { pages, thresholds, metrics: true }).failures.includes("/ (mobile): 5 runs are needed; got 4"));
  // Category scores only (full and a11y modes): the lab metrics are not judged.
  const highCls = labResults(pages).map((result) => ({ ...result, runs: result.runs.map(() => labRun({ cls: 0.3 })) }));
  assert.equal(summarizeLighthouse(highCls, { pages, thresholds, metrics: false }).ok, true);
  assert.equal(summarizeLighthouse(highCls, { pages, thresholds, metrics: true }).ok, false);
  // A score below its threshold fails on the median.
  const lowScore = () => labRun({ scores: { accessibility: 0.9 } });
  const low = labResults(pages).map((result) => ({ ...result, runs: [labRun(), lowScore(), lowScore(), labRun(), lowScore()] }));
  assert.ok(summarizeLighthouse(low, { pages, thresholds, metrics: false }).failures.includes("/ (mobile): accessibility 90 fell below 95"));
});

test("the Lighthouse runner keeps its names, the six THRESHOLDS and the a11y mode, and adds /status and the metrics mode", () => {
  const source = scriptSource("run-lighthouse-audit.mjs");
  for (const line of [
    '"/": { performance: 0.8, accessibility: 0.95, "best-practices": 0.9, seo: 0.9 },',
    '"/modules": { performance: 0.8, accessibility: 0.95, "best-practices": 0.9, seo: 0.9 },',
    '"/lessons/nisq-reality-overview": { performance: 0.75, accessibility: 0.95, "best-practices": 0.9, seo: null },',
    '"/builder": { performance: 0.7, accessibility: 0.95, "best-practices": 0.9, seo: null },',
    '"/account": { performance: 0.8, accessibility: 0.95, "best-practices": 0.9, seo: null },',
    '"/support": { performance: 0.8, accessibility: 0.95, "best-practices": 0.9, seo: 0.9 },',
    '"/status": { performance: null, accessibility: 0.95, "best-practices": null, seo: null },',
  ]) {
    assert.ok(source.includes(line), line);
  }
  assert.match(source, /const DEFAULT_PAGES = \[\.\.\.LAB_PAGES\];/);
  assert.match(source, /function resolveMode\(\)/);
  assert.match(source, /\["full", "a11y", "metrics"\]/);
  assert.match(source, /if \(mode === "a11y"\) \{\n\s+return \["accessibility"\];/);
  // RUNS measured runs; a run that ended in a runtime error alone is replaced, up to RUNTIME_ERROR_REPLACEMENTS times
  // (plan C10, replaceableRun; the second-round review, sweep-01).
  assert.match(source, /for \(let attempt = 1; attempt <= RUNS \+ result\.replaced\.length; attempt \+= 1\)/);
  assert.match(source, /for \(const preset of PRESETS\)/);
  assert.match(source, /metrics: mode === "metrics"/);
  // Lighthouse's final URL and document status are compared after each run, by lighthouseRunProblems (R81-01).
  assert.match(source, /const problems = lighthouseRunProblems\(lhr, targetUrl\);/);
  // R81-02: the run's values are lighthouseRunValues', the parser the replacement rule's test replays.
  assert.match(source, /run: \{ \.\.\.lighthouseRunValues\(lhr, categories\), lanternLcpScripts: await lanternLcpScripts\(result\.artifacts\) \},/);
  assert.doesNotMatch(source, /items\[0\]/, "no network entry stands in for the document");
  assert.doesNotMatch(source, /function documentStatus/, "the runner keeps no document reader of its own");
});

// Codex's assessment of the median of five (PR #81): every run is kept, and each cell says how many runs cross each
// bound and how many painted their LCP element in the first paint.
test("each lab cell counts its runs at or over each bound and its runs whose LCP was the first paint, and keeps every run (Codex's assessment)", () => {
  const five = (values: Record<string, number>[]) => values.map((value) => ({ cls: 0.01, lcp: 1800, tbt: 50, ...value }));
  // Two runs over the LCP bound pass the median, and both are counted.
  const two = judgeMetrics(five([{ lcp: 760 }, { lcp: 2600 }, { lcp: 2700 }, { lcp: 770 }, { lcp: 765 }]));
  assert.equal(two.ok, true);
  assert.equal(two.metrics.lcp.atOrOver, 2);
  assert.equal(two.metrics.cls.atOrOver, 0);
  // A value equal to the bound is at it, so it counts; a missing value is not counted, and the metric still fails.
  assert.equal(judgeMetrics(five([{ tbt: 200 }, { tbt: 199.99 }, {}, {}, {}])).metrics.tbt.atOrOver, 1);
  const missing = judgeMetrics([...five([{ tbt: 250 }, {}, {}, {}]), { cls: 0.01, lcp: 1 }]);
  assert.equal(missing.metrics.tbt.median, null);
  assert.equal(missing.metrics.tbt.atOrOver, 1);
  assert.equal(missing.metrics.tbt.measured, 4, "the runs with a value");
  assert.equal(missing.metrics.cls.measured, 5);
  // The summary keeps all five runs of a cell, its counts, and how many runs had the observed LCP at the observed FCP.
  const pages = ["/modules"];
  const runs = [labRun(), labRun({ lcp: 2640, observedLcp: 1210, observedFcp: 640 }), labRun({ lcp: 2700 }), labRun(), labRun()];
  const summary = summarizeLighthouse(PRESETS.map((preset: string) => ({ page: "/modules", preset, runs, problems: [] })),
    { pages, thresholds: { "/modules": { performance: null, accessibility: 0.95 } }, metrics: true });
  assert.equal(summary.ok, true, summary.failures.join("\n"));
  assert.equal(summary.pages[0].runs.length, RUNS);
  assert.equal(summary.pages[0].metrics?.lcp?.atOrOver, 2);
  assert.equal(summary.pages[0].lcpInFirstPaint, 0, "labRun's observed LCP (660) is not its observed FCP (640)");
  const firstPaint = summarizeLighthouse(PRESETS.map((preset: string) => ({ page: "/modules", preset, runs: runs.map((run, index) => (index < 3 ? { ...run, observedLcp: run.observedFcp } : run)), problems: [] })),
    { pages, thresholds: { "/modules": { performance: null, accessibility: 0.95 } }, metrics: true });
  assert.equal(firstPaint.pages[0].lcpInFirstPaint, 3);
  // Without an observed LCP a run is not counted as painting it first.
  const unread = summarizeLighthouse(PRESETS.map((preset: string) => ({ page: "/modules", preset, runs: runs.map((run) => ({ ...run, observedLcp: null, observedFcp: null })), problems: [] })),
    { pages, thresholds: { "/modules": { performance: null, accessibility: 0.95 } }, metrics: true });
  assert.equal(unread.pages[0].lcpInFirstPaint, 0);
  // The runner prints both, per route and preset, in metrics mode (assessmentLines).
  const source = scriptSource("run-lighthouse-audit.mjs");
  assert.match(source, /if \(mode === "metrics"\) \{\n\s+for \(const line of assessmentLines\(summary\.pages\)\) \{\n\s+console\.log\(line\);/);
  assert.deepEqual(assessmentLines(summary.pages.slice(0, 1)),
    ["/modules (mobile): cls 0/5 at or over 0.1, lcp 2/5 at or over 2500, tbt 0/5 at or over 200; LCP in the first paint in 0/5 runs"]);
});

// The writer's pre-push review of PR #81 (assess-2): each count is of the runs that have the value, so a missing value or
// a missing run never reads as a run below the bound.
test("the assessment line counts each bound of the runs with a value and the first paint of the runs counted (the pre-push review, assess-2)", () => {
  const runs = [labRun({ tbt: 250 }), labRun({ tbt: null }), labRun({ observedLcp: 640 }), labRun()];
  const summary = summarizeLighthouse([{ page: "/modules", preset: "mobile", runs, problems: [] }],
    { pages: ["/modules"], thresholds: { "/modules": { performance: null, accessibility: 0.95 } }, metrics: true });
  assert.deepEqual(assessmentLines(summary.pages),
    ["/modules (mobile): cls 0/4 at or over 0.1, lcp 0/4 at or over 2500, tbt 1/3 at or over 200; LCP in the first paint in 1/4 runs"]);
  assert.deepEqual(assessmentLines([]), []);
});

// Codex finding R81-01 (PR #81): a synthetic Lighthouse result, as the runner receives it.
const LAB_URL = "http://127.0.0.1:3000/modules";
function labResult(items: Record<string, unknown>[], overrides: Record<string, unknown> = {}) {
  return { finalDisplayedUrl: LAB_URL, audits: { "network-requests": { details: { items } } }, ...overrides };
}

test("a run's document status is the final URL's own Document response; a stylesheet alone is no document and fails the run (R81-01)", () => {
  // Codex's case: one successful stylesheet response and no document response.
  const stylesheetOnly = labResult([{ url: `${LAB_URL}.css`, resourceType: "Stylesheet", statusCode: 200 }]);
  assert.equal(documentStatus(stylesheetOnly), null);
  assert.deepEqual(lighthouseRunProblems(stylesheetOnly, LAB_URL), [NO_DOCUMENT_PROBLEM]);
  assert.equal(NO_DOCUMENT_PROBLEM, "no document response for the final URL");
  // The control: the final URL's Document response, 200, after a stylesheet listed first.
  const control = labResult([
    { url: `${LAB_URL}.css`, resourceType: "Stylesheet", statusCode: 200 },
    { url: LAB_URL, resourceType: "Document", statusCode: 200 },
  ]);
  assert.equal(documentStatus(control), 200);
  assert.deepEqual(lighthouseRunProblems(control, LAB_URL), []);
  // A redirect hop listed first (as Lighthouse 13 lists a 307: no resource type) never gives the status, at another
  // URL or at the final URL itself (a same-URL hop that sets a cookie; the writer's pre-push review, r8101-2).
  const redirected = labResult([
    { url: "http://127.0.0.1:3000/old", statusCode: 307 },
    { url: LAB_URL, statusCode: 307 },
    { url: LAB_URL, resourceType: "Document", statusCode: 200 },
  ]);
  assert.equal(documentStatus(redirected), 200);
  assert.deepEqual(lighthouseRunProblems(redirected, LAB_URL), []);
  // An entry of the final URL without a resource type is no document wherever it is listed, after the document too.
  assert.equal(documentStatus(labResult([{ url: LAB_URL, resourceType: "Document", statusCode: 200 }, { url: LAB_URL, statusCode: 307 }])), 200);
  // Another URL's Document (a frame) is not this navigation's document; with no other entry the run fails.
  const frameOnly = labResult([{ url: "http://127.0.0.1:3000/embed", resourceType: "Document", statusCode: 200 }]);
  assert.equal(documentStatus(frameOnly), null);
  assert.deepEqual(lighthouseRunProblems(frameOnly, LAB_URL), [NO_DOCUMENT_PROBLEM]);
  // A request of the final URL that is no Document (a prefetch) is not the document either.
  assert.equal(documentStatus(labResult([{ url: LAB_URL, resourceType: "Fetch", statusCode: 200 }])), null);
  // The final URL's own document with another status fails with that status; no network audit is a missing document.
  assert.deepEqual(lighthouseRunProblems(labResult([{ url: LAB_URL, resourceType: "Document", statusCode: 500 }]), LAB_URL), ["document status 500"]);
  assert.deepEqual(lighthouseRunProblems({ finalDisplayedUrl: LAB_URL, audits: {} }, LAB_URL), [NO_DOCUMENT_PROBLEM]);
  // A runtime error and another final URL are named beside the document's problem, in that order.
  const elsewhere = labResult([], { finalDisplayedUrl: "http://127.0.0.1:3000/elsewhere", runtimeError: { code: "NO_NAVSTART" } });
  assert.deepEqual(lighthouseRunProblems(elsewhere, LAB_URL), [
    "runtime error NO_NAVSTART",
    "final URL http://127.0.0.1:3000/elsewhere",
    NO_DOCUMENT_PROBLEM,
  ]);
});

// The writer's pre-push review of PR #81 (l81-4): only the modes whose scores or metrics depend on the mobile CPU
// multiplier calibrate the host, so the accessibility-only mode runs on any host.
test("the full and metrics modes calibrate the host and the a11y mode does not (the pre-push review, l81-4)", () => {
  assert.equal(calibratesCpu("full"), true);
  assert.equal(calibratesCpu("metrics"), true);
  assert.equal(calibratesCpu("a11y"), false);
  assert.equal(calibratesCpu("unknown"), false);
  const source = scriptSource("run-lighthouse-audit.mjs");
  const gate = source.indexOf("    if (calibratesCpu(mode)) {\n");
  const calibrated = source.indexOf("calibrateCpu(await calibrationIndexes(");
  assert.ok(gate > 0 && gate < calibrated && calibrated < source.indexOf("    } else {\n", gate), "the calibration runs only in a calibrating mode");
  assert.match(source, /\n {2}let mobile;\n/);
  assert.match(JSON.parse(readFileSync(resolve(FRONTEND, "package.json"), "utf8")).scripts["test:a11y"], /--mode=a11y$/);
});

// The writer's pre-push review of PR #81 (r8101-1): Lighthouse's final URL keeps a fragment and its network requests have
// none, so the document is looked up by Lighthouse's own main document URL; the last Document of that URL counts.
test("the document is the main document URL's last Document response, so a final URL with a fragment still finds it (the pre-push review, r8101-1)", () => {
  const fragment = `${LAB_URL}#section`;
  const document200 = [{ url: LAB_URL, resourceType: "Document", statusCode: 200 }];
  // Lighthouse 13's shape for a URL with a fragment: the final URL keeps it, the main document URL and the request do not.
  const withMain = labResult(document200, { finalDisplayedUrl: fragment, mainDocumentUrl: LAB_URL });
  assert.equal(documentUrl(withMain), LAB_URL);
  assert.equal(documentStatus(withMain), 200);
  assert.deepEqual(lighthouseRunProblems(withMain, fragment), []);
  // A report without a main document URL gives its final URL without the fragment.
  const withoutMain = labResult(document200, { finalDisplayedUrl: fragment });
  assert.equal(documentUrl(withoutMain), LAB_URL);
  assert.equal(documentStatus(withoutMain), 200);
  assert.equal(documentUrl({ finalDisplayedUrl: LAB_URL }), LAB_URL);
  assert.equal(documentUrl(undefined), null);
  assert.equal(documentStatus({ audits: { "network-requests": { details: { items: [{ url: null, resourceType: "Document", statusCode: 200 }] } } } }), null);
  // The main document URL decides: a page that moved its URL after the load (history) keeps its document's 200 and
  // fails on its final URL alone; a main document URL with no Document entry has no status.
  const moved = labResult(document200, { finalDisplayedUrl: "http://127.0.0.1:3000/elsewhere", mainDocumentUrl: LAB_URL });
  assert.equal(documentStatus(moved), 200);
  assert.deepEqual(lighthouseRunProblems(moved, LAB_URL), ["final URL http://127.0.0.1:3000/elsewhere"]);
  const other = labResult(document200, { mainDocumentUrl: "http://127.0.0.1:3000/other" });
  assert.equal(documentStatus(other), null);
  assert.deepEqual(lighthouseRunProblems(other, LAB_URL), [`${OTHER_DOCUMENT_PROBLEM} http://127.0.0.1:3000/other`, NO_DOCUMENT_PROBLEM]);
  // The writer's second-round review (code-1), Lighthouse 13.6's shape for a redirect that page script hides: the target
  // 307s to another page, whose script calls history.replaceState back to the target. The final URL is the target, and
  // the other page's document is the main document, 200: the run fails on its main document URL.
  const hidden = labResult([
    { url: LAB_URL, statusCode: 307 },
    { url: "http://127.0.0.1:3000/other", resourceType: "Document", statusCode: 200 },
  ], { mainDocumentUrl: "http://127.0.0.1:3000/other" });
  assert.equal(documentStatus(hidden), 200);
  assert.deepEqual(lighthouseRunProblems(hidden, LAB_URL), ["main document URL http://127.0.0.1:3000/other"]);
  assert.equal(OTHER_DOCUMENT_PROBLEM, "main document URL");
  // A plain redirect fails on both URLs; the target's own main document with a fragment on the target passes (above).
  assert.deepEqual(lighthouseRunProblems(labResult([{ url: "http://127.0.0.1:3000/other", resourceType: "Document", statusCode: 200 }],
    { finalDisplayedUrl: "http://127.0.0.1:3000/other", mainDocumentUrl: "http://127.0.0.1:3000/other" }), LAB_URL), [
    "final URL http://127.0.0.1:3000/other",
    "main document URL http://127.0.0.1:3000/other",
  ]);
  // Of two Document responses of the URL (a reload), the last is the navigation's, as Lighthouse's main resource is.
  assert.equal(documentStatus(labResult([{ url: LAB_URL, resourceType: "Document", statusCode: 503 }, ...document200])), 200);
  assert.equal(documentStatus(labResult([...document200, { url: LAB_URL, resourceType: "Document", statusCode: 503 }])), 503);
});

type FlowStep = { name: string; preset: string; present: boolean; skipped: string | null; inp: (number | null)[] };

function flowStep(name: string, preset: string, overrides: Partial<FlowStep> = {}): FlowStep {
  return { name, preset, present: true, skipped: null, inp: [40, 60, 50], ...overrides };
}

function flowSteps(change: (step: FlowStep) => FlowStep = (step) => step) {
  return expectedFlowSteps().map((expected: { name: string; preset: string }) => change(
    expected.name === "chapter seek"
      ? flowStep(expected.name, expected.preset, { present: false, skipped: ALLOWED_FLOW_SKIPS["chapter seek"], inp: [] })
      : flowStep(expected.name, expected.preset),
  ));
}

test("a flow step without an INP value fails, and the only allowed skip is a printed chapter-seek skip without chapters", () => {
  assert.deepEqual(FLOW_STEPS.map((step: { name: string }) => step.name), ["theme toggle", "chapter seek", "nav toggle", "tutor launcher"]);
  assert.deepEqual(expectedFlowSteps().filter((step: { name: string }) => step.name === "nav toggle"), [{ name: "nav toggle", preset: "mobile" }]);
  const fine = judgeFlow(flowSteps());
  assert.equal(fine.ok, true, fine.failures.join("\n"));
  assert.deepEqual(fine.steps.find((step: { name: string; preset: string }) => step.name === "theme toggle" && step.preset === "desktop"),
    { name: "theme toggle", preset: "desktop", skipped: null, median: 50, within: true });
  const cases: [string, (step: FlowStep) => FlowStep, string][] = [
    ["a null INP", (step) => (step.name === "tutor launcher" && step.preset === "mobile" ? { ...step, inp: [40, null, 50] } : step),
      "tutor launcher (mobile): a run has no INP value"],
    ["no INP at all", (step) => (step.name === "theme toggle" && step.preset === "desktop" ? { ...step, inp: [] } : step),
      "theme toggle (desktop): 3 runs are needed; got 0"],
    ["one run", (step) => (step.name === "theme toggle" && step.preset === "desktop" ? { ...step, inp: [40] } : step),
      "theme toggle (desktop): 3 runs are needed; got 1"],
    ["a slow median", (step) => (step.name === "nav toggle" ? { ...step, inp: [150, 250, 200] } : step),
      "nav toggle (mobile): median INP 200 ms is not below 200 ms"],
    ["a silent chapter skip", (step) => (step.name === "chapter seek" && step.preset === "mobile" ? { ...step, skipped: "skipped" } : step),
      "chapter seek (mobile): skipped without an allowed reason"],
    ["a skip while chapters are shown", (step) => (step.name === "chapter seek" && step.preset === "desktop" ? { ...step, present: true } : step),
      "chapter seek (desktop): skipped although its control is present; the step must run"],
    ["an unlisted skip", (step) => (step.name === "tutor launcher" && step.preset === "desktop"
      ? { ...step, present: false, skipped: ALLOWED_FLOW_SKIPS["chapter seek"], inp: [] } : step),
      "tutor launcher (desktop): skipped without an allowed reason"],
    ["a missing control", (step) => (step.name === "theme toggle" && step.preset === "mobile" ? { ...step, present: false } : step),
      "theme toggle (mobile): its control is missing"],
  ];
  for (const [label, change, failure] of cases) {
    const verdict = judgeFlow(flowSteps(change));
    assert.equal(verdict.ok, false, label);
    assert.deepEqual(verdict.failures, [failure], label);
  }
  assert.deepEqual(judgeFlow(flowSteps().filter((step) => step.name !== "nav toggle")).failures, ["nav toggle (mobile): 0 results, expected 1"]);
  assert.deepEqual(judgeFlow([...flowSteps(), flowStep("nav toggle", "desktop")]).failures, ["nav toggle (desktop): not a listed step"]);
  // Chapters that appear must be timed: the step then runs and is judged like any other.
  const withChapters = judgeFlow(flowSteps((step) => (step.name === "chapter seek" ? flowStep(step.name, step.preset) : step)));
  assert.equal(withChapters.ok, true, withChapters.failures.join("\n"));
  assert.equal(withChapters.steps.filter((step: { skipped: unknown }) => step.skipped).length, 0);
});

// Lead findings L81-1 and L81-2 (PR #81): what the lab records of its host and of each run's LCP.

test("the host's benchmark index is the median of three calibration navigations; fewer, NaN, zero or a negative index is refused", () => {
  assert.equal(CPU_CALIBRATION.samples, 3);
  assert.equal(CPU_CALIBRATION.base, 4);
  assert.equal(CPU_CALIBRATION.path, "/health");
  assert.deepEqual(hostBenchmark([1500, 1700, 1600]), { indexes: [1500, 1700, 1600], median: 1600 });
  // The median: one outlier, high or low, does not move it.
  assert.equal(hostBenchmark([1600, 1650, 9000]).median, 1650);
  assert.equal(hostBenchmark([100, 1600, 1650]).median, 1600);
  for (const bad of [[], [1600, 1650], [1600, 1650, 1700, 1750], [1600, Number.NaN, 1700], [1600, 0, 1700], [1600, -5, 1700],
    [1600, null, 1700], [1600, "1650", 1700], [1600, Number.POSITIVE_INFINITY, 1700]]) {
    assert.throws(() => hostBenchmark(bad as number[]), /calibration/, JSON.stringify(bad));
  }
  assert.throws(() => hostBenchmark(undefined as unknown as number[]), /calibration/);
});

// The review's tests (a)-(e) for L81-1: m = base x median(host index) / R, inside [min, max] or refused, never clamped.
test("the mobile CPU multiplier is 4 x the host's median index / R, and a host outside the band [2, 8] fails, never clamped (L81-1)", () => {
  const R = CPU_CALIBRATION.reference;
  assert.equal(R, 3490.5);
  assert.deepEqual([CPU_CALIBRATION.min, CPU_CALIBRATION.max], [2, 8]);
  const same = (index: number) => [index, index, index];
  // (a) At R the multiplier is Lighthouse's own 4.
  assert.deepEqual(calibrateCpu(same(R)), { indexes: same(R), median: R, reference: R, multiplier: 4, band: [2, 8] });
  // (b) It is linear in the host's index: 0.75R gives 3 and 1.5R gives 6.
  assert.equal(calibrateCpu(same(0.75 * R)).multiplier, 3);
  assert.equal(calibrateCpu(same(1.5 * R)).multiplier, 6);
  // (c) It uses the median: one outlier, high or low, does not move it.
  assert.equal(calibrateCpu([R, R, 1.9 * R]).multiplier, 4);
  assert.equal(calibrateCpu([0.55 * R, R, R]).multiplier, 4);
  // (d) Fewer than three indexes, NaN, zero or a negative index is refused before any multiplier.
  for (const bad of [[R, R], [R, Number.NaN, R], [R, 0, R], [R, -R, R]]) {
    assert.throws(() => calibrateCpu(bad), /needs exactly|must be a positive/, JSON.stringify(bad));
  }
  // (e) The band's edges are inside it; a host beyond either edge fails with the band message, never clamped.
  assert.equal(calibrateCpu(same(R / 2)).multiplier, 2);
  assert.equal(calibrateCpu(same(2 * R)).multiplier, 8);
  for (const index of [R / 2 - 1, 2 * R + 1, 0.1 * R, 10 * R]) {
    assert.throws(() => calibrateCpu(same(index)), /^Error: host outside the calibration band: /, String(index));
  }
});

test("each lab run's applied CPU multiplier is the calibrated one on mobile and 1 on desktop (L81-1)", () => {
  const pages = [...LAB_PAGES];
  const thresholds = Object.fromEntries(pages.map((page) => [page, { performance: null, accessibility: 0.95 }]));
  const applied = (mobile: number, desktop: number) => labResults(pages).map((result) => ({
    ...result, runs: result.runs.map((run: Record<string, unknown>) => ({ ...run, cpuSlowdownMultiplier: result.preset === "mobile" ? mobile : desktop })),
  }));
  const fine = summarizeLighthouse(applied(4.37, 1), { pages, thresholds, metrics: true, cpu: { mobile: 4.37, desktop: 1 } });
  assert.equal(fine.ok, true, fine.failures.join("\n"));
  const defaultMobile = summarizeLighthouse(applied(4, 1), { pages, thresholds, metrics: true, cpu: { mobile: 4.37, desktop: 1 } });
  assert.deepEqual(defaultMobile.failures, pages.flatMap((page) => Array.from({ length: RUNS }, (_, index) => `${page} (mobile): run ${index + 1}: CPU multiplier 4, not the calibrated 4.37`)));
  const slowedDesktop = summarizeLighthouse(applied(4.37, 4), { pages, thresholds, metrics: true, cpu: { mobile: 4.37, desktop: 1 } });
  assert.equal(slowedDesktop.failures.length, RUNS * pages.length);
  assert.ok(slowedDesktop.failures.every((failure) => failure.includes("(desktop): run ") && failure.endsWith("CPU multiplier 4, not the calibrated 1")));
  // The category-only modes judge no lab metric, so they check no multiplier.
  assert.equal(summarizeLighthouse(applied(4, 1), { pages, thresholds, metrics: false, cpu: { mobile: 4.37, desktop: 1 } }).ok, true);
});

test("a lab run without its benchmark index, applied CPU multiplier, LCP element or LCP breakdown fails the summary, whose bounds stay at 0.1, 2500 ms and 200 ms", () => {
  assert.deepEqual(Object.fromEntries(Object.entries(LAB_BUDGET).map(([name, budget]) => [name, (budget as { below: number }).below])),
    { cls: 0.1, lcp: 2500, tbt: 200 });
  const pages = [...LAB_PAGES];
  const thresholds = Object.fromEntries(pages.map((page) => [page, { performance: null, accessibility: 0.95 }]));
  const fine = summarizeLighthouse(labResults(pages), { pages, thresholds, metrics: true });
  assert.equal(fine.ok, true, fine.failures.join("\n"));
  assert.deepEqual(fine.pages[0].runs[1], {
    attempt: 2, cls: 0.01, tbt: 40, benchmarkIndex: 1600, cpuSlowdownMultiplier: 4, lcp: 1800, observedLcp: 660, lcpElement: "main > h1",
    lcpBreakdown: { ttfb: 40, loadDelay: null, loadDuration: null, renderDelay: 620 }, serverResponseTime: 38,
    fcp: 900, observedFcp: 640, lanternLcpScripts: 0,
  });
  const cases: [string, Record<string, unknown>, string][] = [
    ["no benchmark index", { benchmarkIndex: null }, "no benchmark index"],
    ["a zero benchmark index", { benchmarkIndex: 0 }, "no benchmark index"],
    ["no CPU multiplier", { cpuSlowdownMultiplier: undefined }, "no CPU multiplier"],
    ["a NaN CPU multiplier", { cpuSlowdownMultiplier: Number.NaN }, "no CPU multiplier"],
    ["no LCP element", { lcpElement: null }, "no LCP element"],
    ["an empty LCP element", { lcpElement: "" }, "no LCP element"],
    ["no LCP breakdown", { lcpBreakdown: null }, "no LCP breakdown"],
    ["a breakdown without its time to first byte", { lcpBreakdown: { ...LCP_BREAKDOWN, ttfb: null } }, "no LCP breakdown"],
    ["a breakdown without its render delay", { lcpBreakdown: { ...LCP_BREAKDOWN, renderDelay: undefined } }, "no LCP breakdown"],
  ];
  for (const [label, change, problem] of cases) {
    const results = labResults(pages).map((result) => (result.page === "/builder" && result.preset === "mobile"
      ? { ...result, runs: [labRun(), labRun(change), labRun(), labRun(), labRun()] } : result));
    assert.deepEqual(summarizeLighthouse(results, { pages, thresholds, metrics: true }).failures, [`/builder (mobile): run 2: ${problem}`], label);
    // The category-only modes judge no lab metric, so they ask for none of it.
    assert.equal(summarizeLighthouse(results, { pages, thresholds, metrics: false }).ok, true, label);
  }
});

function lighthouseResult({ node = "main > h1" as string | null, rows = [["timeToFirstByte", 41.2], ["elementRenderDelay", 618.9]] as [string, number][],
  observed = 660.1 as number | null, serverResponse = 38.4 as number | null } = {}) {
  return {
    audits: {
      "lcp-breakdown-insight": {
        details: {
          type: "list",
          items: [
            { type: "table", headings: [], items: rows.map(([subpart, duration]) => ({ subpart, label: `${subpart} label`, duration })) },
            ...(node ? [{ type: "node", selector: node, nodeLabel: "Secret page text", snippet: "<h1>Secret page text</h1>", path: "1,HTML" }] : []),
          ],
        },
      },
      metrics: { details: { type: "debugdata", items: [{ observedLargestContentfulPaint: observed, largestContentfulPaint: 1800,
        observedFirstContentfulPaint: observed === null ? null : 640.4, firstContentfulPaint: 901.6 }] } },
      "server-response-time": { numericValue: serverResponse },
    },
  };
}

test("the LCP element, its breakdown, the observed LCP and the server response are read from Lighthouse 13's result, never its page text", () => {
  assert.deepEqual([...LAB_DETAIL_AUDITS], ["network-requests", "metrics", "lcp-breakdown-insight", "server-response-time"]);
  const text = lcpDetail(lighthouseResult());
  assert.deepEqual(text, {
    lcpElement: "main > h1", lcpBreakdown: { ttfb: 41.2, loadDelay: null, loadDuration: null, renderDelay: 618.9 }, observedLcp: 660.1, serverResponseTime: 38.4,
    fcp: 901.6, observedFcp: 640.4,
  });
  assert.ok(!JSON.stringify(text).includes("Secret page text"));
  const image = lcpDetail(lighthouseResult({ node: "img.hero", rows: [["timeToFirstByte", 40], ["resourceLoadDelay", 300], ["resourceLoadDuration", 900], ["elementRenderDelay", 60]] }));
  assert.deepEqual(image.lcpBreakdown, { ttfb: 40, loadDelay: 300, loadDuration: 900, renderDelay: 60 });
  assert.equal(image.lcpElement, "img.hero");
  // No insight, an insight without its table or node, or no metrics: each value it lacks is null, never invented.
  assert.deepEqual(lcpDetail({ audits: {} }), { lcpElement: null, lcpBreakdown: null, observedLcp: null, serverResponseTime: null, fcp: null, observedFcp: null });
  assert.deepEqual(lcpDetail(lighthouseResult({ node: null })).lcpElement, null);
  assert.deepEqual(lcpDetail(lighthouseResult({ rows: [] })).lcpBreakdown, { ttfb: null, loadDelay: null, loadDuration: null, renderDelay: null });
  assert.deepEqual(lcpDetail(lighthouseResult({ observed: null, serverResponse: null })).observedLcp, null);
  assert.deepEqual(lcpDetail(lighthouseResult({ observed: null })).observedFcp, null);
  assert.deepEqual(lcpDetail(undefined), { lcpElement: null, lcpBreakdown: null, observedLcp: null, serverResponseTime: null, fcp: null, observedFcp: null });
});

test("the Lighthouse runner reads the host's benchmark index from three navigations of /health before any page and keeps each run's index, multiplier and LCP detail", () => {
  const source = scriptSource("run-lighthouse-audit.mjs");
  const calibrated = source.indexOf("const host = calibrateCpu(await calibrationIndexes(port, new URL(CPU_CALIBRATION.path, options.base).toString()));");
  assert.ok(calibrated > 0 && calibrated < source.indexOf("for (const page of DEFAULT_PAGES)"), "the calibration comes before the page loop");
  assert.match(source, /for \(let sample = 0; sample < CPU_CALIBRATION\.samples; sample \+= 1\) \{\n\s+const result = await lighthouse\(url, \{ port, logLevel: "error", output: "json", onlyAudits: \["network-requests"\], blankPage: labStartPage\(url\) \}\);\n\s+indexes\.push\(result\?\.lhr\?\.environment\?\.benchmarkIndex \?\? null\);/);
  assert.match(source, /onlyAudits: \[\.\.\.LAB_DETAIL_AUDITS\],/);
  // Each run's values are lighthouseRunValues' (audit-lib.mjs, R81-02): its index, applied multiplier and LCP detail.
  assert.match(source, /run: \{ \.\.\.lighthouseRunValues\(lhr, categories\),/);
  const values = lighthouseRunValues({
    finalDisplayedUrl: "http://127.0.0.1:3000/",
    environment: { benchmarkIndex: 2489.5 },
    configSettings: { throttling: { cpuSlowdownMultiplier: 2.852886 } },
    audits: {
      "network-requests": { details: { items: [{ url: "http://127.0.0.1:3000/", resourceType: "Document", statusCode: 200 }] } },
      "lcp-breakdown-insight": { details: { items: [{ type: "node", selector: "main > h1" }] } },
    },
    categories: { performance: { score: 0.9 } },
  }, ["performance"]);
  assert.equal(values.benchmarkIndex, 2489.5);
  assert.equal(values.cpuSlowdownMultiplier, 2.852886);
  assert.equal(values.lcpElement, "main > h1");
  assert.equal(values.status, 200);
  assert.deepEqual(values.scores, { performance: 0.9 });
  assert.equal(values.lanternLcpScripts, null, "the runner adds Lantern's count");
  assert.match(source, /calibration = \{ path: CPU_CALIBRATION\.path, \.\.\.host, host: HOST \};/);
  // L81-1: the mobile preset is Lighthouse's mobileSlow4G with the calibrated multiplier; desktop is its desktop config.
  assert.match(source, /^import \* as constants from "lighthouse\/core\/config\/constants\.js";$/m);
  assert.match(source, /^import desktopConfig from "lighthouse\/core\/config\/desktop-config\.js";$/m);
  assert.match(source, /function mobileConfig\(multiplier\) \{\n {2}return \{ extends: "lighthouse:default", settings: \{ throttling: \{ \.\.\.constants\.throttling\.mobileSlow4G, cpuSlowdownMultiplier: multiplier \} \} \};\n\}/);
  assert.match(source, /\n\s+mobile = mobileConfig\(host\.multiplier\);/);
  assert.match(source, /const result = await lighthouse\(targetUrl, flags, preset === "desktop" \? desktopConfig : mobile\);/);
  assert.match(source, /await runOnce\(port, new URL\(page, options\.base\)\.toString\(\), preset, categories, mobile\)/);
  assert.match(source, /summarizeLighthouse\(results, \{ pages: DEFAULT_PAGES, thresholds, metrics: mode === "metrics", cpu: calibration \? \{ mobile: calibration\.multiplier, desktop: 1 \} : null \}\)/);
  assert.match(source, /const HOST = \{ cpu: cpus\(\)\[0\]\?\.model \?\? null, cores: cpus\(\)\.length \};/);
  // Every run's host index, multiplier and LCP detail is printed, so the job's log alone shows them.
  assert.match(source, /console\.log\(`\$\{page\} \(\$\{preset\}\) run \$\{attempt\}: benchmarkIndex \$\{run\.benchmarkIndex\}, CPU \$\{run\.cpuSlowdownMultiplier\}x/);
  // No run is measured again: the runtime-error replacement is the only extra run (plan C10).
  assert.ok(!/confirm/i.test(source), "no fresh set");
});

// L81-2 (the lead's decision): every run records its simulated and observed FCP and LCP, its LCP element and how many
// script evaluations Lantern's LCP estimate counted; a breach names that cause and never drops or discounts a run.
test("a lab run without its simulated and observed FCP and LCP or Lantern's script count fails the summary (L81-2)", () => {
  const pages = [...LAB_PAGES];
  const thresholds = Object.fromEntries(pages.map((page) => [page, { performance: null, accessibility: 0.95 }]));
  const cases: [string, Record<string, unknown>, string][] = [
    ["no simulated FCP", { fcp: null }, "no FCP or LCP (simulated and observed)"],
    ["no observed FCP", { observedFcp: undefined }, "no FCP or LCP (simulated and observed)"],
    ["no observed LCP", { observedLcp: Number.NaN }, "no FCP or LCP (simulated and observed)"],
    ["no Lantern script count", { lanternLcpScripts: null }, "no count of the script evaluations Lantern's LCP counted"],
    ["a negative count", { lanternLcpScripts: -1 }, "no count of the script evaluations Lantern's LCP counted"],
    ["a fractional count", { lanternLcpScripts: 1.5 }, "no count of the script evaluations Lantern's LCP counted"],
  ];
  for (const [label, change, problem] of cases) {
    const results = labResults(pages).map((result) => (result.page === "/modules" && result.preset === "desktop"
      ? { ...result, runs: [labRun(), labRun(), labRun(change), labRun(), labRun()] } : result));
    assert.deepEqual(summarizeLighthouse(results, { pages, thresholds, metrics: true }).failures, [`/modules (desktop): run 3: ${problem}`], label);
    assert.equal(summarizeLighthouse(results, { pages, thresholds, metrics: false }).ok, true, label);
  }
  // A count of zero is a count.
  const none = labResults(pages).map((result) => ({ ...result, runs: result.runs.map(() => labRun({ lanternLcpScripts: 0 })) }));
  assert.equal(summarizeLighthouse(none, { pages, thresholds, metrics: true }).ok, true);
});

test("an LCP breach names the runs whose Lantern LCP counted a script evaluation before the observed LCP, and the median keeps every run (L81-2)", () => {
  const pages = [...LAB_PAGES];
  const thresholds = Object.fromEntries(pages.map((page) => [page, { performance: null, accessibility: 0.95 }]));
  const cell = (runs: Record<string, unknown>[]) => labResults(pages).map((result) => (result.page === "/account" && result.preset === "mobile"
    ? { ...result, runs: runs.map((run) => labRun(run)) } : result));
  const counted = summarizeLighthouse(cell([{ lcp: 2510, lanternLcpScripts: 3 }, { lcp: 2600, lanternLcpScripts: 4 }, { lcp: 760, lanternLcpScripts: 0 },
    { lcp: 2700, lanternLcpScripts: 2 }, { lcp: 770, lanternLcpScripts: 0 }]), { pages, thresholds, metrics: true });
  assert.deepEqual(counted.failures, ["/account (mobile): lcp: median 2510ms is not below 2500ms; Lantern's LCP counted a script "
    + "evaluation that started before the observed LCP in runs 1, 2 and 4 of the 5 counted"]);
  const summary = counted.pages.find((page: { page: string; preset: string }) => page.page === "/account" && page.preset === "mobile");
  assert.equal(summary?.metrics?.lcp?.median, 2510);
  assert.deepEqual(summary?.runs.map((run: { lanternLcpScripts: number }) => run.lanternLcpScripts), [3, 4, 0, 2, 0]);
  const plain = summarizeLighthouse(cell([{ lcp: 2510 }, { lcp: 2600 }, { lcp: 760 }, { lcp: 2700 }, { lcp: 770 }]), { pages, thresholds, metrics: true });
  assert.deepEqual(plain.failures, ["/account (mobile): lcp: median 2510ms is not below 2500ms; Lantern's LCP counted no script evaluation "
    + "before the observed LCP in any of the 5 runs"]);
  const one = summarizeLighthouse(cell([{ lcp: 2510, lanternLcpScripts: 1 }, { lcp: 2600 }, { lcp: 760 }, { lcp: 2700 }, { lcp: 770 }]), { pages, thresholds, metrics: true });
  assert.match(one.failures[0], /in run 1 of the 5 counted$/);
  // The writer's pre-push review (l81-1): after a replaced run each counted run is named by its attempt, as the log names
  // it; the Lantern cause, a run's own problem and its CPU multiplier all use that number.
  const attempts = labResults(pages).map((result) => (result.page === "/account" && result.preset === "mobile"
    ? { ...result, runs: [
      labRun({ attempt: 2, lcp: 2600 }),
      labRun({ attempt: 3, lcp: 2610, lanternLcpScripts: 2, lcpElement: null }),
      labRun({ attempt: 4, lcp: 2620, lanternLcpScripts: 1 }),
      labRun({ attempt: 5, lcp: 760 }),
      labRun({ attempt: 6, lcp: 770, cpuSlowdownMultiplier: 3 }),
    ] } : result));
  const numbered = summarizeLighthouse(attempts, { pages, thresholds, metrics: true, cpu: { mobile: 4, desktop: 4 } });
  assert.deepEqual(numbered.failures, [
    "/account (mobile): lcp: median 2600ms is not below 2500ms; Lantern's LCP counted a script evaluation that started before "
      + "the observed LCP in runs 3 and 4 of the 5 counted",
    "/account (mobile): run 3: no LCP element",
    "/account (mobile): run 6: CPU multiplier 3, not the calibrated 4",
  ]);
  const cellRuns = numbered.pages.find((page: { page: string; preset: string }) => page.page === "/account" && page.preset === "mobile")?.runs;
  assert.deepEqual(cellRuns?.map((run: { attempt: number }) => run.attempt), [2, 3, 4, 5, 6]);
  // The runner gives each counted run its attempt.
  assert.match(scriptSource("run-lighthouse-audit.mjs"), /result\.runs\.push\(\{ \.\.\.once\.run, attempt \}\);/);
  // Within the bound, nothing is said about Lantern, however many runs counted scripts.
  assert.equal(summarizeLighthouse(cell([{ lcp: 2600, lanternLcpScripts: 5 }, { lcp: 2700, lanternLcpScripts: 5 }, {}, {}, {}]),
    { pages, thresholds, metrics: true }).ok, true);
});

test("Lantern's LCP graphs are read for the script requests whose evaluation they count, by Lantern's own node types (L81-2)", () => {
  const network = (url: string, resourceType = "Script") => ({ type: "network", request: { url, resourceType } });
  const cpu = (...urls: string[]) => ({ type: "cpu", getEvaluateScriptURLs: () => new Set(urls) });
  const graph = (...nodes: unknown[]) => ({ traverse: (visit: (node: unknown) => void) => nodes.forEach(visit) });
  const page = "http://localhost:3000/account";
  const [a, b] = ["http://localhost:3000/_next/static/chunks/a.js", "http://localhost:3000/_next/static/chunks/b.js"];
  // The document's inline scripts are no script request, so a graph with only them counts none.
  assert.deepEqual(lanternScriptEvaluations([graph(network(page, "Document"), cpu(page))]), []);
  // A script request whose evaluation is not in the graph is not counted, nor an evaluation without its request.
  assert.deepEqual(lanternScriptEvaluations([graph(network(a), cpu(page))]), []);
  assert.deepEqual(lanternScriptEvaluations([graph(cpu(a)), graph(network(a))]), []);
  // Each script once across the optimistic and the pessimistic graph.
  assert.deepEqual(lanternScriptEvaluations([graph(network(a), network(b), cpu(a, page)), graph(network(a), cpu(a), network(b), cpu(b))]), [a, b]);
  // Without the graphs there is no count, never a zero.
  assert.equal(lanternScriptEvaluations(null), null);
  assert.equal(lanternScriptEvaluations([graph(network(a), cpu(a)), null]), null);
});

test("the Lighthouse runner counts each run's script evaluations in Lantern's own LCP graphs and prints its FCP and LCP (L81-2)", () => {
  const source = scriptSource("run-lighthouse-audit.mjs");
  assert.match(source, /^import \{ Audit \} from "lighthouse\/core\/audits\/audit\.js";$/m);
  assert.match(source, /^import \{ LanternLargestContentfulPaint \} from "lighthouse\/core\/computed\/metrics\/lantern-largest-contentful-paint\.js";$/m);
  assert.match(source, /const context = \{ computedCache: new Map\(\), settings: artifacts\.settings \};\n {4}const lantern = await LanternLargestContentfulPaint\.request\(Audit\.makeMetricComputationDataInput\(artifacts, context\), context\);\n {4}return lanternScriptEvaluations\(\[lantern\.optimisticGraph, lantern\.pessimisticGraph\]\)\?\.length \?\? null;/);
  assert.match(source, /lanternLcpScripts: await lanternLcpScripts\(result\.artifacts\) \},/);
  assert.match(source, /FCP \$\{wholeMs\(run\.fcp\)\} \(observed \$\{wholeMs\(run\.observedFcp\)\}\) LCP \$\{wholeMs\(run\.lcp\)\} \(observed \$\{wholeMs\(run\.observedLcp\)\}\)/);
  assert.match(source, /Lantern LCP script evaluations \$\{run\.lanternLcpScripts\}/);
});

test("the flow runner keeps each run's benchmark index and records that its timespans run unthrottled", () => {
  const source = scriptSource("run-lighthouse-flow.mjs");
  assert.match(source, /benchmarkIndex: result\.steps\[0\]\?\.lhr\?\.environment\?\.benchmarkIndex \?\? null/);
  assert.match(source, /benchmark: runs\.map\(\(item\) => \(\{ preset: item\.preset, run: item\.run, benchmarkIndex: item\.benchmarkIndex \}\)\),/);
  assert.match(source, /timespansThrottled: false,/);
  assert.ok(!/confirm/i.test(source), "no fresh set");
});

// Lead finding L81-3 (PR #81): an open critical item names the nodes it covers.
test("an open critical item carries every selector and the node count of the cells it covers", () => {
  // The first of the four cells has a node no other cell has, and the last a second one: both are kept.
  const first = expectedAxeCells().find((expected) => expected.route === "/" && expected.state === "page");
  const cells = fullCells((made) => {
    if (made.route === "/" && made.state === "page") {
      const selectors = ["button.assistant-launcher"];
      if (made.theme === first?.theme && made.viewport === first?.viewport) {
        selectors.push("#first-cell-only");
      }
      if (made.theme === "light" && made.viewport === "phone") {
        selectors.push("#new-disclosure-toggle");
      }
      made.incomplete = [axeResult("aria-valid-attr-value", "critical", selectors)];
    }
  });
  assert.ok(!(first?.theme === "light" && first?.viewport === "phone"));
  const dispositions = [{ rule: "aria-valid-attr-value", route: "/", state: "page", reason: "open: DI-187",
    selectors: ["button.assistant-launcher", "#first-cell-only", "#new-disclosure-toggle"] }];
  const summary = summarizeAxe(cells, { expected: expectedAxeCells(), dispositions });
  assert.deepEqual(openCriticalItems(summary), [{
    rule: "aria-valid-attr-value", route: "/", state: "page", reason: "open: DI-187", cells: 4, nodes: 6,
    selectors: ["#first-cell-only", "#new-disclosure-toggle", "button.assistant-launcher"],
  }]);
  const runner = scriptSource("run-axe-audit.mjs");
  assert.match(runner, /\(\$\{item\.cells\} cells, \$\{item\.nodes\} nodes: \$\{item\.selectors\.join\(", "\)\}\)/);
});

type Walk = {
  route: string; viewport: string; state: string; rendered: { ok: boolean; problems: string[] }; ended: boolean; trap: boolean;
  stops: {
    role: string; name: string; indicatorVisible: boolean; obscured: boolean; partlyObscured?: boolean; coveredBy?: string | null;
    obscuredBecause?: string | null;
  }[];
  focusReturn?: { closedBy: string; returned: boolean }[];
};

function walk(route: string, viewport: string, state: string, overrides: Partial<Walk> = {}): Walk {
  return {
    route, viewport, state, rendered: { ok: true, problems: [] }, ended: true, trap: false,
    stops: [{ role: "link", name: "Skip to content", indicatorVisible: true, obscured: false }],
    ...(FOCUS_RETURN_STATES.includes(state) ? { focusReturn: [{ closedBy: "Escape", returned: true }, { closedBy: "close button", returned: true }] } : {}),
    ...overrides,
  };
}

function walks(change: (item: Walk) => Walk = (item) => item) {
  return expectedWalkCells().map((cell: { route: string; viewport: string; state: string }) => change(walk(cell.route, cell.viewport, cell.state)));
}

test("the keyboard walk covers every route on both viewports and each state, and fails a hidden or covered stop, a trap and a lost focus return", () => {
  assert.equal(expectedWalkCells().length, servedRoutes().length * 2 + STATES.length);
  assert.deepEqual([...FOCUS_RETURN_STATES], ["chat open, empty"]);
  const options = { focusReturnStates: [...FOCUS_RETURN_STATES] };
  assert.equal(judgeKeyboardWalk(walks(), expectedWalkCells(), options).ok, true);
  const chat = (item: Walk) => item.state === "chat open, empty";
  const cases: [string, (item: Walk) => Walk, string][] = [
    ["no indicator", (item) => (item.route === "/support" && item.viewport === "phone"
      ? { ...item, stops: [{ role: "button", name: "Send", indicatorVisible: false, obscured: false }] } : item),
      '/support | page | phone: stop 1 (button "Send") shows no focus indicator'],
    ["covered", (item) => (item.route === "/" && item.viewport === "desktop" && item.state === "page"
      ? { ...item, stops: [{ role: "link", name: "Home", indicatorVisible: true, obscured: true }] } : item),
      '/ | page | desktop: stop 1 (link "Home") is covered'],
    ["covered, and what covers it", (item) => (item.route === "/" && item.viewport === "phone" && item.state === "page"
      ? { ...item, stops: [{ role: "link", name: "Skip to content", indicatorVisible: true, obscured: true, coveredBy: "a.brand-mark" }] } : item),
      '/ | page | phone: stop 1 (link "Skip to content") is covered by a.brand-mark'],
    ["outside the viewport", (item) => (item.route === "/simulations" && item.viewport === "desktop" && item.state === "page"
      ? { ...item, stops: [{ role: "link", name: "Module 6", indicatorVisible: true, obscured: true, obscuredBecause: "outside the viewport" }] } : item),
      '/simulations | page | desktop: stop 1 (link "Module 6") is outside the viewport'],
    ["no size", (item) => (item.route === "/simulations" && item.viewport === "phone" && item.state === "page"
      ? { ...item, stops: [{ role: "link", name: "Module 6", indicatorVisible: true, obscured: true, obscuredBecause: "no size" }] } : item),
      '/simulations | page | phone: stop 1 (link "Module 6") has no size'],
    ["a trap", (item) => (chat(item) ? { ...item, trap: true, ended: false } : item), "/lessons/[slug] | chat open, empty | desktop: focus is trapped"],
    ["no end", (item) => (item.route === "/terms" && item.viewport === "phone" ? { ...item, ended: false } : item),
      "/terms | page | phone: the walk did not end within its stop limit"],
    ["no stop", (item) => (item.route === "/terms" && item.viewport === "desktop" ? { ...item, stops: [] } : item), "/terms | page | desktop: no focusable stop"],
    ["Escape loses focus", (item) => (chat(item) ? { ...item, focusReturn: [{ closedBy: "Escape", returned: false }, { closedBy: "close button", returned: true }] } : item),
      "/lessons/[slug] | chat open, empty | desktop: focus did not return to the launcher after Escape"],
    ["no focus-return check", (item) => (chat(item) ? { ...item, focusReturn: [{ closedBy: "Escape", returned: true }] } : item),
      "/lessons/[slug] | chat open, empty | desktop: no focus-return check after close button"],
    ["not rendered", (item) => (item.route === "/privacy" && item.viewport === "desktop" ? { ...item, rendered: { ok: false, problems: ["status 500, expected 200"] } } : item),
      "/privacy | page | desktop: the page did not render as expected (status 500, expected 200)"],
  ];
  for (const [label, change, failure] of cases) {
    assert.deepEqual(judgeKeyboardWalk(walks(change), expectedWalkCells(), options).failures, [failure], label);
  }
  assert.deepEqual(judgeKeyboardWalk(walks().slice(1), expectedWalkCells(), options).failures, ["/ | page | desktop: no walk"]);
  // WCAG 2.4.11 (AA) fails a stop that is entirely hidden; a partly covered stop is recorded and passes.
  const partly = walks((item) => (item.route === "/" && item.state === "page"
    ? { ...item, stops: [{ role: "link", name: "Home", indicatorVisible: true, obscured: false, partlyObscured: true, coveredBy: "header.site-header" }] } : item));
  assert.equal(judgeKeyboardWalk(partly, expectedWalkCells(), options).ok, true);
});

// Plan C8 (F15): on a phone the open panel is modal. The walk records that the page behind it is inert and that Tab
// stays inside it, then counts the elements left inert after Escape, the close button, a navigation and a resize.
test("the phone chat walk fails a non-modal panel, a live page behind it, a Tab that leaves it, and an element left inert", () => {
  assert.deepEqual([...MODAL_STATES], ["chat open on phone"]);
  assert.deepEqual([...MODAL_STEPS], ["Escape", "close button", "navigate", "resize to 1280 px"]);
  const state = STATES.find((item) => item.name === "chat open on phone");
  assert.ok(state && state.route === "/lessons/[slug]" && state.viewport === "phone");
  const options = { focusReturnStates: [...FOCUS_RETURN_STATES], modalStates: [...MODAL_STATES] };
  const good = { whileOpen: { modal: true, siblingsInert: true, tabStayedInPanel: true }, steps: [
    // After Escape and the close button the panel is gone and focus is on the launcher.
    { step: "Escape", open: false, inertLeft: 0, returned: true },
    { step: "close button", open: false, inertLeft: 0, returned: true },
    // A route change and a resize move no focus to the launcher, and the resize leaves the panel open.
    { step: "navigate", open: false, inertLeft: 0, returned: false },
    { step: "resize to 1280 px", open: true, inertLeft: 0, returned: false },
  ] };
  const changed = (name: string, change: object) => ({ ...good, steps: good.steps.map((item) => (item.step === name ? { ...item, ...change } : item)) });
  const phone = (item: Walk) => item.state === "chat open on phone";
  const withModal = (modal: unknown) => walks((item) => (phone(item) ? { ...item, modal } as Walk : item));
  assert.equal(judgeKeyboardWalk(withModal(good), expectedWalkCells(), options).ok, true);
  const key = "/lessons/[slug] | chat open on phone | phone";
  const cases: [string, unknown, string][] = [
    ["not modal", { ...good, whileOpen: { ...good.whileOpen, modal: false } }, `${key}: the open panel is not modal`],
    ["page live", { ...good, whileOpen: { ...good.whileOpen, siblingsInert: false } }, `${key}: the page behind the modal panel is not inert`],
    ["Tab leaves", { ...good, whileOpen: { ...good.whileOpen, tabStayedInPanel: false } }, `${key}: Tab reached the page while the panel was modal`],
    ["left inert", { ...good, steps: good.steps.map((item) => (item.step === "navigate" ? { ...item, inertLeft: 4 } : item)) }, `${key}: 4 element(s) left inert after navigate`],
    ["a step missing", { ...good, steps: good.steps.filter((item) => item.step !== "resize to 1280 px") }, `${key}: no modal check after resize to 1280 px`],
    ["a step that could not run", { ...good, steps: good.steps.map((item) => (item.step === "Escape" ? { step: "Escape", problem: "timeout" } : item)) }, `${key}: the modal check after Escape could not run (timeout)`],
    ["Escape loses focus", changed("Escape", { returned: false }), `${key}: focus did not return to the launcher after Escape`],
    ["the close button loses focus", changed("close button", { returned: false }), `${key}: focus did not return to the launcher after close button`],
    ["focus not recorded", changed("close button", { returned: undefined }), `${key}: focus did not return to the launcher after close button`],
    ["still open", changed("Escape", { open: true }), `${key}: the modal panel stayed open after Escape`],
    ["open not recorded", changed("close button", { open: undefined }), `${key}: the modal panel stayed open after close button`],
  ];
  for (const [label, modal, failure] of cases) {
    assert.deepEqual(judgeKeyboardWalk(withModal(modal), expectedWalkCells(), options).failures, [failure], label);
  }
  // No record at all fails every check.
  assert.equal(judgeKeyboardWalk(walks(), expectedWalkCells(), options).failures.length, 3 + MODAL_STEPS.length);
  // The runner passes the modal states to the judge and runs the steps on the walk's own page.
  const runner = scriptSource("run-keyboard-walk.mjs");
  assert.match(runner, /judgeKeyboardWalk\(walks, expectedWalkCells\(\), \{ focusReturnStates: \[\.\.\.FOCUS_RETURN_STATES\], modalStates: \[\.\.\.MODAL_STATES\] \}\)/);
  assert.match(runner, /if \(MODAL_STATES\.includes\(cell\.state\)\) \{\s*result\.modal = await checkModalPanel\(opened\.page, entry\.path\);/);
  // Each step records where focus is, read by the same function as the desktop check.
  assert.match(runner, /await action\(\);\s*const returned = await launcherFocused\(page\);\s*const after = await modalState\(page\);\s*result\.steps\.push\(\{ [^}]*returned \}\);/);
  for (const step of MODAL_STEPS) {
    assert.ok(runner.includes(`await step("${step}", async () => {`), step);
  }
});

test("the walk presses no key on another control before the opened chat has moved focus to its message field", () => {
  const runner = scriptSource("run-keyboard-walk.mjs");
  assert.match(runner, /async function composerSettled\(page\) \{\s*await page\.waitForFunction\(\(\) => document\.activeElement\?\.id === "assistant-message", \{ timeout: 10000 \}\);\s*await page\.evaluate\(\(\) => new Promise\(\(resolve\) => requestAnimationFrame\(\(\) => requestAnimationFrame\(\(\) => resolve\(\)\)\)\)\);\s*\}/);
  // Both ways to reopen the chat wait: the desktop check, and the opening that every phone step uses.
  assert.match(runner, /waitForSelector\("\.assistant-close-button", \{ visible: true, timeout: 10000 \}\);\s*await composerSettled\(page\);\s*await page\.focus\("\.assistant-close-button"\);/);
  const opening = runner.slice(runner.indexOf("async function openPanelFromLauncher("), runner.indexOf("async function tabStaysInPanel("));
  assert.match(opening, /press\("Enter"\);[^;]*waitForSelector\([^;]*timeout: 10000 \}\);\s*await composerSettled\(page\);\s*\}/);
  assert.equal(runner.match(/\.press\("Enter"\)/g)?.length, 4);
  // The page's own part: focus goes to the field in an animation frame.
  assert.match(readFileSync(new URL("../src/components/teaching-assistant-chat.tsx", import.meta.url), "utf8"), /requestAnimationFrame\(\(\) => \{\s*textareaRef\.current\?\.focus\(\);/);
});

test("a stop outside the viewport gets the whole wait, so a smooth scroll that begins late is not read as a hidden stop", async () => {
  const names = ["window", "document", "requestAnimationFrame", "performance"] as const;
  const before = names.map((name) => Object.getOwnPropertyDescriptor(globalThis, name));
  // One frame is 16 ms of a counted clock. top(frame) is where the element stands in that frame.
  const settle = async (top: (frame: number) => number) => {
    let frames = 0;
    const values = {
      window: { innerWidth: 1366, innerHeight: 900, scrollX: 0, scrollY: 0 },
      document: { body: {}, documentElement: {} },
      requestAnimationFrame: (callback: () => void) => { frames += 1; queueMicrotask(callback); return frames; },
      performance: { now: () => frames * 16 },
    };
    names.forEach((name) => Object.defineProperty(globalThis, name, { value: values[name], configurable: true, writable: true }));
    const element = { getBoundingClientRect: () => ({ left: 616, right: 709, top: top(frames), bottom: top(frames) + 21, width: 93, height: 21 }) };
    await focusSettled(element);
    return { frames, top: top(frames) };
  };
  try {
    // Still for 20 frames below the fold, then ten frames of scrolling: the hosted run of 2026-12-25 read the first place.
    const late = await settle((frame) => (frame <= 20 ? 1092 : Math.max(439, 1092 - (frame - 20) * 66)));
    assert.equal(late.top, 439);
    assert.ok(late.frames < 40, `${late.frames} frames`);
    // A stop in view costs four frames, as before; one that never comes into view ends at the deadline, still outside.
    assert.deepEqual(await settle(() => 439), { frames: 4, top: 439 });
    assert.deepEqual(await settle(() => 1092), { frames: 94, top: 1092 });
  } finally {
    names.forEach((name, index) => {
      const descriptor = before[index];
      if (descriptor) {
        Object.defineProperty(globalThis, name, descriptor);
      } else {
        Reflect.deleteProperty(globalThis, name);
      }
    });
  }
  const source = scriptSource("audit-browser.mjs");
  assert.match(source, /await page\.evaluate\(focusSettled, handle\);\s*const stop = await page\.evaluate\(/);
});

test("the walk's focus check hit-tests the centre and four corners and fails only an entirely covered stop", () => {
  const source = scriptSource("audit-browser.mjs");
  assert.match(source, /const covered = !points\.some\(onElement\);/);
  assert.match(source, /partlyObscured: sized && inView && partlyCovered,/);
  assert.match(source, /obscured: !sized \|\| !inView \|\| covered,/);
  assert.match(source, /\[rect\.left \+ rect\.width \/ 2, rect\.top \+ rect\.height \/ 2\],/);
  // Plan C8: each corner point sits inside its rounded corner (the pill-shaped skip link was read as partly covered).
  for (const [name, x, y, property] of [
    ["topLeft", "left +", "top +", "TopLeft"],
    ["topRight", "right -", "top +", "TopRight"],
    ["bottomLeft", "left +", "bottom -", "BottomLeft"],
    ["bottomRight", "right -", "bottom -", "BottomRight"],
  ]) {
    assert.ok(source.includes(`[rect.${x} ${name}, rect.${y} ${name}],`), name);
    assert.ok(source.includes(`const ${name} = corner(style.border${property}Radius);`), name);
  }
  assert.match(source, /const radius = Math\.min\(Math\.max\(length\(horizontal, rect\.width\), length\(vertical, rect\.height\)\), rect\.width \/ 2, rect\.height \/ 2\);/);
  assert.match(source, /return 1 \+ Math\.max\(0, radius\) \* \(1 - Math\.SQRT1_2\);/);
  assert.match(source, /const length = \(value, size\) => \(value\.endsWith\("%"\) \? \(Number\.parseFloat\(value\) \/ 100\) \* size : Number\.parseFloat\(value\)\) \|\| 0;/);
});

test("a stop's indicator may be a ring its box draws under :focus-within, never one drawn always or by another rule", () => {
  // Plan C8 (F6): the tutor's text field draws no outline; its box does, under :focus-within, outside the white field.
  const box = { selector: "div.assistant-compose-input", outline: true, shadow: true, focusWithinOutline: true, focusWithinShadow: true, holdsElement: true };
  const plain = { selector: "form.assistant-compose", outline: false, shadow: false, focusWithinOutline: false, focusWithinShadow: false, holdsElement: true };
  assert.equal(focusWithinIndicator([box]), "div.assistant-compose-input");
  assert.equal(focusWithinIndicator([plain, box]), "div.assistant-compose-input");
  assert.equal(focusWithinIndicator([{ ...box, shadow: false, focusWithinShadow: false }]), "div.assistant-compose-input");
  assert.equal(focusWithinIndicator([{ ...box, outline: false, focusWithinOutline: false }]), "div.assistant-compose-input");
  // Drawn always (no :focus-within rule declares it), drawn by the rule but not now, or a box that does not hold the
  // element: no indicator.
  assert.equal(focusWithinIndicator([{ ...box, focusWithinOutline: false, focusWithinShadow: false }]), null);
  assert.equal(focusWithinIndicator([{ ...box, outline: false, shadow: false }]), null);
  assert.equal(focusWithinIndicator([{ ...box, shadow: false, focusWithinOutline: false }]), null);
  assert.equal(focusWithinIndicator([{ ...box, outline: false, focusWithinShadow: false }]), null);
  assert.equal(focusWithinIndicator([{ ...box, holdsElement: false }]), null);
  // Only the nearest FOCUS_WITHIN_DEPTH ancestors count.
  assert.equal(FOCUS_WITHIN_DEPTH, 3);
  assert.equal(focusWithinIndicator([plain, plain, plain, box]), null);
  assert.equal(focusWithinIndicator([plain, plain, box]), "div.assistant-compose-input");
  assert.equal(focusWithinIndicator([]), null);
  assert.equal(focusWithinIndicator(undefined), null);
  // describeFocus lists the ancestors only for a sized stop without its own indicator, reads :focus-within rules, and
  // the walk's verdict is the element's own indicator or the helper's.
  const source = scriptSource("audit-browser.mjs");
  assert.match(source, /ancestors: sized && !\(outline \|\| shadow\) \? ancestorsOf\(\) : \[\],/);
  assert.match(source, /rule\.selectorText\.includes\(":focus-within"\)/);
  assert.match(source, /for \(let node = element\.parentElement; node && node !== document\.body && list\.length < depth; node = node\.parentElement\)/);
  assert.match(source, /\}, handle, FOCUS_WITHIN_DEPTH\);/);
  assert.match(source, /const ring = focusWithinIndicator\(ancestors\);/);
  // A rule declares a ring only with a value other than none or zero, read from the shorthand too (var() leaves the
  // longhands empty), and only through a selector of its list that holds :focus-within.
  assert.match(source, /return values\.length > 0 && !values\.some\(\(value\) => value === "none" \|\| value === "0" \|\| value === "0px"\);/);
  assert.match(source, /focusWithinOutline: matching\.some\(\(rule\) => declared\(rule, \["outline", "outline-style", "outline-width", "outline-color"\]\)\),/);
  assert.match(source, /focusWithinShadow: matching\.some\(\(rule\) => declared\(rule, \["box-shadow"\]\)\),/);
  assert.match(source, /return parts\.map\(\(part\) => part\.trim\(\)\)\.filter\(\(part\) => part\.includes\(":focus-within"\)\);/);
  assert.match(source, /indicatorVisible: described\.indicatorVisible \|\| ring !== null,/);
  assert.match(source, /holdsElement: box\.left <= rect\.left \+ 1 && box\.top <= rect\.top \+ 1 && box\.right >= rect\.right - 1 && box\.bottom >= rect\.bottom - 1,/);
});

test("every record names its tool, commit, date, browser, environment, digest note and what it does not cover", () => {
  const header = recordHeader({ tool: "axe-core", commit: COMMIT, env: "ci", chrome: "Chrome/1.0", toolVersion: "4.14.0", digest: "d".repeat(64),
    notAudited: ["x"], date: new Date("2026-12-04T00:00:00Z") });
  assert.deepEqual(header, {
    tool: "axe-core", date: "2026-12-04T00:00:00.000Z", commit: COMMIT, env: "ci", chrome: "Chrome/1.0", toolVersion: "4.14.0",
    sourceDigest: "d".repeat(64), sourceDigestNote: "informational only; it never decides a page state", notAudited: ["x"],
  });
  for (const name of RUNNERS) {
    const source = scriptSource(name);
    assert.match(source, /\.\.\.recordHeader\(\{/, name);
    assert.match(source, /commit: options\.commit,\n\s+env: options\.env,\n\s+chrome: launched\.version,/, name);
    assert.match(source, /notAudited: (?:NOT_AUDITED|\[\n\s+\.\.\.NOT_AUDITED)/, name);
    assert.match(source, /process\.exit\((?:summary\.ok|ok) \|\| options\.reportOnly \? 0 : 1\)/, name);
    assert.match(source, /await checkApiSlugs\(options\.api, API_SLUGS\)/, name);
  }
});

// --- Plan C4: the browser check of the strict web-vitals reporter -----------------------------------------------------

const VITALS_ROUTE = "/lessons/[slug]";

type VitalsDocument = {
  name: string; rendered: { ok: boolean; problems: string[] }; steps: { step: string; soft?: boolean; width?: number; sameDocument?: boolean }[];
  samples: { body: Record<string, unknown>; status: number | null }[];
};

function vitalSample(name: string, id: string, value: number, overrides: Record<string, unknown> = {}, status: number | null = 200) {
  return {
    body: {
      metric_id: id, metric_name: name, path: VITALS_ROUTE, route: VITALS_ROUTE, build_sha: COMMIT, form_factor: "mobile", value, delta: value,
      rating: "good", navigation_type: "navigate", connection_type: "4g", ...overrides,
    },
    status,
  };
}

function vitalsDocuments(change: (document: VitalsDocument) => VitalsDocument = (document) => document): VitalsDocument[] {
  const rendered = { ok: true, problems: [] };
  const a: VitalsDocument = {
    name: "A", rendered,
    steps: [{ step: "soft navigation", soft: true }, { step: "soft navigation", soft: true }, { step: "hide" }, { step: "show" }, { step: "interaction" }, { step: "hide" }],
    samples: [vitalSample("TTFB", "a-ttfb", 120.4), vitalSample("FCP", "a-fcp", 812), vitalSample("LCP", "a-lcp", 1250), vitalSample("CLS", "a-cls", 0.01)],
  };
  const b: VitalsDocument = {
    name: "B", rendered,
    steps: [{ step: "hide" }, { step: "show" }, { step: "layout shift" }, { step: "resize", width: 1366, sameDocument: true }, { step: "hide" }],
    samples: [vitalSample("TTFB", "b-ttfb", 110), vitalSample("CLS", "b-cls", 0), vitalSample("CLS", "b-cls", 0.18, { delta: 0.18 })],
  };
  return [a, b].map(change);
}

function judgeVitals(change?: (document: VitalsDocument) => VitalsDocument) {
  return judgeVitalsCheck(vitalsDocuments(change), { commit: COMMIT, route: VITALS_ROUTE, formFactor: "mobile" });
}

test("the vitals check judges the strict fields, one id per metric, document loads only, and CLS re-sent in the load's cell", () => {
  assert.equal(JSON.parse(readFileSync(resolve(FRONTEND, "package.json"), "utf8")).scripts["test:vitals"], "node ./scripts/run-vitals-check.mjs");
  assert.deepEqual([...VITALS_DOCUMENTS], ["A", "B"]);
  // The check's field set and dropped navigation types are the client's (lib/web-vitals.ts).
  const built = buildVitalPayload({ id: "v5-1", name: "CLS", value: 0.01, delta: 0.01, rating: "good", navigationType: "navigate" },
    { build: COMMIT, route: "/lessons/[slug]", formFactor: "mobile" }, "4g");
  assert.deepEqual(Object.keys(built ?? {}).sort(), [...STRICT_VITAL_FIELDS]);
  assert.deepEqual([...DROPPED_NAVIGATION_TYPES], [...CLIENT_DROPPED_NAVIGATION_TYPES]);
  const fine = judgeVitals();
  assert.equal(fine.ok, true, fine.failures.join("; "));
  const onlyA = (change: (document: VitalsDocument) => VitalsDocument) => (document: VitalsDocument) => (document.name === "A" ? change(document) : document);
  const onlyB = (change: (document: VitalsDocument) => VitalsDocument) => (document: VitalsDocument) => (document.name === "B" ? change(document) : document);
  const withSample = (sample: ReturnType<typeof vitalSample>) => (document: VitalsDocument) => ({ ...document, samples: [...document.samples, sample] });
  const cases: [string, (document: VitalsDocument) => VitalsDocument, string[]][] = [
    ["a soft-navigation sample", onlyA(withSample(vitalSample("LCP", "a-lcp", 300, { navigation_type: "soft-navigation" }))),
      ["document A: sample 5 (LCP): navigation type soft-navigation is not a document load"]],
    ["a back-forward-cache sample", onlyB(withSample(vitalSample("TTFB", "b-ttfb", 5, { navigation_type: "back-forward-cache" }))),
      ["document B: sample 4 (TTFB): navigation type back-forward-cache is not a document load"]],
    ["a second id for one metric", onlyA(withSample(vitalSample("CLS", "a-cls-2", 0.02))), ["document A: CLS was sent under 2 ids"]],
    ["the form factor recomputed after the resize", onlyB((document) => ({ ...document,
      samples: [...document.samples.slice(0, 2), vitalSample("CLS", "b-cls", 0.18, { form_factor: "desktop" })] })),
      ["document B: sample 3 (CLS): form factor desktop, expected the load's mobile"]],
    ["the raw path", onlyA(withSample(vitalSample("INP", "a-inp", 48, { path: "/lessons/nisq-reality-overview" }))),
      ["document A: sample 5 (INP): route /lessons/[slug] and path /lessons/nisq-reality-overview, expected /lessons/[slug] for both"]],
    ["an unknown build", onlyA(withSample(vitalSample("INP", "a-inp", 48, { build_sha: "unknown" }))),
      [`document A: sample 5 (INP): build unknown is not the audited ${COMMIT}`]],
    ["a refused sample", onlyA(withSample(vitalSample("INP", "a-inp", 48, {}, 422))), ["document A: sample 5 (INP): the API answered 422"]],
    ["an unanswered sample", onlyA(withSample(vitalSample("INP", "a-inp", 48, {}, null))), ["document A: sample 5 (INP): the API answered null"]],
    ["a user-agent field", onlyA(withSample(vitalSample("INP", "a-inp", 48, { user_agent: "x" }))),
      ["document A: sample 5 (INP): its fields are not the strict set"]],
    ["CLS not re-sent", onlyB((document) => ({ ...document, samples: document.samples.slice(0, 2) })),
      ["document B: CLS was sent 1 time(s); the shift before the last hide must be sent again"]],
    ["CLS not larger", onlyB((document) => ({ ...document, samples: [...document.samples.slice(0, 2), vitalSample("CLS", "b-cls", 0)] })),
      ["document B: the CLS sent last is not larger than the first"]],
    ["no resize across 768 px", onlyB((document) => ({ ...document, steps: document.steps.filter((step) => step.step !== "resize") })),
      ["document B: no resize across 768 px within the document"]],
    ["a resize that reloaded the page", onlyB((document) => ({ ...document,
      steps: document.steps.map((step) => (step.step === "resize" ? { ...step, sameDocument: false } : step)) })),
      ["document B: no resize across 768 px within the document"]],
    ["a hard navigation", onlyA((document) => ({ ...document, steps: [{ step: "soft navigation", soft: false }, ...document.steps.slice(1)] })),
      ["document A: the two in-app navigations did not both stay in the document"]],
    ["no sample", onlyA((document) => ({ ...document, samples: [] })), ["document A: no sample was sent"]],
    ["not rendered", onlyB((document) => ({ ...document, rendered: { ok: false, problems: ["status 500, expected 200"] } })),
      ["document B: the page did not render as expected (status 500, expected 200)"]],
  ];
  for (const [label, change, failures] of cases) {
    assert.deepEqual(judgeVitals(change).failures, failures, label);
  }
  assert.deepEqual(judgeVitalsCheck(vitalsDocuments().slice(0, 1), { commit: COMMIT, route: VITALS_ROUTE, formFactor: "mobile" }).failures,
    ["document B: missing"]);
});

test("the vitals runner opens both documents at phone width, simulates hide and show, and records what it does not cover", () => {
  const source = scriptSource("run-vitals-check.mjs");
  assert.match(source, /^const VITALS_ROUTE = "\/lessons\/\[slug\]";$/m);
  assert.match(source, /await page\.setViewport\(\{ \.\.\.VIEWPORTS\.phone \}\);/);
  // The resize changes the size only (a changed isMobile or hasTouch would reload the page and end the document).
  assert.match(source, /await opened\.page\.setViewport\(\{ \.\.\.VIEWPORTS\.phone, width: VIEWPORTS\.desktop\.width, height: VIEWPORTS\.desktop\.height \}\);/);
  assert.ok(VIEWPORTS.phone.width < 768 && VIEWPORTS.desktop.width >= 768);
  assert.match(source, /judgeVitalsCheck\(documents, \{ commit: options\.commit, route: VITALS_ROUTE, formFactor: "mobile" \}\)/);
  assert.match(source, /writeReport\(options\.out, "vitals-check\.json", record\)/);
  assert.match(source, /hide and show are a simulated visibilitychange/);
  assert.match(source, /a scripted check is never AC-11-1 evidence/);
  // Samples reach the CI API; the check intercepts nothing.
  assert.doesNotMatch(source, /setRequestInterception|request\.respond|request\.abort/);
});

// --- Plan C7: the layout check of the lesson video's status slot -------------------------------------------------------

type LayoutCell = {
  width: number; rootFont: string; state: string; rendered: { ok: boolean; problems: string[] }; stateReached: boolean;
  slotHeight: number | null; rootFontPx: number; shifts: { value: number; sources: { node: string | null; videoOrSlot: boolean }[] }[];
};

function layoutCells(change: (cell: LayoutCell) => LayoutCell = (cell) => cell): LayoutCell[] {
  return expectedLayoutCells().map((expected: { width: number; rootFont: string; state: string }) =>
    change({
      ...expected,
      rendered: { ok: true, problems: [] },
      stateReached: true,
      slotHeight: expected.rootFont === "200%" ? 260 : 130,
      rootFontPx: expected.rootFont === "200%" ? 32 : 16,
      shifts: [{ value: 0.001, sources: [{ node: "footer.site-footer", videoOrSlot: false }] }],
    }),
  );
}

test("the layout check needs every video state at four widths and two root fonts, one slot height each, and no shift of the video", () => {
  assert.deepEqual([...LAYOUT_WIDTHS], [320, 360, 390, 1280]);
  assert.deepEqual([...LAYOUT_ROOT_FONTS], ["100%", "200%"]);
  assert.deepEqual([...VIDEO_STATES], ["preparing", "ready", "error"]);
  assert.equal(expectedLayoutCells().length, 24);
  assert.ok(SLOT_HEIGHT_TOLERANCE > 0 && SLOT_HEIGHT_TOLERANCE < 0.1);
  // A shift elsewhere on the page is recorded, not judged here (the lab CLS is Lighthouse's).
  assert.deepEqual(judgeLayoutCheck(layoutCells()), { ok: true, failures: [] });
  const cases: [string, LayoutCell[], RegExp][] = [
    ["a missing cell", layoutCells().slice(1), /^320 px, root font 100%, preparing: missing$/],
    ["no slot", layoutCells((cell) => (cell.state === "error" && cell.width === 360 ? { ...cell, slotHeight: null } : cell)), /360 px, root font 100%, error: no video status slot/],
    ["a page that did not render", layoutCells((cell) => (cell.width === 390 && cell.rootFont === "100%" && cell.state === "ready" ? { ...cell, rendered: { ok: false, problems: ["status 500"] } } : cell)), /390 px, root font 100%, ready: the page did not render \(status 500\)/],
    ["a state never reached", layoutCells((cell) => (cell.width === 1280 && cell.state === "error" && cell.rootFont === "100%" ? { ...cell, stateReached: false } : cell)), /1280 px, root font 100%, error: the video never reached the state/],
    ["a root font not applied", layoutCells((cell) => (cell.rootFont === "200%" && cell.width === 320 && cell.state === "ready" ? { ...cell, rootFontPx: 16 } : cell)), /320 px, root font 200%, ready: the root font is 16 px, not 32 px/],
    ["a taller ready slot", layoutCells((cell) => (cell.width === 360 && cell.rootFont === "200%" && cell.state === "ready" ? { ...cell, slotHeight: 259.9 } : cell)), /^360 px, root font 200%: the slot's height differs between states \(260, 259\.9, 260 px\)$/],
    ["a shift that moves the video", layoutCells((cell) => (cell.width === 1280 && cell.rootFont === "100%" && cell.state === "ready" ? { ...cell, shifts: [{ value: 0.04, sources: [{ node: "video.lesson-video", videoOrSlot: true }] }] } : cell)), /1280 px, root font 100%, ready: a layout shift of 0\.04 moved the video or its status slot/],
  ];
  for (const [name, cells, message] of cases) {
    const verdict = judgeLayoutCheck(cells);
    assert.equal(verdict.ok, false, name);
    assert.ok(verdict.failures.some((failure: string) => message.test(failure)), `${name}: ${verdict.failures.join(" | ")}`);
  }
  // A difference inside the rounding tolerance is one height.
  const rounded = layoutCells((cell) => (cell.state === "error" ? { ...cell, slotHeight: (cell.slotHeight ?? 0) + SLOT_HEIGHT_TOLERANCE / 2 } : cell));
  assert.equal(judgeLayoutCheck(rounded).ok, true);
});

test("the layout runner forces the video's states, opens each width on its preset at each root font, and records what it does not cover", () => {
  assert.equal(JSON.parse(readFileSync(resolve(FRONTEND, "package.json"), "utf8")).scripts["test:layout"], "node ./scripts/run-layout-check.mjs");
  const source = scriptSource("run-layout-check.mjs");
  assert.match(source, /^const LAYOUT_ROUTE = "\/lessons\/\[slug\]";$/m);
  assert.match(source, /for \(const expected of expectedLayoutCells\(\)\) \{/);
  assert.match(source, /viewport: expected\.width < PHONE_BELOW \? "phone" : "desktop",\n\s+width: expected\.width,\n\s+rootFontSize: expected\.rootFont === "100%" \? undefined : expected\.rootFont,\n\s+handlers: \[videoHandler\(expected\.state, released\)\],/);
  assert.match(source, /^const PHONE_BELOW = 768;$/m);
  assert.match(source, /\.waitForSelector\(`\.video-status-slot\.\$\{expected\.state\}`, \{ timeout: 20000 \}\)/);
  // A shift is reported only inside the viewport: the slot, still preparing, is scrolled to the middle of the view
  // first, and only then is the held answer released, so the change of state happens in view.
  const order = [
    '.waitForSelector(".video-status-slot.preparing", { timeout: 20000 })',
    '.then((slot) => slot.evaluate((element) => element.scrollIntoView({ block: "center" })))',
    "await pause(QUIET_MS);\n    release();",
    "const stateReached = inView && await opened.page",
    ".waitForSelector(`.video-status-slot.${expected.state}`",
    "...(await measure(opened.page))",
  ];
  const at = order.map((part) => source.indexOf(part));
  assert.ok(at.every((index) => index > 0), order.filter((_, index) => at[index] < 0).join(" | "));
  assert.deepEqual([...at].sort((a, b) => a - b), at, "scroll into view, then release, then wait for the state, then measure");
  assert.equal(source.split("release();").length - 1, 1, "the answer is released once, after the scroll");
  assert.match(source, /return \{ \.\.\.expected, rendered, inView, stateReached, \.\.\.\(await measure\(opened\.page\)\) \};/);
  // Every shift since the navigation began, each source marked when it is the video, the slot or inside the slot.
  assert.match(source, /observer\.observe\(\{ type: "layout-shift", buffered: true \}\);/);
  assert.match(source, /videoOrSlot: node\.matches\("video\.lesson-video"\) \|\| Boolean\(node\.closest\("\.video-status-slot"\)\),/);
  assert.match(source, /slotHeight: slot \? slot\.getBoundingClientRect\(\)\.height : null,/);
  assert.match(source, /const summary = judgeLayoutCheck\(cells\);/);
  assert.match(source, /writeReport\(options\.out, "layout-check\.json", record\)/);
  assert.match(source, /a real video: the three states are forced by interception/);
  assert.match(source, /a scripted check is never AC-11-1 evidence/);
  // The axe states wait for the same slot.
  const browser = scriptSource("audit-browser.mjs");
  for (const state of VIDEO_STATES) {
    assert.ok(browser.includes(`await page.waitForSelector(".video-status-slot.${state}", { timeout: 20000 });`), state);
  }
  // openCell takes a width on top of the preset, and sets a root font on <html> through the CSSOM (the CSP is untouched).
  assert.match(browser, /await page\.setViewport\(\{ \.\.\.VIEWPORTS\[viewport\], \.\.\.\(width \? \{ width \} : \{\}\) \}\);/);
  assert.match(browser, /document\.documentElement\.style\.fontSize = size;/);
  assert.doesNotMatch(browser, /createElement\("style"\)|<style|insertAdjacentHTML/);
  // With a release promise, every answer that ends "preparing" (the 206 probe, the 503) waits for it; without one, the
  // axe states answer at once as before. The interception listener answers a deferred action when it settles.
  assert.match(browser, /export function videoHandler\(mode, release = null\) \{/);
  assert.match(browser, /const answer = \(respond\) => \(release \? \{ deferred: release\.then\(\(\) => respond\) \} : \{ respond \}\);/);
  const handler = browser.slice(browser.indexOf("export function videoHandler"), browser.indexOf("export function handlersForState"));
  assert.equal(handler.split("return answer(").length - 1, 2, "the 503 and the 206 both go through answer()");
  assert.doesNotMatch(handler, /return \{ respond/);
  assert.match(browser, /\} else if \(action\.deferred\) \{\n\s+void action\.deferred\.then\(\(respond\) => request\.respond\(respond\)\)\.catch\(\(\) => undefined\);/);
  assert.match(browser, /return \[videoHandler\(state\.video\)\];/);
});

test("each Lighthouse navigation starts from a file of the audited site, not from about:blank (LAB-01)", () => {
  // LAB-01: Lighthouse changes the browser process before the trace starts, not while it runs.
  assert.equal(labStartPage("http://localhost:3000/builder?from=x#top"), "http://localhost:3000/robots.txt");
  assert.equal(labStartPage("http://127.0.0.1:3000"), "http://127.0.0.1:3000/robots.txt");
  const audit = scriptSource("run-lighthouse-audit.mjs");
  const flow = scriptSource("run-lighthouse-flow.mjs");
  // The calibration, the audited runs and the flow: every place that starts Lighthouse, and there is no other.
  assert.match(audit, /onlyAudits: \["network-requests"\], blankPage: labStartPage\(url\) \}\)/);
  assert.match(audit, /output: "json",\n {4}blankPage: labStartPage\(targetUrl\),\n {2}\};/);
  assert.match(flow, /flags: \{ logLevel: "error", blankPage: labStartPage\(url\) \},/);
  assert.equal(audit.match(/await lighthouse\(/g)?.length, 2);
  assert.equal(flow.match(/startFlow\(/g)?.length, 1);
  // The file exists on the site, and the site's opener policy covers it as well.
  assert.match(readFileSync(join(FRONTEND, "src/app/robots.ts"), "utf-8"), /export default function robots\(\)/);
  assert.match(readFileSync(join(FRONTEND, "next.config.ts"), "utf-8"), /key: "Cross-Origin-Opener-Policy", value: "same-origin"/);
});
