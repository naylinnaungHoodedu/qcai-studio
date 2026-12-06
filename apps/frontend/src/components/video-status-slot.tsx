// Phase 11 slice 11-C (plan C7; design E7; F12): the lesson video's status as one persistent slot. Every message comes
// from VIDEO_STREAM_MESSAGES, and every message is also rendered as a hidden sizer in the same grid cell as the visible
// status line, so the slot is always as high as its longest message at any width, zoom or font size, with no hard-coded
// height: changing the state never moves the video below it. The button row always keeps its space; while the video is
// ready it is hidden and inert, so it takes no focus.
// Plan C9 (F16; WCAG 2.5.3, 2.4.4): each control's name starts with its visible words and ends with the video's title,
// so two panels on one page never share a name; the file link says it opens a new tab.

import type { ReactNode } from "react";

export const VIDEO_STREAM_MESSAGES = Object.freeze({
  preparing: "Loading the lesson video…",
  ready: "Stream ready",
  loadError:
    "We couldn't load the video here. You can retry or open it directly, or keep going: the lesson text below is available now.",
  playbackError:
    "The video ran into a playback problem. Retry, open it directly, or keep going with the lesson text below.",
});

export type VideoStreamMessage = keyof typeof VIDEO_STREAM_MESSAGES;
export type VideoStreamState = "preparing" | "ready" | "error";

const MESSAGE_KEYS = Object.keys(VIDEO_STREAM_MESSAGES) as VideoStreamMessage[];

// The same markup for the visible line and for its sizer, so both take the same height.
function messageContent(message: VideoStreamMessage): ReactNode {
  return message === "ready" ? (
    <span className="status-pill completed">{VIDEO_STREAM_MESSAGES.ready}</span>
  ) : (
    VIDEO_STREAM_MESSAGES[message]
  );
}

export function VideoStatusSlot({
  state,
  message,
  assetUrl,
  videoTitle,
  onRetry,
}: {
  state: VideoStreamState;
  message: VideoStreamMessage;
  assetUrl: string;
  videoTitle: string;
  onRetry: () => void;
}) {
  const ready = state === "ready";
  return (
    <div className={`video-status-banner video-status-slot ${state}`}>
      <p className="eyebrow">Stream status</p>
      <div className="video-status-messages">
        {MESSAGE_KEYS.map((key) => (
          <p aria-hidden="true" className="video-status-sizer" key={key}>
            {messageContent(key)}
          </p>
        ))}
        <p className="video-status-message" role="status">
          {messageContent(message)}
        </p>
      </div>
      <div className={`button-row video-status-actions${ready ? " is-hidden" : ""}`} inert={ready}>
        <button className="secondary-button" onClick={onRetry} type="button">
          Retry video<span className="sr-only">{`: ${videoTitle}`}</span>
        </button>
        <a className="secondary-button" href={assetUrl} rel="noreferrer" target="_blank">
          Open video file<span className="sr-only">{`: ${videoTitle} (new tab)`}</span>
        </a>
      </div>
    </div>
  );
}
