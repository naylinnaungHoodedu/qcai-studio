import { accountNamed, answerUnused, changeSession, endIfChanged, hasAccountCookie, nothingSent } from "./session-change";
import type { TutorSubmissionPayload } from "./tutor-submission";
import {
  AuthAction,
  AssistantChatResponse,
  AuthSession,
  ArenaLeaderboardEntry,
  ArenaProfile,
  ArenaTicket,
  ArenaStatus,
  AdaptivePath,
  BuilderFeedItem,
  BuilderProfile,
  BuilderScenario,
  BuilderSubmissionResult,
  CourseProgress,
  CourseOverview,
  LearningDashboard,
  LearnerRecord,
  LearnerRecordOperation,
  LearningPulse,
  LearnerProfile,
  LessonDetail,
  ModuleDetail,
  Note,
  PeerReview,
  PublicWebVitalSummary,
  ProjectBrief,
  ProjectSubmission,
  QAHistoryItem,
  QuizAttemptResult,
  QAResponse,
  RealtimeFeedback,
  ReviewQueueItem,
  SearchResult,
  ServiceHealth,
  SkillGapReport,
  SupportRequestReceipt,
  TutorThread,
  TutorThreadDetail,
  UserProfile,
} from "@/lib/types";
import { normalizeAssistantHistory } from "@/lib/assistant-chat";
import { ApiError, describeApiError } from "@/lib/api-errors";
import { AUTH_CSRF_COOKIE_NAME, AUTH_CSRF_HEADER } from "@/lib/auth";
import { isFinalStatus, TimedOutError } from "@/lib/unanswered";

const DEFAULT_PRODUCTION_API_BASE_URL = "https://api.qantumlearn.academy";
const LOCAL_DEV_API_BASE_URL = "http://127.0.0.1:8000";
const SERVER_API_BASE_URL =
  process.env.API_BASE_URL ||
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  (process.env.NODE_ENV === "production" ? DEFAULT_PRODUCTION_API_BASE_URL : LOCAL_DEV_API_BASE_URL);
const CLIENT_API_BASE_URL = "/api/backend";
const DEMO_USER_ID = "demo-learner";
const DEMO_ROLE = "learner";
const PUBLIC_REVALIDATE_SECONDS = 300;
// The longest that a page waits for one read of the API, its body included, on the server and in the browser. A cold start of
// the API must fit the web proxy's 8 s (infra/cloudrun/deployment.md, "Start-up preparation"), so 15 s lets a normal one end.
// A request that changes data is never cut, and neither is a tutor turn (up to 45 s). The exception is an account action: the
// page can be hidden meanwhile, and the action then counts as one that nobody could confirm.
const ANSWER_LIMIT_MS = 15000;
// Answers that arrive within this time share one question to the API whose they are.
const SHARED_CHECK_MS = 10;
// What was sent is not sent again because the question after it failed. So that question is asked once more after this time.
const CHECK_AGAIN_MS = 1000;
// The API does not look at who asks for these, and nobody is shown the answer to an event. Each other answer is a learner's.
const ANSWERS_ABOUT_NOBODY = /^\/(?:health|search|analytics\/events|arena\/(?:leaderboard|status)|builder\/feed|projects\/catalog)(?:\?|$)/;
const GUEST_CSRF_COOKIE_NAME = "qcai_guest_csrf";
const PUBLIC_WEB_VITAL_RETRY_DELAY_MS = 250;
const ENABLE_DEMO_AUTH =
  process.env.ENABLE_DEMO_AUTH != null
    ? process.env.ENABLE_DEMO_AUTH === "true"
    : process.env.NEXT_PUBLIC_ENABLE_DEMO_AUTH != null
      ? process.env.NEXT_PUBLIC_ENABLE_DEMO_AUTH === "true"
      : process.env.NODE_ENV !== "production";

type FetchOptions = RequestInit & {
  headers?: HeadersInit;
  cacheMode?: "public" | "private";
};

function readCookieValue(name: string): string | null {
  if (typeof document === "undefined") {
    return null;
  }
  const prefix = `${name}=`;
  const match = document.cookie
    .split(";")
    .map((item) => item.trim())
    .find((item) => item.startsWith(prefix));
  if (!match) {
    return null;
  }
  return decodeURIComponent(match.slice(prefix.length));
}

