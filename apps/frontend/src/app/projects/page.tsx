import type { Metadata } from "next";

import { PageErrorState } from "@/components/page-state";
import { ProjectsStudio } from "@/components/projects-studio";
import { fetchProjectCatalog } from "@/lib/api";
import { buildPageMetadata } from "@/lib/metadata";
import { newPageRead } from "@/lib/page-read";

export const dynamic = "force-dynamic";
export const metadata: Metadata = buildPageMetadata({
  title: "Project Studio",
  description:
    "Private QC+AI project workspace for submissions, peer review, and live drafting feedback.",
  path: "/projects",
  index: false,
});

// Only the catalog comes with the page. The open page reads what belongs to the learner (ProjectsStudio).
export default async function ProjectsPage() {
  const catalog = await fetchProjectCatalog().catch(() => null);

  if (!catalog) {
    return (
      <PageErrorState
        title="The project studio could not be loaded"
        detail="The project catalog failed to load for this request."
      />
    );
  }

  return <ProjectsStudio initialCatalog={catalog} pageRead={newPageRead()} />;
}
