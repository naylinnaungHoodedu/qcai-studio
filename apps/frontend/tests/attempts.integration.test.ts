import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";

import { QueryClient } from "@tanstack/react-query";

import { ApiError } from "../src/lib/api-errors";
import {
  attemptsNow, attemptState, listNow, listRead, markAttempt, newAttemptNote, nextStep, noteFailure, readList,
} from "../src/lib/attempts";
import type { ListQuery } from "../src/lib/attempts";
import { keepNewerEntries } from "../src/lib/newer-entries";
import { afterFailure, afterListed, emptied, emptySubmission, isEmpty, projectEntries } from "../src/lib/project-form";
import type { ProjectForm } from "../src/lib/project-form";

// Walks every order of the events of one project, and of one review, up to a length. The store, the rule and the changes
// of the form are the real ones. Beside them stands a plain record of what happened, which knows nothing of the rule. The
// clock is of no help to either: it often stands still, and it only goes back.

const KEY = ["sent"];
const PROJECT = { slug: "routing", title: "Routing brief" };
const EVENTS = [
  "edit", "write the first text again", "send", "send anyway", "success", "refusal", "unknown", "a read starts", "it ends with it",
  "it ends without it", "it fails", "remove the oldest kept text", "remove the newest kept text", "the oldest is in the list", "the newest is in the list", "return",
] as const;
type Event = (typeof EVENTS)[number];
// `settled` is final. `seen` holds as long as the latest list was asked for after the outcome. A text that the learner has
// replaced or that has arrived need not be readable (`textDone`), and one that was removed must not be (`removed`).
type Sent = {
  id: number; text: string; summary: string; end: "running" | "success" | "refusal" | "unknown";
  settled: boolean; seen: boolean; textDone: boolean; removed: boolean;
};

// All entries: two texts with one part in common are still two.
const textOf = (form: ProjectForm) => JSON.stringify(projectEntries(form));

class Walk {
  client = new QueryClient();
  list: ListQuery<unknown> = { data: { items: [], startedStep: nextStep() }, status: "success", fetchStatus: "idle" };
  // The read that is on its way, with the outcomes that were unknown when it started.
  reading: { startedStep: number; after: Sent[] } | undefined;
  isListed = true;
  written = 0;
  draft: ProjectForm = this.edited(emptySubmission(PROJECT));
  record: Sent[] = [];
  constructor(readonly isReview: boolean) {}

  // The notes are the same in every text, so that two texts always have a part in common.
  edited(form: ProjectForm, text = `text ${(this.written += 1)}`): ProjectForm {
    return { ...form, solution_summary: text, implementation_notes: "The same notes." };
  }
  state(draft: ProjectForm | undefined = this.draft) {
    const list = { ...listRead(this.list), isOpen: this.isReview ? this.isListed : undefined };
    return attemptState<ProjectForm, unknown>(attemptsNow(this.client, KEY), draft, list, projectEntries);
  }
  get running() { return this.record.find(({ end }) => end === "running"); }
  get open() { return this.record.filter(({ end, settled, seen }) => end === "unknown" && !settled && !(this.isReview && this.isListed && seen)); }