function applyCsrfHeader(headers: Headers): void {
  if (headers.has("authorization") || headers.has(AUTH_CSRF_HEADER)) {
    return;
  }
  const csrfToken = readCookieValue(AUTH_CSRF_COOKIE_NAME) || readCookieValue(GUEST_CSRF_COOKIE_NAME);
  if (csrfToken) {
    headers.set(AUTH_CSRF_HEADER, csrfToken);
  }
}

function applyDemoAuthHeaders(headers: Headers): void {
  if (!ENABLE_DEMO_AUTH) {
    headers.delete("x-demo-user");
    headers.delete("x-demo-role");
    return;
  }
  if (headers.has("authorization")) {
    headers.delete("x-demo-user");
    headers.delete("x-demo-role");
    return;
  }
  if (!headers.has("x-demo-user")) {
    headers.set("x-demo-user", DEMO_USER_ID);
  }
  if (!headers.has("x-demo-role")) {
    headers.set("x-demo-role", DEMO_ROLE);
  }
}

function resolveApiBaseUrl(): string {
  if (typeof window === "undefined") {
    return SERVER_API_BASE_URL;
  }
  return CLIENT_API_BASE_URL;
}

// The read is raced against the limit and gets no signal for it: Next.js does not share a fetch that has a signal between
// the components of one render (next/dist/server/lib/dedupe-fetch.js). A caller's own signal goes to fetch unchanged.
// late: what the wait ends with. A status that has come before its body stays known.
type Late = { error: Error };
function withAnswerLimit<T>(read: (late: Late) => Promise<T>): Promise<T> {
  const late: Late = {
    error: new TimedOutError(`The API did not answer within ${ANSWER_LIMIT_MS / 1000} seconds, so the request timed out.`),
  };
  let timer: ReturnType<typeof setTimeout> | undefined;
  const limit = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => reject(late.error), ANSWER_LIMIT_MS);
  });
  return Promise.race([read(late), limit]).finally(() => clearTimeout(timer));
}

let nextCheck: Promise<void> | undefined;
// Asks who is signed in, always after the answers that wait for it are complete (accountNamed() in session-change.ts).
function checkAccount(wait = SHARED_CHECK_MS): Promise<void> {
  nextCheck ??= new Promise<void>((resolve) => setTimeout(resolve, wait)).then(async () => {
    nextCheck = undefined;
    if (!endIfChanged()) {
      await fetchMe();
    }
  });
  return nextCheck;
}

