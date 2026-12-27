"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useId, useState } from "react";

import { QACitationList, QASourceList } from "@/components/citation-lists";
import { ConflictDisclosure, EvidencePanel } from "@/components/evidence-panel";
import { actionError, ignoreHeldKey } from "@/components/live-status";
import { LocalTime } from "@/components/local-time";
import { ListPlaceholder } from "@/components/page-state";
import { ReadWaiting } from "@/components/read-waiting";
import { askQuestion, fetchQAHistory, postAnalyticsEvent } from "@/lib/api";
import { storedSources } from "@/lib/stored-sources";
import { QAHistoryItem, QAResponse } from "@/lib/types";

export function QAPanel({
  lessonSlug,
  seedQuestions,
}: {
  lessonSlug: string;
  seedQuestions: string[];
}) {
  const queryClient = useQueryClient();
  const [question, setQuestion] = useState(seedQuestions[0] ?? "");
  const [response, setResponse] = useState<QAResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const historyHeadingId = useId();

  const historyQuery = useQuery({
    queryKey: ["qa-history", lessonSlug],
    queryFn: () => fetchQAHistory(lessonSlug, { limit: 5 }),
  });

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!question.trim() || isLoading) {
      return;
    }
    setIsLoading(true);
    setError(null);
    setResponse(null);
    try {
      const answer = await askQuestion(question.trim(), lessonSlug);
      setResponse(answer);
      void queryClient.invalidateQueries({ queryKey: ["qa-history", lessonSlug] });
      void postAnalyticsEvent("lesson_qa_asked", lessonSlug, {
        question_length: question.trim().length,
        citation_count: answer.citations.length,
        retrieval_mode: answer.retrieval_mode,
      }).catch(() => null);
    } catch (nextError) {
      setError(actionError(nextError, "Could not retrieve an answer right now."));
    } finally {
      setIsLoading(false);
    }
  }

  function renderHistoryItem(item: QAHistoryItem) {
    return (
      <li className="citation-card" key={item.id}>
        <strong>{item.question}</strong>
        <p className="muted"><LocalTime value={item.created_at} /></p>
        <p className={item.withdrawn ? "muted" : undefined}>{item.answer}</p>
        <QASourceList sources={storedSources(item)} />
        {/* Phase 4 (V1.7, AC-4-6): a stored answer quoting passages that may disagree is shown with its disclosure. */}
        <ConflictDisclosure conflicts={item.conflicts} />
      </li>
    );
  }

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <p className="eyebrow">Course Q&A</p>
          <h2>Ask this lesson</h2>
        </div>
      </div>
      <div className="prompt-pills">
        {seedQuestions.map((item) => (
          <button key={item} className="prompt-pill" onClick={() => setQuestion(item)} type="button">
            {item}
          </button>
        ))}
      </div>
      <form autoComplete="off" className="stack" onSubmit={submit}>
        <textarea
          aria-label="Question for this lesson"
          className="note-input"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          rows={4}
        />
        <div className="button-row">
          {/* Not disabled while it waits, because a disabled button loses the focus. */}
          <button aria-disabled={isLoading} className="primary-button" onKeyDown={ignoreHeldKey} type="submit">
            {isLoading ? "Retrieving..." : "Ask a question"}
          </button>
          <button
            className="secondary-button"
            onClick={() => setShowHistory((current) => !current)}
            type="button"
          >
            {showHistory ? "Hide recent questions" : "Show recent questions"}
          </button>
        </div>
      </form>
      {/* Plan C9 (F8): one polite live region, rendered before any answer and kept in every state, so the answer or
          the error that arrives inside it is announced (a region inserted together with its content may not be). */}
      <div aria-live="polite" className="qa-live">
        {error ? <p className="muted">{error}</p> : null}
        {response ? (
          <div className="qa-response">
            <p className="retrieval-mode">{response.retrieval_mode}</p>
            <p>{response.answer}</p>
            <QACitationList citations={response.citations} />
            {/* Phase 3 (task 3.8, E-46): the evidence panel, only when the API sent one (development by default). */}
            {response.evidence ? <EvidencePanel evidence={response.evidence} /> : null}
          </div>
        ) : null}
      </div>
      {showHistory ? (
        <div className="stack">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Recent questions</p>
              <h3 id={historyHeadingId}>Your last 5 questions</h3>
            </div>
          </div>
          {historyQuery.isLoading ? <ListPlaceholder label="Loading recent questions..." /> : null}
          <ReadWaiting query={historyQuery} what="recent questions" />
          {historyQuery.isError ? (
            <p className="muted">{actionError(historyQuery.error, "Could not load recent questions.")}</p>
          ) : null}
          {/* Plan C9 (F8): the recent questions are a list named by the heading above it; no empty list. */}
          {historyQuery.data?.length ? (
            <ul aria-labelledby={historyHeadingId} className="stack citation-list">
              {historyQuery.data.map(renderHistoryItem)}
            </ul>
          ) : null}
          {historyQuery.data?.length === 0 && !historyQuery.isError && historyQuery.fetchStatus === "idle" ? (
            <p className="muted">No saved Q&A yet for this lesson.</p>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
