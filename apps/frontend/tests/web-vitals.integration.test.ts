// Phase 11 slice 11-C (plan C4, C10; design E6a; PD-109, PD-113): the strict web-vitals sample. The route list, the
// matching rule, the bounds and the build pattern equal the API's; the payload carries the template, never the raw path;
// values are sent unrounded; an unknown build, a soft navigation or a back-forward-cache restore sends nothing; the route
// and form factor are those of the document, captured once; a sample is sent without cookies.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { postPublicWebVital } from "../src/lib/api";
import { RETENTION_SCHEDULE } from "../src/lib/privacy-disclosures";
import {
  BUILD_SHA_PATTERN,
  buildVitalPayload,
  captureVitalContext,
  DROPPED_NAVIGATION_TYPES,
  formFactor,
  ROUTE_TEMPLATES,
  routeTemplate,
  VITAL_BOUNDS,
  type ReportedMetric,
  type VitalContext,
} from "../src/lib/web-vitals";

const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(TEST_DIR, "../../..");
const BUILD = "95336ed886c620d9a639ef0250daa99c1fcf1549";

function repoText(path: string): string {
  return readFileSync(resolve(REPO_ROOT, path), "utf8").replace(/\r\n/g, "\n");
}

function lessonContext(overrides: Partial<VitalContext> = {}): VitalContext {
  return { build: BUILD, route: "/lessons/[slug]", formFactor: "mobile", ...overrides };
}

function metric(overrides: Partial<ReportedMetric> = {}): ReportedMetric {
  return { id: "v5-1764806400000-1234567890123", name: "CLS", value: 0.05, delta: 0.05, rating: "good", navigationType: "navigate", ...overrides };
}

test("the route templates equal the server's list both ways, and the matching rule is the server's", () => {
  const server = repoText("apps/api/app/services/web_vitals_routes.py");
  const block = server.split("ROUTE_TEMPLATES: tuple[str, ...] = (", 2)[1].split("\n)", 1)[0];
  const listed = [...block.matchAll(/^\s+"([^"]+)",$/gm)].map((match) => match[1]);
  assert.equal(listed.length, 27);
  assert.deepEqual([...ROUTE_TEMPLATES], listed);
  // The cases the API's own test pins (test_route_templates_match_the_frontend_app_routes), and the rule's edges.
  const cases: [string, string | null][] = [
    ["/support", "/support"],
    ["/modules", "/modules"],
    ["/simulations/subjects/finance/portfolio", "/simulations/subjects/[subjectSlug]/[simulationSlug]"],
    ["/modules/hardware-first", "/modules/[slug]"],
    ["/", "/"],
    ["/lessons/x/y", null],
    ["lessons", null],
    ["/lessons/nisq-reality-overview?tab=notes#outline", "/lessons/[slug]"],
    ["/lessons/nisq-reality-overview/", "/lessons/[slug]"],
    ["/simulations/subjects/finance", "/simulations/subjects/[subjectSlug]"],
    ["/simulations/subjects", "/simulations/[slug]"],
    ["/lessons/-leading-dash", null],
    ["/lessons/%C3%A9t%C3%A9", null],
    [`/lessons/a${"b".repeat(127)}`, "/lessons/[slug]"],
    [`/lessons/a${"b".repeat(128)}`, null],
    ["/no-such-page", null],
  ];
  for (const [path, expected] of cases) {
    assert.equal(routeTemplate(path), expected, path);
  }
  assert.ok(ROUTE_TEMPLATES.every((template) => routeTemplate(template.replace(/\[[A-Za-z]+\]/g, "x1")) === template));
});

test("the bounds, names and build pattern equal the API schema's", () => {
  const schemas = repoText("apps/api/app/schemas.py");
  const bounds = schemas.match(/^VITAL_BOUNDS = \{([^}]+)\}$/m)?.[1] ?? "";
  assert.deepEqual(Object.fromEntries([...bounds.matchAll(/"([A-Z]+)": (\d+)/g)].map((match) => [match[1], Number(match[2])])), { ...VITAL_BOUNDS });
  assert.match(schemas, /^VITAL_FORM_FACTORS = \("desktop", "mobile"\)$/m);
  assert.equal(schemas.match(/^VITAL_BUILD_SHA = re\.compile\(r"(.+)"\)$/m)?.[1], BUILD_SHA_PATTERN.source);
  assert.deepEqual([...DROPPED_NAVIGATION_TYPES], ["soft-navigation", "back-forward-cache"]);
});