async function apiFetch<T>(path: string, options: FetchOptions = {}): Promise<T> {
  const { cacheMode = "private", ...requestOptions } = options;
  const headers = new Headers(requestOptions.headers);
  if (requestOptions.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const method = (requestOptions.method ?? "GET").toUpperCase();
  const isPublicRequest = cacheMode === "public";
  const isSafeMethod = method === "GET" || method === "HEAD" || method === "OPTIONS";
  // A page on the server is filled as for nobody, and a request there says nothing of the visitor: the learner of the browser
  // can change while the page is on its way. What belongs to a learner is read in the open page.
  if (typeof window !== "undefined") {
    if (!isPublicRequest || !isSafeMethod) {
      applyCsrfHeader(headers);
    }
    if (!isPublicRequest) {
      applyDemoAuthHeaders(headers);
    }
  }

  const fetchOptions = {
    ...requestOptions,
    headers,
  };
  if (
    cacheMode === "public" &&
    typeof window === "undefined" &&
    (method === "GET" || method === "HEAD")
  ) {
    fetchOptions.next = { revalidate: PUBLIC_REVALIDATE_SECONDS };
  } else {
    fetchOptions.cache = "no-store";
  }

  // What the learner of this tab does must not go out under the session of another one. A request without cookies belongs to
  // nobody.
  const writes = !isSafeMethod && requestOptions.credentials !== "omit";
  if (writes && endIfChanged()) {
    throw nothingSent();
  }
  // An account action is what changes the session, so its own answer is used after a change.
  const isAccountRequest = path.startsWith("/auth/");
  const writesForLearner = writes && !isAccountRequest;
  const aboutLearner = (writesForLearner || isSafeMethod) && !isPublicRequest && !ANSWERS_ABOUT_NOBODY.test(path);
  const request = async (late?: Late): Promise<T> => {
    const result = await sendRequest<T>(`${resolveApiBaseUrl()}${path}`, fetchOptions, aboutLearner, late);
    if (aboutLearner && !isAccountRequest && hasAccountCookie()) {
      const check = checkAccount();
      // The second check is shared as every check is, so another answer can bring it sooner or wait for it.
      const again = (error: unknown) => {
        if (error instanceof ApiError && isFinalStatus(error.status)) throw error;
        return checkAccount(CHECK_AGAIN_MS);
      };
      await (writes ? check.catch(again) : check).catch((error: unknown) => {
        // What was sent has arrived, so the error of the check must not read as its refusal.
        throw writes ? new Error("We could not confirm that this worked. Check it before you send it again.") : error;
      });
    }
    return result;
  };
  const answer = isSafeMethod || isAccountRequest ? withAnswerLimit(request) : request();
  // Once the whole answer or its error is here, and before the caller gets it: it may be about the learner before. A public
  // read is about nobody.
  return answer.finally(() => {
    if (endIfChanged() && (writesForLearner || (isSafeMethod && !isPublicRequest))) {
      throw answerUnused();
    }
  });
}

async function sendRequest<T>(url: string, options: RequestInit, aboutLearner: boolean, late?: Late): Promise<T> {
  const response = await fetch(url, options);
  // The body can take long, and the page of the learner before must not stay on the screen until it is here.
  endIfChanged();
  if (!response.ok) {
    if (aboutLearner && response.status === 401) {
      accountNamed(null);
    }
    const terminal = response.status === 503 && response.headers.get("X-Tutor-Submission-Status") === "new-submission-required";
    let messageIsDetail = false;
    let detail =
      describeApiError(response.status, response.headers, {}) || `API request failed: ${response.status}`;
    if (late) {
      late.error = new ApiError(response.status, detail, terminal);
    }
    try {
      const payload = (await response.json()) as { detail?: unknown; error?: unknown };
      const describedError = describeApiError(response.status, response.headers, payload);
      if (describedError) {
        detail = describedError;
        messageIsDetail = payload.detail === describedError;
      }
    } catch {
      // Keep the status-based fallback when the error body is not JSON.
    }
    throw new ApiError(response.status, detail, terminal, messageIsDetail);
  }

  return response.json() as Promise<T>;
}

export function getApiBaseUrl(): string {
  return SERVER_API_BASE_URL;
}

export function getClientApiBaseUrl(): string {
  return CLIENT_API_BASE_URL;
}

export async function fetchCourseOverview(): Promise<CourseOverview> {
  return apiFetch<CourseOverview>("/content/course", { cacheMode: "public" });
}

export async function fetchCourseProgress(): Promise<CourseProgress> {
  return apiFetch<CourseProgress>("/content/progress");
}

export async function fetchModule(slug: string): Promise<ModuleDetail> {
  return apiFetch<ModuleDetail>(`/content/modules/${slug}`, { cacheMode: "public" });
}

export async function fetchLesson(slug: string): Promise<LessonDetail> {
  return apiFetch<LessonDetail>(`/content/lessons/${slug}`, { cacheMode: "public" });
}

export async function fetchLessonNotes(
  slug: string,
  options: { limit?: number; offset?: number } = {},
): Promise<Note[]> {
  const params = new URLSearchParams();
  if (options.limit) {
    params.set("limit", String(options.limit));
  }
  if (options.offset) {
    params.set("offset", String(options.offset));
  }
  const suffix = params.size ? `?${params.toString()}` : "";
  return apiFetch<Note[]>(`/content/lessons/${slug}/notes${suffix}`);
}

export async function createLessonNote(
  slug: string,
  body: string,
  anchorValue?: string,
): Promise<Note> {
  return apiFetch<Note>(`/content/lessons/${slug}/notes`, {
    method: "POST",
    body: JSON.stringify({
      body,
      anchor_type: anchorValue ? "chapter" : null,
      anchor_value: anchorValue ?? null,
    }),
  });
}

export async function askQuestion(
  question: string,
  lessonSlug?: string,
): Promise<QAResponse> {
  return apiFetch<QAResponse>("/qa/ask", {
    method: "POST",
    body: JSON.stringify({
      question,
      lesson_slug: lessonSlug ?? null,
      top_k: 4,
    }),
  });
}

export async function chatWithTeachingAssistant(payload: TutorSubmissionPayload, submissionKey?: string): Promise<AssistantChatResponse> {
  // The question takes the shown conversation along. A question with a key has just been checked: the key belongs to a learner.
  if (!submissionKey && hasAccountCookie()) {
    await checkAccount().catch(() => {
      throw new Error("We could not check who is signed in, so your question was not sent. You can try again.");
    });
  }
  return apiFetch<AssistantChatResponse>("/assistant/chat", {
    method: "POST",
    headers: submissionKey ? { "Idempotency-Key": submissionKey } : undefined,
    body: JSON.stringify({
      message: payload.message,
      thread_id: payload.thread_id ?? null,
      lesson_slug: payload.lesson_slug ?? null,
      page_path: payload.page_path ?? null,
      history: normalizeAssistantHistory(payload.history ?? []),
      top_k: payload.top_k ?? 4,
    }),
  });
}

export async function fetchTutorThreads(): Promise<TutorThread[]> {
  return apiFetch<TutorThread[]>("/assistant/threads");
}

export async function fetchTutorThread(threadId: string): Promise<TutorThreadDetail> {
  return apiFetch<TutorThreadDetail>(`/assistant/threads/${encodeURIComponent(threadId)}`);
}

export async function createTutorThread(title?: string): Promise<TutorThread> {
  return apiFetch<TutorThread>("/assistant/threads", {
    method: "POST",
    body: JSON.stringify({ title: title ?? null }),
  });
}

export async function fetchLearnerRecord(): Promise<LearnerRecord> {
  return apiFetch<LearnerRecord>("/learner-record");
}

export async function postLearnerRecordOperations(
  operations: LearnerRecordOperation[],
  expectedRecordVersion: number,
): Promise<{ receipts: Array<{ operation_id: string; status: "applied" | "duplicate" }>; record: LearnerRecord }> {
  return apiFetch("/learner-record/operations", {
    method: "POST",
    body: JSON.stringify({ operations, expected_record_version: expectedRecordVersion }),
  });
}

export async function fetchQAHistory(
  lessonSlug?: string,
  options: { limit?: number; offset?: number } = {},
): Promise<QAHistoryItem[]> {
  const params = new URLSearchParams();
  if (lessonSlug) {
    params.set("lesson_slug", lessonSlug);
  }
  if (options.limit) {
    params.set("limit", String(options.limit));
  }
  if (options.offset) {
    params.set("offset", String(options.offset));
  }
  return apiFetch<QAHistoryItem[]>(`/qa/history?${params.toString()}`);
}

export async function searchContent(
  query: string,
  lessonSlug?: string,
): Promise<SearchResult[]> {
  const params = new URLSearchParams({ query });
  if (lessonSlug) {
    params.set("lesson_slug", lessonSlug);
  }
  return apiFetch<SearchResult[]>(`/search?${params.toString()}`);
}

// Who is signed in, only for the browser.
export async function fetchMe(): Promise<UserProfile> {
  const user = await apiFetch<UserProfile>("/auth/me");
  if (typeof user?.user_id !== "string" || !user.user_id.trim()) {
    throw new Error("Your session could not be identified. Refresh and try again.");
  }
  accountNamed(user);
  return user;
}

// A sign-in and a new account. An answer that names no learner confirms nothing.
function startSession(path: string, done: "signed-in" | "registered", email: string, password: string): Promise<AuthSession> {
  return changeSession(async () => {
    const session = await apiFetch<AuthSession>(path, { method: "POST", body: JSON.stringify({ email, password }) });
    if (!session?.user?.user_id) {
      throw new Error("The answer names no learner.");
    }
    return session;
  }, done);
}

export async function registerAccount(email: string, password: string): Promise<AuthSession> {
  return startSession("/auth/register", "registered", email, password);
}

export async function loginAccount(email: string, password: string): Promise<AuthSession> {
  return startSession("/auth/login", "signed-in", email, password);
}

export async function logoutAccount(): Promise<AuthAction> {
  return changeSession(() => apiFetch<AuthAction>("/auth/logout", {
    method: "POST",
  }), "signed-out");
}

export async function deleteAccount(password: string): Promise<AuthAction> {
  return changeSession(() => apiFetch<AuthAction>("/auth/account", {
    method: "DELETE",
    body: JSON.stringify({ password }),
  }), "deleted");
}

export async function postAnalyticsEvent(
  eventType: string,
  lessonSlug?: string,
  payload: Record<string, unknown> = {},
): Promise<void> {
  await apiFetch("/analytics/events", {
    method: "POST",
    body: JSON.stringify({
      event_type: eventType,
      lesson_slug: lessonSlug ?? null,
      payload,
    }),
  });
}

export async function postPublicWebVital(payload: {
  metric_id: string;
  metric_name: string;
  path: string;
  value: number;
  delta?: number | null;
  rating: string;
  navigation_type?: string | null;
  connection_type?: string | null;
  // A strict sample (Phase 11 design E6b) carries all three; the reporter always sends them (lib/web-vitals.ts).
  route?: string;
  build_sha?: string;
  form_factor?: "desktop" | "mobile";
}): Promise<void> {
  const isRetryableTelemetryError = (error: unknown): boolean => {
    if (!(error instanceof Error)) {
      return false;
    }
    const message = error.message.toLowerCase();
    return (
      message.includes("timed out") ||
      message.includes("could not reach") ||
      message.includes("upstream_timeout") ||
      message.includes("upstream_unavailable") ||
      message.includes("api request failed: 502") ||
      message.includes("api request failed: 503") ||
      message.includes("api request failed: 504")
    );
  };

  for (let attempt = 1; attempt <= 2; attempt += 1) {
    try {
      // Phase 11 slice 11-C (plan C10): the route is anonymous (the origin check only), so a sample carries no cookies. A
      // guest session set while it is in flight (a link prefetch to a guest-bootstrap page) cannot then pair a guest
      // cookie with a CSRF header read before it arrived, which the API refuses (403).
      await apiFetch("/analytics/public-web-vitals", {
        method: "POST",
        cacheMode: "public",
        credentials: "omit",
        keepalive: true,
        body: JSON.stringify(payload),
      });
      return;
    } catch (error) {
      if (attempt === 2 || !isRetryableTelemetryError(error)) {
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, PUBLIC_WEB_VITAL_RETRY_DELAY_MS));
    }
  }
}

