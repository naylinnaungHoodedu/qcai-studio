export const SUPPORT_REQUEST_TYPES = [
  { value: "product", label: "Product support" },
  { value: "privacy", label: "Privacy request" },
  { value: "partnership", label: "Partnership or pilot" },
  { value: "security", label: "Security disclosure" },
] as const;

export const SUPPORT_RESPONSE_TARGETS = [
  {
    title: "Product and privacy",
    target: "First response within 2 business days",
    detail: "Covers learner help, account issues, privacy questions, and correction/deletion follow-up.",
  },
  {
    title: "Partnership and pilots",
    target: "First response within 5 business days",
    detail: "Used for evaluative reviews, institutional pilots, and manually scoped commercial conversations.",
  },
  {
    title: "Security disclosures",
    target: "Acknowledgement within 5 business days",
    detail: "Initial acknowledgement arrives through the public disclosure channel before any deeper remediation timeline is confirmed.",
  },
] as const;

export const STATUS_CHANNELS = [
  {
    title: "Public support intake",
    status: "Live",
    detail: "The support page now includes a structured intake form that records requests and returns a public ticket reference.",
  },
  {
    title: "Operational status surface",
    status: "Live",
    detail: "The status page summarizes live API health, response expectations, recent releases, and current hardening decisions.",
  },
  {
    title: "Browser telemetry",
    status: "Live",
    detail:
      "Core Web Vitals go from the browser to a first-party endpoint, each sample with the page's route template, the build and phone or desktop width. Below, one deployed build is judged against the field budget; the all-samples summary is shown as mixed and is not judged.",
  },
  {
    title: "Seeded demo transparency",
    status: "Live",
    detail:
      "First-visit project, builder, and arena activity may include labeled seeded demo records derived from fictional audit personas rather than undisclosed live-user traffic.",
  },
] as const;

export const ACCESSIBILITY_VALIDATION_LOG = [
  {
    flow: "Builder workbench",
    status: "Validated",
    detail:
      "Keyboard traversal, slot activation, removal, focus visibility, and live-status messaging were rechecked on the public builder flow.",
  },
  {
    flow: "Account lifecycle",
    status: "Validated",
    detail:
      "Create, login, logout, and delete-account forms were rechecked for labels, visible focus, and clear submission messaging.",
  },
  {
    flow: "Lesson playback and study controls",
    status: "Validated",
    detail:
      "Lesson navigation, flashcard/quiz links, media framing, and public study actions were reviewed for structural semantics and keyboard reachability.",
  },
  {
    flow: "Automated accessibility tooling",
    status: "Live",
    detail:
      "A browser-based Lighthouse accessibility audit now runs against the public route set through npm test:a11y.",
  },
] as const;

export const ACCESSIBILITY_FIX_LOG = [
  {
    title: "Builder step targets remain keyboard reachable",
    detail:
      "Circuit slots keep focus, announce their placement status, and support Enter, Space, Delete, and Backspace interactions.",
  },
  {
    title: "Support intake uses labeled controls and status messaging",
    detail:
      "Each support field is labeled, validation text is explicit, and submission results are announced in a live region.",
  },
  {
    title: "Public ops pages keep a predictable document structure",
    detail:
      "Status and accessibility pages follow the site-wide skip-link, heading, landmark, and panel patterns.",
  },
] as const;

export const ACCESSIBILITY_TRACKED_FOLLOWUPS = [
  "A full NVDA/VoiceOver assistive-technology lab pass remains an explicit operational follow-up because it requires dedicated screen-reader environments outside the deployment pipeline.",
  "Simulation-heavy interactions should continue to be rechecked when new drag, chart, or canvas behaviors are added.",
] as const;

// Phase 11 slice 11-C (plan C6; F17): what the /status page says CI runs. tests/web-vitals-budget.integration.test.ts
// holds each entry to a step of the frontend-browser job in .github/workflows/ci.yml, PERFORMANCE_THRESHOLDS to
// scripts/run-lighthouse-audit.mjs, and LAB_METRIC_BUDGETS, LAB_RUNS and LAB_PRESETS to scripts/audit-lib.mjs.
export const BROWSER_CHECKS_IN_CI = {
  job: "frontend-browser",
  // Plan C10: each check is a gate.
  reportOnly: false,
  checks: [
    {
      script: "test:lighthouse",
      mode: "metrics",
      detail: "Lighthouse on the lab pages below: the lab metrics and the accessibility score.",
    },
    { script: "test:flow", mode: null, detail: "A Lighthouse user flow on the lesson page: interaction to next paint per control." },
    {
      script: "test:vitals",
      mode: null,
      detail: "The web-vitals check: each sample reaches the API with the build id, the route template and the load's form factor.",
    },
    {
      script: "test:layout",
      mode: null,
      detail: "The layout check on the lesson page: the video's status keeps one height in all three states, and no layout shift moves the video.",
    },
    { script: "test:axe", mode: null, detail: "axe-core on every served route in both themes and at phone and desktop width, and the named states." },
    { script: "test:keyboard", mode: null, detail: "A scripted keyboard walk. It is not a person's keyboard record." },
  ],
} as const;

export const LAB_RUNS = 3;
export const LAB_PRESETS = ["mobile", "desktop"] as const;
export const LAB_METRIC_BUDGETS = [
  { metric: "CLS", below: 0.1, unit: "", provisional: false },
  { metric: "LCP", below: 2500, unit: "ms", provisional: true },
  { metric: "TBT", below: 200, unit: "ms", provisional: true },
] as const;

// The Lighthouse thresholds per lab page. CI's metrics mode judges the accessibility score; the performance score is
// recorded, not judged; performance, best practices and SEO are judged only by the full mode, run by hand.
export const PERFORMANCE_THRESHOLDS = [
  { page: "/", performance: 0.8, accessibility: 0.95, bestPractices: 0.9, seo: 0.9 },
  { page: "/modules", performance: 0.8, accessibility: 0.95, bestPractices: 0.9, seo: 0.9 },
  { page: "/lessons/nisq-reality-overview", performance: 0.75, accessibility: 0.95, bestPractices: 0.9, seo: null },
  { page: "/builder", performance: 0.7, accessibility: 0.95, bestPractices: 0.9, seo: null },
  { page: "/account", performance: 0.8, accessibility: 0.95, bestPractices: 0.9, seo: null },
  { page: "/support", performance: 0.8, accessibility: 0.95, bestPractices: 0.9, seo: 0.9 },
  { page: "/status", performance: null, accessibility: 0.95, bestPractices: null, seo: null },
] as const;

export const SECURITY_HARDENING_DECISIONS = [
  {
    title: "CSP style-attribute hardening is still in progress",
    detail:
      "The live CSP no longer allows broad inline styles, but style-src-attr remains temporarily enabled because builder and simulation surfaces still rely on inline positioning, sizing, and accent variables.",
  },
  {
    title: "COEP is intentionally deferred",
    detail:
      "Cross-Origin-Embedder-Policy is not enabled yet because the public deployment still needs a broader compatibility review across protected media delivery, future embeds, and any cross-origin learning integrations.",
  },
] as const;