  // Does nothing, and says so, where the page does not offer the event.
  apply(event: Event): boolean {
    const { can, kept, findable } = this.state();
    switch (event) {
      case "edit": case "write the first text again": {
        const text = event === "edit" ? undefined : this.record[0]?.summary;
        if (event !== "edit" && (!text || text === this.draft.solution_summary)) return false;
        // Who changes a refused text in the form replaces it knowingly.
        if (!this.running) {
          for (const sent of this.record) if (sent.end === "refusal" && sent.text === textOf(this.draft)) sent.textDone = true;
        }
        this.draft = this.edited(this.draft, text);
        return true;
      }
      case "send": case "send anyway": {
        if (can !== (event === "send" ? "send" : "choose") || isEmpty(this.draft)) return false;
        const state = { status: "pending", variables: this.draft, submittedAt: Date.now(), context: newAttemptNote() };
        const stored = this.client.getMutationCache().build(this.client, { mutationKey: KEY, gcTime: Infinity }, state as never);
        this.record.push({
          id: stored.mutationId, text: textOf(this.draft), summary: this.draft.solution_summary, end: "running",
          settled: false, seen: false, textDone: false, removed: false,
        });
        return true;
      }
      case "success": case "refusal": case "unknown": {
        const { running } = this;
        if (!running) return false;
        const stored = this.client.getMutationCache().find({ mutationKey: KEY, status: "pending" });
        assert.ok(stored);
        const sent = stored.state.variables as ProjectForm;
        running.end = event;
        if (event === "success") {
          stored.state = { ...stored.state, status: "success", data: {} };
          if (this.draft.form_number === sent.form_number) this.draft = keepNewerEntries(this.draft, sent, emptied(sent));
          for (const earlier of this.record) earlier.settled = true;
        } else {
          const error = event === "refusal" ? new ApiError(422, "No.") : new Error("no answer");
          noteFailure(stored.state.context as Parameters<typeof noteFailure>[0]);
          stored.state = { ...stored.state, status: "error", error };
          this.draft = afterFailure(this.draft, sent);
          assert.equal(this.state().lastFailed?.id, running.id, "each new failure is told");
        }
        return true;
      }
      case "a read starts":
        if (this.reading) return false;
        this.reading = { startedStep: nextStep(), after: this.record.filter(({ end }) => end === "unknown") };
        this.list = { ...this.list, fetchStatus: "fetching" };
        for (const sent of this.record) sent.seen = false;
        return true;
      case "it ends with it": case "it ends without it":
        // The rule does not look for a project in its list.
        if (!this.reading || (!this.isReview && event === "it ends without it")) return false;
        this.list = { data: { items: [], startedStep: this.reading.startedStep }, status: "success", fetchStatus: "idle" };
        this.isListed = event === "it ends with it";
        for (const sent of this.reading.after) sent.seen = true;
        this.reading = undefined;
        return true;
      case "it fails":
        if (!this.reading) return false;
        this.list = { ...this.list, status: "error", fetchStatus: "idle" };
        this.reading = undefined;
        return true;
      case "remove the oldest kept text": case "remove the newest kept text": {
        const run = kept.at(event === "remove the oldest kept text" ? 0 : -1);
        if (!run || (event === "remove the newest kept text" && kept.length < 2)) return false;
        markAttempt(this.client, KEY, run, "text removed", projectEntries);
        const sent = this.record.find(({ id }) => id === run.id);
        assert.ok(sent);
        // With all its copies, also those with an unknown outcome.
        for (const other of this.record) if (other.text === sent.text) other.removed = true;
        return true;
      }
      case "the oldest is in the list": case "the newest is in the list": {
        const run = findable.at(event === "the oldest is in the list" ? 0 : -1);
        if (this.isReview || !run) return false;
        if (event === "the newest is in the list" && findable.length < 2) return false;
        markAttempt(this.client, KEY, run, "listed", projectEntries);
        const { lastFailed } = this.state();
        const before = this.draft;
        this.draft = afterListed(before, run.sent, !(lastFailed && lastFailed.id > run.id));
        for (const sent of this.record) {
          if (sent.id === run.id) sent.settled = true;
          // The same text is in the list, whichever attempt brought it there.
          if (sent.end === "refusal" && sent.text === textOf(run.sent)) sent.textDone = true;
        }
        const wasSentWhole = this.record.some(({ id, text }) => id > run.id && text === textOf(before));
        if (wasSentWhole && textOf(before) !== textOf(run.sent)) assert.equal(this.draft, before, "a form that was sent stays whole");
        return true;
      }
      case "return":
        // An unsent draft ends with the page. What was sent comes back.
        this.draft = attemptState<ProjectForm, unknown>(attemptsNow(this.client, KEY), undefined, { isReading: false, startedStep: 0 }, projectEntries).form
          ?? emptySubmission(PROJECT);
        if (!isEmpty(this.draft)) {
          assert.ok(this.record.some(({ text, removed }) => text === textOf(this.draft) && !removed), "a removed text does not come back");
        }
        return true;
    }
  }

  check() {
    const { can, unresolved, findable, kept, isOtherText } = this.state();
    // Exactly the outcomes that nobody has settled: so settling or removing one changes no other.
    const lost = this.open;
    assert.deepEqual(unresolved.map(({ id }) => id), lost.map(({ id }) => id), "unresolved");

    const isClosed = this.isReview && (!this.isListed || this.record.some(({ end }) => end === "success"));
    assert.equal(can, this.running || isClosed ? "nothing" : !lost.length ? "send" : this.reading ? "nothing" : "choose", "what may be done");
    assert.deepEqual(findable.map(({ id }) => id), can === "choose" ? lost.filter(({ seen }) => seen).map(({ id }) => id) : [], "findable");
    if (can === "choose") assert.equal(isOtherText, !lost.some(({ text }) => text === textOf(this.draft)), "the button's words");

    // Every text of a failed attempt can be read, unless the learner has removed or replaced it, or it has arrived.
    const readable = [this.draft, ...kept.map(({ sent }) => sent)].map(textOf);
    const lastSuccess = this.record.findLast(({ end }) => end === "success")?.id ?? 0;
    for (const { id, text, end, settled, textDone, removed } of this.record) {
      if ((end === "refusal" || end === "unknown") && id > lastSuccess && !settled && !textDone && !removed) {
        assert.ok(readable.includes(text) || this.running?.text === text, `${text} can be read`);
      }
    }
    // No text is there twice, and a removed one does not come back by itself.
    assert.equal(new Set(readable).size, readable.length, "one copy of each text");
    for (const run of kept) {
      assert.ok(!this.record.find(({ id }) => id === run.id)?.removed, "a removed text stays away");
    }
  }
}

function backwardClock(t: TestContext) {
  let looks = 0;
  t.mock.method(Date, "now", () => 1_000_000_000_000 - Math.floor((looks += 1) / 3));
}

