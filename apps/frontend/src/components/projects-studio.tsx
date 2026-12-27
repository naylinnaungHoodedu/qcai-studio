"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { FormEvent, startTransition, useEffect, useRef, useState } from "react";

import {
  createProjectSubmission,
  fetchMyProjectSubmissions,
  fetchProjectCatalog,
  fetchProjectReviewQueue,
  retractProjectSubmission,
  requestRealtimeFeedback,
  submitPeerReview,
} from "@/lib/api";
import { ReadFailure, useKeptFocus } from "@/components/live-status";
import { ListPlaceholder } from "@/components/page-state";
import { ReadWaiting } from "@/components/read-waiting";
import { firstShownAt, PageRead } from "@/lib/page-read";
import { formatProjectAuthorLabel, SEEDED_DEMO_DISCLOSURE } from "@/lib/seeded-demo";
import { ProjectBrief, RealtimeFeedback, ReviewQueueItem } from "@/lib/types";


type ProjectsStudioProps = {
  initialCatalog: ProjectBrief[];
  pageRead: PageRead;
};

type ReviewDraft = {
  feedback: string;
  rubric_scores: Record<string, number>;
};

function toErrorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

function buildInitialReviewDraft(item: ReviewQueueItem): ReviewDraft {
  return {
    feedback: "",
    rubric_scores: Object.fromEntries(item.rubric.map((criterion) => [criterion.id, 3])),
  };
}

