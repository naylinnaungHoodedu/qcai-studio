// Phase 11 slice 11-C (design E10, plan C1): the one route list of the browser audits. The axe runner, the Lighthouse
// runner, the user flow and the keyboard walk all read it, so the audited set cannot drift between them.
//
// ROUTE_TEMPLATES equals apps/api/app/services/web_vitals_routes.py (the server's list, one entry per page of the app
// router; a test compares the two). Each route has one representative path and what a rendered page must show
// ("expect"): the HTTP status, the exact text of its h1, and the API failures it may meet while signed out, empty by
// default. A 429 or a 5xx is never allowed (audit-lib.mjs refuses such a list). Every page is audited signed out.
//
// /review is the one route that is not served in a production build (the reviewer console renders only outside
// production, lib/v3-review.ts). It is requested and must be the not-found page; it is never an audited cell. Measured
// at 739bf96 on the standalone server: a not-found page answers HTTP 200 with Next's not-found fallback, because the
// root layout streams first, so "the not-found page" is read from the rendered page, not from the status.

export const ROUTE_TEMPLATES = Object.freeze([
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
]);

export const THEMES = Object.freeze(["dark", "light"]);

// The phone viewport is 390 x 844 (plan C2); the desktop one is a common laptop size.
export const VIEWPORTS = Object.freeze({
  desktop: Object.freeze({ width: 1366, height: 900, deviceScaleFactor: 1, isMobile: false, hasTouch: false }),
  phone: Object.freeze({ width: 390, height: 844, deviceScaleFactor: 3, isMobile: true, hasTouch: true }),
});

// The theme script in app/layout.tsx applies this localStorage key before the first paint, so an audit writes it before
// navigation (plan F20) instead of toggling the theme afterwards.
export const THEME_STORAGE_KEY = "qcai-theme";

// The page a not-found route renders (app/not-found.tsx), and the one an error boundary renders (app/error.tsx).
export const NOT_FOUND_H1 = "This route does not exist in QC+AI Studio.";
export const ERROR_BOUNDARY_H1 = "The page could not be loaded";

const LESSON = "nisq-reality-overview";
const LESSON_TITLE = "Hybrid Quantum-Classical Design in the NISQ Era";
const MODULE = "nisq-hybrid-workflows";

// The slugs that come from the API's seeded course. The runners fetch each before any audit; a missing one stops the run,
// so a page can never be audited in its "unavailable" state by accident.
export const API_SLUGS = Object.freeze([
  Object.freeze({ kind: "lesson", slug: LESSON, apiPath: `/content/lessons/${LESSON}` }),
  Object.freeze({ kind: "module", slug: MODULE, apiPath: `/content/modules/${MODULE}` }),
]);

function route(template, path, h1, options = {}) {
  return Object.freeze({
    template,
    path,
    served: true,
    lab: Boolean(options.lab),
    expect: Object.freeze({ status: 200, h1, apiFailures: Object.freeze(options.apiFailures ?? []) }),
  });
}

export const ROUTES = Object.freeze([
  route("/", "/", "Learn QC+AI through the realities of superconducting hardware and hybrid system design.", { lab: true }),
  route("/about", "/about", "A public QC+AI learning platform built for technical trust, not just surface polish."),
  route("/accessibility", "/accessibility", "Accessibility validation is tracked publicly instead of hidden behind release notes."),
  route("/account", "/account", "How account safety is handled", { lab: true }),
  route("/arena", "/arena", "AI & Quantum Challenge Arena"),
  route("/attribution", "/attribution", "Human-directed, AI-assisted product authorship"),
  route("/audit-fixtures", "/audit-fixtures", "Fictional audit users and realistic QA commands are available on the public domain."),
  route("/builder", "/builder", "Microlearning Drag-and-Drop Builder", { lab: true }),
  route("/dashboard", "/dashboard", "Your learning dashboard"),
  route("/flashcards/[lessonSlug]", `/flashcards/${LESSON}`, LESSON_TITLE),
  route("/lessons/[slug]", `/lessons/${LESSON}`, LESSON_TITLE, { lab: true }),
  route("/modules", "/modules", "Study the QC+AI path before you commit to the full platform.", { lab: true }),
  route("/modules/[slug]", `/modules/${MODULE}`, "QC+AI Overview and the NISQ Reality"),
  route("/privacy", "/privacy", "Privacy policy"),
  route("/projects", "/projects", "Hands-on projects and peer-reviewed assignments"),
  route("/quiz/[lessonSlug]", `/quiz/${LESSON}`, LESSON_TITLE),
  Object.freeze({
    template: "/review",
    path: "/review",
    served: false,
    lab: false,
    reason: "not served in a production build",
    expect: Object.freeze({ notFound: true, apiFailures: Object.freeze([]) }),
  }),
  route("/search", "/search", "Search the local QC+AI materials"),
  route("/simulations", "/simulations", "Thirty-four QC+AI simulations, split across curriculum studios and subject labs."),
  route("/simulations/[slug]", "/simulations/the-nisq-fidelity-cliff", "The NISQ Fidelity Cliff"),
  route("/simulations/subjects/[subjectSlug]", "/simulations/subjects/quantum-mechanics-and-information", "Quantum Mechanics & Information"),
  route(
    "/simulations/subjects/[subjectSlug]/[simulationSlug]",
    "/simulations/subjects/quantum-mechanics-and-information/bloch-sphere-visualizer",
    "Bloch Sphere Visualizer",
  ),
  route("/status", "/status", "Public service health, support operations, and browser governance are visible.", { lab: true }),
  route("/support", "/support", "Operator identity, support contact, and public-offering status are explicit.", { lab: true }),
  route("/syllabus", "/syllabus", "Quantum Computing and AI: Hardware-Constrained Hybrid Learning"),
  route("/terms", "/terms", "Terms of use"),
  route("/whats-new", "/whats-new", "Recent releases, current status, and the next visible growth steps."),
]);

