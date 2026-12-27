import type { Metadata } from "next";

import { LearningDashboardView } from "@/components/learning-dashboard";
import { PageErrorState } from "@/components/page-state";
import { fetchCourseOverview } from "@/lib/api";
import { buildPageMetadata } from "@/lib/metadata";
import { newPageRead } from "@/lib/page-read";

export const dynamic = "force-dynamic";
export const metadata: Metadata = buildPageMetadata({
  title: "Learning Dashboard",
  description:
    "Private learner analytics workspace with progress, pacing, skill gaps, and study feedback for QC+AI study.",
  path: "/dashboard",
  index: false,
});

// Only the course comes with the page. The open page reads what belongs to the learner (LearningDashboardView).
export default async function DashboardPage() {
  const course = await fetchCourseOverview().catch(() => null);

  if (!course) {
    return (
      <PageErrorState
        title="The dashboard could not be loaded"
        detail="The course overview could not be read, so the analytics workspace is in a safe fallback state."
      />
    );
  }

  return <LearningDashboardView course={course} pageRead={newPageRead()} />;
}
