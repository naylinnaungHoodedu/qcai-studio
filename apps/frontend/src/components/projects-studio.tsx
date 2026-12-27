"use client";

import { useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";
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
import { AttemptName, SentTime } from "@/components/attempt-name";
import { KeptText } from "@/components/kept-text";
import { actionError, ignoreHeldKey, LiveStatus, ReadFailure, useKeptFocus, useSingleRun } from "@/components/live-status";
import { LocalTime } from "@/components/local-time";
import { ListPlaceholder } from "@/components/page-state";
import { ReadWaiting } from "@/components/read-waiting";
import { SteadyFocus } from "@/components/steady-focus";
import {
  Attempt,
  attemptsNow,
  attemptState,
  isUnknown,
  listNow,
  ListQuery,
  listRead,
  markAttempt,
  newAttemptNote,
  noteFailure,
  readList,
  useAttempts,
} from "@/lib/attempts";
import { ApiError } from "@/lib/api-errors";
import { hasNewerEntries, keepNewerEntries } from "@/lib/newer-entries";
import { firstShownAt, PageRead } from "@/lib/page-read";
import {
  afterFailure,
  afterListed,
  draftOf,
  emptied,
  emptySubmission,
  isEmpty,
  newFormNumber,
  projectEntries,
  ProjectForm,
  projectText,
} from "@/lib/project-form";
import { formatProjectAuthorLabel, SEEDED_DEMO_DISCLOSURE } from "@/lib/seeded-demo";
import { ProjectBrief, ProjectSubmission, RealtimeFeedback, ReviewQueueItem } from "@/lib/types";


type ProjectsStudioProps = {
  initialCatalog: ProjectBrief[];
  pageRead: PageRead;
};

type ReviewDraft = {
  feedback: string;
  rubric_scores: Record<string, number>;
};

// A review that the learner has started. It stays when the queue drops the submission, so it has what its card needs then:
// nothing of what the other learner wrote, and the ids of the cards before it, for its place.
type ReviewForm = {
  form_number: number;
  draft: ReviewDraft;
  item: Pick<ReviewQueueItem, "submission_id" | "project_title" | "rubric">;
  before: number[];
};

// A check of one draft of one project. Without a result it has failed.
type Coaching = { project_slug: string; draft: string; result: RealtimeFeedback | null };

// The keys of what was sent. Each entry has the whole form that was sent, so it can come back after a failure.
const SUBMISSIONS = ["project-submission"];
const REVIEWS = ["peer-review"];

// For a project that has no form now: no text is the same as this one.
const NO_FORM = emptySubmission(undefined, 0);

// The API's refusal, before another sentence.
function asSentence(text: string): string {
  return text.replace(/[^.!?]$/, "$&.");
}

// With its submission: two reviews can have the same words and scores, and are still two texts.
function reviewEntries({ draft, item }: ReviewForm): object {
  return { ...draft, submission_id: item.submission_id };
}

function scoresText({ draft, item }: ReviewForm): string {
  return item.rubric.map(({ id, label }) => `${label} ${draft.rubric_scores[id] ?? 3}`).join(", ");
}

function buildInitialReviewDraft(item: Pick<ReviewQueueItem, "rubric">): ReviewDraft {
  return {
    feedback: "",
    rubric_scores: Object.fromEntries(item.rubric.map((criterion) => [criterion.id, 3])),
  };
}

export function ProjectsStudio({ initialCatalog, pageRead }: ProjectsStudioProps) {
  const queryClient = useQueryClient();
  // What was sent from this browser tab, also on an earlier visit to this page.
  const projectRuns = useAttempts<ProjectForm, ProjectSubmission>(SUBMISSIONS);
  const reviewRuns = useAttempts<ReviewForm, unknown>(REVIEWS);
  function runsOf(projectSlug: string, runs = projectRuns) {
    return runs.filter((run) => run.sent.project_slug === projectSlug);
  }
  function projectState(projectSlug: string, runs = projectRuns, list: ListQuery<ProjectSubmission> = submissionsQuery) {
    return attemptState(runsOf(projectSlug, runs), forms[projectSlug] ?? NO_FORM, listRead(list), projectEntries);
  }
  // For a press: the attempts and the list as they are now. Both can have changed since React has drawn the page.
  function projectStateNow(projectSlug: string) {
    const list = listNow<ProjectSubmission>(queryClient, ["project-submissions", pageRead.id]);
    return projectState(projectSlug, attemptsNow(queryClient, SUBMISSIONS), list);
  }
  // What a new form of a project starts with: the text of a failed submission, if there is one.
  function failedText(projectSlug: string): ProjectForm | undefined {
    return attemptState(runsOf(projectSlug), undefined, { isReading: false, startedStep: 0 }, projectEntries).form;
  }
  function startForm(project: ProjectBrief | undefined): ProjectForm {
    return (project && failedText(project.slug)) ?? emptySubmission(project);
  }
  // One form for each project that the learner has written for, so that a text stays when another project is chosen.
  const [forms, setForms] = useState<Record<string, ProjectForm>>(() => {
    const form = startForm(initialCatalog[0]);
    return { [form.project_slug]: form };
  });
  const [shownSlug, setShownSlug] = useState(initialCatalog[0]?.slug ?? "");
  const submission = forms[shownSlug];
  function changeForm(projectSlug: string, change: (current: ProjectForm) => ProjectForm) {
    setForms((current) => (current[projectSlug] ? { ...current, [projectSlug]: change(current[projectSlug]) } : current));
  }
  const changeSubmission = (change: (current: ProjectForm) => ProjectForm) => changeForm(shownSlug, change);
  const [coaching, setCoaching] = useState<Coaching | null>(null);
  // Counts the drafts, so that an answer can tell whether its own draft is still the newest.
  const draftNumber = useRef(0);
  const submitButton = useRef<HTMLButtonElement>(null);
  const [reviewForms, setReviewForms] = useState<Record<number, ReviewForm>>({});
  const [studioHeading, rememberStudioFocus] = useKeptFocus<HTMLHeadingElement>();
  const [catalogHeading, rememberCatalogFocus] = useKeptFocus<HTMLHeadingElement>();
  const [submissionsHeading, rememberSubmissionsFocus] = useKeptFocus<HTMLHeadingElement>();
  const [queueHeading, rememberQueueFocus] = useKeptFocus<HTMLHeadingElement>();

  // Only the catalog came with this page. Start the two private reads independently in the browser.
  const catalogQuery = useQuery({
    queryKey: ["project-catalog", pageRead.id],
    queryFn: fetchProjectCatalog,
    initialData: initialCatalog,
    initialDataUpdatedAt: firstShownAt(pageRead),
  });
  const submissionsQuery = useQuery({
    queryKey: ["project-submissions", pageRead.id],
    queryFn: () => readList(() => fetchMyProjectSubmissions()),
  });
  const queueQuery = useQuery({
    queryKey: ["project-review-queue", pageRead.id],
    queryFn: () => readList(() => fetchProjectReviewQueue()),
  });
  const queue = queueQuery.data?.items ?? [];
  // Each submission takes one review from a learner, but the queue still has it until it is read again.
  const lastReview = reviewRuns.at(-1);
  const isSendingReview = reviewRuns.some((run) => run.status === "pending");
  const acceptedReviews = reviewRuns.filter((run) => run.status === "success");
  const isAccepted = (submissionId: number) => acceptedReviews.some((run) => run.sent.item.submission_id === submissionId);
  const [acceptedBefore] = useState(acceptedReviews.length);
  // At the success the form goes, but not when the learner has changed it since the sending.
  const [acceptedSeen, setAcceptedSeen] = useState(acceptedReviews.length);
  if (acceptedSeen !== acceptedReviews.length) {
    setAcceptedSeen(acceptedReviews.length);
    for (const { sent } of acceptedReviews.slice(acceptedSeen)) {
      const form = reviewForms[sent.item.submission_id];
      if (form && !hasNewerEntries(form.draft, sent.draft)) {
        dropReviewForm(sent.item.submission_id);
      }
    }
  }
  function reviewState(submissionId: number, runs = reviewRuns, list: ListQuery<ReviewQueueItem> = queueQuery) {
    const attempts = runs.filter((run) => run.sent.item.submission_id === submissionId);
    // A duplicate answers whether this learner can send, not which text arrived. Removing the text does not reopen it.
    const duplicate = attempts.find(isAlreadyReviewed);
    const isOpen = !duplicate && (list.data?.items ?? []).some((item) => item.submission_id === submissionId);
    const state = attemptState(attempts, reviewForms[submissionId], { ...listRead(list), isOpen }, reviewEntries);
    return { ...state, duplicate, unresolved: duplicate ? [] : state.unresolved };
  }
  // The learner's own texts: what is in the forms now, and what a failed review had where no newer text was started.
  const ownReviews: Record<number, ReviewForm> = { ...reviewForms };
  for (const { sent } of reviewRuns) {
    const { form } = reviewState(sent.item.submission_id);
    if (form) {
      ownReviews[sent.item.submission_id] = form;
    }
  }

  const available = queue.filter((item) => !reviewState(item.submission_id).duplicate);
  const waitingReviews = available.filter((item) => !isAccepted(item.submission_id));
  // `peer` is the queue's own item, with what the other learner wrote. It is missing once the queue has dropped it.
  const shownReviews: Array<ReviewForm["item"] & { peer?: ReviewQueueItem }> = available
    .filter((item) => waitingReviews.includes(item) || ownReviews[item.submission_id])
    .map((item) => ({ ...item, peer: item }));
  // A card that only the learner's own text keeps stays behind the nearest card that was before it.
  for (const { item, before } of Object.values(ownReviews)) {
    if (!shownReviews.some((shown) => shown.submission_id === item.submission_id)) {
      shownReviews.splice(shownReviews.findLastIndex((shown) => before.includes(shown.submission_id)) + 1, 0, item);
    }
  }

  // The retractions and the submissions that the API has accepted. Their answers win over the list, which can be older: its
  // refresh can be slow, and it can fail.
  const retractions = useMutationState({
    filters: { mutationKey: ["project-retraction"] },
    select: ({ state }) => ({
      id: state.variables as number,
      pending: state.status === "pending",
      isPaused: state.isPaused,
      answer: state.data as ProjectSubmission | undefined,
    }),
  });
  const retracting = retractions.find((run) => run.pending);
  const retractingId = retracting?.id;
  const accepted = projectRuns.flatMap((run) => (run.answer ? [run.answer] : []));
  const listed = submissionsQuery.data?.items ?? [];
  // The API numbers the submissions in their order. One that the list lacks is new only when it is after all of the list;
  // an older one has left the list, because the API gives the newest ones only.
  const missing = accepted.filter((made) => listed.every((item) => item.id < made.id)).sort((a, b) => b.id - a.id);
  const shownSubmissions = [...missing, ...listed].map((item) => {
    const answer = retractions.find((run) => run.id === item.id && run.answer)?.answer;
    return answer ? { ...item, status: answer.status } : item;
  });

  // Before the first catalog there was no form, so its first project is the choice.
  const catalog = catalogQuery.data ?? [];
  if (!shownSlug && catalog.length) {
    setForms({ [catalog[0].slug]: startForm(catalog[0]) });
    setShownSlug(catalog[0].slug);
  }
  // Never another project than the form's own: a text that was written for one must not be sent to another.
  const selectedProject = catalog.find((project) => project.slug === submission.project_slug);
  const hasLeftCatalog = submission.project_slug !== "" && !selectedProject;
  const selectedSlug = selectedProject?.slug;
  const selectedTitle = selectedProject?.title;
  const draft = draftOf(submission);

  const shownState = projectState(submission.project_slug);
  const isSubmitting = shownState.running !== undefined;
  // Only when a failure arrives, also one of an earlier visit. A learner who empties a field later is about to write there.
  const failedRuns = projectRuns.filter((run) => run.status === "error");
  const [failuresSeen, setFailuresSeen] = useState(() => failedRuns.map((run) => run.id));
  const newFailures = failedRuns.filter((run) => !failuresSeen.includes(run.id));
  if (newFailures.length) {
    setFailuresSeen([...failuresSeen, ...newFailures.map((run) => run.id)]);
    for (const { sent } of newFailures) {
      changeForm(sent.project_slug, (current) => afterFailure(current, sent));
    }
  }
  // The latest attempt of each project comes last.
  const sentSlugs = [...new Set(projectRuns.map((run) => run.sent.project_slug).reverse())].reverse();
  const isInCatalog = (projectSlug: string) => catalog.some((project) => project.slug === projectSlug);
  // Failed texts that no form shows, and that a choice of their project cannot bring back without a loss.
  const keptRuns = sentSlugs.filter((slug) => slug === shownSlug || !isInCatalog(slug)).flatMap((slug) => projectState(slug).kept);
  // Texts for a project that has left the catalog, after the learner chose another one.
  const leftForms = Object.values(forms).filter(
    (form) => form !== submission && !isEmpty(form) && !isInCatalog(form.project_slug),
  );
  // The successes that the page no longer names. Those of an earlier visit are in the list.
  const [quietRuns, setQuietRuns] = useState(() => succeededRuns());
  function succeededRuns(): number[] {
    return projectRuns.filter((run) => run.status === "success").map((run) => run.id);
  }

  // Coaching is about one draft of one project. A draft that was submitted as a whole keeps its own while the form is empty.
  const lastRun = runsOf(submission.project_slug).at(-1);
  const wasSubmitted =
    lastRun?.status === "success" &&
    lastRun.sent.form_number === submission.form_number &&
    draftOf(lastRun.sent) === coaching?.draft &&
    draft === draftOf(emptied(submission));
  const isCoached = coaching?.project_slug === submission.project_slug && (coaching.draft === draft || wasSubmitted);
  const liveFeedback = isCoached ? coaching.result : null;
  const isUnchecked = isCoached && !coaching.result && !wasSubmitted;

  const publicSubmissionCount = catalog.reduce((total, project) => total + project.submitted_count, 0);
  const publicReviewCount = catalog.reduce((total, project) => total + project.peer_reviews_received, 0);

  const liveFeedbackMutation = useMutation({
    mutationFn: ({ content, projectSlug }: { content: string; projectSlug: string }) =>
      requestRealtimeFeedback({ context_type: "project_submission", content, project_slug: projectSlug }),
  });
  // The mutation is a new object on every render. Its mutate function stays the same, so an effect can depend on it.
  const { mutate: requestLiveFeedback } = liveFeedbackMutation;

  const submitMutation = useMutation({
    mutationKey: SUBMISSIONS,
    // Without a time limit: the page must know what it has sent.
    gcTime: Infinity,
    mutationFn: (form: ProjectForm) =>
      createProjectSubmission({
        project_slug: form.project_slug,
        title: form.title,
        solution_summary: form.solution_summary,
        implementation_notes: form.implementation_notes,
        confidence_level: form.confidence_level,
      }),
    onMutate: newAttemptNote,
    // After a lost answer only a new list can show if the submission has arrived. A read that is already on its way is
    // stopped: it is too old for that, and a page that is shown again would wait for it and start no other.
    onError: (_, __, note) => {
      noteFailure(note);
      void queryClient.cancelQueries({ queryKey: ["project-submissions"] });
      void queryClient.invalidateQueries({ queryKey: ["project-submissions"] });
    },
    onSuccess: (_, form) => {
      // A form that the learner has started since then stays as it is.
      changeForm(form.project_slug, (current) =>
        current.form_number === form.form_number ? keepNewerEntries(current, form, emptied(form)) : current,
      );
      void queryClient.invalidateQueries({ queryKey: ["project-catalog"] });
      void queryClient.invalidateQueries({ queryKey: ["project-submissions"] });
      void queryClient.invalidateQueries({ queryKey: ["project-review-queue"] });
    },
  });

  const reviewMutation = useMutation({
    mutationKey: REVIEWS,
    // Without a time limit: an accepted review must not be offered again.
    gcTime: Infinity,
    mutationFn: ({ item, draft }: ReviewForm) =>
      submitPeerReview({ submission_id: item.submission_id, rubric_scores: draft.rubric_scores, feedback: draft.feedback }),
    onMutate: newAttemptNote,
    // The queue is read anew, as the list of submissions above.
    onError: (_, sent, note) => {
      noteFailure(note);
      const id = sent.item.submission_id;
      setReviewForms((current) =>
        current[id] && hasNewerEntries(current[id].draft, sent.draft)
          ? { ...current, [id]: { ...current[id], form_number: newFormNumber() } }
          : current,
      );
      void queryClient.cancelQueries({ queryKey: ["project-review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["project-review-queue"] });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["project-submissions"] });
      void queryClient.invalidateQueries({ queryKey: ["project-review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["project-catalog"] });
    },
  });

  const retractMutation = useMutation({
    mutationKey: ["project-retraction"],
    // Without a time limit: an accepted retraction must not be offered again.
    gcTime: Infinity,
    mutationFn: (submissionId: number) => retractProjectSubmission(submissionId),
    // After a lost answer only a new list can show if the retraction was done.
    onError: () => void queryClient.invalidateQueries({ queryKey: ["project-submissions"] }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["project-submissions"] });
      void queryClient.invalidateQueries({ queryKey: ["project-review-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["project-catalog"] });
    },
  });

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
              setCoaching({ project_slug: selectedSlug, draft, result });
            }
          },
          onError: () => {
            if (draftNumber.current === number) {
              setCoaching({ project_slug: selectedSlug, draft, result: null });
            }
          },
        },
      );
    }, 650);
    return () => window.clearTimeout(timer);
  }, [draft, selectedSlug, selectedTitle, requestLiveFeedback]);

  function selectProject(project: ProjectBrief) {
    if (project.slug === shownSlug) {
      return;
    }
    startTransition(() => {
      setForms((current) => {
        const { [shownSlug]: left, ...others } = current;
        // What was sent and is not answered with a success is kept with its attempt, so the form keeps only other text.
        const sent = shownState.running?.sent ?? failedText(shownSlug);
        const isSent = sent && !hasNewerEntries(left, sent);
        const kept = isSent || isEmpty(left) ? others : current;
        return { ...kept, [project.slug]: kept[project.slug] ?? startForm(project) };
      });
      setShownSlug(project.slug);
      setCoaching(null);
      setQuietRuns(succeededRuns());
    });
  }

  // `again` is the learner's own choice to send after an unknown outcome.
  function submitProject(again: boolean) {
    const { can } = projectStateNow(submission.project_slug);
    if (selectedProject && (can === "send" || (again && can === "choose"))) {
      if (again) {
        submitButton.current?.focus({ preventScroll: true });
      }
      submitMutation.mutate(submission);
    }
  }

  function handleSubmission(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    submitProject(false);
  }

  // The learner has found this one submission in the list. Any other one stays as it is.
  function closeListed(run: Attempt<ProjectForm, unknown>) {
    const { id, sent } = run;
    if (!projectStateNow(sent.project_slug).findable.some((found) => found.id === id)) {
      return;
    }
    submitButton.current?.focus({ preventScroll: true });
    markAttempt(queryClient, SUBMISSIONS, run, "listed", projectEntries);
    const { lastFailed } = projectStateNow(sent.project_slug);
    const isLatest = !(lastFailed && lastFailed.id > id);
    changeForm(sent.project_slug, (current) => afterListed(current, sent, isLatest));
    setQuietRuns(succeededRuns());
  }

  // What the form says after a submission: about the shown project first, then about the others, by their names. A failure
  // and a wait for a connection are always told, the success of another project only when there is nothing to say about the
  // shown one.
  function submissionStatus(): string | null {
    const told = sentSlugs.flatMap((slug) => {
      const { running, lastFailed } = projectState(slug);
      if (running) {
        return running.isPaused ? [running] : [];
      }
      const run = lastFailed ?? runsOf(slug).at(-1);
      // Nothing can be done any more for a project that has left the catalog, once its text is removed.
      const isTold = lastFailed ? !lastFailed.mark || isInCatalog(slug) : run?.status === "success" && !quietRuns.includes(run.id);
      return run && isTold ? [run] : [];
    });
    const shown = told.filter((run) => run.sent.project_slug === shownSlug);
    const others = told.filter((run) => !shown.includes(run) && (!shown.length || run.status !== "success"));
    const texts = [...shown, ...others].map(runStatus);
    return texts.map((text, index) => (index < texts.length - 1 ? asSentence(text) : text)).join(" ") || null;
  }

  function runStatus(run: (typeof projectRuns)[number]): string {
    const { sent, error } = run;
    if (run.isPaused) {
      return `Waiting for a connection to send your submission for "${sent.project_title}". Keep this tab open.`;
    }
    const isShown = sent.project_slug === shownSlug;
    const earlier = `Your submission for "${sent.project_title}"`;
    if (run.status === "success") {
      if (sent.form_number !== submission.form_number) {
        return `${earlier} was sent.`;
      }
      return !isEmpty(submission)
        ? "Your project was submitted as you sent it. The entries that you changed since then are not submitted yet."
        : "Your project was submitted.";
    }
    const { unresolved, kept } = projectState(sent.project_slug);
    const isInForm = isShown && !run.mark && !kept.includes(run);
    const place = run.mark || (isInForm && isEmpty(submission))
      ? ""
      : isInForm
        ? "Your text is still here."
        : isShown || !isInCatalog(sent.project_slug)
          ? "Its text is below."
          : "Choose that project to get its text back.";
    const refusal = actionError(error, "");
    const refused = isInForm ? refusal : `${earlier} was refused. ${refusal}`;
    if (!unresolved.length) {
      return isInForm ? refused : `${asSentence(refused)} ${place}`;
    }
    const outcome = isUnknown(run)
      ? `${isInForm ? "Your project" : earlier} may not have arrived.`
      : `${asSentence(refused)} But an earlier try may have arrived.`;
    const next = submissionsQuery.isFetching
      ? "Your submissions are being loaded again."
      : submissionsQuery.isError || submissionsQuery.isPaused
        ? "Your submissions could not be loaded again. If you submit again now, your work may be there twice."
        : 'Look for it under "Submitted evidence" first, and submit again only if it is not there.';
    return [outcome, isShown && !hasLeftCatalog ? next : "", place].filter(Boolean).join(" ");
  }

  function dropReviewForm(submissionId: number) {
    setReviewForms((current) => {
      const next = { ...current };
      delete next[submissionId];
      return next;
    });
  }

  function reviewForm({ submission_id, project_title, rubric }: ReviewForm["item"], draft: ReviewDraft): ReviewForm {
    const ids = shownReviews.map((shown) => shown.submission_id);
    return {
      form_number: ownReviews[submission_id]?.form_number ?? newFormNumber(),
      draft,
      item: { submission_id, project_title, rubric },
      before: ids.slice(0, ids.indexOf(submission_id)),
    };
  }

  function changeReview(item: ReviewForm["item"], draft: ReviewDraft) {
    const form = reviewForm(item, draft);
    setReviewForms((current) => ({ ...current, [item.submission_id]: form }));
  }

  // The queue drops a submission that the learner has reviewed. So after an unknown outcome, a queue that was read again and
  // still has it allows another try. Without that queue it is the learner's own choice (`again`).
  function sendReview(item: ReviewForm["item"], draft: ReviewDraft, again = false) {
    // As they are now, as in projectStateNow.
    const runs = attemptsNow<ReviewForm, unknown>(queryClient, REVIEWS);
    const queueNow = listNow<ReviewQueueItem>(queryClient, ["project-review-queue", pageRead.id]);
    const { can } = reviewState(item.submission_id, runs, queueNow);
    if (!runs.some((run) => run.status === "pending") && (can === "send" || (again && can === "choose"))) {
      const form = reviewForm(item, draft);
      setReviewForms((current) => ({ ...current, [item.submission_id]: form }));
      reviewMutation.mutate(form);
    }
  }

  // Removes the text in the card's own field. A text that is kept beside it stays, and what became of a review stays unknown.
  function removeReview(submissionId: number) {
    const { kept } = reviewState(submissionId);
    // Of equal texts only one is shown, so the others stay with it.
    const isKept = ({ sent }: Attempt<ReviewForm, unknown>) =>
      kept.some((other) => !hasNewerEntries(reviewEntries(other.sent), reviewEntries(sent)));
    dropReviewForm(submissionId);
    for (const run of reviewRuns) {
      if (run.sent.item.submission_id === submissionId && !isKept(run)) {
        markAttempt(queryClient, REVIEWS, run, "text removed", reviewEntries);
      }
    }
  }

  function isAlreadyReviewed({ error }: Attempt<ReviewForm, unknown>): boolean {
    return error instanceof ApiError && error.status === 400 && error.messageIsDetail
      && error.message === "You have already reviewed this submission.";
  }

  // What a review's card says below its field.
  function reviewStatus(submissionId: number, isWaiting: boolean): string | null {
    if (isAccepted(submissionId)) {
      return lastReview?.sent.item.submission_id === submissionId
        ? "Your review was sent. The changes that you made since then were not sent."
        : null;
    }
    const { running, lastFailed, unresolved, form, duplicate } = reviewState(submissionId);
    if (duplicate) return actionError(duplicate.error, "");
    const hasText = Boolean(form?.draft.feedback);
    if (running?.isPaused) {
      return "Waiting for a connection to send your review. Keep this tab open.";
    }
    if (running || !lastFailed) {
      return isWaiting || !queueQuery.data ? null : `The review queue no longer has this submission.${hasText ? " Your entries are still here." : ""}`;
    }
    const isRefused = !isUnknown(lastFailed);
    const refusal = actionError(lastFailed.error, "");
    if (!unresolved.length) {
      return isRefused ? refusal : hasText ? "Your review has not arrived so far. Your text is still here, so you can try again." : null;
    }
    const review = isRefused ? "an earlier try" : "your review";
    // A draft can return before this visit has a queue. Only a known list can tell us the item left.
    const outcome = !isWaiting && queueQuery.data
      ? `${review} may have been sent. The review queue no longer has this submission.`
      : queueQuery.isFetching
        ? `it is not known if ${review} was sent. The review queue is being loaded again.`
        : `it is not known if ${review} was sent, and the review queue could not be loaded again.`;
    const place = !hasText ? "" : isWaiting ? " Your text is still here." : " Your entries are still here.";
    return (isRefused ? `${asSentence(refusal)} But ${outcome}` : outcome[0].toUpperCase() + outcome.slice(1)) + place;
  }

  // Why a card has no Submit review.
  function closedReviewNote(submissionId: number): string {
    if (isAccepted(submissionId)) {
      return "This review was sent without your latest changes. You can review a submission only once.";
    }
    const { duplicate, unresolved } = reviewState(submissionId);
    if (!duplicate && !queueQuery.data) {
      return "Until the review queue loads, you cannot send this review.";
    }
    return unresolved.length
      ? "It is not known if this review was sent. You cannot send it again from here."
      : "You cannot send a review of this submission from here.";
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
            <strong>{queueQuery.data ? waitingReviews.length : "–"}</strong>
            <p>Review work from other learners and seeded audit fixtures to strengthen evaluation instincts.</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Live feedback</span>
            <strong>{liveFeedback?.signal ?? "ready"}</strong>
            <p>Draft analysis updates as your submission becomes more concrete.</p>
          </article>
        </div>
        {catalogQuery.isError || queueQuery.isError || catalogQuery.isPaused || queueQuery.isPaused ? (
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
            <ReadWaiting query={catalogQuery} what="the projects" />
            {catalogQuery.data?.length === 0 && !catalogQuery.isError && !catalogQuery.isPaused ? (
              <p className="muted">No projects are available yet.</p>
            ) : null}
            {catalog.map((project) => (
              <button
                className={`builder-scenario-card ${project.slug === submission.project_slug ? "is-selected" : ""}`}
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
              <h2 ref={studioHeading} tabIndex={-1}>
                {selectedProject?.title ?? (submission.project_title || "Select a project")}
              </h2>
            </div>
            {selectedProject ? <span className="score-pill">{selectedProject.estimated_hours}h</span> : null}
          </div>
          <LiveStatus>
            {hasLeftCatalog
              ? `"${submission.project_title}" is no longer in the project catalog${
                  isEmpty(submission) ? "" : ", so its text cannot be submitted or checked. The text stays here to copy"
                }. Choose a project to go on.`
              : null}
          </LiveStatus>
          {submission.project_slug ? (
            <>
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
                </>
              ) : null}
              <form
                autoComplete="off"
                className="stack"
                onChange={() => setQuietRuns(succeededRuns())}
                onKeyDown={ignoreHeldKey}
                onSubmit={handleSubmission}
              >
                <input
                  aria-label="Submission title"
                  value={submission.title}
                  onChange={(event) => changeSubmission((current) => ({ ...current, title: event.target.value }))}
                  placeholder="Submission title"
                />
                <textarea
                  aria-label="Solution summary"
                  className="note-input"
                  rows={6}
                  value={submission.solution_summary}
                  onChange={(event) => {
                    setCoaching(null);
                    changeSubmission((current) => ({ ...current, solution_summary: event.target.value }));
                  }}
                  placeholder="Describe the system design, decision boundary, or migration plan you are proposing."
                />
                <textarea
                  aria-label="Implementation notes"
                  className="note-input"
                  rows={6}
                  value={submission.implementation_notes}
                  onChange={(event) => {
                    setCoaching(null);
                    changeSubmission((current) => ({ ...current, implementation_notes: event.target.value }));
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
                      changeSubmission((current) => ({ ...current, confidence_level: Number(event.target.value) }))
                    }
                  />
                </label>
                <button
                  className="primary-button"
                  aria-disabled={shownState.can !== "send" || hasLeftCatalog}
                  ref={submitButton}
                  type="submit"
                >
                  {isSubmitting ? "Submitting..." : "Submit assignment"}
                </button>
                <LiveStatus>{submissionStatus()}</LiveStatus>
              </form>
              {/* Outside the form, so that Enter in a field is never this choice. While the list is read, the buttons stay
                  and do nothing, so that the focus stays too. */}
              {shownState.unresolved.length && !isSubmitting && selectedProject ? (
                <>
                  <div className="button-row">
                    <button
                      aria-disabled={shownState.can !== "choose"}
                      className="secondary-button"
                      onClick={() => submitProject(true)}
                      onKeyDown={ignoreHeldKey}
                      type="button"
                    >
                      {!shownState.isOtherText ? "Submit again" : isEmpty(submission) ? "Submit anyway" : "Submit the new text"}
                    </button>
                  </div>
                  {shownState.unresolved.map((run) => (
                    <div className="button-row" key={run.id}>
                      <p className="muted" id={`unresolved-${run.id}`}>
                        <AttemptName run={run} text={draftOf(run.sent).trim() || run.sent.title} />
                      </p>
                      <button
                        aria-describedby={`unresolved-${run.id}`}
                        aria-disabled={!shownState.findable.includes(run)}
                        className="secondary-button"
                        onClick={() => closeListed(run)}
                        onKeyDown={ignoreHeldKey}
                        type="button"
                      >
                        It is in the list
                      </button>
                    </div>
                  ))}
                </>
              ) : null}
            </>
          ) : null}
          {keptRuns.map((run) => (
            <KeptText
              key={run.id}
              note={
                <>
                  <SentTime run={run} />. {isUnknown(run) ? "It may have arrived. " : ""}Confidence level: {run.sent.confidence_level}.
                  It goes when a later submission of this project arrives.
                </>
              }
              onRemove={() => {
                rememberStudioFocus();
                markAttempt(queryClient, SUBMISSIONS, run, "text removed", projectEntries);
              }}
              text={projectText(run.sent)}
              title={`The text that you sent for "${run.sent.project_title}"`}
            />
          ))}
          {leftForms.map((form) => (
            <KeptText
              key={form.form_number}
              note={`Confidence level: ${form.confidence_level}. This project is no longer in the catalog.`}
              onRemove={() => {
                rememberStudioFocus();
                changeForm(form.project_slug, emptied);
              }}
              text={projectText(form)}
              title={`Your text for "${form.project_title}"`}
            />
          ))}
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
            {isUnchecked ? (
              <p className="muted">Automatic feedback could not be loaded. Change your draft to try again.</p>
            ) : null}
          </div>
        </section>
      </div>

      <SteadyFocus className="projects-grid">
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
                shownSubmissions.length
                  ? "Your submissions could not be refreshed. The last known list is shown."
                  : "Your submissions could not be loaded."
              }
            />
            <ReadWaiting query={submissionsQuery} what="your submissions" />
            {shownSubmissions.map((item) => (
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
                      aria-disabled={retractingId !== undefined}
                      onKeyDown={ignoreHeldKey}
                      onClick={() => {
                        rememberSubmissionsFocus();
                        if (retractingId === undefined) {
                          retract(item.id);
                        }
                      }}
                      type="button"
                    >
                      {retractingId === item.id ? "Retracting..." : "Retract submission"}
                    </button>
                  </div>
                ) : null}
                <LiveStatus>
                  {retractingId === item.id && retracting?.isPaused
                    ? "Waiting for a connection to retract this submission. Keep this tab open."
                    : retractMutation.variables !== item.id
                      ? null
                      : item.status === "retracted"
                        ? "Submission retracted."
                        : retractMutation.isError
                          ? actionError(retractMutation.error, "It is not known if this submission was retracted. You can try again.")
                          : null}
                </LiveStatus>
              </article>
            ))}
            {submissionsQuery.isSuccess && submissionsQuery.fetchStatus === "idle" && shownSubmissions.length === 0 ? (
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
                waitingReviews.length
                  ? "The review queue could not be refreshed. The last known list is shown."
                  : "The review queue could not be loaded."
              }
            />
            <ReadWaiting query={queueQuery} what="the review queue" />
            <LiveStatus>
              {lastReview?.status === "success" && acceptedReviews.length > acceptedBefore && !reviewForms[lastReview.sent.item.submission_id]
                ? "Your review was sent."
                : null}
            </LiveStatus>
            {shownReviews.map(({ peer, ...item }) => {
              const ownReview = ownReviews[item.submission_id];
              const reviewDraft = ownReview?.draft ?? buildInitialReviewDraft(item);
              const { running, can, unresolved, kept, isOtherText, duplicate } = reviewState(item.submission_id);
              // A review that is on its way keeps its button, so that the focus has a place when its card goes.
              const isWaiting = !isAccepted(item.submission_id) && (peer !== undefined || running !== undefined);
              return (
                <article className="project-submission-card" key={item.submission_id} tabIndex={-1}>
                  {peer ? (
                    <>
                      <strong>{peer.title}</strong>
                      <p className="muted">
                        {peer.project_title} | submitted by {formatProjectAuthorLabel(peer.author_handle)}
                      </p>
                      <p>{peer.solution_summary}</p>
                      <p className="muted">{peer.implementation_notes}</p>
                    </>
                  ) : (
                    <>
                      <strong>
                        {isAccepted(item.submission_id)
                          ? "Your own text and scores from a review that was sent"
                          : "Your own text and scores for a review"}
                      </strong>
                      <p className="muted">
                        {item.project_title} | The other learner&apos;s text is no longer shown here.
                      </p>
                    </>
                  )}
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
                            changeReview(item, {
                              ...reviewDraft,
                              rubric_scores: { ...reviewDraft.rubric_scores, [criterion.id]: Number(event.target.value) },
                            })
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
                    onFocus={rememberQueueFocus}
                    onChange={(event) => changeReview(item, { ...reviewDraft, feedback: event.target.value })}
                    placeholder="Give specific technical feedback tied to the rubric."
                  />
                  {!isWaiting ? (
                    <>
                      <p className="muted">
                        {closedReviewNote(item.submission_id)} Copy the text from here if you want to keep it. Your scores
                        here:{" "}
                        {scoresText({ ...ownReview, draft: reviewDraft, item })}.
                      </p>
                      <button
                        className="secondary-button"
                        onClick={() => {
                          rememberQueueFocus();
                          removeReview(item.submission_id);
                        }}
                        type="button"
                      >
                        Remove this text
                      </button>
                    </>
                  ) : (
                    <div className="button-row">
                      <button
                        className="secondary-button"
                        aria-disabled={isSendingReview || can !== "send"}
                        onKeyDown={ignoreHeldKey}
                        onClick={() => {
                          rememberQueueFocus();
                          sendReview(item, reviewDraft);
                        }}
                        type="button"
                      >
                        {running ? "Submitting..." : "Submit review"}
                      </button>
                      {unresolved.length && !running ? (
                        <button
                          className="secondary-button"
                          aria-disabled={isSendingReview || can !== "choose"}
                          onFocus={rememberQueueFocus}
                          onKeyDown={ignoreHeldKey}
                          onClick={() => {
                            rememberQueueFocus();
                            sendReview(item, reviewDraft, true);
                          }}
                          type="button"
                        >
                          {!isOtherText ? "Submit again anyway" : reviewDraft.feedback ? "Submit the new text anyway" : "Submit anyway"}
                        </button>
                      ) : null}
                    </div>
                  )}
                  {unresolved.length > 1 ? (
                    <ul className="goal-list">
                      {unresolved.map((run) => (
                        <li key={run.id}><AttemptName run={run} text={run.sent.draft.feedback} />. It may have been sent.</li>
                      ))}
                    </ul>
                  ) : null}
                  {kept.map((run) => (
                    <KeptText
                      key={run.id}
                      note={
                        <>
                          <SentTime run={run} />. {unresolved.includes(run) ? "It may have been sent. " : ""}Scores: {scoresText(run.sent)}.
                          {duplicate ? "Copy this text if you want to keep it." : "It goes when a review of this submission is sent."}
                        </>
                      }
                      onRemove={() => {
                        rememberQueueFocus();
                        markAttempt(queryClient, REVIEWS, run, "text removed", reviewEntries);
                      }}
                      text={run.sent.draft.feedback}
                      title={duplicate ? "Your earlier review text" : "The review that you sent before"}
                    />
                  ))}
                  <LiveStatus>{reviewStatus(item.submission_id, isWaiting)}</LiveStatus>
                </article>
              );
            })}
            {queueQuery.isSuccess && queueQuery.fetchStatus === "idle" && waitingReviews.length === 0 ? (
              <p className="muted">No peer submissions are waiting for review yet.</p>
            ) : null}
          </div>
        </section>
      </SteadyFocus>
    </div>
  );
}
