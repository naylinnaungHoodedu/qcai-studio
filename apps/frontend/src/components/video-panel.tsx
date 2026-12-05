"use client";

import { useEffect, useId, useRef, useState } from "react";

import { getClientApiBaseUrl } from "@/lib/api";
import { mediaDisclosure } from "@/lib/media-disclosure";
import { mediaTextView } from "@/lib/media-text";
import { SourceAsset, VideoChapter } from "@/lib/types";

function formatTimestamp(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return `${minutes.toString().padStart(2, "0")}:${remainder
    .toString()
    .padStart(2, "0")}`;
}

export function VideoPanel({
  videoAsset,
  chapters,
  eyebrow = "Video Lesson",
}: {
  videoAsset?: SourceAsset | null;
  chapters: VideoChapter[];
  eyebrow?: string;
}) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const labelId = useId();
  const [activeChapterId, setActiveChapterId] = useState(chapters[0]?.id ?? "");
  const [videoUrl, setVideoUrl] = useState<string | null>(null);
  const [streamState, setStreamState] = useState<"preparing" | "ready" | "error">("preparing");
  const [streamMessage, setStreamMessage] = useState("Loading the lesson video…");
  const [refreshToken, setRefreshToken] = useState(0);
  const resolvedVideoUrl =
    videoAsset?.download_url != null ? `${getClientApiBaseUrl()}${videoAsset.download_url}` : null;
  const showStreamRecoveryControls = streamState !== "ready";
  // Phase 11 slice 11-B (design E12, SC-11B-18): times, excerpts and seek only for validated chapters (lib/media-text.ts).
  const view = mediaTextView(videoAsset?.transcript_state, chapters);
  const seek = view.seek;

  useEffect(() => {
    // The active-chapter highlight exists only on the seek buttons, so it follows the playhead only where the chapters
    // seek (validated aligned chapters); an author note's times are shown without a highlight (D3-03).
    if (!videoRef.current || chapters.length === 0 || !seek) {
      return;
    }
    const video = videoRef.current;
    const updateActiveChapter = () => {
      const currentTime = video.currentTime;
      const activeChapter =
        chapters.find(
          (chapter) =>
            currentTime >= chapter.timestamp_start && currentTime < chapter.timestamp_end,
        ) ?? chapters[chapters.length - 1];
      setActiveChapterId(activeChapter?.id ?? "");
    };
    video.addEventListener("timeupdate", updateActiveChapter);
    return () => video.removeEventListener("timeupdate", updateActiveChapter);
  }, [chapters, seek]);

  useEffect(() => {
    // Without a video URL the panel renders its document-only notice and reads none of the stream state;
    // bootstrapStream resets that state when a URL arrives.
    if (!resolvedVideoUrl) {
      return;
    }
    const streamUrl = resolvedVideoUrl;
    let cancelled = false;

    async function bootstrapStream() {
      setVideoUrl(null);
      setStreamState("preparing");
      setStreamMessage("Loading the lesson video…");

      try {
        const response = await fetch(streamUrl, {
          method: "GET",
          cache: "no-store",
          credentials: "same-origin",
          headers: {
            Range: "bytes=0-1023",
          },
        });
        if (!response.ok || ![200, 206].includes(response.status)) {
          throw new Error(`bootstrap ${response.status}`);
        }
        if (cancelled) {
          return;
        }
        setVideoUrl(streamUrl);
        setStreamState("ready");
        setStreamMessage("Video ready to play. If it stalls, retry.");
      } catch {
        if (cancelled) {
          return;
        }
        setStreamState("error");
        setStreamMessage(
          "We couldn't load the video here. You can retry or open it directly, or keep going: the lesson text below is available now.",
        );
      }
    }

    void bootstrapStream();

    return () => {
      cancelled = true;
    };
  }, [refreshToken, resolvedVideoUrl]);

  useEffect(() => {
    if (!videoRef.current || !videoUrl) {
      return;
    }
    videoRef.current.load();
  }, [videoUrl]);

  if (!videoAsset || !resolvedVideoUrl) {
    return (
      <section className="panel">
        <h2>Lesson Media</h2>
        <p>This lesson uses document-grounded content only.</p>
      </section>
    );
  }

  function seekToChapter(chapter: VideoChapter) {
    if (!videoRef.current) {
      return;
    }
    videoRef.current.currentTime = chapter.timestamp_start;
    void videoRef.current.play().catch(() => null);
    setActiveChapterId(chapter.id);
  }

  // V-1 (W-1, VERIFIER_RELEASE_PLAN G5): visible text beside the player, before playback; never a tooltip.
  const disclosure = mediaDisclosure(videoAsset);
  const hasChapters = chapters.length > 0;

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <p className="eyebrow">{eyebrow}</p>
          <h2>{videoAsset.title}</h2>
        </div>
      </div>
      {disclosure ? (
        <p className="media-disclosure" id={labelId} role="note">
          {disclosure}
        </p>
      ) : null}
      <div className={hasChapters ? "video-panel-grid" : "stack"}>
        <div className="stack">
          {showStreamRecoveryControls ? (
            <div className={`video-status-banner ${streamState}`}>
              <p className="eyebrow">Stream status</p>
              <p>{streamMessage}</p>
              <div className="button-row">
                <button
                  className="secondary-button"
                  onClick={() => setRefreshToken((current) => current + 1)}
                  type="button"
                >
                  Retry stream
                </button>
                <a className="secondary-button" href={resolvedVideoUrl} rel="noreferrer" target="_blank">
                  Open direct asset
                </a>
              </div>
            </div>
          ) : (
            <div className="video-ready-indicator" role="status" aria-live="polite">
              <span className="status-pill completed">Stream ready</span>
            </div>
          )}
          <video
            aria-describedby={disclosure ? labelId : undefined}
            aria-label={`${eyebrow}: ${videoAsset.title}`}
            className="lesson-video"
            controls
            onError={() => {
              setStreamState("error");
              setStreamMessage(
                "The video ran into a playback problem. Retry, open it directly, or keep going with the lesson text below.",
              );
            }}
            onLoadedData={() => {
              setStreamState("ready");
            }}
            playsInline
            preload="metadata"
            ref={videoRef}
          >
            {videoUrl ? <source src={videoUrl} type="video/mp4" /> : null}
          </video>
          {/* Rendered once for every state (lib/media-text.ts): an outline is not a transcript, and no caption track exists
              for any video in the app (VERIFIER_RELEASE_PLAN G5.3, V1-R3-01; Phase 11 E12). */}
          <p className="muted">{view.note}</p>
          {hasChapters ? (
          <div className="chapter-list">
            {chapters.map((chapter) => (
              <article className="chapter-card" key={chapter.id}>
                {view.showTimes ? (
                  <div className="chapter-stamp">
                    <span>{formatTimestamp(chapter.timestamp_start)}</span>
                    <span>{formatTimestamp(chapter.timestamp_end)}</span>
                  </div>
                ) : null}
                <div>
                  <h3>{chapter.title}</h3>
                  <p>{chapter.summary}</p>
                  {view.showExcerpts && chapter.transcript_excerpt ? (
                    <p className="muted">{chapter.transcript_excerpt}</p>
                  ) : null}
                </div>
              </article>
            ))}
          </div>
          ) : null}
        </div>

        {hasChapters ? (
        <aside className="transcript-panel">
          <div className="panel-header">
            <div>
              {/* "Transcript excerpts" only over validated aligned chapters; every other list is an outline, never a
                  transcript of the narration (VERIFIER_RELEASE_PLAN G5.4; Phase 11 E12, SC-11B-18). */}
              <p className="eyebrow">{view.heading}</p>
              <h3>Chapter outline</h3>
            </div>
          </div>
          <ol className="transcript-list">
            {chapters.map((chapter, index) => (
              <li key={chapter.id}>
                {view.seek ? (
                  <button
                    className={`transcript-segment ${chapter.id === activeChapterId ? "is-active" : ""}`}
                    onClick={() => seekToChapter(chapter)}
                    type="button"
                  >
                    <span className="eyebrow">
                      {index + 1}. {formatTimestamp(chapter.timestamp_start)}
                    </span>
                    <strong>{chapter.title}</strong>
                    <p>{(view.showExcerpts && chapter.transcript_excerpt) || chapter.summary}</p>
                  </button>
                ) : (
                  <div className="transcript-segment">
                    <span className="eyebrow">
                      {index + 1}.{view.showTimes ? ` ${formatTimestamp(chapter.timestamp_start)}` : ""}
                    </span>
                    <strong>{chapter.title}</strong>
                    <p>{chapter.summary}</p>
                  </div>
                )}
              </li>
            ))}
          </ol>
        </aside>
        ) : null}
      </div>
    </section>
  );
}
