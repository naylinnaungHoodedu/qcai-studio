"use client";

import Link from "next/link";
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { CSSProperties, FormEvent, useState } from "react";

import { actionError, ignoreHeldKey, LiveStatus, ReadFailure, useKeptFocus, useSingleRun } from "@/components/live-status";
import { LocalTime } from "@/components/local-time";
import { ListPlaceholder } from "@/components/page-state";
import { ReadWaiting } from "@/components/read-waiting";
import {
  createLearningCheckIn,
  fetchAdaptivePath,
  fetchCourseProgress,
  fetchLearningDashboard,
  fetchSkillGapReport,
  requestRealtimeFeedback,
  updateLearnerProfile,
} from "@/lib/api";
import { hasNewerEntries, keepNewerEntries } from "@/lib/newer-entries";
import { PageRead } from "@/lib/page-read";
import { CourseOverview, LearnerProfile, RealtimeFeedback } from "@/lib/types";


const ROLE_OPTIONS = [
  "Quantum ML Engineer",
  "Quantum Optimization Analyst",
  "QC+AI Product Strategist",
  "Applied Quantum Systems Engineer",
];

const PACE_OPTIONS = ["balanced", "accelerate", "stabilize"];

const SKILL_LABELS: Array<{ id: string; label: string }> = [
  { id: "quantum_hardware", label: "Quantum hardware" },
  { id: "hybrid_architecture", label: "Hybrid architecture" },
  { id: "optimization", label: "Optimization" },
  { id: "applied_qcai", label: "Applied QC+AI" },
  { id: "representation_xai", label: "Representation and XAI" },
  { id: "industry_strategy", label: "Industry strategy" },
  { id: "roadmapping", label: "Roadmapping" },
];

const SKILL_HELP: Record<string, string> = {
  quantum_hardware: "How well you reason about routing, noise, qubit limits, and executable circuit realism.",
  hybrid_architecture: "How clearly you can place a bounded quantum stage inside a wider classical workflow.",
  optimization: "How well you reformulate constrained problems, reason about QUBO structure, and compare baselines.",
  applied_qcai: "How well you evaluate realistic application-fit for hybrid QC+AI systems.",
  representation_xai: "How well you reason about features, explainability, kernels, and representation quality.",
  industry_strategy: "How well you judge commercial readiness, migration timing, and sector-specific value.",
  roadmapping: "How well you translate technical capability into staged execution plans and future direction.",
};

type LearningDashboardProps = {
  course: CourseOverview;
  pageRead: PageRead;
};

const EMPTY_CHECK_IN = {
  motivation_level: 3,
  focus_level: 3,
  energy_level: 3,
  session_minutes: 30,
  today_goal: "",
  blocker: "",
};

// Stands for a part of the page that has no answer yet. The hero says that the read of all these parts failed, and has the
// button for it.
function NoAnswer({ query, what }: { query: Pick<UseQueryResult, "errorUpdateCount" | "isLoading">; what: string }) {
  if (query.errorUpdateCount > 0) {
    return <p className="muted">{`Could not load ${what}. You can try again at the top of this page.`}</p>;
  }
  return query.isLoading ? <ListPlaceholder label={`Loading ${what}...`} /> : null;
}

