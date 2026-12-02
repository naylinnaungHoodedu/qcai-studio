"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";

import { ConflictDisclosure, EvidencePanel } from "@/components/evidence-panel";
import { normalizeAssistantHistory } from "@/lib/assistant-chat";
import { chatWithTeachingAssistant, fetchTutorThread, fetchTutorThreads, postAnalyticsEvent } from "@/lib/api";
import { AssistantChatMessage, AssistantChatResponse, EvidenceConflictPayload } from "@/lib/types";

type ChatBubble = {
  id: string;
  role: "user" | "assistant";
  content: string;
  createdAt: string;
  citations?: AssistantChatResponse["citations"];
  // Phase 3 (task 3.8): the evidence panel, only when the API sends one; stored history bubbles have none.
  evidence?: AssistantChatResponse["evidence"];
  // Phase 4 (V1.7, AC-4-6): a stored reply's conflict labels, which the thread read returns with it; the bubble shows
  // them as its disclosure (a live reply's are in its panel).
  conflicts?: EvidenceConflictPayload[] | null;
  // P2-12-D-18: true for a reply Claude wrote from the course passages (a live reply's provider, or a stored reply's
  // generated_by); the bubble carries the "AI-generated answer (Claude)" label.
  aiGenerated?: boolean;
  courseNote?: string | null;
  isError?: boolean;
};

const AI_GENERATED_LABEL = "AI-generated answer (Claude)";

function buildWelcomeMessage(): ChatBubble {
  return {
    id: "assistant-welcome",
    role: "assistant",
    content:
      "Welcome to QC+AI Studio. Ask about quantum computing, course modules, or a specific concept and I will help from the course materials.",
    createdAt: new Date().toISOString(),
  };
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
  const [threadId, setThreadId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const transcriptRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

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
    if (!isOpen || threadId) {
      return;
    }
    let active = true;
    void fetchTutorThreads()
      .then(async (threads) => {
        const latest = threads[0];
        if (!latest || !active) {
          return;
        }
        const detail = await fetchTutorThread(latest.id);
        if (!active) {
          return;
        }
        setThreadId(detail.id);
        if (detail.messages.length) {
          setMessages(
            detail.messages.map((message) => ({
              id: message.id,
              role: message.role,
              content: message.content,
              createdAt: message.created_at,
              conflicts: message.conflicts ?? null,
              aiGenerated: message.generated_by === "anthropic",
              courseNote: message.course_note,
            })),
          );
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
      behavior: "smooth",
    });
  }, [isOpen, messages, isSending]);

  useEffect(() => {
    if (!isOpen) {
      return;
    }

    function handleKeydown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setIsOpen(false);
      }
    }

    window.addEventListener("keydown", handleKeydown);
    return () => window.removeEventListener("keydown", handleKeydown);
  }, [isOpen]);

  async function submitMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || isSending) {
      return;
    }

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

    setDraft("");
    setError(null);
    setMessages((current) => [...current, userBubble]);
    setIsSending(true);

    try {
      const response = await chatWithTeachingAssistant({
        message,
        thread_id: threadId,
        lesson_slug: lessonSlug,
        page_path: pathname,
        history,
      });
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
        courseNote: response.citations.find((source) => source.course_note)?.course_note,
      };
      setMessages((current) => [...current, assistantBubble]);
      void postAnalyticsEvent("teaching_assistant_message", lessonSlug, {
        page_path: pathname,
        provider: response.provider,
        model: response.model,
        citation_count: response.citations.length,
        tutor_thread_id: response.thread_id ?? null,
        grounding_decision: response.decision ?? "answer",
      }).catch(() => null);
    } catch (nextError) {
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
    setIsOpen(true);
    focusComposer();
  }

  return (
    <div className="assistant-shell" data-open={isOpen ? "true" : "false"}>
      {isOpen ? (
        <aside
          aria-busy={isSending}
          aria-describedby="assistant-compose-note"
          aria-labelledby="assistant-panel-title"
          aria-modal="false"
          className="assistant-panel"
          id="teaching-assistant-panel"
          role="dialog"
        >
          <header className="assistant-panel-header">
            <div className="assistant-panel-title">
              <div className="assistant-panel-badge" aria-hidden="true">
                <RobotIcon />
              </div>
              <div className="assistant-panel-heading">
                <strong id="assistant-panel-title">Quantum Teaching Assistant</strong>
                <p className="assistant-status-line">
                  <span className="assistant-status-dot" aria-hidden="true" />
                  Online &amp; ready to help
                </p>
              </div>
            </div>
            <button
              aria-label="Close teaching assistant"
              className="assistant-close-button"
              onClick={() => setIsOpen(false)}
              type="button"
            >
              <CloseIcon />
            </button>
          </header>

          <div className="assistant-transcript-surface">
            <div
              aria-busy={isSending}
              aria-live="polite"
              aria-relevant="additions text"
              className="assistant-transcript"
              ref={transcriptRef}
              role="log"
            >
              {messages.map((message) => (
                <article
                  className={`assistant-bubble assistant-bubble--${message.role}${message.isError ? " is-error" : ""}`}
                  key={message.id}
                >
                  {message.aiGenerated ? <p className="assistant-ai-label">{AI_GENERATED_LABEL}</p> : null}
                  <p>{message.content}</p>
                  {message.courseNote ? (
                    <aside aria-label="Authored course note">
                      <strong>Course note</strong>
                      <p>{message.courseNote}</p>
                    </aside>
                  ) : null}
                  {message.citations?.length ? (
                    <div className="assistant-citation-list">
                      {message.citations.map((citation, index) => (
                        <div className="assistant-citation" key={`${message.id}-${citation.chunk_id}`}>
                          <strong>
                            [{index + 1}] {citation.section_title}
                          </strong>
                          <span>
                            {citation.source_title}
                            {citation.timestamp_label ? ` | ${citation.timestamp_label}` : ""}
                            {citation.provisional ? " | Provisional citation" : ""}
                          </span>
                        </div>
                      ))}
                    </div>
                  ) : null}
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
                aria-label={isSending ? "Sending message" : "Send message"}
                className="primary-button assistant-send-button"
                disabled={isSending || !draft.trim()}
                type="submit"
              >
                <SendIcon />
                <span className="sr-only">{isSending ? "Sending message" : "Send message"}</span>
              </button>
            </div>
            <p className="assistant-compose-note muted" id="assistant-compose-note">
              Ask me about qubits, gates, algorithms, or our course materials. I cite approved course evidence and will say when the evidence is not strong enough to answer. When AI answers are switched on, your question and the course passages that match it are sent to Anthropic, whose Claude model can write an answer labelled &quot;{AI_GENERATED_LABEL}&quot;. Sources can include authored lessons and paper excerpts cleared for Anthropic processing. For each ebook excerpt, we send Anthropic the book title and PDF page along with the excerpt. At most four passages are sent in total. Your account details are never sent, and email addresses, phone numbers, IP addresses, credentials in web addresses and common API keys or tokens in a question are removed before it is sent; please leave names and other personal details out of your questions.
            </p>
            {error ? <p className="assistant-compose-error">{error}</p> : null}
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