// The interaction states audited beside the plain page (plan C1). Each names its route, the one viewport it runs on
// (the phone nav exists only there) and whether it is a lesson video state, which the runner forces by intercepting the
// browser's range probe and media request (held, 206, 503), never by the LFS pointer.
export const STATES = Object.freeze([
  Object.freeze({ name: "chat open, empty", route: "/lessons/[slug]", viewport: "desktop" }),
  Object.freeze({ name: "chat open, one answer", route: "/lessons/[slug]", viewport: "desktop" }),
  // Plan C8: on a phone the open panel is modal; the walk also checks that the page behind it is inert and comes back.
  Object.freeze({ name: "chat open on phone", route: "/lessons/[slug]", viewport: "phone" }),
  Object.freeze({ name: "builder node selected", route: "/builder", viewport: "desktop" }),
  Object.freeze({ name: "quiz answered", route: "/quiz/[lessonSlug]", viewport: "desktop" }),
  Object.freeze({ name: "support form with errors", route: "/support", viewport: "desktop" }),
  Object.freeze({ name: "nav open on phone", route: "/", viewport: "phone" }),
  Object.freeze({ name: "lesson video preparing", route: "/lessons/[slug]", viewport: "desktop", video: "preparing" }),
  Object.freeze({ name: "lesson video ready", route: "/lessons/[slug]", viewport: "desktop", video: "ready" }),
  Object.freeze({ name: "lesson video error", route: "/lessons/[slug]", viewport: "desktop", video: "error" }),
]);

// What no audit covers, printed in every record (plan C1, C11; DI-192).
export const NOT_AUDITED = Object.freeze([
  "/review: not served in a production build",
  "signed-in views: every page is audited signed out (DI-192)",
  "the documentary panel: the CI API serves no documentary, which needs the media store (plan F23, DI-192)",
  "chapter seek: strict transcripts serve no chapters (plan F23, DI-192)",
  "API content: the records cover the frontend build, not the course content the API serves",
]);

export function servedRoutes() {
  return ROUTES.filter((entry) => entry.served);
}

export function unservedRoutes() {
  return ROUTES.filter((entry) => !entry.served);
}

export function routeFor(template) {
  const entry = ROUTES.find((candidate) => candidate.template === template);
  if (!entry) {
    throw new Error(`No route entry for ${template}.`);
  }
  return entry;
}

// The seven Lighthouse lab pages: the six of the old audit and /status.
export const LAB_PAGES = Object.freeze(ROUTES.filter((entry) => entry.lab).map((entry) => entry.path));

// Every cell the axe audit must produce: each served route in both themes on both viewports, and each state in both
// themes on its own viewport. A cell that is missing, or whose page did not render, fails the audit.
export function expectedAxeCells() {
  const cells = [];
  for (const entry of servedRoutes()) {
    for (const theme of THEMES) {
      for (const viewport of Object.keys(VIEWPORTS)) {
        cells.push({ route: entry.template, theme, viewport, state: "page" });
      }
    }
  }
  for (const state of STATES) {
    for (const theme of THEMES) {
      cells.push({ route: state.route, theme, viewport: state.viewport, state: state.name });
    }
  }
  return cells;
}

// The scripted keyboard walk (plan C2, C3): every served route on both viewports and each state on its own viewport, in
// one theme. The chat states also check that focus returns to the launcher after Escape and after the close button.
export const WALK_THEME = "dark";
export const FOCUS_RETURN_STATES = Object.freeze(["chat open, empty"]);
// The modal states (plan C8): while the panel is open, Tab stays inside it and the page behind it is inert; after each
// of Escape, the close button, a client-side navigation and a resize to a desktop width, no element is left inert.
export const MODAL_STATES = Object.freeze(["chat open on phone"]);

export function expectedWalkCells() {
  const cells = [];
  for (const entry of servedRoutes()) {
    for (const viewport of Object.keys(VIEWPORTS)) {
      cells.push({ route: entry.template, viewport, state: "page" });
    }
  }
  for (const state of STATES) {
    cells.push({ route: state.route, viewport: state.viewport, state: state.name });
  }
  return cells;
}

// The user flow runs on the lesson page: the tutor launcher, the theme and nav toggles and (when served) the chapter
// outline are all on it.
export const FLOW_ROUTE = "/lessons/[slug]";
