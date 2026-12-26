"use client";

import { FormEvent, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { usePathname } from "next/navigation";
import { flushSync } from "react-dom";

import { AssistantCitationList, AssistantSourceList } from "@/components/citation-lists";
import { ConflictDisclosure, EvidencePanel } from "@/components/evidence-panel";
import { normalizeAssistantHistory } from "@/lib/assistant-chat";
import { chatWithTeachingAssistant, fetchMe, fetchServiceHealth, fetchTutorThread, fetchTutorThreads, postAnalyticsEvent } from "@/lib/api";
import { ApiError } from "@/lib/api-errors";
import { ASSISTANT_MODAL_QUERY, dockPageBesidePanel, inertBackground } from "@/lib/inert-background";
import { scrollBehavior } from "@/lib/motion";
import { storedSources, type SourceView } from "@/lib/stored-sources";
import { AssistantChatMessage, AssistantChatResponse, EvidenceConflictPayload, TutorThreadDetail } from "@/lib/types";

import {
  beginSubmission, forgetSubmission, readSubmission, submissionExpired, submissionOwner,
  TUTOR_SESSION_CHANGED, TUTOR_SUBMISSION_STORAGE_KEY, type PendingSubmission,
} from "@/lib/tutor-submission";

type ChatBubble = {
  id: string;
  role: "user" | "assistant";
  content: string;
  createdAt: string;
  citations?: AssistantChatResponse["citations"];
  // A stored reply's sources with the API's numbers; a live reply has citations instead.
  sources?: SourceView[];
  // Phase 3 (task 3.8): the evidence panel, only when the API sends one; stored history bubbles have none.
  evidence?: AssistantChatResponse["evidence"];
  // Phase 4 (V1.7, AC-4-6): a stored reply's conflict labels, which the thread read returns with it; the bubble shows
  // them as its disclosure (a live reply's are in its panel).
  conflicts?: EvidenceConflictPayload[] | null;
  // P2-12-D-18: true for a reply Claude wrote from the course passages (a live reply's provider, or a stored reply's
  // generated_by). This determines whether the response label is shown.
  aiGenerated?: boolean;
  isError?: boolean;
};

const AI_GENERATED_LABEL = "Grounded AI response";

function buildWelcomeMessage(): ChatBubble {
  return {
    id: "assistant-welcome",
    role: "assistant",
    content:
      "Welcome to QC+AI Studio. Ask about quantum computing, course modules, or a specific concept and I will help from the course materials.",
    createdAt: new Date().toISOString(),
  };
}

function storedBubbles(thread: TutorThreadDetail): ChatBubble[] {
  return thread.messages.map((message) => ({
    id: message.id,
    role: message.role,
    content: message.content,
    createdAt: message.created_at,
    sources: message.role === "assistant" ? storedSources(message) : [],
    conflicts: message.conflicts ?? null,
    aiGenerated: message.generated_by === "anthropic",
  }));
}

// After a retry the stored conversation replaces the one on screen. A message that this page added itself has another
// id there; its bubble is kept, so the log does not read an old message out again.
function keepShownBubbles(shown: ChatBubble[], stored: ChatBubble[]): ChatBubble[] {
  const storedIds = new Set(stored.map((bubble) => bubble.id));
  const own = shown.filter((bubble) => !bubble.isError && !storedIds.has(bubble.id));
  const shownIds = new Set(shown.map((bubble) => bubble.id));
  return stored.map((bubble) => {
    const index = shownIds.has(bubble.id) ? -1 : own.findIndex((item) => item.role === bubble.role && item.content === bubble.content);
    return index < 0 ? bubble : own.splice(0, index + 1)[index];
  });
}

// Resolves when the page as it is now has been drawn: the second callback runs after the first one's frame. Assistive
// technology follows the drawn page, so two changes in one frame are one change to it. A hidden tab waits.
function pageDrawn(): Promise<void> {
  return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
}

function toErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "The teaching assistant is unavailable right now.";
}