// Takes one more event after `path` and checks the page. False where the page does not offer the event.
function step(walk: Walk, path: Event[], event: Event): boolean {
  try {
    if (!walk.apply(event)) return false;
    walk.check();
    return true;
  } catch (error) {
    throw new Error(`${[...path, event].join(" > ")}: ${error instanceof Error ? error.message : error}`);
  }
}

const DEPTH = 7;
for (const [name, isReview] of [["project", false], ["review", true]] as const) {
  test(`every order of up to ${DEPTH} events of one ${name} keeps the texts and never sends past an unknown outcome`, (t) => {
    backwardClock(t);
    let walked = 0;
    const seen = { choose: 0, several: 0 };
    const visit = (path: Event[]) => {
      // An event that the page does not offer changes nothing, so the next one can use the same walk.
      let walk: Walk | undefined;
      for (const event of EVENTS) {
        // The same event twice in a row gives nothing new, except a removal.
        if (event === path.at(-1) && !event.startsWith("remove")) continue;
        if (!walk) {
          walk = new Walk(isReview);
          for (const earlier of path) walk.apply(earlier);
        }
        if (!step(walk, path, event)) continue;
        walked += 1;
        if (walk.state().can === "choose") seen.choose += 1;
        if (walk.state().unresolved.length > 1) seen.several += 1;
        walk = undefined;
        if (path.length + 1 < DEPTH) visit([...path, event]);
      }
    };
    visit([]);
    t.diagnostic(JSON.stringify({ walked, ...seen }));
    assert.ok(walked > 50_000 && seen.choose > 5000 && seen.several > 1000, JSON.stringify({ walked, ...seen }));
  });

  test(`long random orders of the events of one ${name} keep the same rules`, (t) => {
    backwardClock(t);
    // The same numbers in every run, so that a failure can be repeated.
    let seed = 233;
    const random = (below: number) => {
      seed = (Math.imul(seed, 1_664_525) + 1_013_904_223) >>> 0;
      return Math.floor((seed / 2 ** 32) * below);
    };
    // How often a removal took two unknown copies, and a read that started before an outcome ended after it.
    const seen = { copies: 0, crossed: 0 };
    for (let round = 0; round < 2000; round += 1) {
      const walk = new Walk(isReview);
      const path: Event[] = [];
      while (path.length < 25) {
        const event = EVENTS[random(EVENTS.length)];
        const { reading } = walk;
        const removed = walk.record.filter((sent) => sent.removed).length;
        if (!step(walk, path, event)) continue;
        path.push(event);
        if (walk.record.filter((sent) => sent.removed && sent.end === "unknown").length > removed + 1) seen.copies += 1;
        if (reading && !walk.reading && walk.open.some((sent) => !reading.after.includes(sent))) seen.crossed += 1;
      }
    }
    t.diagnostic(JSON.stringify(seen));
    assert.ok(seen.copies > 20 && seen.crossed > 100, JSON.stringify(seen));
  });
}

test("only a read that started after the failure and ended with success is newer, also when the clock stands still", async (t) => {
  t.mock.method(Date, "now", () => 1_000_000_000_000);
  const client = new QueryClient();
  t.after(() => client.clear());
  const key = ["project-review-queue", "visit"];
  const draft = emptySubmission(PROJECT);
  const note = newAttemptNote();
  const state = { status: "pending", variables: draft, submittedAt: Date.now(), context: note };
  const stored = client.getMutationCache().build(client, { mutationKey: KEY, gcTime: Infinity }, state as never);
  const can = () =>
    attemptState<ProjectForm, unknown>(attemptsNow(client, KEY), draft, { ...listRead(listNow(client, key)), isOpen: true }, projectEntries).can;
  const read = () => {
    let ok: (items: string[]) => void = () => undefined;
    let fail: (error: Error) => void = () => undefined;
    const answer = new Promise<string[]>((resolve, reject) => { ok = resolve; fail = reject; });
    const done = client.fetchQuery({ queryKey: key, queryFn: () => readList(() => answer), retry: false }).catch(() => null);
    return { ok, fail, done };
  };
  const first = await readList(async () => ["the item"]);
  client.setQueryData(key, first);

  const early = read();
  noteFailure(note);
  stored.state = { ...stored.state, status: "error", error: new Error("no answer") };
  assert.equal(can(), "nothing", "the list is being read");
  early.ok(["the item"]);
  await early.done;
  assert.equal(can(), "choose", "that read started before the failure");

  const failing = read();
  failing.fail(new Error("no connection"));
  await failing.done;
  assert.equal(can(), "choose", "a failed read shows nothing");

  const late = read();
  late.ok(["the item"]);
  await late.done;
  assert.equal(can(), "send");
  client.setQueryData(key, first);
  assert.equal(can(), "choose", "the first browser read started before the failure");
  client.removeQueries({ queryKey: key });
  assert.equal(can(), "choose", "without a list nothing is known");
});
