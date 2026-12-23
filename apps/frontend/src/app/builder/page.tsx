import type { Metadata } from "next";
import { cache, Suspense } from "react";

import { BuilderMetricGrid, BuilderMetrics, BuilderStudio } from "@/components/builder-studio";
import { ListPlaceholder } from "@/components/page-state";
import { fetchBuilderFeed, fetchBuilderProfile, fetchBuilderScenarios } from "@/lib/api";
import { buildPageMetadata } from "@/lib/metadata";
import { newPageRead } from "@/lib/page-read";
import { BuilderFeedItem, BuilderProfile, BuilderScenario } from "@/lib/types";

export const dynamic = "force-dynamic";
export const metadata: Metadata = buildPageMetadata({
  title: "Microlearning Builder",
  description:
    "Private drag-and-drop QC+AI dependency builder for scenario sequencing, scoring, and shared learning maps.",
  path: "/builder",
  index: false,
});

// L81-2: the page component does not wait for the API, so a hard load paints the hero's heading, its LCP element, from
// the shell. The hero's cards and the studio stream in, each inside its own Suspense boundary, from one read of the
// builder's data per request; the cards keep their frame while they wait, and nothing of the page follows the studio.
const loadBuilderData = cache(async () => {
  const [scenariosResult, profileResult, feedResult] = await Promise.allSettled([
    fetchBuilderScenarios(),
    fetchBuilderProfile(),
    fetchBuilderFeed(),
  ]);
  // null, not an empty list: a failed read shows nothing about the scenarios or the feed, so the browser reads again.
  const initialScenarios: BuilderScenario[] | null =
    scenariosResult.status === "fulfilled" ? scenariosResult.value : null;
  const initialProfile: BuilderProfile | null =
    profileResult.status === "fulfilled" ? profileResult.value : null;
  const initialFeed: BuilderFeedItem[] | null =
    feedResult.status === "fulfilled" ? feedResult.value : null;
  return { initialScenarios, initialProfile, initialFeed, pageRead: newPageRead() };
});

async function BuilderMetricsData() {
  const { initialScenarios, initialProfile, pageRead } = await loadBuilderData();
  return <BuilderMetrics initialProfile={initialProfile} initialScenarios={initialScenarios} pageRead={pageRead} />;
}

async function BuilderStudioData() {
  const { initialScenarios, initialProfile, initialFeed, pageRead } = await loadBuilderData();
  return (
    <BuilderStudio
      initialFeed={initialFeed}
      initialProfile={initialProfile}
      initialScenarios={initialScenarios}
      pageRead={pageRead}
    />
  );
}

function BuilderStudioFallback() {
  return (
    <div className="builder-stage-stack">
      <section className="panel builder-scenario-panel">
        <div className="panel-header">
          <div>
            <p className="eyebrow">Scenario ladder</p>
            <h2>Unlocked circuits</h2>
          </div>
        </div>
        <ListPlaceholder label="Loading scenarios..." />
      </section>
      <section className="panel builder-workbench">
        <div className="panel-header">
          <div>
            <p className="eyebrow">Workbench</p>
          </div>
        </div>
        <ListPlaceholder label="Loading the workbench..." />
      </section>
    </div>
  );
}

export default function BuilderPage() {
  return (
    <div className="page-stack">
      <section className="section-block builder-hero">
        <div className="section-heading">
          <p className="eyebrow">Game 2</p>
          <h1>Microlearning Drag-and-Drop Builder</h1>
          <p>
            Construct dependency graphs as puzzle circuits. Each completed map unlocks the next engineering challenge,
            updates your streak, and can be published into the shared feed.
          </p>
        </div>
        <Suspense fallback={<BuilderMetricGrid />}>
          <BuilderMetricsData />
        </Suspense>
      </section>
      <Suspense fallback={<BuilderStudioFallback />}>
        <BuilderStudioData />
      </Suspense>
    </div>
  );
}
