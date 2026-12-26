import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";
import type { TestContext } from "node:test";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { createElement } from "react";
import type { ReactElement } from "react";
import { renderToString } from "react-dom/server";

import { BuilderStudio } from "../src/components/builder-studio";
import { LearningDashboardView } from "../src/components/learning-dashboard";
import { LocalTime } from "../src/components/local-time";
import { ProjectsStudio } from "../src/components/projects-studio";

// The server knows neither the reader's time zone nor the reader's format. A page that writes a time in "its own" zone
// into the first markup differs from the browser's first render, and React then throws the markup away (error 418).

const AT = "2026-12-01T23:30:00Z";
const FIRST_TEXT = "2026-12-01 23:30 UTC";
const pageRead = () => ({ id: "read", readAt: 0 });
const feedback = { summary: "", signal: "stabilize", confidence_label: "medium", recommended_actions: [], suggested_resources: [] };

const PAGES: Array<[name: string, times: number, page: () => ReactElement]> = [
  ["dashboard", 3, () => createElement(LearningDashboardView, {
    course: { id: "course", title: "", summary: "", modules: [], source_assets: [] },
    progress: {
      user_id: "learner", total_lessons: 0, visited_lessons: 0, completed_lessons: 0, progress_percent: 0, modules: [], lessons: [],
      recent_notes: [{ id: 1, body: "A note.", lesson_slug: "lesson", created_at: AT }],
      recent_quiz_attempts: [{ id: 1, lesson_slug: "lesson", score: 2, created_at: AT }],
    },
    initialDashboard: {
      profile: { user_id: "learner", target_role: "Quantum ML Engineer", weekly_goal_hours: 4, preferred_pace: "balanced", self_ratings: {} },
      metrics: {
        progress_percent: 0, motivation_score: 0, focus_score: 0, momentum_score: 0, consistency_score: 0, active_streak_days: 0, weekly_goal_hours: 4,
        weekly_goal_progress_percent: 0, completed_lessons: 0, projects_submitted: 0, peer_reviews_completed: 0,
      },
      activity: [], heatmap: [], module_insights: [], recommendations: [], coach_feedback: feedback,
      pulses: [{ id: 1, motivation_level: 4, focus_level: 3, energy_level: 3, session_minutes: 30, created_at: AT }],
    },
    initialPath: { target_role: "", pace_mode: "balanced", adaptation_summary: "", steps: [] },
    initialGapReport: { target_role: "", role_summary: "", readiness_percent: 0, strengths: [], gaps: [], recommendations: [] },
    pageRead: pageRead(),
  })],
  ["project studio", 1, () => createElement(ProjectsStudio, {
    initialCatalog: [], initialQueue: [], pageRead: pageRead(),
    initialSubmissions: [{
      id: 1, project_slug: "routing", project_title: "Routing brief", title: "Work", solution_summary: "", implementation_notes: "", confidence_level: 3,
      status: "submitted", ai_feedback_summary: null, ai_recommendations: [], average_peer_score: null, review_count: 0, created_at: AT,
    }],
  })],
  ["builder", 1, () => createElement(BuilderStudio, {
    initialScenarios: [], initialProfile: null, pageRead: pageRead(),
    initialFeed: [{ id: 1, public_handle: "handle-1", scenario_slug: "one", scenario_title: "A map", caption: "", completion_percent: 100, created_at: AT }],
  })],
];

// The first markup, with a zone and a format of its own for every call.
function firstMarkup(t: TestContext, page: () => ReactElement, local: string) {
  const mocked = t.mock.method(Date.prototype, "toLocaleString", () => local);
  try {
    return renderToString(createElement(QueryClientProvider, { client: new QueryClient() }, page()));
  } finally {
    mocked.mock.restore();
  }
}

for (const [name, times, page] of PAGES) {
  test(`the first markup of the ${name} is the same in every time zone and format`, (t) => {
    const server = firstMarkup(t, page, "01/12/2026, 11:30:00 pm");
    assert.equal(server, firstMarkup(t, page, "12/1/2026, 6:30:00 PM"));
    assert.equal(server.split(`<time dateTime="${AT}">${FIRST_TEXT}</time>`).length - 1, times);
  });
}

test("no page or component writes a time in a format of its own", () => {
  const src = new URL("../src/", import.meta.url);
  const own = readdirSync(src, { recursive: true, encoding: "utf8" })
    .map((name) => name.replaceAll("\\", "/"))
    .filter((name) => /\.tsx?$/.test(name) && /new Date\([^)]*\)\.toLocale/.test(readFileSync(new URL(name, src), "utf8")));
  // The chat shows its times only after the reader opened it, so they are never in the first markup.
  assert.deepEqual(own.sort(), ["components/local-time.tsx", "components/teaching-assistant-chat.tsx"]);
});

// SQLite gives the API times without a zone. They are UTC.
test("a time without a zone is read as UTC, on a server and in a browser in any zone", (t) => {
  const zone = process.env.TZ;
  t.after(() => {
    if (zone === undefined) delete process.env.TZ;
    else process.env.TZ = zone;
  });
  // The text that a browser shows after its first render. React chooses it only there, so the hook is replaced.
  const internals = (React as unknown as Record<string, { H: unknown }>).__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE;
  const browserText = (value: string) => {
    const earlier = internals.H;
    internals.H = { useSyncExternalStore: (_: unknown, browser: () => string) => browser() };
    try {
      return (LocalTime({ value }).props as { children: string }).children;
    } finally {
      internals.H = earlier;
    }
  };
  const markup = (value: string) => renderToString(createElement(LocalTime, { value }));
  for (const name of ["UTC", "America/New_York", "Asia/Kolkata"]) {
    process.env.TZ = name;
    assert.equal(new Date(AT).getTimezoneOffset(), { UTC: 0, "America/New_York": 300, "Asia/Kolkata": -330 }[name], "the zone is in use");
    for (const value of ["2026-12-01T23:30:00", "2026-12-01T23:30:00.123456", "2026-12-01T23:30"]) {
      assert.equal(markup(value), `<time dateTime="${value}Z">${FIRST_TEXT}</time>`, name);
      assert.equal(browserText(value), new Date(`${value}Z`).toLocaleString(), name);
    }
  }
});

test("a time with an offset is given in UTC, and an unknown one as it came", () => {
  const text = (value: string) => renderToString(createElement(LocalTime, { value })).replace(/<[^>]+>/g, "");
  assert.equal(text("2026-12-01T23:30:59.123456-05:00"), "2026-12-02 04:30 UTC");
  assert.match(text("unknown"), /^unknown/);
});
