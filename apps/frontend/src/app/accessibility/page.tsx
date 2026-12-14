import type { Metadata } from "next";
import Link from "next/link";

import { AccessibilityRecordView } from "@/components/accessibility-record";
import { Breadcrumbs } from "@/components/breadcrumbs";
import { StructuredData } from "@/components/structured-data";
import { ACCESSIBILITY_AUDIT_RECORD, ACCESSIBILITY_MANUAL_RECORDS } from "@/lib/accessibility-audits";
import { buildBreadcrumbStructuredData, buildPageMetadata } from "@/lib/metadata";
import { ACCESSIBILITY_FIX_LOG, ACCESSIBILITY_TRACKED_FOLLOWUPS } from "@/lib/operations-governance";

// Phase 11 slice 11-C (plan C11; PD-111): the build this page was built from, inlined by `next build`. The page compares
// it with the record's audited commit on each request (the root layout reads headers, so the page is dynamic).
const BUILD_SHA = process.env.NEXT_PUBLIC_BUILD_SHA;

export const metadata: Metadata = buildPageMetadata({
  title: "Accessibility Records",
  description:
    "The newest dated record of the automated browser checks CI runs on QC+AI Studio, and the accessibility work that is not done.",
  path: "/accessibility",
});

export default function AccessibilityPage() {
  const structuredData = buildBreadcrumbStructuredData([
    { name: "Home", path: "/" },
    { name: "Accessibility", path: "/accessibility" },
  ]);

  return (
    <div className="page-stack">
      <StructuredData data={structuredData} id="accessibility-breadcrumb-jsonld" />
      <section className="section-block">
        <Breadcrumbs
          items={[
            { label: "Home", href: "/" },
            { label: "Accessibility" },
          ]}
        />
        <p className="eyebrow">Accessibility</p>
        <h1>Accessibility validation is tracked publicly instead of hidden behind release notes.</h1>
        <p className="hero-text">
          CI runs automated browser checks on each commit: axe-core rules, Lighthouse, a scripted keyboard walk and a
          layout check. Below is the newest committed record of them, with its date and the commit it audited, and the
          work that is not done. Automated checks find some problems; they cannot show that a page meets WCAG.
        </p>
      </section>

      <AccessibilityRecordView
        record={ACCESSIBILITY_AUDIT_RECORD}
        manual={ACCESSIBILITY_MANUAL_RECORDS}
        buildSha={BUILD_SHA}
        now={new Date()}
      />

      <section className="panel legal-copy">
        <h2>Earlier fixes</h2>
        <p>These notes describe earlier changes. They are history, not a check of the build you are using.</p>
        <div className="stack">
          {ACCESSIBILITY_FIX_LOG.map((item) => (
            <article className="metric-card" key={item.title}>
              <span className="eyebrow">Earlier fix</span>
              <strong className="about-metric-value">{item.title}</strong>
              <p>{item.detail}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="panel legal-copy">
        <h2>Tracked follow-up work</h2>
        <ul className="compact-list">
          {ACCESSIBILITY_TRACKED_FOLLOWUPS.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
        <p>
          If you encounter an accessibility problem on a public route, use the <Link href="/support">support page</Link>{" "}
          so the issue lands in the first-party review queue instead of disappearing into generic feedback.
        </p>
      </section>
    </div>
  );
}
