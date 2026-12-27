"use client";

import { useMemo, useState } from "react";

import { postAnalyticsEvent, recordQuizAttempt } from "@/lib/api";
import { feedbackFor, feedbackForAnswer, resultLabel } from "@/lib/quiz-feedback";
import { QuizAttemptResult, QuizQuestion } from "@/lib/types";
import { actionError, ignoreHeldKey } from "@/components/live-status";

// Plan Phase 4 B (R-42): the questions carry no answer key, and the panel computes no score. The server scores a saved
// attempt and returns its feedback; the model answer and rubric of each answered question come from that response.
// The feedback arrives after a network call, so the save result is announced in a live region (WCAG 2.1 4.1.3), and
// each question's input names its feedback (aria-describedby). The server's exact-match verdict is labelled as such for
// a short answer (resultLabel): only a choice item is called correct or not correct.
// The saved attempt keeps the answers that were submitted with it: the learner can change an answer after the save, or
// while it runs, and a verdict is shown only beside the answer it was given for (feedbackForAnswer).
export function QuizPanel({
  lessonSlug,
  questions,
}: {
  lessonSlug: string;
  questions: QuizQuestion[];
}) {
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedAttempt, setSavedAttempt] = useState<(QuizAttemptResult & { submitted: Record<string, string> }) | null>(null);

  const answeredCount = useMemo(() => {
    return questions.reduce((total, question) => {
      return total + (answers[question.id]?.trim() ? 1 : 0);
    }, 0);
  }, [answers, questions]);
  const hasFreeResponseQuestion = questions.some((question) => question.choices.length === 0);

  async function handleSaveAttempt() {
    if (!answeredCount || isSaving) {
      return;
    }
    setIsSaving(true);
    setSaveError(null);
    try {
      const result = await recordQuizAttempt(lessonSlug, answers);
      setSavedAttempt({ ...result, submitted: answers });
      void postAnalyticsEvent("quiz_attempt_saved", lessonSlug, {
        answered_count: answeredCount,
        question_count: questions.length,
        score: result.score,
      }).catch(() => null);
    } catch (error) {
      setSaveError(actionError(error, "We couldn't confirm whether this attempt was saved. Saving again may create another attempt."));
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <p className="eyebrow">Quiz</p>
          <h2>Exam-style check</h2>
        </div>
      </div>
      <div className="stack">
        {questions.map((question, index) => {
          const feedback = feedbackForAnswer(
            feedbackFor(question.id, savedAttempt),
            savedAttempt?.submitted[question.id],
            answers[question.id],
          );
          const feedbackId = `quiz-feedback-${question.id}`;
          const describedBy = feedback.state === "none" ? undefined : feedbackId;
          const result = resultLabel(question, feedback);
          return (
            <article className="quiz-card" key={question.id}>
              <p className="quiz-index">
                Question {index + 1} · {question.difficulty}
              </p>
              <h3>{question.prompt}</h3>
              {question.choices.length ? (
                <div className="choice-list">
                  {question.choices.map((choice) => (
                    <label className="choice-item" key={choice}>
                      <input
                        aria-describedby={describedBy}
                        autoComplete="off"
                        checked={answers[question.id] === choice}
                        name={question.id}
                        onChange={() =>
                          setAnswers((current) => ({
                            ...current,
                            [question.id]: choice,
                          }))
                        }
                        type="radio"
                      />
                      <span>{choice}</span>
                    </label>
                  ))}
                </div>
              ) : (
                <textarea
                  aria-describedby={describedBy}
                  aria-label={`Answer for question ${index + 1}: ${question.prompt}`}
                  autoComplete="off"
                  className="note-input"
                  onChange={(event) =>
                    setAnswers((current) => ({
                      ...current,
                      [question.id]: event.target.value,
                    }))
                  }
                  placeholder="Write your answer"
                  rows={4}
                  value={answers[question.id] ?? ""}
                />
              )}
              {result ? (
                <div className="quiz-result" id={feedbackId}>
                  <p>
                    <strong>{result}</strong>
                  </p>
                  <p>
                    <strong>Model answer:</strong> {feedback.answer}
                  </p>
                  {feedback.explanation ? <p className="muted">{feedback.explanation}</p> : null}
                </div>
              ) : null}
              {feedback.state === "unanswered" ? (
                <p className="muted" id={feedbackId}>
                  Answer this question and save an attempt to see its rubric.
                </p>
              ) : null}
              {feedback.state === "changed" ? (
                <p className="muted" id={feedbackId}>
                  Changed since the last save.
                </p>
              ) : null}
            </article>
          );
        })}
      </div>
      <div className="button-row">
        <button
          // Not disabled while it saves, because a disabled button loses the focus.
          aria-disabled={isSaving}
          className="primary-button"
          disabled={answeredCount === 0}
          onClick={() => void handleSaveAttempt()}
          onKeyDown={ignoreHeldKey}
          type="button"
        >
          {isSaving ? "Saving..." : "Save attempt"}
        </button>
        <div className="score-pill">Answered: {answeredCount} / {questions.length}</div>
      </div>
      {hasFreeResponseQuestion ? (
        <p className="muted">
          Short answers are scored on the server by exact match; use the model answer shown after saving for final judgment.
        </p>
      ) : null}
      <div aria-live="polite" role="status">
        {saveError ? <p className="muted">{saveError}</p> : null}
        {savedAttempt && !isSaving && !saveError ? (
          <p className="muted">
            Saved attempt #{savedAttempt.attempt_id}. Recorded score: {savedAttempt.score} / {questions.length}.
            {savedAttempt.feedback?.length ? " Feedback is shown under each question." : null}
          </p>
        ) : null}
      </div>
    </section>
  );
}