test("the payload carries exactly the strict fields, with the template as both route and path and no raw slug", () => {
  const context = captureVitalContext(null, { pathname: "/lessons/nisq-reality-overview", innerWidth: 390 }, BUILD);
  const payload = buildVitalPayload(metric({ name: "LCP", value: 1825.5, delta: 1825.5 }), context, "4g");
  assert.deepEqual(payload, {
    metric_id: "v5-1764806400000-1234567890123",
    metric_name: "LCP",
    path: "/lessons/[slug]",
    route: "/lessons/[slug]",
    build_sha: BUILD,
    form_factor: "mobile",
    value: 1825.5,
    delta: 1825.5,
    rating: "good",
    navigation_type: "navigate",
    connection_type: "4g",
  });
  assert.doesNotMatch(JSON.stringify(payload), /nisq-reality-overview/);
  assert.equal(buildVitalPayload(metric(), lessonContext({ build: `ci-${BUILD}` }))?.build_sha, `ci-${BUILD}`);
  assert.equal(buildVitalPayload(metric({ delta: undefined }), lessonContext())?.delta, null);
  assert.equal(buildVitalPayload(metric({ navigationType: undefined }), lessonContext())?.navigation_type, null);
});

test("an unknown build, metric, route, form factor or rating sends nothing", () => {
  for (const build of [undefined, "", "unknown", BUILD.slice(1), BUILD.toUpperCase(), `ci-${BUILD.slice(1)}`, `${BUILD}\n`, `dev-${BUILD}`]) {
    assert.equal(buildVitalPayload(metric(), lessonContext({ build })), null, String(build));
  }
  assert.equal(buildVitalPayload(metric({ name: "FID" }), lessonContext()), null);
  assert.equal(buildVitalPayload(metric({ name: "cls" }), lessonContext()), null);
  assert.equal(buildVitalPayload(metric(), lessonContext({ route: null })), null);
  assert.equal(buildVitalPayload(metric(), lessonContext({ formFactor: null })), null);
  assert.equal(buildVitalPayload(metric({ rating: undefined }), lessonContext()), null);
  assert.equal(buildVitalPayload(metric({ rating: "bad" }), lessonContext()), null);
  assert.equal(buildVitalPayload(metric({ id: "" }), lessonContext()), null);
});

test("values and deltas are sent unrounded; NaN, Infinity, a negative or out-of-bound value send nothing", () => {
  for (const value of [0.09996, 0.10004, 0.0951, 0.1049, 0.0949, 0]) {
    const payload = buildVitalPayload(metric({ value, delta: value }), lessonContext());
    assert.equal(payload?.value, value, String(value));
    assert.equal(payload?.delta, value, String(value));
  }
  assert.equal(buildVitalPayload(metric({ value: 0.10004, delta: 0.00008 }), lessonContext())?.delta, 0.00008);
  for (const value of [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, -0.01, 10.0001]) {
    assert.equal(buildVitalPayload(metric({ value }), lessonContext()), null, String(value));
  }
  for (const delta of [Number.NaN, Number.POSITIVE_INFINITY, 10.0001]) {
    assert.equal(buildVitalPayload(metric({ delta }), lessonContext()), null, String(delta));
  }
  assert.equal(buildVitalPayload(metric({ name: "LCP", value: 120000, delta: 120000 }), lessonContext())?.value, 120000);
  assert.equal(buildVitalPayload(metric({ name: "LCP", value: 120000.5 }), lessonContext()), null);
  // The API refuses a negative delta (schemas.py, ge=0): a metric that shrank keeps its value and sends no delta.
  const shrunk = buildVitalPayload(metric({ name: "INP", value: 180, delta: -24, rating: "good" }), lessonContext());
  assert.equal(shrunk?.value, 180);
  assert.equal(shrunk?.delta, null);
});

test("a soft-navigation or back-forward-cache metric sends nothing (no browser support needed)", () => {
  for (const navigationType of ["soft-navigation", "back-forward-cache"]) {
    for (const name of Object.keys(VITAL_BOUNDS)) {
      assert.equal(buildVitalPayload(metric({ name, navigationType }), lessonContext()), null, `${name} ${navigationType}`);
    }
  }
  for (const navigationType of ["navigate", "reload", "back-forward", "prerender", "restore"]) {
    assert.equal(buildVitalPayload(metric({ navigationType }), lessonContext())?.navigation_type, navigationType);
  }
});

