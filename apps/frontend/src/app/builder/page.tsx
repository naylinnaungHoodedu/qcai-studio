import type { Metadata } from "next";
import { Suspense } from "react";

import { BuilderFeed, BuilderMetrics, BuilderStudio } from "@/components/builder-studio";
import { ListPlaceholder } from "@/components/page-state";
import { fetchBuilderFeed } from "@/lib/api";
import { buildPageMetadata } from "@/lib/metadata";
import { newPageRead, PageRead } from "@/lib/page-read";

export const dynamic = "force-dynamic";
export const metadata: Metadata = buildPageMetadata({
  title: "Microlearning Builder",
  description:
    "Private drag-and-drop QC+AI dependency builder for scenario sequencing, scoring, and shared learning maps.",
  path: "/builder",
  index: false,
});

// The shared maps are the same for everybody and stream in on their own. null, not an empty list: a failed read says nothing
// about the feed, so the browser reads again.
async function BuilderFeedData({ pageRead }: { pageRead: PageRead }) {
  return <BuilderFeed initialFeed={await fetchBuilderFeed().catch(() => null)} pageRead={pageRead} />;
}

// L81-2: the page waits for no API, so a hard load paints the hero, its LCP element, at once. The scenarios say what the
// learner has unlocked and completed, so they and the profile are read in the open page.
export default function BuilderPage() {
  const pageRead = newPageRead();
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
        <BuilderMetrics pageRead={pageRead} />
      </section>
      <BuilderStudio
        feed={
          <Suspense fallback={<ListPlaceholder label="Loading shared maps..." />}>
            <BuilderFeedData pageRead={pageRead} />
          </Suspense>
        }
        pageRead={pageRead}
      />
    </div>
  );
}