function buildMessageId(prefix: string): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function inferLessonSlug(pathname: string): string | undefined {
  const match = pathname.match(/^\/lessons\/([^/?#]+)/);
  return match?.[1];
}

// Phase 11 slice 11-C (plan C8): whether the panel is modal at the current width (lib/inert-background.ts). Read
// through useSyncExternalStore, so a resize across the width updates it without a state write in an effect; the
// server render and the first client render assume a wide screen.
function subscribeToModalWidth(onChange: () => void): () => void {
  const media = window.matchMedia(ASSISTANT_MODAL_QUERY);
  media.addEventListener("change", onChange);
  return () => media.removeEventListener("change", onChange);
}

function readModalWidth(): boolean {
  return window.matchMedia(ASSISTANT_MODAL_QUERY).matches;
}

function readModalWidthOnServer(): boolean {
  return false;
}

const FOCUSABLE_IN_PANEL =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

function formatTimestamp(value: string): string {
  return new Date(value).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
  });
}

function RobotIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d="M12 4v3" />
      <rect x="5" y="7" width="14" height="11" rx="3" />
      <path d="M9 2h6" />
      <path d="M8 12h.01" />
      <path d="M16 12h.01" />
      <path d="M9 16h6" />
    </svg>
  );
}

function SendIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d="M22 2 11 13" />
      <path d="m22 2-7 20-4-9-9-4Z" />
    </svg>
  );
}

function StarIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d="m12 2 1.9 4.8L19 8.7l-4 3.4 1.2 5.2L12 14.6 7.8 17.3 9 12.1 5 8.7l5.1-1.9Z" />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d="m6 6 12 12" />
      <path d="M18 6 6 18" />
    </svg>
  );
}

