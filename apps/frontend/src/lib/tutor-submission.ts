import { endIfChanged } from "./session-change";
import type { AssistantChatMessage, UserProfile } from "./types";

export type TutorSubmissionPayload = {
  message: string;
  thread_id?: string | null;
  lesson_slug?: string | null;
  page_path?: string | null;
  history?: AssistantChatMessage[];
  top_k?: number;
};

type TabStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export type PendingSubmission = {
  key: string;
  owner: string;
  payload: TutorSubmissionPayload;
};

export const TUTOR_SUBMISSION_STORAGE_KEY = "qcai-tutor-pending-submission";
export const TUTOR_SESSION_CHANGED = "qcai:tutor-session-changed";
const windowMs = 24 * 60 * 60 * 1000;
const uuid7Pattern = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function hex(bytes: Uint8Array): string {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function makeKey(now: number): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  let timestamp = now;
  for (let i = 5; i >= 0; i--) {
    bytes[i] = timestamp % 256;
    timestamp = Math.floor(timestamp / 256);
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x70;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const h = hex(bytes);
  return [h.slice(0, 8), h.slice(8, 12), h.slice(12, 16), h.slice(16, 20), h.slice(20)].join("-");
}

export async function submissionOwner(profile: Pick<UserProfile, "user_id" | "auth_provider">): Promise<string> {
  if (!profile.user_id?.trim() || !profile.auth_provider?.trim()) {
    throw new Error("Your tutor session could not be identified. Refresh and try again.");
  }
  const identity = new TextEncoder().encode(JSON.stringify([profile.auth_provider, profile.user_id]));
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", identity)));
}

export function submissionExpired(pending: PendingSubmission, now = Date.now()): boolean {
  const issued = Number.parseInt(pending.key.replaceAll("-", "").slice(0, 12), 16);
  return issued + windowMs <= now;
}

export function readSubmission(storage: TabStorage, owner: string): PendingSubmission | null {
  // The storage may already be the next learner's, so this comes before each use of it. The tutor shows nothing of this
  // error after a change: it knows that its session has ended.
  if (endIfChanged()) {
    throw new Error("Your tutor session changed. Enter a question for this session.");
  }
  const raw = storage.getItem(TUTOR_SUBMISSION_STORAGE_KEY);
  if (!raw) return null;
  try {
    const p = JSON.parse(raw) as PendingSubmission;
    if (p?.owner === owner && uuid7Pattern.test(p.key) && typeof p.payload?.message === "string"
        && p.payload.message.trim().length > 0 && p.payload.message.length <= 2000
        && (p.payload.history === undefined || (Array.isArray(p.payload.history) && p.payload.history.length <= 8
          && p.payload.history.every(item => (item?.role === "assistant" || item?.role === "user")
            && typeof item.content === "string" && item.content.length <= 4000)))) return p;
  } catch {
    // A corrupt entry has no authenticated owner or replayable request.
  }
  storage.removeItem(TUTOR_SUBMISSION_STORAGE_KEY);
  return null;
}

export function forgetSubmission(storage: TabStorage, key: string): void {
  try {
    const raw = storage.getItem(TUTOR_SUBMISSION_STORAGE_KEY);
    if (!raw || JSON.parse(raw)?.key !== key) return;
    storage.removeItem(TUTOR_SUBMISSION_STORAGE_KEY);
  } catch {
    // A storage error after a successful response must not turn delivery into a retry.
    // readSubmission will remove a malformed entry on the next available access.
  }
}

export function beginSubmission(storage: TabStorage, owner: string, payload: TutorSubmissionPayload, now = Date.now()): PendingSubmission {
  const prior = readSubmission(storage, owner);
  if (prior && prior.payload.message === payload.message) {
    if (!submissionExpired(prior, now)) return prior;
    forgetSubmission(storage, prior.key);
    throw new Error("The prior submission expired. Review the question, then send it to start a new submission.");
  }
  const next = { key: makeKey(now), owner, payload };
  try {
    storage.setItem(TUTOR_SUBMISSION_STORAGE_KEY, JSON.stringify(next));
  } catch {
    throw new Error("This tab could not save the submission. Your question is still in the composer.");
  }
  return next;
}

// The open tutor shows nothing any more. A question that was saved for a retry stays: it has its own check of the owner.
export function endShownConversation(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(TUTOR_SESSION_CHANGED));
  }
}

export function clearTutorSession(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(TUTOR_SUBMISSION_STORAGE_KEY);
  } catch {
    // The tab may have disabled storage.
  }
  endShownConversation();
}
