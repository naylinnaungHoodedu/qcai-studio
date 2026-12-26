import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";

import React from "react";
import type { ReactElement, ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { QuizPanel } from "../src/components/quiz-panel";
import type { QuizQuestion } from "../src/lib/types";

// FE-04: a verdict belongs to the answer that was submitted. The panel itself runs here: its two hooks are replaced by
// a store that outlives a render, its handlers are called from the element tree, and only fetch is a stand-in.
const CHANGED = "Changed since the last save.";
const UNANSWERED = "Answer this question and save an attempt to see its rubric.";
const QUESTIONS: QuizQuestion[] = [
  { id: "q1", question_type: "mcq", prompt: "Which gate?", choices: ["X", "H", "Z"], difficulty: "core" },
  { id: "q2", question_type: "short_answer", prompt: "Name the state.", choices: [], difficulty: "core" },
];
const KEYS: Record<string, string> = { q1: "H", q2: "Bell state" };

type Props = Record<string, unknown> & { children?: ReactNode };

function elementsOf(node: ReactNode): Array<ReactElement<Props>> {
  if (Array.isArray(node)) {
    return node.flatMap(elementsOf);
  }
  return React.isValidElement<Props>(node) ? [node, ...elementsOf(node.props.children)] : [];
}

// The server's rule (apps/api/app/services/quiz_keys.py, score_attempt).
function attemptFor(responses: Record<string, string>, attemptId: number) {
  const feedback = QUESTIONS.map(({ id }) =>
    responses[id]?.trim()
      ? { question_id: id, answered: true, correct: responses[id] === KEYS[id], answer: KEYS[id], explanation: `Why ${id}` }
      : { question_id: id, answered: false, correct: null, answer: null, explanation: null },
  );
  return { status: "saved", attempt_id: attemptId, score: feedback.filter((item) => item.correct).length, feedback };
}

const settle = () => new Promise((done) => setTimeout(done, 10));

function mountPanel(t: TestContext) {
  const cells: unknown[] = [];
  let cursor = 0;
  t.mock.method(React, "useState", ((initial: unknown) => {
    const index = cursor++;
    if (index === cells.length) {
      cells.push(initial);
    }
    return [cells[index], (next: unknown) => {
      cells[index] = typeof next === "function" ? next(cells[index]) : next;
    }];
  }) as typeof React.useState);
  t.mock.method(React, "useMemo", ((compute: () => unknown) => compute()) as typeof React.useMemo);

  const sent: Array<Record<string, string>> = [];
  const replies: Array<(ok?: boolean) => void> = [];
  t.mock.method(globalThis, "fetch", (async (url: unknown, init?: RequestInit) => {
    if (!String(url).endsWith("/content/quiz-attempts")) {
      return Response.json({});
    }
    const body = JSON.parse(String(init?.body));
    assert.deepEqual(Object.keys(body).sort(), ["lesson_slug", "responses"], "nothing new is sent");
    sent.push(body.responses);
    const attempt = attemptFor(body.responses, sent.length);
    return new Promise<Response>((answer) => {
      replies.push((ok = true) => answer(ok ? Response.json(attempt) : Response.json({ detail: "no" }, { status: 400 })));
    });
  }) as typeof fetch);

  const render = () => {
    cursor = 0;
    return QuizPanel({ lessonSlug: "synthetic-lesson", questions: QUESTIONS });
  };
  const find = (match: (element: ReactElement<Props>) => boolean) => {
    const found = elementsOf(render()).find(match);
    assert.ok(found);
    return found.props;
  };
  const panel = {
    sent,
    choose(choice: string) {
      const label = find((element) => element.type === "label" && element.key === choice);
      const input = elementsOf(label.children).find((element) => element.type === "input");
      (input?.props.onChange as () => void)();
    },
    write(value: string) {
      (find((element) => element.type === "textarea").onChange as (event: unknown) => void)({ target: { value } });
    },
    async startSave() {
      (find((element) => element.type === "button").onClick as () => void)();
      await settle();
    },
    async reply(ok = true) {
      replies.shift()?.(ok);
      await settle();
    },
    async save() {
      await panel.startSave();
      await panel.reply();
    },
    // The markup of one question's card.
    card(id: string) {
      const card = elementsOf(render()).find((element) => element.type === "article" && element.key === id);
      assert.ok(card);
      return renderToStaticMarkup(card).replaceAll("&#x27;", "'");
    },
  };
  return panel;
}

function assertChanged(card: string, id: string) {
  assert.ok(card.includes(`<p class="muted" id="quiz-feedback-${id}">${CHANGED}</p>`), card);
  assert.ok(card.includes(`aria-describedby="quiz-feedback-${id}"`), "the input names the text");
  assert.doesNotMatch(card, /quiz-result|orrect|atch|Model answer|Why q/);
  assert.ok(!card.includes(UNANSWERED));
}

function assertVerdict(card: string, id: string, verdict: string) {
  assert.ok(card.includes(`<strong>${verdict}</strong>`), card);
  assert.ok(card.includes(`Why ${id}`));
  assert.ok(!card.includes(CHANGED));
}

test("a changed choice shows no old verdict, and the saved choice shows it again", async (t) => {
  const panel = mountPanel(t);
  panel.choose("X");
  assert.doesNotMatch(panel.card("q1"), /quiz-feedback|quiz-result|Changed/, "nothing before the first save");
  await panel.save();
  assertVerdict(panel.card("q1"), "q1", "Not correct");
  panel.choose("H");
  assertChanged(panel.card("q1"), "q1");
  panel.choose("X");
  assertVerdict(panel.card("q1"), "q1", "Not correct");
  panel.choose("H");
  await panel.save();
  assertVerdict(panel.card("q1"), "q1", "Correct");
  assert.deepEqual(panel.sent, [{ q1: "X" }, { q1: "H" }]);
});

test("an answer changed while a save is running does not take the verdict of the submitted answer", async (t) => {
  const panel = mountPanel(t);
  panel.choose("H");
  await panel.startSave();
  panel.choose("Z");
  await panel.reply();
  assert.deepEqual(panel.sent, [{ q1: "H" }]);
  assertChanged(panel.card("q1"), "q1");
  panel.choose("H");
  assertVerdict(panel.card("q1"), "q1", "Correct");
});

test("a failed save keeps the comparison with the last attempt that was saved", async (t) => {
  const panel = mountPanel(t);
  panel.choose("X");
  await panel.save();
  panel.choose("H");
  await panel.startSave();
  await panel.reply(false);
  assertChanged(panel.card("q1"), "q1");
  panel.choose("X");
  assertVerdict(panel.card("q1"), "q1", "Not correct");
});

test("a short answer is compared exactly, as the server does", async (t) => {
  const panel = mountPanel(t);
  panel.write("Bell state");
  await panel.save();
  assertVerdict(panel.card("q2"), "q2", "Matches the model answer");
  for (const text of ["Bell state ", "bell state", ""]) {
    panel.write(text);
    assertChanged(panel.card("q2"), "q2");
  }
  panel.write("Bell state");
  assertVerdict(panel.card("q2"), "q2", "Matches the model answer");
});

test("a question left empty in the attempt keeps its hint until it gets an answer", async (t) => {
  const panel = mountPanel(t);
  panel.choose("H");
  await panel.save();
  assert.ok(panel.card("q2").includes(UNANSWERED));
  panel.write("  ");
  assert.ok(panel.card("q2").includes(UNANSWERED), "blank text is no answer");
  panel.write("Bell state");
  assertChanged(panel.card("q2"), "q2");
  assertVerdict(panel.card("q1"), "q1", "Correct");
});