export function TeachingAssistantChat() {
  const pathname = usePathname() ?? "/";
  const lessonSlug = inferLessonSlug(pathname);
  const [isOpen, setIsOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [messages, setMessages] = useState<ChatBubble[]>(() => [buildWelcomeMessage()]);
  const [isSending, setIsSending] = useState(false);
  // The log is read out only from the first question of this opening on, and never while old messages come in.
  const [announces, setAnnounces] = useState(false);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingSubmission | null>(null);
  const inFlight = useRef(false);
  const sessionEpoch = useRef(0);
  const transcriptRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const shellRef = useRef<HTMLDivElement | null>(null);
  const panelRef = useRef<HTMLElement | null>(null);
  const launcherRef = useRef<HTMLButtonElement | null>(null);
  // Set when the learner closes the panel (button or Escape): the launcher mounts only after the panel unmounts, so
  // focus moves to it in the effect after that render (plan C8, F15).
  const returnFocusToLauncher = useRef(false);
  const narrowScreen = useSyncExternalStore(subscribeToModalWidth, readModalWidth, readModalWidthOnServer);
  const isModal = isOpen && narrowScreen;
  // A route change closes a modal panel, so the page the learner moved to is not left inert behind it.
  const [shownPathname, setShownPathname] = useState(pathname);
  if (shownPathname !== pathname) {
    setShownPathname(pathname);
    if (isModal) {
      setIsOpen(false);
    }
  }

  // One effect with its cleanup for the page around the open panel: inert behind a modal panel, docked beside a
  // non-modal one. Close, Escape, a route change, unmounting and a resize across the modal width each run the cleanup.
  useEffect(() => {
    const shell = shellRef.current;
    if (!isOpen || !shell) {
      return;
    }
    return isModal ? inertBackground(shell) : dockPageBesidePanel(document.documentElement);
  }, [isOpen, isModal]);

  useEffect(() => {
    if (isOpen || !returnFocusToLauncher.current) {
      return;
    }
    returnFocusToLauncher.current = false;
    launcherRef.current?.focus();
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    const frame = requestAnimationFrame(() => {
      textareaRef.current?.focus();
    });
    return () => cancelAnimationFrame(frame);
  }, [isOpen]);

  useEffect(() => {
    const changed = () => {
      sessionEpoch.current++;
      setAnnounces(false);
      setMessages([buildWelcomeMessage()]);
      setThreadId(null);
      setDraft("");
      setPending(null);
      setError(null);
    };
    window.addEventListener(TUTOR_SESSION_CHANGED, changed);
    return () => window.removeEventListener(TUTOR_SESSION_CHANGED, changed);
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    let active = true;
    const epoch = sessionEpoch.current;
    async function restoreDraft() {
      const storage = window.sessionStorage;
      if (!storage.getItem(TUTOR_SUBMISSION_STORAGE_KEY)) return;
      const owner = await submissionOwner(await fetchMe());
      if (!active || epoch !== sessionEpoch.current || inFlight.current) return;
      const saved = readSubmission(storage, owner);
      setPending(saved);
      if (!saved) return;
      setDraft((current) => current || saved.payload.message);
      if (submissionExpired(saved)) {
        forgetSubmission(storage, saved.key);
        setPending(null);
        setError("Your previous submission expired. Review the question before sending it again.");
      }
    }
    void restoreDraft().catch(() => {});
    return () => { active = false; };
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen || threadId) {
      return;
    }
    let active = true;
    const epoch = sessionEpoch.current;
    void fetchTutorThreads()
      .then(async (threads) => {
        const latest = threads[0];
        if (!latest || !active) {
          return;
        }
        const detail = await fetchTutorThread(latest.id);
        if (!active || epoch !== sessionEpoch.current || inFlight.current) return;
        setThreadId(detail.id);
        if (detail.messages.length) {
          // A question that failed in the meantime has turned the announcements on.
          flushSync(() => setAnnounces(false));
          setMessages(storedBubbles(detail));
        }
      })
      .catch(() => null);
    return () => {
      active = false;
    };
  }, [isOpen, threadId]);

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    transcriptRef.current?.scrollTo({
      top: transcriptRef.current.scrollHeight,
      behavior: scrollBehavior(),
    });
  }, [isOpen, messages, isSending]);

  // Escape closes the panel only when focus is inside it or on the body, so an Escape that closes the nav menu leaves
  // the panel open; inside the panel it stops there. While the panel is modal, Tab and Shift+Tab wrap inside it.
  useEffect(() => {
    const panel = panelRef.current;
    if (!isOpen || !panel) {
      return;
    }

    function close() {
      returnFocusToLauncher.current = true;
      setIsOpen(false);
    }

    function handlePanelKeydown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.stopPropagation();
        close();
        return;
      }
      if (event.key !== "Tab" || !isModal || !panel) {
        return;
      }
      const stops = [...panel.querySelectorAll<HTMLElement>(FOCUSABLE_IN_PANEL)].filter((item) => item.getClientRects().length > 0);
      if (!stops.length) {
        event.preventDefault();
        return;
      }
      const first = stops[0];
      const last = stops[stops.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }

    function handleWindowKeydown(event: KeyboardEvent) {
      const active = document.activeElement;
      if (event.key === "Escape" && (active === null || active === document.body)) {
        close();
      }
    }

    panel.addEventListener("keydown", handlePanelKeydown);
    window.addEventListener("keydown", handleWindowKeydown);
    return () => {
      panel.removeEventListener("keydown", handlePanelKeydown);
      window.removeEventListener("keydown", handleWindowKeydown);
    };
  }, [isOpen, isModal]);

  async function submitMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || inFlight.current) {
      return;
    }

    inFlight.current = true;
    const epoch = sessionEpoch.current;
    const userBubble: ChatBubble = {
      id: buildMessageId("user"),
      role: "user",
      content: message,
      createdAt: new Date().toISOString(),
    };
    const history: AssistantChatMessage[] = normalizeAssistantHistory(
      [...messages, userBubble].map((item) => ({
        role: item.role,
        content: item.content,
      })),
    );

    setError(null);
    setAnnounces(true);
    setIsSending(true);
    let operation: PendingSubmission | null = null;
    let retrying = false;
    let preserveDraft = true;
    try {
      const health = await fetchServiceHealth("private").catch(() => null);
      const advertised = health?.tutor_submission_keys;
      const mode = advertised === "uuidv7" || advertised === "replay-only" ? advertised : null;
      let hasSaved = !!pending;
      try {
        hasSaved ||= !!window.sessionStorage.getItem(TUTOR_SUBMISSION_STORAGE_KEY);
      } catch {
        if (mode === "uuidv7") throw new Error("This tab could not save the submission. Your question is still here.");
      }
      const payload = { message, thread_id: threadId, lesson_slug: lessonSlug, page_path: pathname, history };
      if (mode === "uuidv7" || hasSaved) {
        const profile = await fetchMe();
        if (epoch !== sessionEpoch.current) return;
        const owner = await submissionOwner(profile);
        const saved = readSubmission(window.sessionStorage, owner);
        if ((hasSaved && !saved) || (pending && pending.owner !== owner)) {
          preserveDraft = false;
          setPending(null);
          setDraft("");
          setThreadId(null);
          setMessages([buildWelcomeMessage()]);
          throw new Error("Your tutor session changed. Enter a question for this session.");
        }
        if (saved && saved.payload.message === message && !mode) {
          throw new Error("Your previous submission is pending. Protected retries are temporarily unavailable.");
        }
        retrying = saved?.payload.message === message;
        if (profile.auth_provider !== "demo" && (mode === "uuidv7" || (mode === "replay-only" && retrying))) {
          operation = beginSubmission(window.sessionStorage, owner, payload);
          setPending(operation);
        }
      }
      if (epoch !== sessionEpoch.current) return;
      setDraft("");
      const bubble = operation ? { ...userBubble, id: `submission-${operation.key}` } : userBubble;
      setMessages((current) => current.some(item => item.id === bubble.id) ? current : [...current, bubble]);
      const response = await chatWithTeachingAssistant(operation?.payload ?? payload, operation?.key);
      if (epoch !== sessionEpoch.current) return;
      if (operation) {
        forgetSubmission(window.sessionStorage, operation.key);
        setPending(null);
      }
      if (response.thread_id) {
        setThreadId(response.thread_id);
      }

      const assistantBubble: ChatBubble = {
        id: buildMessageId("assistant"),
        role: "assistant",
        content: response.answer,
        createdAt: new Date().toISOString(),
        citations: response.citations,
        evidence: response.evidence ?? null,
        aiGenerated: response.provider === "anthropic",
      };
      if (retrying && response.thread_id) {
        const thread = await fetchTutorThread(response.thread_id).catch(() => null);
        if (epoch !== sessionEpoch.current) return;
        const stored = thread ? storedBubbles(thread) : [];
        // The answer's place: right after its own question, else after a last message that is this question. An earlier
        // equal question or answer alone is another turn: a long conversation comes back without its newest messages.
        const asks = (item?: ChatBubble) => item?.role === "user" && item.content === message;
        const matched = stored.findLastIndex((item, index) => item.role === "assistant" && item.content === response.answer && asks(stored[index - 1]));
        const answerAt = matched >= 0 ? matched : asks(stored.at(-1)) ? stored.length : 0;
        if (answerAt > 0) {
          // First everything before the answer, silently; then the answer, read out. A conversation that does not hold
          // the answer yet gets the live one.
          const rest = stored.slice(answerAt);
          const answer = rest[0]?.role === "assistant" ? rest : [assistantBubble, ...rest];
          flushSync(() => setAnnounces(false));
          flushSync(() => setMessages((current) => keepShownBubbles(current, stored.slice(0, answerAt))));
          await pageDrawn();
          if (epoch !== sessionEpoch.current) return;
          flushSync(() => setAnnounces(true));
          setMessages((current) => [...current, ...answer]);
        } else {
          setMessages((current) => [...current, assistantBubble]);
        }
      } else {
        setMessages((current) => [...current, assistantBubble]);
      }
      void postAnalyticsEvent("teaching_assistant_message", lessonSlug, {
        page_path: pathname,
        provider: response.provider,
        model: response.model,
        citation_count: response.citations.length,
        tutor_thread_id: response.thread_id ?? null,
        grounding_decision: response.decision ?? "answer",
      }).catch(() => null);
    } catch (nextError) {
      if (epoch !== sessionEpoch.current) return;
      if (nextError instanceof ApiError && (nextError.requiresNewTutorSubmission || [401, 403, 410].includes(nextError.status)) && (operation || pending)) {
        forgetSubmission(window.sessionStorage, (operation ?? pending)!.key);
        setPending(null);
        if ([401, 403].includes(nextError.status)) { preserveDraft = false; setDraft(""); }
      } else if (pending && submissionExpired(pending)) {
        setPending(null);
      }
      if (preserveDraft) setDraft((current) => current || message);
      const messageText = toErrorMessage(nextError);
      setError(messageText);
      setMessages((current) => [
        ...current,
        {
          id: buildMessageId("assistant-error"),
          role: "assistant",
          content: messageText,
          createdAt: new Date().toISOString(),
          isError: true,
        },
      ]);
    } finally {
      inFlight.current = false;
      setIsSending(false);
    }
  }

  function focusComposer() {
    requestAnimationFrame(() => {
      textareaRef.current?.focus();
    });
  }

  function openAssistant() {
    setError(null);
    setAnnounces(isSending);
    // Restore a pending question only after this opening has confirmed the current account.
    if (pending && pending.payload.message === draft.trim()) setDraft("");
    setIsOpen(true);
    focusComposer();
  }

  const sendLabel = isSending ? "Sending message" : pending?.payload.message === draft.trim() ? "Retry submission" : "Send message";

  return (
    <div className="assistant-shell" data-open={isOpen ? "true" : "false"} ref={shellRef}>
      {isOpen ? (
        <aside
          aria-describedby="assistant-compose-note"
          aria-labelledby="assistant-panel-title"
          aria-modal={isModal}
          className="assistant-panel"
          id="teaching-assistant-panel"
          ref={panelRef}
          role="dialog"
        >
          <header className="assistant-panel-header">
            <div className="assistant-panel-title">
              <div className="assistant-panel-badge" aria-hidden="true">
                <RobotIcon />
              </div>
              <div className="assistant-panel-heading">
                <strong id="assistant-panel-title">Quantum Teaching Assistant</strong>
                <p className="assistant-status-line">Answers from the course material</p>
              </div>
            </div>
            <button
              aria-label="Close teaching assistant"
              className="assistant-close-button"
              onClick={() => {
                returnFocusToLauncher.current = true;
                setIsOpen(false);
              }}
              type="button"
            >
              <CloseIcon />
            </button>
          </header>

          <div className="assistant-transcript-surface">
            <div
              aria-busy={isSending}
              aria-label="Conversation"
              aria-live={announces ? "polite" : "off"}
              aria-relevant="additions text"
              className="assistant-transcript"
              ref={transcriptRef}
              role="log"
              tabIndex={0}
            >
              {messages.map((message) => (
                <article
                  className={`assistant-bubble assistant-bubble--${message.role}${message.isError ? " is-error" : ""}`}
                  key={message.id}
                >
                  {message.aiGenerated ? <p className="assistant-ai-label">{AI_GENERATED_LABEL}</p> : null}
                  <p>{message.content}</p>
                  {/* Plan C9 (F8): the sources as a named, ordered list; nothing when there are none. */}
                  <AssistantCitationList citations={message.citations} keyPrefix={message.id} />
                  <AssistantSourceList keyPrefix={message.id} sources={message.sources ?? []} />
                  {message.evidence ? <EvidencePanel evidence={message.evidence} /> : <ConflictDisclosure conflicts={message.conflicts} />}
                  <time className="assistant-bubble-time" dateTime={message.createdAt}>
                    {formatTimestamp(message.createdAt)}
                  </time>
                </article>
              ))}
              {isSending ? (
                <article className="assistant-bubble assistant-bubble--assistant">
                  <p>Checking the course sources...</p>
                </article>
              ) : null}
            </div>
          </div>

          <form className="assistant-compose" onSubmit={submitMessage}>
            <label className="sr-only" htmlFor="assistant-message">
              Ask the teaching assistant
            </label>
            <div className="assistant-compose-input">
              <textarea
                id="assistant-message"
                maxLength={2000}
                onChange={(event) => setDraft(event.target.value)}
                placeholder="Ask about quantum computing..."
                ref={textareaRef}
                rows={1}
                value={draft}
              />
              <button
                aria-label={sendLabel}
                className="primary-button assistant-send-button"
                disabled={isSending || !draft.trim()}
                type="submit"
              >
                <SendIcon />
                <span className="sr-only">{sendLabel}</span>
              </button>
            </div>
            <p className="assistant-compose-note muted" id="assistant-compose-note">
              Ask me about qubits, gates, algorithms, or our course materials.
            </p>
            {/* Persistent and outside the log: the log is busy while a question is sent, which keeps assistive
                technology from reading it, so this line announces sending and errors (plan C8, F15). */}
            <p className="sr-only" role="status">
              {isSending ? "Checking the course sources..." : (error ?? "")}
            </p>
            {error ? <p className="assistant-compose-error">{error}</p> : null}
            {pending && !isSending ? (
              <button type="button" className="secondary-button" onClick={() => {
                forgetSubmission(window.sessionStorage, pending.key);
                setPending(null);
                setError(null);
              }}>Discard pending submission</button>
            ) : null}
          </form>
        </aside>
      ) : null}

      {!isOpen ? (
        <button
          aria-controls="teaching-assistant-panel"
          aria-expanded={isOpen}
          aria-haspopup="dialog"
          aria-label="Open teaching assistant"
          className="assistant-launcher"
          onClick={openAssistant}
          ref={launcherRef}
          type="button"
        >
          <span className="assistant-launcher-icon" aria-hidden="true">
            <RobotIcon />
            <span className="assistant-launcher-star">
              <StarIcon />
            </span>
          </span>
          <span className="sr-only">Teaching assistant</span>
        </button>
      ) : null}
    </div>
  );
}
