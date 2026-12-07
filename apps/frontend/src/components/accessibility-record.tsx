// Phase 11 slice 11-C (plan C11; PD-111; E10, F17): the newest committed CI record on the accessibility page. Every
// number, date and commit comes from the record; the build's id and the time come from the page, per request. The view
// says what the automated checks cover and what is not done; it never says the site conforms.
import {
  ACCESSIBILITY_NOT_DONE,
  RECORD_MAX_AGE_DAYS,
  describeRecordBuild,
  openCriticalGroups,
  recordAgeDays,
  recordIsOld,
  seriousGroups,
  type AccessibilityAuditRecord,
  type AccessibilityManualRecord,
  type AuditImpact,
} from "@/lib/accessibility-record";

const IMPACTS: AuditImpact[] = ["critical", "serious", "moderate", "minor"];

type AccessibilityRecordViewProps = {
  record: AccessibilityAuditRecord | null;
  manual: AccessibilityManualRecord[];
  buildSha: string | undefined;
  now: Date;
};

function score(value: number | null): string {
  return value === null ? "no value" : value.toFixed(2);
}

function milliseconds(value: number | null): string {
  return value === null ? "no value" : `${value} ms`;
}

// Plan C12 (design E10; DI-185): the human keyboard records. A person fills in docs/accessibility/manual/TEMPLATE.md;
// until one does for the build in use, the page says there is none for this version.
function ManualRecords({ manual, buildSha }: { manual: AccessibilityManualRecord[]; buildSha: string | undefined }) {
  const current = manual.some((entry) => entry.commit === buildSha?.trim());
  return (
    <section className="panel legal-copy">
      <h2>Human keyboard record</h2>
      {current ? null : <p>No human keyboard record for this version.</p>}
      {manual.length ? (
        <ul className="compact-list">
          {manual.map((entry) => (
            <li key={entry.file}>
              Human keyboard record of {entry.date} for commit {entry.commit} ({entry.tester_role}; {entry.device};{" "}
              {entry.browser}): {Object.values(entry.failing).reduce((total, count) => total + count, 0)} of {entry.checks}{" "}
              checks fail, {entry.failing.critical} of them critical.
            </li>
          ))}
        </ul>
      ) : null}
      <p>
        A record is a person&apos;s pass through a fixed checklist (keyboard, zoom, reduced motion, NVDA, VoiceOver and
        TalkBack), committed beside the template it is copied from. The template is never counted as a record.
      </p>
    </section>
  );
}

function NotDone({ items }: { items: readonly string[] }) {
  return (
    <section className="panel legal-copy">
      <h2>What is not done</h2>
      <ul className="compact-list">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </section>
  );
}

