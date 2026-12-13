// Phase 11 slice 11-C (plan C11; PD-111; E10, F17): the shape of the committed CI record (apps/frontend/scripts/
// audit-record.mjs writes it; src/lib/accessibility-audits.ts is generated from the newest one) and what the
// accessibility page says about it. The page compares the record's audited commit with the build's id on each request:
// "this build" only when they are equal, which in practice happens only in a later rebuild of that commit. Its age is
// computed per request too, and a record older than 90 days is labelled so. No source digest decides any of this.

export type AuditImpact = "critical" | "serious" | "moderate" | "minor";
export type AuditImpactCounts = Record<AuditImpact, number>;

export type AccessibilityAuditRecord = {
  file: string;
  sha256: string;
  schema: string;
  date: string;
  commit: string;
  checkout: string;
  run: { id: string; attempt: number; job_result: string };
  env: string;
  source_digest: string;
  source_digest_note: string;
  chrome: string;
  axe_version: string;
  lighthouse_version: string;
  themes: string[];
  viewports: Record<string, string>;
  tags: string[];
  routes: string[];
  states: { name: string; route: string; viewport: string }[];
  not_audited: string[];
  reports: { file: string; tool: string; sha256: string; ok: boolean; failures: number }[];
  ok: boolean;
  axe: {
    cells: { expected: number; audited: number };
    violations: AuditImpactCounts;
    incomplete: AuditImpactCounts;
    serious: { cell: string; rule: string; nodes: number }[];
    // L81-3: the nodes' selectors and count; a record from before L81-3 has neither.
    open_critical: { rule: string; route: string; state: string; reason: string; cells: number; nodes?: number; selectors?: string[] }[];
    dispositions: { live: number; problems: number; unused: number };
    contrast: { nodes: number; computed: number; named: number; failed: number; lowest: { ratio: number; need: number } | null };
  };
  lighthouse: {
    runs: number;
    presets: string[];
    bounds: Record<string, { below: number; provisional: boolean }>;
    pages: {
      page: string;
      preset: string;
      cls: number | null;
      lcp_ms: number | null;
      tbt_ms: number | null;
      performance: number | null;
      accessibility: number | null;
      // L81-1, L81-2: each run's host index, CPU multiplier and LCP detail; a record from before L81-1 has none.
      runs?: AccessibilityLabRun[];
      // Codex's assessment (PR #81): the runs at or over each bound and the LCP in the first paint; older records have none.
      runs_at_or_over?: { cls: number | null; lcp: number | null; tbt: number | null } | null;
      lcp_in_first_paint?: number | null;
    }[];
    replaced: number;
    // R81-02: each replaced run and the category scores it kept; older records have none.
    replaced_runs?: { page: string; preset: string; run: number | null; problem: string | null; scores: Record<string, number | null> | null }[];
    calibration?: AccessibilityLabCalibration | null;
  };
  flow: {
    route: string;
    inp_below_ms: number;
    steps: { name: string; preset: string; inp_ms: number | null; skipped: string | null }[];
    timespans_throttled?: boolean | null;
    benchmark_indexes?: { preset: string; run: number; benchmark_index: number | null }[];
  };
  keyboard: { theme: string; walks: { route: string; viewport: string; state: string; stops: number; ended: boolean }[]; failures: number };
  layout: { cells: number; failures: number };
  vitals: { documents: number; failures: number };
};

// Lead findings L81-1 and L81-2: one lab run's host index, applied CPU multiplier and LCP detail. The writer's pre-push
// review of PR #81: its attempt, and its CLS, LCP and TBT as measured (unrounded); older records have no attempt, CLS or
// TBT, and a rounded LCP.
export type AccessibilityLabRun = {
  run?: number | null;
  cls?: number | null;
  tbt_ms?: number | null;
  benchmark_index: number | null;
  cpu_slowdown_multiplier: number | null;
  lcp_ms: number | null;
  observed_lcp_ms: number | null;
  lcp_element: string | null;
  lcp_breakdown_ms: { ttfb: number | null; load_delay: number | null; load_duration: number | null; render_delay: number | null } | null;
  server_response_ms: number | null;
  fcp_ms?: number | null;
  observed_fcp_ms?: number | null;
  lantern_lcp_scripts?: number | null;
};

