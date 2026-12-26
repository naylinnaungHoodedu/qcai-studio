import type { Metadata } from "next";
import Link from "next/link";

import { Breadcrumbs } from "@/components/breadcrumbs";
import { StructuredData } from "@/components/structured-data";
import { fetchPublicWebVitalsSummary, fetchServiceHealth } from "@/lib/api";
import { settleWithin } from "@/lib/lesson-reads";
import { buildBreadcrumbStructuredData, buildPageMetadata } from "@/lib/metadata";
import { PAGE_HOLD_MS, shownRead } from "@/lib/page-answer";
import {
  BROWSER_CHECKS_IN_CI,
  LAB_METRIC_BUDGETS,
  LAB_PRESETS,
  LAB_RUNS,
  PERFORMANCE_THRESHOLDS,
  SECURITY_HARDENING_DECISIONS,
  STATUS_CHANNELS,
  SUPPORT_RESPONSE_TARGETS,
} from "@/lib/operations-governance";
import { FEATURE_AVAILABILITY, RECENT_UPDATES } from "@/lib/public-status";
import { utcText } from "@/lib/utc-time";
import { budgetView, fetchPublicWebVitalsBudget, fieldBuild } from "@/lib/web-vitals-budget";

// Phase 11 slice 11-C (plan C6; PD-109): the build this page was built from, inlined by `next build`; the field budget
// is read for it only.
const BUILD_SHA = process.env.NEXT_PUBLIC_BUILD_SHA;
// This read does not go through lib/api.ts, so it gets the same limit here as the reads there (SERVER_READ_LIMIT_MS).
const BUDGET_READ_LIMIT_MS = 15000;

export const metadata: Metadata = buildPageMetadata({
  title: "Public Status and Operations",
  description:
    "Review current QC+AI Studio service health, support operations, browser monitoring, and security-hardening decisions.",
  path: "/status",
});

