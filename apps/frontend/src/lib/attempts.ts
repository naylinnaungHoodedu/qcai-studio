import { MutationStatus, QueryClient, QueryState, useMutationState } from "@tanstack/react-query";

import { ApiError } from "@/lib/api-errors";
import { hasNewerEntries } from "@/lib/newer-entries";

// What a page has sent. The entries are those of the learner's own query client: they stay when the learner leaves the page
// and returns, and they end with that client when another learner uses the tab. The mutations need gcTime: Infinity.
export type Attempt<Sent, Answer> = AttemptNote & {
  id: number;
  sent: Sent;
  sentAt: number;
  status: MutationStatus;
  // It waits for a connection and has not left the browser.
  isPaused: boolean;
  answer: Answer | undefined;
  error: unknown;
};

// What the page notes about an attempt, as the context of its mutation (onMutate: newAttemptNote, onError: noteFailure).
// `mark` is what the learner has said about it: its text may go, or it is in the list on the server.
type AttemptNote = { failedStep: number; mark?: "text removed" | "listed" };

// The order of events in this tab: each start of a list read and each failure takes the next number. A clock cannot give
// this order, because two events can have the same time and a clock can be set back.
let lastStep = 0;

export function nextStep(): number {
  lastStep += 1;
  return lastStep;
}

// Until the failure is noted, no list is newer than it.
export function newAttemptNote(): AttemptNote {
  return { failedStep: Infinity };
}

export function noteFailure(note: AttemptNote | undefined): void {
  if (note) {
    note.failedStep = nextStep();
  }
}

type Stored = ReturnType<ReturnType<QueryClient["getMutationCache"]>["findAll"]>[number];

function toAttempt<Sent, Answer>({ mutationId, state }: Stored): Attempt<Sent, Answer> {
  return {
    ...newAttemptNote(),
    ...(state.context as AttemptNote | undefined),
    id: mutationId,
    sent: state.variables as Sent,
    sentAt: state.submittedAt,
    status: state.status,
    isPaused: state.isPaused,
    answer: state.data as Answer | undefined,
    error: state.error,
  };
}

// The oldest first.
export function useAttempts<Sent, Answer>(mutationKey: string[]): Attempt<Sent, Answer>[] {
  return useMutationState({ filters: { mutationKey }, select: (stored) => toAttempt<Sent, Answer>(stored as Stored) });
}

// The same at this moment, for a handler: what React has drawn can be older.
export function attemptsNow<Sent, Answer>(client: QueryClient, mutationKey: string[]): Attempt<Sent, Answer>[] {
  return client.getMutationCache().findAll({ mutationKey }).map((stored) => toAttempt<Sent, Answer>(stored));
}

// Marks one attempt. It stays in the store, because the attempts before and after it are judged beside it.
// The page shows equal texts once. So a removed text goes from every attempt that has exactly the same entries, or another
// copy would take its place. That settles none of them. "listed" is only about the one attempt: another one with an unknown
// outcome needs its own mark. But a refused attempt is only a text, so its copy of the listed text goes.
export function markAttempt<Sent>(
  client: QueryClient,
  mutationKey: string[],
  { id, sent }: { id: number; sent: Sent },
  mark: AttemptNote["mark"],
  entriesOf: (sent: Sent) => object,
): void {
  const cache = client.getMutationCache();
  const isCopy = (run: Attempt<Sent, unknown>) =>
    !run.mark && (mark === "text removed" || !isUnknown(run)) && !hasNewerEntries(entriesOf(run.sent), entriesOf(sent));
  for (const stored of cache.findAll({ mutationKey, status: "error" })) {
    const run = toAttempt<Sent, unknown>(stored);
    if (run.id === id || isCopy(run)) {
      const note: AttemptNote = { failedStep: run.failedStep, mark: run.id === id ? mark : "text removed" };
      stored.state = { ...stored.state, context: note };
      // Tells useAttempts to look again.
      cache.notify({ type: "updated", mutation: stored, action: { type: "continue" } });
    }
  }
}

// After a server error or a lost connection nobody knows if the action was done. Only a 4xx is a clear refusal.
export function isUnknown({ status, error }: Attempt<unknown, unknown>): boolean {
  return status === "error" && !(error instanceof ApiError && error.status < 500);
}

// Keep each answer with the step taken before the request, including the first read of a visit.
export type StartedList<Item> = { items: Item[]; startedStep: number };