export function ProjectsStudio({ initialCatalog, pageRead }: ProjectsStudioProps) {
  const queryClient = useQueryClient();
  const [selectedProjectSlug, setSelectedProjectSlug] = useState(initialCatalog[0]?.slug ?? "");
  const [submission, setSubmission] = useState({
    title: initialCatalog[0] ? `${initialCatalog[0].title} submission` : "",
    solution_summary: "",
    implementation_notes: "",
    confidence_level: 3,
  });
  const [liveFeedback, setLiveFeedback] = useState<RealtimeFeedback | null>(null);
  const [liveFeedbackFailed, setLiveFeedbackFailed] = useState(false);
  // Counts the drafts, so that an answer can tell whether its own draft is still the newest.
  const draftNumber = useRef(0);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const [reviewForms, setReviewForms] = useState<Record<number, ReviewDraft>>({});

  const [submissionsHeading, rememberSubmissionsFocus] = useKeptFocus<HTMLHeadingElement>();
  const [queueHeading, rememberQueueFocus] = useKeptFocus<HTMLHeadingElement>();

  // The entries of this visit (lib/page-read.ts). Only the catalog comes with the page.
  const catalogQuery = useQuery({
    queryKey: ["project-catalog", pageRead.id],
    queryFn: fetchProjectCatalog,
    initialData: initialCatalog,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });
  const submissionsQuery = useQuery({
    queryKey: ["project-submissions", pageRead.id],
    queryFn: () => fetchMyProjectSubmissions(),
  });
  const queueQuery = useQuery({
    queryKey: ["project-review-queue", pageRead.id],
    queryFn: () => fetchProjectReviewQueue(),
  });

  const selectedProject = (catalogQuery.data ?? []).find((project) => project.slug === selectedProjectSlug) ?? catalogQuery.data?.[0];
  const selectedSlug = selectedProject?.slug;
  const selectedTitle = selectedProject?.title;
  const draft = `${submission.solution_summary}\n${submission.implementation_notes}`;
  const publicSubmissionCount = (catalogQuery.data ?? []).reduce((total, project) => total + project.submitted_count, 0);
  const publicReviewCount = (catalogQuery.data ?? []).reduce((total, project) => total + project.peer_reviews_received, 0);

  const liveFeedbackMutation = useMutation({
    mutationFn: ({ content, projectSlug }: { content: string; projectSlug: string }) =>
      requestRealtimeFeedback({ context_type: "project_submission", content, project_slug: projectSlug }),
  });
  // The mutation is a new object on every render. Its mutate function stays the same, so an effect can depend on it.
  const { mutate: requestLiveFeedback } = liveFeedbackMutation;

  const submitMutation = useMutation({
    mutationFn: () =>
      createProjectSubmission({
        project_slug: selectedProjectSlug,
        title: submission.title,
        solution_summary: submission.solution_summary,
        implementation_notes: submission.implementation_notes,
        confidence_level: submission.confidence_level,
      }),
    onSuccess: () => {
      setSubmissionError(null);
      setLiveFeedbackFailed(false);
      setSubmission({
        title: selectedProject ? `${selectedProject.title} submission` : "",
        solution_summary: "",
        implementation_notes: "",
        confidence_level: 3,
      });
      void queryClient.invalidateQueries({ queryKey: ["project-catalog"] });
      void queryClient.invalidateQueries({ queryKey: ["project-submissions"] });
      void queryClient.invalidateQueries({ queryKey: ["project-review-queue"] });
    },
    onError: (error) => {
      setSubmissionError(toErrorMessage(error, "Could not submit the project."));
    },
  });

  const reviewMutation = useMutation({
    mutationFn: ({ submissionId, draft }: { submissionId: number; draft: ReviewDraft }) =>
      submitPeerReview({
        submission_id: submissionId,
        rubric_scores: draft.rubric_scores,
        feedback: draft.feedback,
      }),
    onSuccess: (_, variables) => {
      setReviewForms((current) => {
        const next = { ...current };
        delete next[variables.submissionId];
        return next;
      });
      void queryClient.invalidateQueries({ queryKey: ["project-submissions"] });
      void queryClient.invalidateQueries({ queryKey: ["project-review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["project-catalog"] });
    },
  });

  const retractMutation = useMutation({
    mutationFn: (submissionId: number) => retractProjectSubmission(submissionId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["project-submissions"] });
      void queryClient.invalidateQueries({ queryKey: ["project-review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["project-catalog"] });
    },
  });

  // One check for each draft of a project, after a pause in typing. Only a changed draft starts another one.
  useEffect(() => {
    draftNumber.current += 1;
    const number = draftNumber.current;
    if (selectedSlug === undefined || draft.trim().length < 180) {
      return;
    }
    const timer = window.setTimeout(() => {
      requestLiveFeedback(
        { content: `${selectedTitle}\n${draft}`.trim(), projectSlug: selectedSlug },
        {
          onSuccess: (result) => {
            if (draftNumber.current === number) {
              setLiveFeedback(result);
            }
          },
          onError: () => {
            if (draftNumber.current === number) {
              setLiveFeedbackFailed(true);
            }
          },
        },
      );
    }, 650);
    return () => window.clearTimeout(timer);
  }, [draft, selectedSlug, selectedTitle, requestLiveFeedback]);

  function clearLiveFeedback() {
    setLiveFeedback(null);
    setLiveFeedbackFailed(false);
  }

  function selectProject(project: ProjectBrief) {
    // At once: an answer can arrive before React has drawn the other project.
    draftNumber.current += 1;
    startTransition(() => {
      setSelectedProjectSlug(project.slug);
      setSubmission({
        title: `${project.title} submission`,
        solution_summary: "",
        implementation_notes: "",
        confidence_level: 3,
      });
      clearLiveFeedback();
      setSubmissionError(null);
    });
  }

  function handleSubmission(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    submitMutation.mutate();
  }

  function reviewDraftFor(item: ReviewQueueItem): ReviewDraft {
    return reviewForms[item.submission_id] ?? buildInitialReviewDraft(item);
  }

  return (
    <div className="page-stack">
      <section className="section-block project-hero">
        <div className="section-heading">
          <p className="eyebrow">Applied learning</p>
          <h1>Hands-on projects and peer-reviewed assignments</h1>
          <p>
            Move beyond passive watching. Build design artifacts, get automatic feedback while drafting, and review peer
            submissions against explicit technical rubrics.
          </p>
        </div>
        <div className="analytics-metric-grid">
          <article className="metric-card emphasis-card">
            <span className="eyebrow">Public submissions</span>
            <strong>{publicSubmissionCount}</strong>
            <p>Visible project evidence now includes labeled seeded demo work for immediate evaluation.</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Public peer reviews</span>
            <strong>{publicReviewCount}</strong>
            <p>Rubric-backed review activity is visible before the first live learner submission arrives.</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Peer queue</span>
            <strong>{queueQuery.data?.length ?? "–"}</strong>
            <p>Review work from other learners and seeded audit fixtures to strengthen evaluation instincts.</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Live feedback</span>
            <strong>{liveFeedback?.signal ?? "ready"}</strong>
            <p>Draft analysis updates as your submission becomes more concrete.</p>
          </article>
        </div>
        <p className="muted">
          {SEEDED_DEMO_DISCLOSURE} Review the <Link href="/audit-fixtures">audit fixtures</Link> to trace the fictional
          personas behind any labeled seeded records.
        </p>
      </section>

      <div className="projects-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Project catalog</p>
              <h2>Pick a practical challenge</h2>
            </div>
          </div>
          <div className="stack">
            {catalogQuery.isLoading ? <ListPlaceholder label="Loading the project catalog..." /> : null}
            {(catalogQuery.data ?? []).map((project) => (
              <button
                className={`builder-scenario-card ${project.slug === selectedProjectSlug ? "is-selected" : ""}`}
                key={project.slug}
                onClick={() => selectProject(project)}
                type="button"
              >
                <span className="eyebrow">{project.difficulty}</span>
                <strong>{project.title}</strong>
                <p>{project.summary}</p>
                <p className="muted">
                  {project.estimated_hours}h | {project.submitted_count} submissions | {project.peer_reviews_received} peer reviews
                </p>
              </button>
            ))}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Submission studio</p>
              <h2>{selectedProject?.title ?? "Select a project"}</h2>
            </div>
            {selectedProject ? <span className="score-pill">{selectedProject.estimated_hours}h</span> : null}
          </div>
          {selectedProject ? (
            <>
              <p className="muted">{selectedProject.deliverable}</p>
              <div className="button-row">
                {selectedProject.linked_lessons.map((lessonSlug) => (
                  <Link className="secondary-button inline-action" href={`/lessons/${lessonSlug}`} key={lessonSlug}>
                    Review {lessonSlug}
                  </Link>
                ))}
              </div>
              <div className="stack">
                {selectedProject.rubric.map((criterion) => (
                  <article className="citation-card" key={criterion.id}>
                    <strong>{criterion.label}</strong>
                    <p>{criterion.description}</p>
                  </article>
                ))}
              </div>
              <form autoComplete="off" className="stack" onSubmit={handleSubmission}>
                <input
                  aria-label="Submission title"
                  value={submission.title}
                  onChange={(event) => setSubmission((current) => ({ ...current, title: event.target.value }))}
                  placeholder="Submission title"
                />
                <textarea
                  aria-label="Solution summary"
                  className="note-input"
                  rows={6}
                  value={submission.solution_summary}
                  onChange={(event) => {
                    clearLiveFeedback();
                    setSubmission((current) => ({ ...current, solution_summary: event.target.value }));
                  }}
                  placeholder="Describe the system design, decision boundary, or migration plan you are proposing."
                />
                <textarea
                  aria-label="Implementation notes"
                  className="note-input"
                  rows={6}
                  value={submission.implementation_notes}
                  onChange={(event) => {
                    clearLiveFeedback();
                    setSubmission((current) => ({ ...current, implementation_notes: event.target.value }));
                  }}
                  placeholder="Explain constraints, validation metrics, baselines, and failure triggers."
                />
                <label>
                  Confidence level
                  <input
                    type="range"
                    min={1}
                    max={5}
                    value={submission.confidence_level}
                    onChange={(event) =>
                      setSubmission((current) => ({ ...current, confidence_level: Number(event.target.value) }))
                    }
                  />
                </label>
                <button className="primary-button" disabled={submitMutation.isPending} type="submit">
                  {submitMutation.isPending ? "Submitting..." : "Submit assignment"}
                </button>
                {submissionError ? <p className="muted">{submissionError}</p> : null}
              </form>
            </>
          ) : null}
        </section>

        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Automatic draft feedback</p>
              <h2>Draft coaching</h2>
            </div>
          </div>
          {liveFeedback ? (
            <div className="stack">
              <article className="insight-card">
                <span className="eyebrow">{liveFeedback.signal}</span>
                {/* The API's confidence_label follows the draft's length. Nothing measures a confidence, so none is
                    shown. */}
                <h3>Suggested next steps</h3>
                <p>{liveFeedback.summary}</p>
                <ul className="goal-list">
                  {liveFeedback.recommended_actions.map((action) => (
                    <li key={action}>{action}</li>
                  ))}
                </ul>
              </article>
              {liveFeedback.suggested_resources.map((resource) => (
                <article className="citation-card" key={`${resource.href}-${resource.title}`}>
                  <strong>{resource.title}</strong>
                  <p className="muted">{resource.reason}</p>
                  <p>{resource.summary}</p>
                  <Link className="secondary-button inline-action" href={resource.href}>
                    Open resource
                  </Link>
                </article>
              ))}
            </div>
          ) : (
            <p className="muted">Start drafting the submission. Once the text is substantive, it is checked automatically against simple rules.</p>
          )}
          {/* On the page before any failure, so the text that arrives inside it is announced. */}
          <div aria-live="polite" role="status">
            {liveFeedbackFailed ? (
              <p className="muted">Automatic feedback could not be loaded. Change your draft to try again.</p>
            ) : null}
          </div>
        </section>
      </div>

      <div className="projects-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">My assignments</p>
              <h2 ref={submissionsHeading} tabIndex={-1}>
                Submitted evidence
              </h2>
            </div>
          </div>
          <div className="stack">
            <ReadFailure
              query={submissionsQuery}
              remember={rememberSubmissionsFocus}
              text={
                submissionsQuery.data
                  ? "Your submissions could not be refreshed. The last known list is shown."
                  : "Your submissions could not be loaded."
              }
            />
            <ReadWaiting query={submissionsQuery} what="your submissions" />
            {submissionsQuery.isLoading ? <ListPlaceholder label="Loading your submissions..." /> : null}
            {(submissionsQuery.data ?? []).map((item) => (
              <article className="project-submission-card" key={item.id}>
                <div className="panel-header">
                  <div>
                    <strong>{item.title}</strong>
                    <p className="muted">
                      {item.project_title} | {new Date(item.created_at).toLocaleString()}
                    </p>
                  </div>
                  <span className="score-pill">{item.average_peer_score ?? "No score yet"}</span>
                </div>
                <p>{item.solution_summary}</p>
                {item.ai_feedback_summary ? <p className="muted">Automatic feedback: {item.ai_feedback_summary}</p> : null}
                {item.ai_recommendations.length ? (
                  <ul className="goal-list">
                    {item.ai_recommendations.map((recommendation) => (
                      <li key={recommendation}>{recommendation}</li>
                    ))}
                  </ul>
                ) : null}
                <p className="muted">
                  {item.review_count} peer reviews recorded. Status: {item.status.replace("_", " ")}.
                </p>
                {item.status !== "retracted" ? (
                  <div className="button-row">
                    <button
                      className="secondary-button"
                      disabled={retractMutation.isPending}
                      onClick={() => retractMutation.mutate(item.id)}
                      type="button"
                    >
                      {retractMutation.isPending ? "Retracting..." : "Retract submission"}
                    </button>
                  </div>
                ) : null}
              </article>
            ))}
            {submissionsQuery.data?.length === 0 && !submissionsQuery.isError && submissionsQuery.fetchStatus === "idle" ? (
              <p className="muted">No project submissions yet. Submit one to create applied evidence for your skill graph.</p>
            ) : null}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Peer review</p>
              <h2 ref={queueHeading} tabIndex={-1}>
                Review queue
              </h2>
            </div>
          </div>
          <div className="stack">
            <ReadFailure
              query={queueQuery}
              remember={rememberQueueFocus}
              text={
                queueQuery.data
                  ? "The review queue could not be refreshed. The last known list is shown."
                  : "The review queue could not be loaded."
              }
            />
            <ReadWaiting query={queueQuery} what="the review queue" />
            {queueQuery.isLoading ? <ListPlaceholder label="Loading the review queue..." /> : null}
            {(queueQuery.data ?? []).map((item) => {
              const reviewDraft = reviewDraftFor(item);
              return (
                <article className="project-submission-card" key={item.submission_id}>
                  <strong>{item.title}</strong>
                  <p className="muted">
                    {item.project_title} | submitted by {formatProjectAuthorLabel(item.author_handle)}
                  </p>
                  <p>{item.solution_summary}</p>
                  <p className="muted">{item.implementation_notes}</p>
                  <div className="review-grid">
                    {item.rubric.map((criterion) => (
                      <label key={criterion.id}>
                        {criterion.label}
                        <input
                          type="range"
                          min={1}
                          max={5}
                          value={reviewDraft.rubric_scores[criterion.id] ?? 3}
                          onChange={(event) =>
                            setReviewForms((current) => ({
                              ...current,
                              [item.submission_id]: {
                                ...reviewDraft,
                                rubric_scores: {
                                  ...reviewDraft.rubric_scores,
                                  [criterion.id]: Number(event.target.value),
                                },
                              },
                            }))
                          }
                        />
                      </label>
                    ))}
                  </div>
                  <textarea
                    aria-label="Peer review feedback"
                    autoComplete="off"
                    className="note-input"
                    rows={4}
                    value={reviewDraft.feedback}
                    onChange={(event) =>
                      setReviewForms((current) => ({
                        ...current,
                        [item.submission_id]: {
                          ...reviewDraft,
                          feedback: event.target.value,
                        },
                      }))
                    }
                    placeholder="Give specific technical feedback tied to the rubric."
                  />
                  <button
                    className="secondary-button"
                    disabled={reviewMutation.isPending}
                    onClick={() => reviewMutation.mutate({ submissionId: item.submission_id, draft: reviewDraft })}
                    type="button"
                  >
                    {reviewMutation.isPending ? "Submitting..." : "Submit review"}
                  </button>
                </article>
              );
            })}
            {reviewMutation.isError ? (
              <p className="muted">{toErrorMessage(reviewMutation.error, "Could not submit the peer review.")}</p>
            ) : null}
            {retractMutation.isError ? (
              <p className="muted">{toErrorMessage(retractMutation.error, "Could not retract the submission.")}</p>
            ) : null}
            {queueQuery.data?.length === 0 && !queueQuery.isError && queueQuery.fetchStatus === "idle" ? (
              <p className="muted">No peer submissions are waiting for review yet.</p>
            ) : null}
          </div>
        </section>
      </div>
    </div>
  );
}
