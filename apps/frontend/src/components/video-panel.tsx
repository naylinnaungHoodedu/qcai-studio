"use client";

import { useEffect, useId, useRef, useState } from "react";

import { getClientApiBaseUrl } from "@/lib/api";
import { mediaDisclosure } from "@/lib/media-disclosure";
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

  useEffect(() => {
    if (!videoRef.current || chapters.length === 0) {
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
  }, [chapters]);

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
          {/* Shown whether or not curated chapter outlines are served (TRANSCRIPT_POLICY=legacy): an outline is not a
              transcript, and no caption track exists for any video (VERIFIER_RELEASE_PLAN G5.3, V1-R3-01). */}
          <p className="muted">No transcript or caption track is available for this video in the app.</p>
          {hasChapters ? (
          <div className="chapter-list">
            {chapters.map((chapter) => (
              <article className="chapter-card" key={chapter.id}>
                <div className="chapter-stamp">
                  <span>{formatTimestamp(chapter.timestamp_start)}</span>
                  <span>{formatTimestamp(chapter.timestamp_end)}</span>
                </div>
                <div>
                  <h3>{chapter.title}</h3>
                  <p>{chapter.summary}</p>
                  {chapter.transcript_excerpt ? (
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
              {/* Authored chapter outlines, not a transcript of the narration (VERIFIER_RELEASE_PLAN G5.4). */}
              <p className="eyebrow">Outline (not a transcript)</p>
              <h3>Chapter outline</h3>
            </div>
          </div>
          <ol className="transcript-list">
            {chapters.map((chapter, index) => (
              <li key={chapter.id}>
                <button
                  className={`transcript-segment ${chapter.id === activeChapterId ? "is-active" : ""}`}
                  onClick={() => seekToChapter(chapter)}
                  type="button"
                >
                  <span className="eyebrow">
                    {index + 1}. {formatTimestamp(chapter.timestamp_start)}
                  </span>
                  <strong>{chapter.title}</strong>
                  <p>{chapter.transcript_excerpt || chapter.summary}</p>
                </button>
              </li>
            ))}
          </ol>
        </aside>
        ) : null}
      </div>
    </section>
  );
}