export async function fetchPublicWebVitalsSummary(): Promise<PublicWebVitalSummary> {
  return apiFetch<PublicWebVitalSummary>("/analytics/public-web-vitals/summary", {
    cacheMode: "public",
  });
}

export async function fetchServiceHealth(cacheMode: "public" | "private" = "public"): Promise<ServiceHealth> {
  return apiFetch<ServiceHealth>("/health", { cacheMode });
}

export async function submitSupportRequest(payload: {
  name: string;
  email: string;
  organization?: string | null;
  request_type: string;
  page_url?: string | null;
  message: string;
  website?: string | null;
}): Promise<SupportRequestReceipt> {
  return apiFetch<SupportRequestReceipt>("/support/requests", {
    method: "POST",
    cacheMode: "public",
    body: JSON.stringify(payload),
  });
}

// The API scores the responses itself; the score in the result is the one it stored.
export async function recordQuizAttempt(
  lessonSlug: string,
  responses: Record<string, string>,
): Promise<QuizAttemptResult> {
  return apiFetch<QuizAttemptResult>("/content/quiz-attempts", {
    method: "POST",
    body: JSON.stringify({
      lesson_slug: lessonSlug,
      responses,
    }),
  });
}

export async function fetchArenaLeaderboard(): Promise<ArenaLeaderboardEntry[]> {
  return apiFetch<ArenaLeaderboardEntry[]>("/arena/leaderboard");
}

