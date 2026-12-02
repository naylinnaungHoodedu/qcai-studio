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
  if (!counts.documents && !counts.videos) {
    // V1-R2-02: no asset from the API (the checkout rollback on the production image, or the API unreachable).
    return WITHHELD_SOURCES_NOTE;
  }
  const head = counts.documents
    ? `${plural(counts.documents, "source document")} ${counts.documents === 1 ? "shapes" : "shape"} the public curriculum.`
    : "No source document is published yet.";
  return counts.videos ? `${head} ${companionVideosNote(counts.videos)}` : head;
}

// V1-R2-01: the lesson page's downloads panel. Source documents and AI-generated companion videos are listed under
// separate headings, so no video sits under a "source" heading; empty groups are left out.
export const LESSON_MEDIA_EMPTY_NOTE =
  "No source document or companion video for this lesson is approved for public download yet.";
export const LESSON_DOCUMENTS_HEADING = "Source documents";
export const LESSON_VIDEOS_HEADING = "AI-generated companion videos (learning resources, not sources)";

export type LessonMediaGroup<T> = { kind: "document" | "video"; heading: string; assets: T[] };

export function groupLessonMedia<T extends Pick<SourceAsset, "kind">>(
  assets: readonly T[] | null | undefined,
): { groups: LessonMediaGroup<T>[] } {
  const documents: T[] = [];
  const videos: T[] = [];
  for (const asset of assets ?? []) {
    (asset.kind.trim().toLowerCase() === "video" ? videos : documents).push(asset);
  }
  const groups: LessonMediaGroup<T>[] = [];
  if (documents.length) {
    groups.push({ kind: "document", heading: LESSON_DOCUMENTS_HEADING, assets: documents });
  }
  if (videos.length) {
    groups.push({ kind: "video", heading: LESSON_VIDEOS_HEADING, assets: videos });
  }
  return { groups };
}

export function assetKindLabel(asset: SourceAsset): string {
  return asset.kind.trim().toLowerCase() === "video" ? "AI-generated companion video" : asset.kind;
}
