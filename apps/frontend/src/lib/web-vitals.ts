// Phase 11 slice 11-C (plan C4; design E6a; PD-109, PD-113): the strict web-vitals sample the browser sends.
//
// A sample names the page by its route template (`/lessons/[slug]`), never the address the learner visited, and carries
// the build it was measured on and whether the screen was phone or desktop width; no User-Agent is read. The route and
// the form factor are captured once per document and reused for every report of every metric of it, so a later
// re-report of a metric (CLS growing after a resize) keeps the cell it started in. Values are sent exactly as the
// library gives them, never rounded. Only document loads are sampled: a soft navigation or a back-forward-cache
// restore sends nothing.
//
// ROUTE_TEMPLATES and the matching rule are the server's (apps/api/app/services/web_vitals_routes.py); VITAL_BOUNDS and
// the build pattern are the API schema's (apps/api/app/schemas.py). tests/web-vitals.integration.test.ts holds them equal.

export const ROUTE_TEMPLATES = [
  "/",
  "/about",
  "/accessibility",
  "/account",
  "/arena",
  "/attribution",
  "/audit-fixtures",
  "/builder",
  "/dashboard",
  "/flashcards/[lessonSlug]",
  "/lessons/[slug]",
  "/modules",
  "/modules/[slug]",
  "/privacy",
  "/projects",
  "/quiz/[lessonSlug]",
  "/review",
  "/search",
  "/simulations",
  "/simulations/[slug]",
  "/simulations/subjects/[subjectSlug]",
  "/simulations/subjects/[subjectSlug]/[simulationSlug]",
  "/status",
  "/support",
  "/syllabus",
  "/terms",
  "/whats-new",
] as const;

export type RouteTemplate = (typeof ROUTE_TEMPLATES)[number];
export type FormFactor = "desktop" | "mobile";

export const VITAL_BOUNDS = { CLS: 10, FCP: 120000, INP: 120000, LCP: 120000, TTFB: 120000 } as const;
export type VitalName = keyof typeof VITAL_BOUNDS;

export const BUILD_SHA_PATTERN = /^(ci-)?[0-9a-f]{40}$/;
export const MOBILE_BELOW_WIDTH = 768;
// Navigation types that are not a document load (PD-113): the field p75 covers document loads only.
export const DROPPED_NAVIGATION_TYPES = ["soft-navigation", "back-forward-cache"] as const;

const RATINGS = ["good", "needs-improvement", "poor"];
const SEGMENT = /^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$/;
const DYNAMIC = /^\[[A-Za-z][A-Za-z0-9]*\]$/;

function segments(path: string): string[] {
  return path.split("/").filter(Boolean);
}

/**
 * The route template a path belongs to, or null when it matches none. The query and fragment are dropped, a trailing
 * slash is ignored, a dynamic segment takes a slug-like value of at most 128 characters, and where two templates match
 * the one with more fixed segments wins (the server's rule).
 */
export function routeTemplate(path: string): RouteTemplate | null {
  const raw = path.split("?", 1)[0].split("#", 1)[0];
  if (!raw.startsWith("/")) {
    return null;
  }
  const parts = segments(raw);
  let best: RouteTemplate | null = null;
  let bestFixed = -1;
  for (const template of ROUTE_TEMPLATES) {
    const templateParts = segments(template);
    if (templateParts.length !== parts.length) {
      continue;
    }
    const matches = templateParts.every((part, index) => (DYNAMIC.test(part) ? SEGMENT.test(parts[index]) : part === parts[index]));
    if (!matches) {
      continue;
    }
    const fixed = templateParts.filter((part) => !DYNAMIC.test(part)).length;
    if (fixed > bestFixed) {
      best = template;
      bestFixed = fixed;
    }
  }
  return best;
}

/** Mobile below 768 px of viewport width, desktop from there; null while the width is not known (0, for example). */
export function formFactor(width: number): FormFactor | null {
  if (!Number.isFinite(width) || width <= 0) {
    return null;
  }
  return width < MOBILE_BELOW_WIDTH ? "mobile" : "desktop";
}

export type VitalContext = {
  build: string | undefined;
  route: RouteTemplate | null;
  formFactor: FormFactor | null;
};

export type VitalView = { pathname: string; innerWidth: number };

/**
 * The document's context, captured once: the route at the first capture (module load in the browser), the form factor
 * at the first capture that knows the width. A context that already holds both is returned unchanged, so every later
 * report of the document reuses it whatever the current path or width (PD-109).
 */
export function captureVitalContext(previous: VitalContext | null, view: VitalView, build: string | undefined): VitalContext {
  if (previous && previous.formFactor !== null) {
    return previous;
  }
  return {
    build: previous ? previous.build : build,
    route: previous ? previous.route : routeTemplate(view.pathname),
    formFactor: formFactor(view.innerWidth),
  };
}

export type ReportedMetric = {
  id: string;
  name: string;
  value: number;
  delta?: number;
  rating?: string;
  navigationType?: string;
};

export type StrictVitalPayload = {
  metric_id: string;
  metric_name: VitalName;
  path: RouteTemplate;
  route: RouteTemplate;
  build_sha: string;
  form_factor: FormFactor;
  value: number;
  delta: number | null;
  rating: string;
  navigation_type: string | null;
  connection_type: string | null;
};

function isVitalName(name: string): name is VitalName {
  return Object.prototype.hasOwnProperty.call(VITAL_BOUNDS, name);
}

/**
 * The strict sample for one report, or null when nothing may be sent: a build that is not a commit (`unknown`, empty),
 * an unknown metric, no route template, no form factor, a soft navigation or back-forward-cache restore, a value or
 * delta that is not finite, a negative or out-of-bound value, or an unknown rating. A negative delta (a metric that
 * shrank) is sent as null, which the API accepts; the value is still sent. `path` equals the template, so an API image
 * from before the strict contract stores the template too.
 */
export function buildVitalPayload(metric: ReportedMetric, context: VitalContext, connectionType: string | null = null): StrictVitalPayload | null {
  const { build, route, formFactor: form } = context;
  if (typeof build !== "string" || !BUILD_SHA_PATTERN.test(build) || route === null || form === null) {
    return null;
  }
  if (!isVitalName(metric.name)) {
    return null;
  }
  const navigationType = typeof metric.navigationType === "string" ? metric.navigationType : null;
  if (navigationType !== null && (DROPPED_NAVIGATION_TYPES as readonly string[]).includes(navigationType)) {
    return null;
  }
  const bound = VITAL_BOUNDS[metric.name];
  const { value, delta } = metric;
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > bound) {
    return null;
  }
  if (delta !== undefined && (typeof delta !== "number" || !Number.isFinite(delta) || delta > bound)) {
    return null;
  }
  if (typeof metric.rating !== "string" || !RATINGS.includes(metric.rating)) {
    return null;
  }
  if (typeof metric.id !== "string" || metric.id.length === 0 || metric.id.length > 255) {
    return null;
  }
  return {
    metric_id: metric.id,
    metric_name: metric.name,
    path: route,
    route,
    build_sha: build,
    form_factor: form,
    value,
    delta: delta === undefined || delta < 0 ? null : delta,
    rating: metric.rating,
    navigation_type: navigationType !== null && navigationType.length <= 64 ? navigationType : null,
    connection_type: connectionType !== null && connectionType.length <= 64 ? connectionType : null,
  };
}