export async function fetchOwnArenaProfile(): Promise<ArenaProfile | null> {
  return apiFetch<ArenaProfile | null>("/arena/me");
}

export async function requestArenaTicket(): Promise<ArenaTicket> {
  return apiFetch<ArenaTicket>("/arena/ticket", { method: "POST" });
}

export async function fetchArenaStatus(): Promise<ArenaStatus> {
  return apiFetch<ArenaStatus>("/arena/status");
}

export async function fetchBuilderScenarios(): Promise<BuilderScenario[]> {
  return apiFetch<BuilderScenario[]>("/builder/scenarios");
}

export async function fetchBuilderProfile(): Promise<BuilderProfile> {
  return apiFetch<BuilderProfile>("/builder/profile");
}

export async function fetchBuilderFeed(
  options: { limit?: number; offset?: number } = {},
): Promise<BuilderFeedItem[]> {
  const params = new URLSearchParams();
  if (options.limit) {
    params.set("limit", String(options.limit));
  }
  if (options.offset) {
    params.set("offset", String(options.offset));
  }
  const suffix = params.size ? `?${params.toString()}` : "";
  return apiFetch<BuilderFeedItem[]>(`/builder/feed${suffix}`);
}

export async function submitBuilderScenario(
  scenarioSlug: string,
  placements: Record<string, string>,
): Promise<BuilderSubmissionResult> {
  return apiFetch<BuilderSubmissionResult>("/builder/submit", {
    method: "POST",
    body: JSON.stringify({
      scenario_slug: scenarioSlug,
      placements,
    }),
  });
}

