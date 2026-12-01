import type { SourceAsset } from "./types";

// V-1 (W-1 label; owner decisions P2-12-D-14 and P2-12-D-15): every served video is AI-generated, and the page says so
// in visible text beside the player, before playback, and in the lesson's source panel. The API sends the label for each
// approved video (SourceAsset.disclosure, from the manifest's media.generation); this generic text is the fail-safe
// when it does not. Videos are learning resources, never ground truth.
export const GENERIC_AI_VIDEO_LABEL =
  "AI-generated video. It was produced with AI tools. It is a learning resource, not a source itself. Check facts against the lesson's sources.";

export function mediaDisclosure(asset: SourceAsset | null | undefined): string | null {
  if (!asset || asset.kind !== "video" || asset.ai_generated === false) {
    return null;
  }
  return asset.disclosure ?? GENERIC_AI_VIDEO_LABEL;
}

export function shaPrefix(asset: SourceAsset | null | undefined): string | null {
  const sha = asset?.sha256;
  return sha && /^[0-9a-f]{64}$/.test(sha) ? sha.slice(0, 12) : null;
}