export async function readList<Item>(read: () => Promise<Item[]>): Promise<StartedList<Item>> {
  // Before the request: an answer to an earlier request can arrive after the failure and still know nothing of it.
  const startedStep = nextStep();
  return { items: await read(), startedStep };
}

export type ListQuery<Item> = Pick<QueryState<StartedList<Item>>, "data" | "status" | "fetchStatus">;

// The query at this moment, for a handler, as attemptsNow.
export function listNow<Item>(client: QueryClient, queryKey: string[]): ListQuery<Item> {
  return client.getQueryState<StartedList<Item>>(queryKey) ?? { data: undefined, status: "pending", fetchStatus: "idle" };
}

// The list on the server that shows what has arrived. `startedStep` is 0 unless its latest read ended with success.
// `isOpen` is only for a thing that takes one answer and leaves the list with it, as a submission leaves the review queue:
// whether the list still has it.
export type ListRead = { isReading: boolean; startedStep: number; isOpen?: boolean };

export function listRead({ data, status, fetchStatus }: ListQuery<unknown>): ListRead {
  const isKnown = status === "success" && fetchStatus === "idle";
  return { isReading: fetchStatus === "fetching", startedStep: isKnown && data ? data.startedStep : 0 };
}

// The one rule for what was sent for one thing (a project, a review), used to draw the page and again at a press.
// `runs` are its attempts, the oldest first. `draft` is what its form has now; without one, `form` is the text that
// belongs there. `entriesOf` gives what the learner has written in a form.
export function attemptState<Sent extends { form_number: number }, Answer>(
  runs: Attempt<Sent, Answer>[],
  draft: Sent | undefined,
  { isReading, startedStep, isOpen }: ListRead,
  entriesOf: (sent: Sent) => object,
) {
  const isSame = (one: Sent, other: Sent) => !hasNewerEntries(entriesOf(one), entriesOf(other));
  const running = runs.find((run) => run.status === "pending");
  // A success ends all attempts before it. A later refusal ends none: it says nothing about an earlier attempt.
  const since = runs.slice(runs.findLastIndex((run) => run.status === "success") + 1);
  // A refused attempt ends when its text goes. An unknown one stays until the learner says that it is in the list.
  const failed = since.filter((run) => run.status === "error" && (isUnknown(run) ? run.mark !== "listed" : !run.mark));
  // Only a read that started after the failure can show what became of the attempt.
  const isReadAfter = (run: Attempt<Sent, Answer>) => startedStep > run.failedStep;
  // Such a list that still has the thing shows that nothing has arrived.
  const unresolved = failed.filter((run) => isUnknown(run) && !(isOpen && isReadAfter(run)));

  // A changed form replaces the refused text that it started from. The text of an unknown outcome stays readable beside it.
  const isReplaced = (run: Attempt<Sent, Answer>) =>
    !isUnknown(run) &&
    [draft, ...since.filter((later) => later.id > run.id).map((later) => later.sent)].some(
      (other) => other?.form_number === run.sent.form_number,
    );
  // The texts that nothing else shows, each one once.
  const texts: Attempt<Sent, Answer>[] = [];
  for (const run of [...failed].reverse()) {
    const shown = [draft, running?.sent, ...texts.map((later) => later.sent)];
    if (!run.mark && !isReplaced(run) && !shown.some((other) => other && isSame(other, run.sent))) {
      texts.unshift(run);
    }
  }
  const form = draft ?? (running ? undefined : texts.at(-1)?.sent);

  const isClosed = isOpen === false || (isOpen === true && runs.some((run) => run.status === "success"));
  const can: "send" | "choose" | "nothing" =
    running || isClosed ? "nothing" : !unresolved.length ? "send" : isReading ? "nothing" : "choose";
  return {
    running,
    // The latest failure that the page still has to speak about.
    lastFailed: failed.at(-1),
    unresolved,
    form,
    // The texts that the form does not have.
    kept: texts.filter((run) => run.sent !== form),
    // "choose": only by the learner's own choice, because an earlier attempt may have arrived.
    can,
    // The learner can say that these are in the list, because the list is new enough to show them.
    findable: can === "choose" ? unresolved.filter(isReadAfter) : [],
    // That choice would send another text than those that may have arrived.
    isOtherText: !unresolved.some((run) => form && isSame(form, run.sent)),
  };
}
