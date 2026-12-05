import type { TranscriptState, VideoChapter } from "./types";

// Phase 11 slice 11-B (design E12; R-17 "transcript-or-nothing"; SC-11B-18): what the video panel may show of a video's
// chapters. Times, excerpts and seek buttons are shown only for chapters the API validated against a transcript file
// (aligned_transcript, with the video's state saying the same); attested author-note bounds show times only. Legacy
// curated outlines (TRANSCRIPT_POLICY=legacy), a mix or anything unknown keep their title and summary but show no time,
// no excerpt and no seek: hiding is presentation only, the API body still carries them under legacy. No caption track
// is ever rendered.
export const NO_TRANSCRIPT_NOTE = "No transcript or caption track is available for this video in the app.";
export const TRANSCRIPT_EXCERPTS_NOTE = "Transcript excerpts are shown for this video. No caption track is available in the app.";
export const TRANSCRIPT_EXCERPTS_HEADING = "Transcript excerpts";
export const OUTLINE_HEADING = "Outline (not a transcript)";

export type MediaTextView = {
  // The note under the player: rendered once, whatever the chapters.
  note: string;
  // The heading over the chapter list, or null when there is no list.
  heading: string | null;
  showTimes: boolean;
  showExcerpts: boolean;
  seek: boolean;
};

export function mediaTextView(state: TranscriptState | null | undefined, chapters: VideoChapter[]): MediaTextView {
  if (chapters.length === 0) {
    return { note: NO_TRANSCRIPT_NOTE, heading: null, showTimes: false, showExcerpts: false, seek: false };
  }
  if (state === "aligned_transcript" && chapters.every((chapter) => chapter.transcript_status === "aligned_transcript")) {
    return { note: TRANSCRIPT_EXCERPTS_NOTE, heading: TRANSCRIPT_EXCERPTS_HEADING, showTimes: true, showExcerpts: true, seek: true };
  }
  if (state === "author_note" && chapters.every((chapter) => chapter.transcript_status === "author_note")) {
    return { note: NO_TRANSCRIPT_NOTE, heading: OUTLINE_HEADING, showTimes: true, showExcerpts: false, seek: false };
  }
  return { note: NO_TRANSCRIPT_NOTE, heading: OUTLINE_HEADING, showTimes: false, showExcerpts: false, seek: false };
}
