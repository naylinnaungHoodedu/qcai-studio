"use client";

import { startTransition } from "react";
import { useReportWebVitals } from "next/web-vitals";

import { postPublicWebVital } from "@/lib/api";
import { buildVitalPayload, captureVitalContext, type ReportedMetric, type VitalContext, type VitalView } from "@/lib/web-vitals";

type BrowserNavigator = Navigator & {
  connection?: {
    effectiveType?: string;
  };
};

// Phase 11 slice 11-C (plan C4; PD-109): the build id is inlined by `next build` from the builder stage's
// NEXT_PUBLIC_BUILD_SHA. The route template and form factor are captured once per document, here at module load in the
// browser (the form factor at the first report when the width is still 0), and reused for every report.
const BUILD_SHA = process.env.NEXT_PUBLIC_BUILD_SHA;

function currentView(): VitalView {
  return { pathname: window.location.pathname || "/", innerWidth: window.innerWidth };
}

let documentContext: VitalContext | null = typeof window === "undefined" ? null : captureVitalContext(null, currentView(), BUILD_SHA);

// One stable callback for the whole document: Next registers the collectors in an effect keyed on the callback, so an
// inline callback re-registered them on every navigation (finding F2).
function reportWebVital(metric: ReportedMetric): void {
  documentContext = captureVitalContext(documentContext, currentView(), BUILD_SHA);
  const connectionType = (navigator as BrowserNavigator).connection?.effectiveType ?? null;
  const payload = buildVitalPayload(metric, documentContext, connectionType);
  if (payload === null) {
    return;
  }
  startTransition(() => {
    void postPublicWebVital(payload);
  });
}

export function WebVitalsReporter() {
  useReportWebVitals(reportWebVital);
  return null;
}
