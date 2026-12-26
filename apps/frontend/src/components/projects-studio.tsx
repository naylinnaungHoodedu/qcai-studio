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
import { actionError, ignoreHeldKey, LiveStatus, ReadFailure, useKeptFocus, useSingleRun } from "@/components/live-status";
import { LocalTime } from "@/components/local-time";
import { ListPlaceholder } from "@/components/page-state";
import { hasNewerEntries, keepNewerEntries } from "@/lib/newer-entries";
import { firstShownAt, PageRead } from "@/lib/page-read";
import { formatProjectAuthorLabel, SEEDED_DEMO_DISCLOSURE } from "@/lib/seeded-demo";
import { ProjectBrief, ProjectSubmission, RealtimeFeedback, ReviewQueueItem } from "@/lib/types";


type ProjectsStudioProps = {
  initialCatalog: ProjectBrief[];
  initialSubmissions: ProjectSubmission[];
  initialQueue: ReviewQueueItem[];
  pageRead: PageRead;
};

type ReviewDraft = {
  feedback: string;
  rubric_scores: Record<string, number>;
};

function emptySubmission(project: ProjectBrief | undefined) {
  return {
    project_slug: project?.slug ?? "",
    title: project ? `${project.title} submission` : "",
    solution_summary: "",
    implementation_notes: "",
    confidence_level: 3,
  };
}

function buildInitialReviewDraft(item: ReviewQueueItem): ReviewDraft {
  return {
    feedback: "",
    rubric_scores: Object.fromEntries(item.rubric.map((criterion) => [criterion.id, 3])),
  };
}