test("the form factor is mobile below 768 px, and the route and form factor are the document's, captured once", () => {
  assert.equal(formFactor(767), "mobile");
  assert.equal(formFactor(767.5), "mobile");
  assert.equal(formFactor(768), "desktop");
  assert.equal(formFactor(1366), "desktop");
  assert.equal(formFactor(0), null);
  assert.equal(formFactor(Number.NaN), null);
  // A rotation (or resize across 768 px) and a client navigation between two reports of one id keep the first cell.
  const first = captureVitalContext(null, { pathname: "/lessons/nisq-reality-overview", innerWidth: 390 }, BUILD);
  const later = captureVitalContext(first, { pathname: "/modules", innerWidth: 1280 }, BUILD);
  assert.equal(later, first);
  const early = buildVitalPayload(metric({ value: 0.02, delta: 0.02 }), first);
  const grown = buildVitalPayload(metric({ value: 0.14, delta: 0.12 }), later);
  assert.deepEqual([grown?.metric_id, grown?.route, grown?.form_factor], [early?.metric_id, "/lessons/[slug]", "mobile"]);
  // A width of 0 at module load (prerendering) leaves the form factor to the first report that knows it; the route
  // stays the one of the document load.
  const unsized = captureVitalContext(null, { pathname: "/status", innerWidth: 0 }, BUILD);
  assert.deepEqual(unsized, { build: BUILD, route: "/status", formFactor: null });
  assert.equal(buildVitalPayload(metric(), unsized), null);
  const sized = captureVitalContext(unsized, { pathname: "/modules", innerWidth: 1280 }, `ci-${BUILD}`);
  assert.deepEqual(sized, { build: BUILD, route: "/status", formFactor: "desktop" });
  assert.equal(captureVitalContext(sized, { pathname: "/", innerWidth: 390 }, BUILD), sized);
});

test("the reporter registers one module-level callback, reads no pathname hook, rounds nothing and reads no User-Agent", () => {
  const source = repoText("apps/frontend/src/components/web-vitals-reporter.tsx");
  assert.match(source, /^function reportWebVital\(metric: ReportedMetric\): void \{$/m);
  assert.match(source, /^ {2}useReportWebVitals\(reportWebVital\);$/m);
  assert.equal((source.match(/useReportWebVitals\(/g) ?? []).length, 1);
  assert.match(source, /^let documentContext: VitalContext \| null = typeof window === "undefined" \? null : captureVitalContext\(null, currentView\(\), BUILD_SHA\);$/m);
  assert.match(source, /^ {2}documentContext = captureVitalContext\(documentContext, currentView\(\), BUILD_SHA\);$/m);
  assert.match(source, /^const BUILD_SHA = process\.env\.NEXT_PUBLIC_BUILD_SHA;$/m);
  assert.match(source, /buildVitalPayload\(metric, documentContext, connectionType\)/);
  for (const forbidden of [/usePathname/, /toFixed/, /userAgent/, /Math\.round/, /usePathname|useRouter|useSearchParams/]) {
    assert.doesNotMatch(source, forbidden);
  }
  const library = repoText("apps/frontend/src/lib/web-vitals.ts");
  for (const forbidden of [/userAgent/, /toFixed/, /Math\.round/, /toPrecision/]) {
    assert.doesNotMatch(library, forbidden);
  }
});

test("the privacy entry names each stored web-vitals field and neither a page path nor a user-agent", () => {
  const entry = RETENTION_SCHEDULE.find((item) => item.dataClass === "Public web-vitals telemetry");
  assert.ok(entry);
  const text = entry.personalData;
  for (const field of ["route template", "never the address you visited", "name", "value", "change", "rating", "site build",
    "phone or desktop width", "how the page was opened", "connection type", "random id"]) {
    assert.ok(text.includes(field), field);
  }
  assert.doesNotMatch(text, /user-agent|user agent|Page path/i);
  assert.equal(entry.retention, "30 days.");
});

// Plan C10 (CI run 47744577494): a link prefetch to a guest-bootstrap page (/account) sets the guest cookies while a
// sample is in flight. Sent with them, a sample whose CSRF header was read before they arrived is refused (403). The
// route is anonymous (the origin check only), so the sample carries no cookies at all.
test("a sample is sent without cookies, so a guest session set while it is in flight cannot have it refused", async () => {
  const browserGlobals = globalThis as unknown as { window?: unknown; document?: { cookie: string } };
  const originalWindow = browserGlobals.window;
  const originalDocument = browserGlobals.document;
  const originalFetch = global.fetch;
  browserGlobals.window = {};
  browserGlobals.document = { cookie: "qcai_guest_csrf=3b1f2f40-7132-4778-8df5-44c1c5cf6bb0" };
  const calls: { url: string; init: RequestInit | undefined }[] = [];
  global.fetch = async (input, init) => {
    calls.push({ url: String(input), init });
    return Response.json({ status: "accepted" });
  };
  try {
    await postPublicWebVital(buildVitalPayload(metric(), lessonContext(), null)!);
  } finally {
    global.fetch = originalFetch;
    if (originalWindow === undefined) {
      delete browserGlobals.window;
    } else {
      browserGlobals.window = originalWindow;
    }
    if (originalDocument === undefined) {
      delete browserGlobals.document;
    } else {
      browserGlobals.document = originalDocument;
    }
  }
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/backend/analytics/public-web-vitals");
  assert.equal(calls[0].init?.method, "POST");
  assert.equal(calls[0].init?.credentials, "omit");
  assert.equal(calls[0].init?.keepalive, true);
});