export async function shareBuilderScenario(
  scenarioSlug: string,
  caption: string,
  placements: Record<string, string>,
): Promise<BuilderFeedItem> {
  return apiFetch<BuilderFeedItem>("/builder/share", {
    method: "POST",
    body: JSON.stringify({
      scenario_slug: scenarioSlug,
      caption,
      placements,
    }),
  });
}

export async function fetchLearningDashboard(): Promise<LearningDashboard> {
  return apiFetch<LearningDashboard>("/insights/dashboard");
}

export async function fetchAdaptivePath(): Promise<AdaptivePath> {
  return apiFetch<AdaptivePath>("/insights/path");
}

export async function fetchSkillGapReport(): Promise<SkillGapReport> {
  return apiFetch<SkillGapReport>("/insights/skill-gap");
}

export async function updateLearnerProfile(payload: {
  target_role: string;
  weekly_goal_hours: number;
  preferred_pace: string;
  focus_area?: string | null;
  self_ratings: Record<string, number>;
}): Promise<LearnerProfile> {
  return apiFetch<LearnerProfile>("/insights/profile", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function createLearningCheckIn(payload: {
  motivation_level: number;
  focus_level: number;
  energy_level: number;
  session_minutes: number;
  today_goal?: string;
  blocker?: string;
}): Promise<LearningPulse> {
  return apiFetch<LearningPulse>("/insights/check-ins", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function requestRealtimeFeedback(payload: {
  context_type: string;
  content: string;
  lesson_slug?: string;
  project_slug?: string;
  score?: number;
}): Promise<RealtimeFeedback> {
  return apiFetch<RealtimeFeedback>("/insights/realtime-feedback", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchProjectCatalog(): Promise<ProjectBrief[]> {
  return apiFetch<ProjectBrief[]>("/projects/catalog");
}

export async function fetchMyProjectSubmissions(
  options: { limit?: number; offset?: number } = {},
): Promise<ProjectSubmission[]> {
  const params = new URLSearchParams();
  if (options.limit) {
    params.set("limit", String(options.limit));
  }
  if (options.offset) {
    params.set("offset", String(options.offset));
  }
  const suffix = params.size ? `?${params.toString()}` : "";
  return apiFetch<ProjectSubmission[]>(`/projects/my-submissions${suffix}`);
}

export async function fetchProjectReviewQueue(
  options: { limit?: number; offset?: number } = {},
): Promise<ReviewQueueItem[]> {
  const params = new URLSearchParams();
  if (options.limit) {
    params.set("limit", String(options.limit));
  }
  if (options.offset) {
    params.set("offset", String(options.offset));
  }
  const suffix = params.size ? `?${params.toString()}` : "";
  return apiFetch<ReviewQueueItem[]>(`/projects/review-queue${suffix}`);
}

export async function createProjectSubmission(payload: {
  project_slug: string;
  title: string;
  solution_summary: string;
  implementation_notes: string;
  confidence_level: number;
}): Promise<ProjectSubmission> {
  return apiFetch<ProjectSubmission>("/projects/submissions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function submitPeerReview(payload: {
  submission_id: number;
  rubric_scores: Record<string, number>;
  feedback: string;
}): Promise<PeerReview> {
  return apiFetch<PeerReview>("/projects/reviews", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function retractProjectSubmission(
  submissionId: number,
): Promise<ProjectSubmission> {
  return apiFetch<ProjectSubmission>(`/projects/submissions/${submissionId}`, {
    method: "DELETE",
  });
}