export function ProjectsStudio({ initialCatalog, initialSubmissions, initialQueue, pageRead }: ProjectsStudioProps) {
  const queryClient = useQueryClient();
  // The form, with the project that it is for.
  const [submission, setSubmission] = useState(() => emptySubmission(initialCatalog[0]));
  const selectedProjectSlug = submission.project_slug;
  // True when the learner chose another project while a submission was running: its text has then left the form.
  const [sentTextGone, setSentTextGone] = useState(false);
  const [liveFeedback, setLiveFeedback] = useState<RealtimeFeedback | null>(null);
  const [liveFeedbackFailed, setLiveFeedbackFailed] = useState(false);
  // Counts the drafts, so that an answer can tell whether its own draft is still the newest.
  const draftNumber = useRef(0);
  const [reviewForms, setReviewForms] = useState<Record<number, ReviewDraft>>({});
  // Reviews that were sent while the learner still changed them. A submission takes one review from each learner, so the
  // queue drops the card; it stays here for the newer text, with the ids of the cards that were before it.
  const [reviewsWithNewerText, setReviewsWithNewerText] = useState<Array<{ item: ReviewQueueItem; before: number[] }>>([]);
  const [catalogHeading, rememberCatalogFocus] = useKeptFocus<HTMLHeadingElement>();
  const [submissionsHeading, rememberSubmissionsFocus] = useKeptFocus<HTMLHeadingElement>();
  const [queueHeading, rememberQueueFocus] = useKeptFocus<HTMLHeadingElement>();

  // The page's own read has its own entries (lib/page-read.ts).
  const catalogQuery = useQuery({
    queryKey: ["project-catalog", pageRead.id],
    queryFn: fetchProjectCatalog,
    initialData: initialCatalog,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });
  const submissionsQuery = useQuery({
    queryKey: ["project-submissions", pageRead.id],
    queryFn: () => fetchMyProjectSubmissions(),
    initialData: initialSubmissions,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });
  const queueQuery = useQuery({
    queryKey: ["project-review-queue", pageRead.id],
    queryFn: () => fetchProjectReviewQueue(),
    initialData: initialQueue,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });

  // A card that only the learner's newer text keeps stays behind the nearest card that was before it, so that the field in
  // which the learner is typing does not move.
  const shownReviews = [...(queueQuery.data ?? [])];
  for (const { item, before } of reviewsWithNewerText) {
    if (!shownReviews.some((shown) => shown.submission_id === item.submission_id)) {
      shownReviews.splice(shownReviews.findLastIndex((shown) => before.includes(shown.submission_id)) + 1, 0, item);
    }
  }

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
    mutationFn: ({ form, project }: { form: typeof submission; project: ProjectBrief }) =>
      createProjectSubmission({ ...form, project_slug: project.slug }),
    onMutate: () => setSentTextGone(false),
    onSuccess: (_, { form, project }) => {
      if (submission.project_slug === form.project_slug) {
        setLiveFeedbackFailed(false);
      }
      // A form that is now for another project stays as it is.
      setSubmission((current) =>
        current.project_slug === form.project_slug ? keepNewerEntries(current, form, emptySubmission(project)) : current,
      );
      void queryClient.invalidateQueries({ queryKey: ["project-catalog"] });
      void queryClient.invalidateQueries({ queryKey: ["project-submissions"] });
      void queryClient.invalidateQueries({ queryKey: ["project-review-queue"] });
    },
  });

  const reviewMutation = useMutation({
    mutationFn: ({ item, draft }: { item: ReviewQueueItem; draft: ReviewDraft; before: number[] }) =>
      submitPeerReview({
        submission_id: item.submission_id,
        rubric_scores: draft.rubric_scores,
        feedback: draft.feedback,
      }),
    onSuccess: (_, { item, draft, before }) => {
      if (hasNewerEntries(reviewDraftFor(item), draft)) {
        setReviewsWithNewerText((current) => [...current, { item, before }]);
      } else {
        dropReviewDraft(item.submission_id);
      }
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

  const submitProject = useSingleRun(submitMutation.mutate);
  const sendReview = useSingleRun(reviewMutation.mutate);
  const retract = useSingleRun(retractMutation.mutate);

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
      setSubmission(emptySubmission(project));
      clearLiveFeedback();
    });
    // A submission that still runs keeps its state: its button must not send it again.
    if (submitMutation.isPending) {
      setSentTextGone(true);
    } else {
      submitMutation.reset();
    }
  }

  function handleSubmission(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (selectedProject) {
      submitProject({ form: submission, project: selectedProject });
    }
  }

  // What the form says after a submission. An earlier project's outcome names that project.
  function submissionStatus(): string | null {
    const { error, isError, isSuccess, variables } = submitMutation;
    if (!variables || !(isError || isSuccess)) {
      return null;
    }
    const earlier = `Your submission for "${variables.project.title}"`;
    if (isSuccess) {
      if (sentTextGone) {
        return `${earlier} was sent.`;
      }
      return hasNewerEntries(submission, emptySubmission(variables.project))
        ? "Your project was submitted as you sent it. The entries that you changed since then are not submitted yet."
        : "Your project was submitted.";
    }
    if (!sentTextGone) {
      return actionError(error, "Your project may not be submitted. Your text is still here, so you can try again.");
    }
    const refusal = actionError(error, "");
    return refusal
      ? `${earlier} was refused, and its text is no longer in this form. ${refusal}`
      : `${earlier} may not have arrived. Its text is no longer in this form.`;
  }

  function reviewDraftFor(item: ReviewQueueItem): ReviewDraft {
    return reviewForms[item.submission_id] ?? buildInitialReviewDraft(item);
  }

  function dropReviewDraft(submissionId: number) {
    setReviewForms((current) => {
      const next = { ...current };
      delete next[submissionId];
      return next;
    });
  }

  function isReviewWithNewerText(submissionId: number | undefined): boolean {
    return reviewsWithNewerText.some(({ item }) => item.submission_id === submissionId);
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
            <strong>{queueQuery.data?.length ?? "Unknown"}</strong>
            <p>Review work from other learners and seeded audit fixtures to strengthen evaluation instincts.</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Live feedback</span>
            <strong>{liveFeedback?.signal ?? "ready"}</strong>
            <p>Draft analysis updates as your submission becomes more concrete.</p>
          </article>
        </div>
        {catalogQuery.isError || queueQuery.isError ? (
          <p className="muted">Some of these numbers could not be refreshed. The last known ones are shown.</p>
        ) : null}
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
              <h2 ref={catalogHeading} tabIndex={-1}>
                Pick a practical challenge
              </h2>
            </div>
          </div>
          <div className="stack">
            {catalogQuery.isLoading ? <ListPlaceholder label="Loading the project catalog..." /> : null}
            <ReadFailure
              query={catalogQuery}
              remember={rememberCatalogFocus}
              text={
                catalogQuery.data?.length
                  ? "The projects could not be refreshed. The last known list is shown."
                  : "The projects could not be loaded."
              }
            />
            {catalogQuery.data?.length === 0 && !catalogQuery.isError ? (
              <p className="muted">No projects are available yet.</p>
            ) : null}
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
              <form
                className="stack"
                onChange={() => {
                  if (submitMutation.isSuccess) {
                    submitMutation.reset();
                  }
                }}
                onKeyDown={ignoreHeldKey}
                onSubmit={handleSubmission}
              >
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
                <button className="primary-button" aria-disabled={submitMutation.isPending} type="submit">
                  {submitMutation.isPending ? "Submitting..." : "Submit assignment"}
                </button>
                <LiveStatus>{submissionStatus()}</LiveStatus>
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
            {submissionsQuery.isLoading ? <ListPlaceholder label="Loading your submissions..." /> : null}
            <ReadFailure
              query={submissionsQuery}
              remember={rememberSubmissionsFocus}
              text={
                submissionsQuery.data?.length
                  ? "Your submissions could not be refreshed. The last known list is shown."
                  : "Your submissions could not be loaded."
              }
            />
            {(submissionsQuery.data ?? []).map((item) => (
              <article className="project-submission-card" key={item.id} tabIndex={-1}>
                <div className="panel-header">
                  <div>
                    <strong>{item.title}</strong>
                    <p className="muted">
                      {item.project_title} | <LocalTime value={item.created_at} />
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
                      aria-disabled={retractMutation.isPending}
                      onKeyDown={ignoreHeldKey}
                      onClick={() => {
                        rememberSubmissionsFocus();
                        retract(item.id);
                      }}
                      type="button"
                    >
                      {retractMutation.isPending ? "Retracting..." : "Retract submission"}
                    </button>
                  </div>
                ) : null}
                <LiveStatus>
                  {retractMutation.variables !== item.id
                    ? null
                    : retractMutation.isSuccess
                      ? "Submission retracted."
                      : retractMutation.isError
                        ? actionError(retractMutation.error, "This submission may not be retracted. You can try again.")
                        : null}
                </LiveStatus>
              </article>
            ))}
            {submissionsQuery.data?.length === 0 && !submissionsQuery.isError ? (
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
            {queueQuery.isLoading ? <ListPlaceholder label="Loading the review queue..." /> : null}
            <ReadFailure
              query={queueQuery}
              remember={rememberQueueFocus}
              text={
                queueQuery.data?.length
                  ? "The review queue could not be refreshed. The last known list is shown."
                  : "The review queue could not be loaded."
              }
            />
            <LiveStatus>
              {reviewMutation.isSuccess && !isReviewWithNewerText(reviewMutation.variables.item.submission_id)
                ? "Your review was sent."
                : null}
            </LiveStatus>
            {shownReviews.map((item, index) => {
              const reviewDraft = reviewDraftFor(item);
              return (
                <article className="project-submission-card" key={item.submission_id} tabIndex={-1}>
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
                  {isReviewWithNewerText(item.submission_id) ? (
                    <>
                      <p className="muted">
                        This review was sent without your latest changes. You can review a submission only once. Copy the
                        text from here if you want to keep it.
                      </p>
                      <button
                        className="secondary-button"
                        onClick={() => {
                          rememberQueueFocus();
                          setReviewsWithNewerText((current) =>
                            current.filter((kept) => kept.item.submission_id !== item.submission_id),
                          );
                          dropReviewDraft(item.submission_id);
                        }}
                        type="button"
                      >
                        Remove this text
                      </button>
                    </>
                  ) : (
                    <button
                      className="secondary-button"
                      aria-disabled={reviewMutation.isPending}
                      onKeyDown={ignoreHeldKey}
                      onClick={() => {
                        rememberQueueFocus();
                        const before = shownReviews.slice(0, index).map((shown) => shown.submission_id);
                        sendReview({ item, draft: reviewDraft, before });
                      }}
                      type="button"
                    >
                      {reviewMutation.isPending ? "Submitting..." : "Submit review"}
                    </button>
                  )}
                  {/* Below the field: a text above the cards would move the field in which the learner is typing. */}
                  <LiveStatus>
                    {reviewMutation.variables?.item.submission_id !== item.submission_id
                      ? null
                      : reviewMutation.isError
                        ? actionError(
                            reviewMutation.error,
                            "Your review may not be sent. Your text is still here, so you can try again.",
                          )
                        : reviewMutation.isSuccess && isReviewWithNewerText(item.submission_id)
                          ? "Your review was sent. The changes that you made since then were not sent."
                          : null}
                  </LiveStatus>
                </article>
              );
            })}
            {queueQuery.data?.length === 0 && !queueQuery.isError ? (
              <p className="muted">No peer submissions are waiting for review yet.</p>
            ) : null}
          </div>
        </section>
      </div>
    </div>
  );
}
