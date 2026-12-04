import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  checkRendered,
  inDigestScope,
  judgeMetrics,
  median,
  recordEntry,
  requireLocalBase,
  routeListProblems,
  sourceDigest,
  summarizeAxe,
} from "../scripts/audit-lib.mjs";
import {
  expectedAxeCells,
  LAB_PAGES,
  ROUTE_TEMPLATES,
  ROUTES,
  servedRoutes,
  STATES,
  THEMES,
  unservedRoutes,
} from "../scripts/a11y-routes.mjs";

// Phase 11 slice 11-C (plan C1): the declared audit packages, the one route list and the pure audit library.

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
    rule: "video-caption", route: "/lessons/[slug]", state, reason: "open: DI-184",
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

test("median of three, and two runs is refused", () => {
  assert.equal(median([0.12, 0.02, 0.05]), 0.05);
  assert.equal(median([2400, 2600, 2500]), 2500);
  assert.throws(() => median([0.02, 0.05]), /exactly 3 runs/);
  assert.throws(() => median([0.02, 0.05, 0.01, 0.03]), /exactly 3 runs/);
  assert.throws(() => median([0.02, Number.NaN, 0.01]), /finite/);
  const within = judgeMetrics([{ cls: 0.01, lcp: 1800, tbt: 50 }, { cls: 0.2, lcp: 2600, tbt: 400 }, { cls: 0.02, lcp: 1900, tbt: 60 }]);
  assert.equal(within.ok, true, within.failures.join("\n"));
  assert.deepEqual(within.metrics.cls, { median: 0.02, below: 0.1, provisional: false, within: true });
  assert.equal(within.metrics.lcp.provisional, true);
  // A median equal to the bound is not below it, and a run without a value fails the metric.
  const atBound = judgeMetrics([{ cls: 0.1, lcp: 1, tbt: 1 }, { cls: 0.1, lcp: 1, tbt: 1 }, { cls: 0.1, lcp: 1, tbt: 1 }]);
  assert.deepEqual(atBound.failures, ["cls: median 0.1 is not below 0.1"]);
  const missing = judgeMetrics([{ cls: 0.01, lcp: 1, tbt: 1 }, { cls: 0.01, lcp: 1 }, { cls: 0.01, lcp: 1, tbt: 1 }]);
  assert.deepEqual(missing.failures, ["tbt: 3 runs with a value are needed; got 2"]);
  assert.equal(judgeMetrics([{ cls: 0.01, lcp: 1, tbt: 1 }, { cls: 0.01, lcp: 1, tbt: 1 }]).ok, false);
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