export function LearningDashboardView({ course, pageRead }: LearningDashboardProps) {
  const queryClient = useQueryClient();
  // null until the learner's own profile is here. What is typed later stays, also when it is read again.
  const [profileForm, setProfileForm] = useState<LearnerProfile | null>(null);
  const [checkIn, setCheckIn] = useState(EMPTY_CHECK_IN);
  const [coachPrompt, setCoachPrompt] = useState("");
  const [coachResult, setCoachResult] = useState<RealtimeFeedback | null>(null);
  const [progressHeading, rememberProgressFocus] = useKeptFocus<HTMLHeadingElement>();
  const [pathHeading, rememberPathFocus] = useKeptFocus<HTMLHeadingElement>();
  const [gapHeading, rememberGapFocus] = useKeptFocus<HTMLHeadingElement>();

  const [evidenceHeading, rememberEvidenceFocus] = useKeptFocus<HTMLHeadingElement>();

  // The entries of this visit (lib/page-read.ts). Only the course comes with the page.
  const progressQuery = useQuery({
    queryKey: ["course-progress", pageRead.id],
    queryFn: fetchCourseProgress,
  });
  const dashboardQuery = useQuery({
    queryKey: ["learning-dashboard", pageRead.id],
    queryFn: fetchLearningDashboard,
  });
  const pathQuery = useQuery({
    queryKey: ["adaptive-path", pageRead.id],
    queryFn: fetchAdaptivePath,
  });
  const gapQuery = useQuery({
    queryKey: ["skill-gap", pageRead.id],
    queryFn: fetchSkillGapReport,
  });

  const saveProfileMutation = useMutation({
    mutationFn: (form: LearnerProfile) =>
      updateLearnerProfile({
        target_role: form.target_role,
        weekly_goal_hours: form.weekly_goal_hours,
        preferred_pace: form.preferred_pace,
        focus_area: form.focus_area ?? null,
        self_ratings: form.self_ratings,
      }),
    onSuccess: (saved, sent) => {
      setProfileForm((current) => current && {
        ...keepNewerEntries(current, sent, saved),
        self_ratings: keepNewerEntries(current.self_ratings, sent.self_ratings, saved.self_ratings),
      });
      void queryClient.invalidateQueries({ queryKey: ["learning-dashboard"] });
      void queryClient.invalidateQueries({ queryKey: ["adaptive-path"] });
      void queryClient.invalidateQueries({ queryKey: ["skill-gap"] });
    },
  });

  const checkInMutation = useMutation({
    mutationFn: (form: typeof EMPTY_CHECK_IN) => createLearningCheckIn(form),
    onSuccess: (_, sent) => {
      setCheckIn((current) => keepNewerEntries(current, sent, EMPTY_CHECK_IN));
      void queryClient.invalidateQueries({ queryKey: ["learning-dashboard"] });
      void queryClient.invalidateQueries({ queryKey: ["adaptive-path"] });
    },
  });

  const coachMutation = useMutation({
    mutationFn: (content: string) => requestRealtimeFeedback({ context_type: "study_blocker", content }),
    onSuccess: (result) => {
      setCoachResult(result);
    },
  });

  const saveProfile = useSingleRun(saveProfileMutation.mutate);
  const saveCheckIn = useSingleRun(checkInMutation.mutate);
  const askCoach = useSingleRun(coachMutation.mutate);

  const dashboard = dashboardQuery.data;
  const adaptivePath = pathQuery.data;
  const gapReport = gapQuery.data;
  const progress = progressQuery.data;
  const metrics = dashboard?.metrics;
  const modulesBySlug = new Map(progress?.modules.map((item) => [item.module_slug, item]));
  const liveCoach = coachResult ?? dashboard?.coach_feedback;
  if (!profileForm && dashboard) {
    setProfileForm(dashboard.profile);
  }
  const needsSelfRatingBaseline = profileForm && Object.values(profileForm.self_ratings).every((value) => value === 2);

  function changeProfile(entries: Partial<LearnerProfile>) {
    setProfileForm((current) => current && { ...current, ...entries });
  }

  function handleProfileSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (profileForm) {
      saveProfile(profileForm);
    }
  }

  function handleCheckInSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    saveCheckIn(checkIn);
  }

  function handleCoachSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!coachPrompt.trim()) {
      return;
    }
    askCoach(coachPrompt.trim());
  }

  return (
    <div className="page-stack">
      <section className="section-block analytics-hero">
        <div className="section-heading">
          <p className="eyebrow">Learning Intelligence</p>
          <h1 ref={progressHeading} tabIndex={-1}>
            Your learning dashboard
          </h1>
          <p>
            Fixed rules work out your progress, motivation, focus, pacing, skill gaps, and study feedback from your
            lessons, games, projects, check-ins, and profile settings. Motivation, focus, and consistency are shown on a
            0&ndash;100 scale. Motivation and focus start at default values and then follow your check-ins; consistency
            counts your active days in the last seven days.
          </p>
        </div>
        <div className="analytics-metric-grid">
          <article className="metric-card emphasis-card">
            <span className="eyebrow">Progress</span>
            <strong>{metrics?.progress_percent ?? "–"}%</strong>
            <p>{metrics?.completed_lessons ?? "–"} lessons completed across the QC+AI course.</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Motivation</span>
            <strong>
              {metrics?.motivation_score ?? "–"}
              <span className="metric-scale"> / 100</span>
            </strong>
            <p>
              {!dashboard
                ? "Follows your check-ins after the first one."
                : dashboard.pulses.length
                  ? "Worked out from your recent check-ins."
                  : "A default value until your first check-in."}
            </p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Focus</span>
            <strong>
              {metrics?.focus_score ?? "–"}
              <span className="metric-scale"> / 100</span>
            </strong>
            <p>{metrics?.active_streak_days ?? "–"} active days in the current streak.</p>
          </article>
          <article className="metric-card">
            <span className="eyebrow">Goal pacing</span>
            <strong>{metrics?.weekly_goal_progress_percent ?? "–"}%</strong>
            <p>{metrics?.weekly_goal_hours ?? "–"} planned hours this week.</p>
          </article>
        </div>
        <ReadFailure
          query={dashboardQuery}
          remember={rememberProgressFocus}
          text={
            dashboard
              ? "Your progress could not be refreshed. The last known numbers are shown."
              : "Your progress could not be loaded."
          }
        />
        <ReadWaiting query={dashboardQuery} what="your progress" />
      </section>

      {/* Always here and of about the same size, because a panel that comes or goes with the answer moves the page. */}
      <section className="panel onboarding-banner">
        <div className="panel-header">
          <div>
            <p className="eyebrow">Onboarding</p>
            <h2>{needsSelfRatingBaseline ? "Set your skill baseline" : "Your skill baseline"}</h2>
          </div>
          <a className="secondary-button inline-action" href="#profile-tuning">
            Open self-ratings
          </a>
        </div>
        <p>
          {needsSelfRatingBaseline
            ? "Your adaptive path and skill-gap analysis are still leaning on default self-ratings. Set a sharper baseline so the recommendations and role-fit model track your actual starting point."
            : "Your adaptive path and skill-gap analysis start from the self-ratings in your profile settings. Change them when your skills change, so the recommendations and role-fit model stay true."}
        </p>
      </section>

      <div className="insight-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Analytics dashboard</p>
              <h2>Progress, focus, and motivation trends</h2>
            </div>
            <span className="score-pill">Consistency {metrics?.consistency_score ?? "–"} / 100</span>
          </div>
          <div className="analytics-band">
            {dashboard ? null : <NoAnswer query={dashboardQuery} what="your activity" />}
            {dashboard?.activity.map((point) => (
              <div className="activity-bar-card" key={point.date}>
                <div className="activity-bar-track">
                  <span style={{ height: `${Math.max(14, point.events * 14)}px` }} />
                </div>
                <strong>{point.events}</strong>
                <span className="muted">{point.label}</span>
                <span className="muted">
                  F {point.focus_level ?? "-"} / M {point.motivation_level ?? "-"}
                </span>
              </div>
            ))}
          </div>
          <p className="muted">
            &ldquo;Mastery&rdquo; estimates how solid each module looks from your notes, quizzes, and practice. A
            &ldquo;fragile&rdquo; label just means it is worth another pass before you build on it.
          </p>
          {/* One card for each module of the course: their space is kept until they are here. */}
          <div
            className="stack module-insights"
            style={dashboardQuery.isLoading ? ({ "--cards-ahead": course.modules.length } as CSSProperties) : undefined}
          >
            {dashboard?.module_insights.map((insight) => (
              <article className="insight-card" key={insight.module_slug}>
                <div className="panel-header">
                  <div>
                    <span className="eyebrow">{insight.confidence_label}</span>
                    <h3>{insight.module_title}</h3>
                  </div>
                  <span className="score-pill">{insight.mastery_percent}% mastery</span>
                </div>
                <p className="muted">{insight.recommendation}</p>
                {insight.risk_flag ? <p className="muted">{insight.risk_flag}</p> : null}
              </article>
            ))}
          </div>
          <div className="stack">
            <div className="panel-header">
              <div>
                <p className="eyebrow">90-day streak</p>
                <h3>Study heat map</h3>
              </div>
            </div>
            <div aria-label="Learning events for each day" className="heatmap-grid" role="list">
              {dashboard?.heatmap.map((point) => {
                const day = `${point.date}: ${point.events} learning ${point.events === 1 ? "event" : "events"}${point.goal_minutes ? `, ${point.goal_minutes} focus minutes` : ""}`;
                return (
                  <div className={`heatmap-cell intensity-${point.intensity}`} key={point.date} role="listitem" title={day}>
                    <span className="sr-only">{day}</span>
                  </div>
                );
              })}
            </div>
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Check-in</p>
              <h2>Track energy, focus, and blockers</h2>
            </div>
          </div>
          <form
            autoComplete="off"
            className="stack"
            onChange={() => {
              if (checkInMutation.isSuccess) {
                checkInMutation.reset();
              }
            }}
            onKeyDown={ignoreHeldKey}
            onSubmit={handleCheckInSubmit}
          >
            <div className="analytics-form-grid">
              <label>
                Motivation
                <input
                  type="range"
                  min={1}
                  max={5}
                  value={checkIn.motivation_level}
                  onChange={(event) =>
                    setCheckIn((current) => ({ ...current, motivation_level: Number(event.target.value) }))
                  }
                />
              </label>
              <label>
                Focus
                <input
                  type="range"
                  min={1}
                  max={5}
                  value={checkIn.focus_level}
                  onChange={(event) => setCheckIn((current) => ({ ...current, focus_level: Number(event.target.value) }))}
                />
              </label>
              <label>
                Energy
                <input
                  type="range"
                  min={1}
                  max={5}
                  value={checkIn.energy_level}
                  onChange={(event) =>
                    setCheckIn((current) => ({ ...current, energy_level: Number(event.target.value) }))
                  }
                />
              </label>
              <label>
                Session minutes
                <input
                  type="number"
                  min={10}
                  max={240}
                  value={checkIn.session_minutes}
                  onChange={(event) =>
                    setCheckIn((current) => ({ ...current, session_minutes: Number(event.target.value) }))
                  }
                />
              </label>
            </div>
            <textarea
              aria-label="Most important outcome for this session"
              className="note-input"
              rows={3}
              placeholder="What is the most important outcome for this session?"
              value={checkIn.today_goal}
              onChange={(event) => setCheckIn((current) => ({ ...current, today_goal: event.target.value }))}
            />
            <textarea
              aria-label="Current blocker"
              className="note-input"
              rows={3}
              placeholder="What is slowing you down right now?"
              value={checkIn.blocker}
              onChange={(event) => setCheckIn((current) => ({ ...current, blocker: event.target.value }))}
            />
            <button className="primary-button" aria-disabled={checkInMutation.isPending} type="submit">
              {checkInMutation.isPending ? "Saving..." : "Save check-in"}
            </button>
            <LiveStatus>
              {checkInMutation.isSuccess
                ? hasNewerEntries(checkIn, EMPTY_CHECK_IN)
                  ? "Your check-in was saved as you sent it. The entries that you changed since then are not saved yet."
                  : "Check-in saved."
                : checkInMutation.isError
                  ? actionError(
                      checkInMutation.error,
                      "Your check-in may not be saved. Your entries are still here, so you can try again.",
                    )
                  : null}
            </LiveStatus>
          </form>
          <div className="stack">
            {dashboard ? null : <NoAnswer query={dashboardQuery} what="your check-ins" />}
            {dashboard && (dashboardQuery.isError || dashboardQuery.isPaused) ? (
              <p className="muted">This list could not be refreshed. Your newest check-in may be missing.</p>
            ) : null}
            {dashboard?.pulses.map((pulse) => (
              <article className="note-card" key={pulse.id}>
                <strong>
                  Focus {pulse.focus_level}/5, motivation {pulse.motivation_level}/5, energy {pulse.energy_level}/5
                </strong>
                <p className="muted">
                  {pulse.session_minutes} min session | <LocalTime value={pulse.created_at} />
                </p>
                {pulse.today_goal ? <p>{pulse.today_goal}</p> : null}
                {pulse.blocker ? <p className="muted">Blocker: {pulse.blocker}</p> : null}
              </article>
            ))}
          </div>
        </section>
      </div>

      <div className="insight-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Adaptive learning path</p>
              <h2 ref={pathHeading} tabIndex={-1}>
                Your next steps
              </h2>
            </div>
            <span className="status-pill in_progress">{adaptivePath?.pace_mode ?? "..."}</span>
          </div>
          {adaptivePath ? <p className="muted">{adaptivePath.adaptation_summary}</p> : null}
          <div className="stack">
            <ReadFailure
              query={pathQuery}
              remember={rememberPathFocus}
              text={
                adaptivePath
                  ? "Your next steps could not be refreshed. The last ones are shown."
                  : "Your next steps could not be loaded."
              }
            />
            <ReadWaiting query={pathQuery} what="your next steps" />
            {pathQuery.isLoading ? <ListPlaceholder label="Loading your next steps..." /> : null}
            {adaptivePath?.steps.map((step) => (
              <article className="path-step-card" key={step.step_number}>
                <div className="panel-header">
                  <div>
                    <span className="eyebrow">Step {step.step_number}</span>
                    <h3>{step.title}</h3>
                  </div>
                  <span className="score-pill">{step.estimated_minutes} min</span>
                </div>
                <p>{step.summary}</p>
                <p className="muted">{step.reason}</p>
                <div className="button-row">
                  <Link className="primary-button" href={step.href}>
                    Open step
                  </Link>
                  <span className="status-pill completed">{step.intensity}</span>
                  <span className="status-pill">{step.recommendation_type}</span>
                </div>
              </article>
            ))}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Study feedback</p>
              <h2>Feedback and recommendations</h2>
            </div>
          </div>
          <p className="muted">Fixed rules write this feedback. No AI model reads your text here.</p>
          <form
            autoComplete="off"
            className="stack"
            onChange={() => {
              if (coachMutation.isSuccess) {
                coachMutation.reset();
              }
            }}
            onKeyDown={ignoreHeldKey}
            onSubmit={handleCoachSubmit}
          >
            <textarea
              aria-label="Describe your study question"
              className="note-input"
              rows={5}
              placeholder="Describe the concept, blocker, or draft plan you want feedback on."
              value={coachPrompt}
              onChange={(event) => setCoachPrompt(event.target.value)}
            />
            <button className="secondary-button" aria-disabled={coachMutation.isPending} type="submit">
              {coachMutation.isPending ? "Checking..." : "Get feedback"}
            </button>
          </form>
          <LiveStatus>
            {coachMutation.isSuccess
              ? coachPrompt.trim() === coachMutation.variables
                ? "Your feedback is ready below."
                : "The feedback on the text that you sent is ready below. It is not about your newer text."
              : coachMutation.isError
                ? actionError(coachMutation.error, "Feedback could not be loaded. You can try again.")
                : null}
          </LiveStatus>
          {liveCoach ? (
            <>
              <article className="insight-card">
                <span className="eyebrow">{liveCoach.signal}</span>
                {/* The API's confidence_label follows the text's length or the skill gap. Nothing measures a confidence, so
                    none is shown. */}
                <h3>Suggested next steps</h3>
                <p>{liveCoach.summary}</p>
                <ul className="goal-list">
                  {liveCoach.recommended_actions.map((action) => (
                    <li key={action}>{action}</li>
                  ))}
                </ul>
              </article>
              <div className="stack">
                {liveCoach.suggested_resources.map((resource) => (
                  <article className="citation-card" key={`${resource.href}-${resource.title}`}>
                    <strong>{resource.title}</strong>
                    <p className="muted">
                      {resource.reason} | {resource.urgency}
                    </p>
                    <p>{resource.summary}</p>
                    <Link className="secondary-button inline-action" href={resource.href}>
                      Open recommendation
                    </Link>
                  </article>
                ))}
              </div>
            </>
          ) : (
            <NoAnswer query={dashboardQuery} what="your feedback" />
          )}
        </section>
      </div>

      <div className="insight-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Skill gap analysis</p>
              <h2 ref={gapHeading} tabIndex={-1}>
                Role-fit readiness
              </h2>
            </div>
            <span className="score-pill">{gapReport?.readiness_percent ?? "–"}% ready</span>
          </div>
          {gapReport ? <p className="muted">{gapReport.role_summary}</p> : null}
          <div className="stack">
            <ReadFailure
              query={gapQuery}
              remember={rememberGapFocus}
              text={
                gapReport
                  ? "This report could not be refreshed. The last one is shown."
                  : "This report could not be loaded."
              }
            />
            <ReadWaiting query={gapQuery} what="this report" />
            {gapQuery.isLoading ? <ListPlaceholder label="Loading this report..." /> : null}
            {gapReport?.gaps.map((gap) => (
              <article className="skill-gap-card" key={gap.skill_id}>
                <div className="panel-header">
                  <div>
                    <strong>{gap.label}</strong>
                    <p className="muted">{gap.evidence}</p>
                  </div>
                  <span className="score-pill">Gap {gap.gap}</span>
                </div>
                <div className="module-progress">
                  <div className="module-progress-track">
                    <span style={{ width: `${Math.min(100, (gap.current_level / gap.target_level) * 100)}%` }} />
                  </div>
                  <p className="muted">
                    Current {gap.current_level}/5 | target {gap.target_level}/5
                  </p>
                </div>
                <ul className="goal-list">
                  {gap.recommended_actions.map((action) => (
                    <li key={action}>{action}</li>
                  ))}
                </ul>
              </article>
            ))}
          </div>
        </section>

        <section className="panel" id="profile-tuning">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Profile tuning</p>
              <h2>Update role targets and pacing</h2>
            </div>
          </div>
          {profileForm ? (
            <form
              autoComplete="off"
              className="stack"
              onChange={() => {
                if (saveProfileMutation.isSuccess) {
                  saveProfileMutation.reset();
                }
              }}
              onKeyDown={ignoreHeldKey}
              onSubmit={handleProfileSubmit}
            >
              <label>
                Target role
                <select
                  value={profileForm.target_role}
                  onChange={(event) => changeProfile({ target_role: event.target.value })}
                >
                  {ROLE_OPTIONS.map((role) => (
                    <option key={role} value={role}>
                      {role}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Preferred pace
                <select
                  value={profileForm.preferred_pace}
                  onChange={(event) => changeProfile({ preferred_pace: event.target.value })}
                >
                  {PACE_OPTIONS.map((pace) => (
                    <option key={pace} value={pace}>
                      {pace}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Weekly goal hours
                <input
                  type="number"
                  min={1}
                  max={40}
                  value={profileForm.weekly_goal_hours}
                  onChange={(event) => changeProfile({ weekly_goal_hours: Number(event.target.value) })}
                />
              </label>
              <div className="analytics-form-grid">
                {SKILL_LABELS.map((skill) => (
                  <label key={skill.id}>
                    <span title={SKILL_HELP[skill.id]}>{skill.label}</span>
                    <input
                      type="range"
                      min={1}
                      max={5}
                      value={profileForm.self_ratings[skill.id] ?? 2}
                      onChange={(event) =>
                        changeProfile({
                          self_ratings: { ...profileForm.self_ratings, [skill.id]: Number(event.target.value) },
                        })
                      }
                    />
                    <span className="muted">{SKILL_HELP[skill.id]}</span>
                  </label>
                ))}
              </div>
              <button className="primary-button" aria-disabled={saveProfileMutation.isPending} type="submit">
                {saveProfileMutation.isPending ? "Saving..." : "Save profile"}
              </button>
              <LiveStatus>
                {saveProfileMutation.isSuccess
                  ? hasNewerEntries(profileForm, saveProfileMutation.data)
                    ? "Your profile was saved as you sent it. The entries that you changed since then are not saved yet."
                    : "Profile saved."
                  : saveProfileMutation.isError
                    ? actionError(
                        saveProfileMutation.error,
                        "Your profile may not be saved. Your entries are still here, so you can try again.",
                      )
                    : null}
              </LiveStatus>
            </form>
          ) : (
            <NoAnswer query={dashboardQuery} what="your profile settings" />
          )}
          <div className="stack">
            {gapReport?.recommendations.map((recommendation) => (
              <article className="citation-card" key={`${recommendation.href}-${recommendation.title}`}>
                <strong>{recommendation.title}</strong>
                <p className="muted">{recommendation.reason}</p>
                <p>{recommendation.summary}</p>
                <Link className="secondary-button inline-action" href={recommendation.href}>
                  Open
                </Link>
              </article>
            ))}
          </div>
        </section>
      </div>

      <div className="two-column-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Course map</p>
              <h2>Current module state</h2>
            </div>
          </div>
          <div className="lesson-list">
            {course.modules.map((module, index) => {
              const moduleProgress = modulesBySlug.get(module.slug);
              return (
                <article className="lesson-card" key={module.slug}>
                  <div>
                    <p className="eyebrow">Step {index + 1}</p>
                    <h3>{module.title}</h3>
                    <p>{module.summary}</p>
                    {moduleProgress ? (
                      <p className="muted">
                        {moduleProgress.status.replace("_", " ")} | {moduleProgress.progress_percent}% progress
                      </p>
                    ) : null}
                    {progress ? null : <p className="muted">–% progress</p>}
                    {moduleProgress?.status === "completed" ? (
                      <p className="muted">Module complete. Update your skill ratings to sharpen the adaptive path.</p>
                    ) : null}
                  </div>
                  <div className="lesson-actions">
                    <Link className="primary-button" href={`/modules/${module.slug}`}>
                      Continue
                    </Link>
                    {moduleProgress?.status === "completed" ? (
                      <a className="secondary-button" href="#profile-tuning">
                        Update ratings
                      </a>
                    ) : null}
                  </div>
                </article>
              );
            })}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Evidence trail</p>
              <h2 ref={evidenceHeading} tabIndex={-1}>
                Recent notes and quiz history
              </h2>
            </div>
          </div>
          <div className="stack">
            <ReadFailure
              query={progressQuery}
              remember={rememberEvidenceFocus}
              text={
                progress
                  ? "Your module states, notes and quiz history could not be refreshed. The last known ones are shown."
                  : "Your module states, notes and quiz history could not be loaded."
              }
            />
            <ReadWaiting query={progressQuery} what="your module states, notes and quiz history" />
            {progressQuery.isLoading ? <ListPlaceholder label="Loading your notes and quiz history..." /> : null}
            {progress?.recent_notes.map((note) => (
              <article className="note-card" key={note.id}>
                <p>{note.body}</p>
                <span className="muted">
                  {note.lesson_slug} | <LocalTime value={note.created_at} />
                </span>
              </article>
            ))}
            {progress?.recent_quiz_attempts.map((attempt) => (
              <article className="citation-card" key={attempt.id}>
                <strong>{attempt.lesson_slug}</strong>
                <p className="muted">
                  Score {attempt.score} | <LocalTime value={attempt.created_at} />
                </p>
              </article>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