export default async function StatusPage() {
  const structuredData = buildBreadcrumbStructuredData([
    { name: "Home", path: "/" },
    { name: "Status", path: "/status" },
  ]);

  const build = fieldBuild(BUILD_SHA);
  const [healthResult, vitalsResult, budgetResult] = await Promise.allSettled([
    shownRead(fetchServiceHealth(), PAGE_HOLD_MS),
    shownRead(fetchPublicWebVitalsSummary(), PAGE_HOLD_MS),
    settleWithin(
      shownRead(build === null ? Promise.resolve(null) : fetchPublicWebVitalsBudget(build), PAGE_HOLD_MS),
      BUDGET_READ_LIMIT_MS,
    ),
  ]);

  const health = healthResult.status === "fulfilled" ? healthResult.value : null;
  const vitals = vitalsResult.status === "fulfilled" ? vitalsResult.value : null;
  const budget = budgetView(BUILD_SHA, budgetResult.status === "fulfilled" ? budgetResult.value : null);

  return (
    <div className="page-stack">
      <StructuredData data={structuredData} id="status-breadcrumb-jsonld" />
      <section className="hero">
        <div className="hero-copy">
          <Breadcrumbs
            items={[
              { label: "Home", href: "/" },
              { label: "Status" },
            ]}
          />
          <p className="eyebrow">Operations</p>
          <h1>Public service health, support operations, and browser governance are visible.</h1>
          <p className="hero-text">
            This page is the public operational surface for QC+AI Studio. It shows live health signals, response
            targets, performance-monitoring coverage, and the remaining CSP/COEP decisions that still require
            follow-through.
          </p>
          <div className="button-row">
            <Link className="primary-button" href="/support">
              Open support
            </Link>
            <Link className="secondary-button" href="/audit-fixtures">
              Review audit fixtures
            </Link>
            <Link className="secondary-button" href="/accessibility">
              Review accessibility
            </Link>
          </div>
        </div>

        <div className="analytics-metric-grid">
          <article className="metric-card">
            <span className="eyebrow">API health</span>
            <strong className="about-metric-value">{health?.status ?? "Unavailable"}</strong>
            <p>{health ? `${health.app} responded successfully during the current status render.` : "Health check could not be confirmed during this render."}</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Vitals samples, all builds</span>
            <strong className="about-metric-value">{vitals?.total_samples ?? "Unavailable"}</strong>
            <p>
              {vitals === null
                ? "The browser samples could not be read during this render."
                : vitals.last_sample_at
                  ? `Latest browser sample of any build recorded at ${utcText(vitals.last_sample_at)}.`
                  : "No browser samples are recorded."}
            </p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Support targets</span>
            <strong className="about-metric-value">2-5 days</strong>
            <p>Product/privacy requests target 2 business days; partnership and security follow-up target 5.</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Hardening note</span>
            <strong className="about-metric-value">COEP deferred</strong>
            <p>The remaining browser-isolation decision is documented publicly rather than left implicit.</p>
          </article>
        </div>
      </section>

      <section className="two-column-grid">
        {STATUS_CHANNELS.map((item) => (
          <article className="panel legal-copy" key={item.title}>
            <p className="eyebrow">{item.status}</p>
            <h2>{item.title}</h2>
            <p>{item.detail}</p>
          </article>
        ))}
      </section>

      <section className="panel legal-copy">
        <h2>Support response targets</h2>
        <div className="two-column-grid">
          {SUPPORT_RESPONSE_TARGETS.map((item) => (
            <article className="metric-card" key={item.title}>
              <span className="eyebrow">{item.title}</span>
              <strong className="about-metric-value">{item.target}</strong>
              <p>{item.detail}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="panel legal-copy">
        <h2>Browser performance governance</h2>
        <p>
          {`The ${BROWSER_CHECKS_IN_CI.job} job in CI builds the frontend as the image ships it and runs these browser ` +
            "checks on it at every push and pull request, at http://localhost:3000 against a local API on a temporary " +
            "database. "}
          {BROWSER_CHECKS_IN_CI.reportOnly
            ? "For now they report only: a finding is recorded in the job's reports and does not fail the job. The job is not a required check."
            : "A finding fails the job. The job is not a required check."}
        </p>
        <ul>
          {BROWSER_CHECKS_IN_CI.checks.map((check) => (
            <li key={check.script}>
              <code>{`npm run ${check.script}${check.mode ? ` -- --mode=${check.mode}` : ""}`}</code> {check.detail}
            </li>
          ))}
        </ul>
        <p>
          {`Each lab page runs ${LAB_RUNS} times on each of the ${LAB_PRESETS.join(" and ")} presets and is judged on the ` +
            `median: ${LAB_METRIC_BUDGETS.map((item) => `${item.metric} below ${item.below}${item.unit ? ` ${item.unit}` : ""}${item.provisional ? " (provisional)" : ""}`).join(", ")}, ` +
            "and the accessibility score against the table. A lab result supports the field budget below and never replaces it."}
        </p>
        <div className="panel-table-wrap" role="region" aria-label="Lighthouse thresholds per lab page" tabIndex={0}>
          <table className="governance-table">
            <thead>
              <tr>
                <th scope="col">Lab page</th>
                <th scope="col">Accessibility (judged in CI)</th>
                <th scope="col">Performance</th>
                <th scope="col">Best practices</th>
                <th scope="col">SEO</th>
              </tr>
            </thead>
            <tbody>
              {PERFORMANCE_THRESHOLDS.map((item) => (
                <tr key={item.page}>
                  <th scope="row">{item.page}</th>
                  <td>{item.accessibility}</td>
                  <td>{typeof item.performance === "number" ? item.performance : "Not set"}</td>
                  <td>{typeof item.bestPractices === "number" ? item.bestPractices : "Not set"}</td>
                  <td>{typeof item.seo === "number" ? item.seo : "Not set"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p>
          CI records the performance score without judging it. The performance, best-practices and SEO thresholds are
          judged only by Lighthouse&apos;s full mode, run by hand with <code>npm run test:lighthouse</code>.
        </p>

        <h2>{budget.heading}</h2>
        <p>{budget.summary}</p>
        <ul>
          {budget.rules.map((rule) => (
            <li key={rule}>{rule}</li>
          ))}
        </ul>
        {budget.rows.length ? (
          <div className="panel-table-wrap" role="region" aria-label="Field budget per metric and form factor" tabIndex={0}>
            <table className="governance-table">
              <thead>
                <tr>
                  <th scope="col">Metric</th>
                  <th scope="col">Form factor</th>
                  <th scope="col">Samples</th>
                  <th scope="col">p75</th>
                  <th scope="col">Budget (p75)</th>
                  <th scope="col">Provisional</th>
                  <th scope="col">Window complete</th>
                  <th scope="col">Verdict</th>
                </tr>
              </thead>
              <tbody>
                {budget.rows.map((row) => (
                  <tr key={row.key}>
                    <th scope="row">{row.metric}</th>
                    <td>{row.formFactor}</td>
                    <td>{row.samples}</td>
                    <td>{row.p75}</td>
                    <td>{row.budget}</td>
                    <td>{row.provisional}</td>
                    <td>{row.windowComplete}</td>
                    <td>{row.verdict}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}

        {vitals?.metrics?.length ? (
          <>
            <h2>All samples: a mixed summary, not judged</h2>
            <p>
              This summary mixes every build, CI builds, older samples without a build, and phone and desktop, and
              rounds its p75. It is not judged against the budget.
            </p>
            <div className="panel-table-wrap" role="region" aria-label="All samples, a mixed summary" tabIndex={0}>
              <table className="governance-table">
                <thead>
                  <tr>
                    <th scope="col">Metric</th>
                    <th scope="col">Samples</th>
                    <th scope="col">Average</th>
                    <th scope="col">P75</th>
                    <th scope="col">Good rate</th>
                  </tr>
                </thead>
                <tbody>
                  {vitals.metrics.map((metric) => (
                    <tr key={metric.metric_name}>
                      <th scope="row">{metric.metric_name}</th>
                      <td>{metric.sample_count}</td>
                      <td>{metric.average_value}</td>
                      <td>{metric.p75_value}</td>
                      <td>{metric.good_rate_percent}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : null}
      </section>

      <section className="panel legal-copy">
        <h2>Current hardening decisions</h2>
        <div className="two-column-grid">
          {SECURITY_HARDENING_DECISIONS.map((item) => (
            <article className="metric-card" key={item.title}>
              <span className="eyebrow">Security</span>
              <strong className="about-metric-value">{item.title}</strong>
              <p>{item.detail}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="panel legal-copy">
        <h2>Current public availability</h2>
        <div className="two-column-grid">
          {FEATURE_AVAILABILITY.map((item) => (
            <article className="metric-card" key={item.title}>
              <span className="eyebrow">{item.status}</span>
              <strong className="about-metric-value">{item.title}</strong>
              <p>{item.detail}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="panel legal-copy">
        <h2>Recent updates</h2>
        <div className="stack">
          {RECENT_UPDATES.map((item) => (
            <article className="metric-card" key={`${item.date}-${item.title}`}>
              <span className="eyebrow">{item.date}</span>
              <strong className="about-metric-value">{item.title}</strong>
              <p>{item.detail}</p>
            </article>
          ))}
        </div>
      </section>
    </div>
  );
}