// Lead finding L81-1: the host's benchmark indexes from the calibration navigations and their median.
export type AccessibilityLabCalibration = {
  path: string | null;
  benchmark_indexes: number[];
  benchmark_index: number | null;
  reference?: number | null;
  cpu_slowdown_multiplier?: number | null;
  band?: number[] | null;
  host_cpu: string | null;
  host_cores: number | null;
};

// Plan C12 (design E10; DI-185): what the page shows of a committed human keyboard record (audit-lib.mjs's
// summarizeManualRecord): its fields and how many of its checks fail, by severity.
export type AccessibilityManualRecord = {
  file: string;
  date: string;
  commit: string;
  tester_role: string;
  device: string;
  browser: string;
  checks: number;
  failing: AuditImpactCounts;
};

export const RECORD_MAX_AGE_DAYS = 90;
const DAY_MS = 24 * 60 * 60 * 1000;
const COMMIT = /^[0-9a-f]{40}$/;

// Whole days from the record's UTC day to `now`.
export function recordAgeDays(date: string, now: Date): number {
  return Math.floor((now.getTime() - Date.parse(`${date}T00:00:00Z`)) / DAY_MS);
}

export function recordIsOld(date: string, now: Date): boolean {
  return recordAgeDays(date, now) > RECORD_MAX_AGE_DAYS;
}

// PD-111: "this build" only when the build's id is the audited commit itself. A ci- build id, "unknown", no id or any
// other commit gives the second form.
export function describeRecordBuild(commit: string, buildSha: string | undefined): { thisBuild: boolean; text: string } {
  const build = buildSha?.trim() ? buildSha.trim() : "unknown";
  if (COMMIT.test(build) && build === commit) {
    return { thisBuild: true, text: `Recorded for this build (commit ${commit}).` };
  }
  return { thisBuild: false, text: `Recorded for commit ${commit}; this build is ${build}.` };
}

// The open critical items, one line per rule and reason: how many route and state pairs and cells each covers.
export function openCriticalGroups(record: AccessibilityAuditRecord): { rule: string; reason: string; pairs: number; cells: number }[] {
  const groups = new Map<string, { rule: string; reason: string; pairs: number; cells: number }>();
  for (const item of record.axe.open_critical) {
    const key = `${item.rule}\u0000${item.reason}`;
    const group = groups.get(key) ?? { rule: item.rule, reason: item.reason, pairs: 0, cells: 0 };
    group.pairs += 1;
    group.cells += item.cells;
    groups.set(key, group);
  }
  return [...groups.values()];
}

// The serious axe violations, one line per rule: the cells it was found in.
export function seriousGroups(record: AccessibilityAuditRecord): { rule: string; cells: string[] }[] {
  const groups = new Map<string, string[]>();
  for (const item of record.axe.serious) {
    groups.set(item.rule, [...(groups.get(item.rule) ?? []), item.cell]);
  }
  return [...groups.entries()].map(([rule, cells]) => ({ rule, cells }));
}

// What no record covers (plan C11), beside the record's own not-audited list.
export const ACCESSIBILITY_NOT_DONE = [
  "Screen readers: no NVDA, VoiceOver or TalkBack pass is recorded (DI-185).",
  "A person's keyboard pass on each version: the walk above is a script; a human record exists only where one is listed (DI-185).",
  "Captions: the lesson videos have no caption files, so each one is an open critical item (DI-184).",
  "Staging and production: every record is of a CI build served on the runner, not of the deployed site.",
  "Firefox and Safari: only Chrome runs in CI (DI-191).",
  "Reflow at 200% and 400% zoom across the site: only the lesson video slot is measured, at 200% root font size.",
] as const;
