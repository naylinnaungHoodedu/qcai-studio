import type { SourceAsset } from "./types";

// Post-release review of V-1 (V1-R1-02): the served videos are AI-generated companion videos, learning resources and
// never sources or ground truth (P2-12-D-13, P2-12-D-14). Public pages count and name them apart from source documents,
// so no page calls a video a "source asset" or says it shapes the curriculum.
export type CourseMediaCounts = { documents: number; videos: number };

export const WITHHELD_SOURCES_NOTE = "Source documents and videos are withheld until their rights review is complete.";

function plural(count: number, singular: string, pluralForm = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : pluralForm}`;
}

export function countCourseMedia(assets: readonly Pick<SourceAsset, "kind">[] | null | undefined): CourseMediaCounts {
  let documents = 0;
  let videos = 0;
  for (const asset of assets ?? []) {
    const kind = asset.kind.trim().toLowerCase();
    if (kind === "video") {
      videos += 1;
    } else if (kind === "document") {
      documents += 1;
    }
  }
  return { documents, videos };
}

export function companionVideosNote(videos: number): string {
  return `${plural(videos, "AI-generated companion video")} ${videos === 1 ? "accompanies" : "accompany"} the lessons as learning resources, not sources.`;
}

// The home page's course footprint line.
export function courseFootprintNote(assets: readonly Pick<SourceAsset, "kind">[] | null | undefined): string {
  const { documents, videos } = countCourseMedia(assets);
  if (!documents && !videos) {
    return WITHHELD_SOURCES_NOTE;
  }
  const parts: string[] = [];
  parts.push(
    documents
      ? `${plural(documents, "source document")} ${documents === 1 ? "is" : "are"} published.`
      : "Source documents are withheld until their rights review is complete.",
  );
  if (videos) {
    parts.push(companionVideosNote(videos));
  }
  return parts.join(" ");
}

// The about page's corpus card: only source documents count as the corpus that shapes the curriculum.
export function corpusCardNote(counts: CourseMediaCounts): string {
  const head = counts.documents
    ? `${plural(counts.documents, "source document")} ${counts.documents === 1 ? "shapes" : "shape"} the public curriculum.`
    : "No source document is published yet.";
  return counts.videos ? `${head} ${companionVideosNote(counts.videos)}` : head;
}

export function assetKindLabel(asset: SourceAsset): string {
  return asset.kind.trim().toLowerCase() === "video" ? "AI-generated companion video" : asset.kind;
}