export function AccessibilityRecordView({ record, manual, buildSha, now }: AccessibilityRecordViewProps) {
  if (!record) {
    return (
      <>
        <section className="panel legal-copy">
          <h2>Newest CI record</h2>
          <p>
            No CI record is committed for this version. The frontend-browser job in CI writes one for each commit and
            keeps it as a run artifact for 90 days; none of them has been committed here yet.
          </p>
        </section>
        <ManualRecords manual={manual} buildSha={buildSha} />
        <NotDone items={ACCESSIBILITY_NOT_DONE} />
      </>
    );
  }
  const build = describeRecordBuild(record.commit, buildSha);
  const age = recordAgeDays(record.date, now);
  const old = recordIsOld(record.date, now);
  const walks = record.keyboard.walks;
  return (
    <>
      <section className="panel legal-copy">
        <p className="eyebrow">Newest CI record</p>
        <h2>
          Automated browser checks of {record.date} ({age === 1 ? "1 day" : `${age} days`} ago)
        </h2>
        {old ? (
          <p>
            <strong>
              Older than {RECORD_MAX_AGE_DAYS} days: the CI run&apos;s artifact is gone, so this record can no longer be
              checked against it.
            </strong>
          </p>
        ) : null}
        <p>{build.text}</p>
        <ul className="compact-list">
          <li>Audited commit: {record.commit}</li>
          <li>
            CI run {record.run.id}, attempt {record.run.attempt}: the frontend-browser job, whose result was{" "}
            {record.run.job_result}
          </li>
          <li>
            Record file: docs/accessibility/audits/{record.file}, sha256 {record.sha256}
          </li>
          <li>
            Browser: {record.chrome} (the runner&apos;s own, not pinned); axe-core {record.axe_version}; Lighthouse{" "}
            {record.lighthouse_version}
          </li>
          <li>
            Themes: {record.themes.join(" and ")}. Viewports:{" "}
            {Object.entries(record.viewports)
              .map(([name, size]) => `${name} ${size}`)
              .join(", ")}
            .
          </li>
          <li>
            {record.routes.length} routes: {record.routes.join(", ")}
          </li>
          <li>
            {record.states.length} states: {record.states.map((state) => `${state.name} (${state.route}, ${state.viewport})`).join("; ")}
          </li>
        </ul>
        <p>
          The committed file&apos;s sha256 equals the value recorded beside it, which catches an accidental edit only:
          both files could be rewritten together. The record is authentic only as far as it matches the CI run&apos;s
          artifact, which a reviewer compares with the job log before merge and which is kept for 90 days.
        </p>
      </section>

      <section className="panel legal-copy">
        <h2>axe-core rules ({record.tags.join(", ")})</h2>
        <p>
          {record.axe.cells.audited} of {record.axe.cells.expected} route, state, theme and viewport cells audited.
        </p>
        <ul className="compact-list">
          {IMPACTS.map((impact) => (
            <li key={impact}>
              {impact}: {record.axe.violations[impact]} violations, {record.axe.incomplete[impact]} items axe could not
              decide
            </li>
          ))}
        </ul>
        <h3>Open critical items</h3>
        <p>
          A disposition lets the job go on; it does not resolve the item. {record.axe.dispositions.live} dispositions were
          live in this run.
        </p>
        <ul className="compact-list">
          {openCriticalGroups(record).map((group) => (
            <li key={`${group.rule} ${group.reason}`}>
              {group.rule}: {group.reason}, on {group.pairs} route and state pairs ({group.cells} cells)
            </li>
          ))}
        </ul>
        <h3>Serious violations</h3>
        {seriousGroups(record).length ? (
          <ul className="compact-list">
            {seriousGroups(record).map((group) => (
              <li key={group.rule}>
                {group.rule}: {group.cells.join("; ")}
              </li>
            ))}
          </ul>
        ) : (
          <p>None in this run.</p>
        )}
        <h3>Text contrast</h3>
        <p>
          {record.axe.contrast.nodes} text nodes axe could not decide: {record.axe.contrast.computed} computed from the
          page&apos;s own colours, {record.axe.contrast.named} covered by a named pair, {record.axe.contrast.failed} below
          the ratio they need.
          {record.axe.contrast.lowest
            ? ` The lowest computed ratio was ${record.axe.contrast.lowest.ratio}:1 against ${record.axe.contrast.lowest.need}:1.`
            : ""}
        </p>
      </section>

      <section className="panel legal-copy">
        <h2>Lighthouse lab runs</h2>
        <p>
          The median of {record.lighthouse.runs} runs per page on the {record.lighthouse.presets.join(" and ")} presets.
          Lab numbers come from a shared CI runner; they are not field data.
          {record.lighthouse.calibration
            ? ` The mobile preset's CPU slowdown was ${record.lighthouse.calibration.cpu_slowdown_multiplier}x, calibrated to the runner's benchmark index ${record.lighthouse.calibration.benchmark_index} (${record.lighthouse.calibration.reference_multiplier}x at an index of ${record.lighthouse.calibration.reference_index}).`
            : ""}
        </p>
        <ul className="compact-list">
          {record.lighthouse.pages.map((page) => (
            <li key={`${page.page} ${page.preset}`}>
              {page.page} ({page.preset}): accessibility score {score(page.accessibility)}, CLS{" "}
              {page.cls === null ? "no value" : page.cls}, LCP {milliseconds(page.lcp_ms)}, TBT {milliseconds(page.tbt_ms)}
              {page.confirmation
                ? `; measured again: CLS ${page.confirmation.cls === null ? "no value" : page.confirmation.cls}, LCP ${milliseconds(page.confirmation.lcp_ms)}, TBT ${milliseconds(page.confirmation.tbt_ms)}`
                : ""}
            </li>
          ))}
        </ul>
        <p>
          The user flow on {record.flow.route}:{" "}
          {record.flow.steps
            .map((step) => `${step.name} (${step.preset}) ${step.skipped ? `not run: ${step.skipped}` : `INP ${milliseconds(step.inp_ms)}`}${
              typeof step.confirmation_inp_ms === "number" ? `, measured again ${milliseconds(step.confirmation_inp_ms)}` : ""}`)
            .join("; ")}
          .
        </p>
      </section>

      <section className="panel legal-copy">
        <h2>Scripted keyboard walk</h2>
        <p>
          {walks.length} walks pressing Tab through every served route on desktop and phone and through each state, in
          the {record.keyboard.theme} theme: {walks.filter((walk) => walk.viewport === "desktop").length} on desktop,{" "}
          {walks.filter((walk) => walk.viewport === "phone").length} on phone, {record.keyboard.failures} failures. A
          script pressing keys is not a person&apos;s keyboard test.
        </p>
      </section>

      <ManualRecords manual={manual} buildSha={buildSha} />

      <NotDone items={[...record.not_audited, ...ACCESSIBILITY_NOT_DONE]} />
    </>
  );
}
