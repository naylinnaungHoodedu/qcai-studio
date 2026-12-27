import { ApiError } from "@/lib/api-errors";
import { SessionChangedError } from "@/lib/unanswered";
import { AUTH_CSRF_COOKIE_NAME, AUTH_CSRF_HEADER, isGuestUser, type Learner } from "@/lib/auth";
import { clearTutorSession, endShownConversation } from "@/lib/tutor-submission";

// Another learner may use this tab from now on, so nothing that the tab has read for the one before may stay. This is the
// one place that ends it, whatever shows the change. The rule: from the first end on this document shows and sends nothing
// any more, whatever still arrives, and only a full load of the page does. components/providers.tsx puts a page without data
// in the place of everything else. The same name is used for the message to the other tabs.
const PRIVATE_DATA_ENDED = "qcai:private-data-ended";
// The last change of the session that a tab of this browser has made: its time by the browser's clock, and a random number
// that tells two changes of the same moment apart.
const SESSION_CHANGED_STORAGE_KEY = "qcai-session-changed-at";
// What the last account action came to, for the account page after its new load: one of these words, and nothing else. The
// texts say what was done, not who is signed in.
const OUTCOME_STORAGE_KEY = "qcai-account-outcome";
export const OUTCOMES = {
  "signed-in": "You signed in with a persistent account session.",
  registered: "Your account was created, and this browser was signed in to it.",
  "signed-out": "You signed out of the local account session.",
  deleted: "Your account and learner records were deleted from this deployment.",
  refused: "Your last action was refused, so it was not done.",
  unconfirmed: "We could not confirm that your last action worked.",
} as const;
export type Outcome = keyof typeof OUTCOMES;

// The two cookies of a session that a page can read. Each sign-in, here or with the external provider, makes a new random
// value of the first one, and a guest keeps the second one.
function readableSession(): { account: string; guest: string } {
  const cookies = (typeof document === "undefined" ? "" : document.cookie).split(";").map((item) => item.trim());
  const value = (name: string) => cookies.find((item) => item.startsWith(`${name}=`)) ?? "";
  return { account: value(AUTH_CSRF_COOKIE_NAME), guest: value("qcai_guest_csrf") };
}

// Whose data the tab holds: the session at the start of the page, which comes without any data (lib/api.ts). The first guest
// cookie of a visit is added later.
let dataOf = readableSession();
// Whom the API has named under the account cookie of this page.
let account: string | undefined;
// The account cookie of a session that is over on the server while its cookies are still here.
let over = "";
// The data has ended. Nothing takes this back.
let retired = false;
// The new load of a retired page. It is a thing of its own, because a load can fail, be given up or have to wait.
type Load = "none" | "checking" | "pending" | "waiting" | "late";
let load: Load = "none";
// An account action can take long to answer after it has changed the session. The hidden page then says what it waits for.
const CHECKING_MS = 2_000;
// The browser may refuse that load, or the reader may stop it. A page that is still here after this time offers the load.
const LOAD_LATE_MS = 10_000;
// The browser says that the network is back a little before a page can be loaded. A load at once can end on its error page.
const NETWORK_BACK_MS = 1_000;
let timer: ReturnType<typeof setTimeout> | undefined;
// The account actions of this tab that have no answer yet.
let running = 0;
// What the last one came to, until the next read of the session, and what the page before this load has left to say.
let outcome: Outcome | undefined;
let outcomeBefore = savedOutcome();
let otherTabs: BroadcastChannel | null = null;
// The stored change that this page needs no answer to: nothing was read here before it. Read once: another tab can store a
// newer one at any moment.
const handledChange = storedChange();

function onAccountPage(): boolean {
  return typeof window !== "undefined" && window.location.pathname === "/account";
}

function loadedAgain(): boolean {
  if (typeof window === "undefined") {
    return false;
  }
  const [visit] = performance.getEntriesByType("navigation") as PerformanceNavigationTiming[];
  return visit?.type === "reload";
}

// Read once and deleted, by whichever page comes next. Only a page that was loaded anew says it: a later visit does not.
function savedOutcome(): Outcome | null {
  try {
    const word = window.sessionStorage.getItem(OUTCOME_STORAGE_KEY);
    window.sessionStorage.removeItem(OUTCOME_STORAGE_KEY);
    return word && Object.hasOwn(OUTCOMES, word) && onAccountPage() && loadedAgain() ? (word as Outcome) : null;
  } catch {
    // The server has no storage, and a browser may refuse it. Then nothing is said.
    return null;
  }
}

// The first account page after the load says it. A page that has ended leaves it to the next. That a sign-in has worked waits
// for the first real answer to who is signed in: a browser may not have kept the session.
export function takeOutcome(checked: boolean): Outcome | null {
  if (retired) {
    return null;
  }
  // The page has shown what its own last action came to, and this session goes on. A later end is another matter.
  outcome = undefined;
  if (!checked && (outcomeBefore === "signed-in" || outcomeBefore === "registered")) {
    return null;
  }
  const word = outcomeBefore;
  outcomeBefore = null;
  return word;
}

// For the page that waits for its load.
export function waitingOutcome(): Outcome | null {
  return (onAccountPage() && (outcome ?? outcomeBefore)) || null;
}

// The load that takes the place of this page, or "" as long as the data has not ended.
export function loadInstead(): Load | "" {
  return retired ? load : "";
}

export function onPrivateDataEnd(run: () => void): () => void {
  window.addEventListener(PRIVATE_DATA_ENDED, run);
  return () => window.removeEventListener(PRIVATE_DATA_ENDED, run);
}

// Whether the readable cookies are still those of the tab's data. Beside an account the guest cookie says nothing. A guest
// cookie where there was none is no change: nobody else was here in between. Each page brings one (proxy.ts).
// Limit: two pages that are opened at the same moment of a first visit can bring two, and one of them is then loaded anew.
function sameCookies(): boolean {
  const now = readableSession();
  const same = now.account || dataOf.account
    ? now.account === dataOf.account
    : !dataOf.guest || now.guest === dataOf.guest;
  if (same) {
    dataOf = now;
  }
  return same;
}

function storedChange(): string {
  try {
    return window.localStorage.getItem(SESSION_CHANGED_STORAGE_KEY) ?? "";
  } catch {
    // The server has no storage, and a browser may refuse it.
    return "";
  }
}

// A sign-out whose answer was lost may leave its cookies here, so what another tab has stored counts as well.
// Limit: the external provider's return stores and sends nothing, so an open tab notices it by its cookies, when it is
// looked at next, gets an answer or writes.
function changedElsewhere(): boolean {
  const change = storedChange();
  return !sameCookies() || (change !== "" && change !== handledChange);
}

// A browser may lack the channel or refuse it. The other tabs then find the stored time, or compare their cookies.
function channel(): BroadcastChannel | null {
  try {
    otherTabs ??= new BroadcastChannel(PRIVATE_DATA_ENDED);
  } catch {
    // No channel.
  }
  return otherTabs;
}

function tellOtherTabs(): void {
  try {
    window.localStorage.setItem(SESSION_CHANGED_STORAGE_KEY, `${Date.now()} ${Math.random()}`);
  } catch {
    // The browser may have disabled storage.
  }
  try {
    channel()?.postMessage(null);
  } catch {
    // The same.
  }
}

function stopTimer(): void {
  clearTimeout(timer);
  timer = undefined;
}

// The word is saved first, because the browser may leave the page at any moment after it.
function setLoad(next: Load): void {
  const word = waitingOutcome();
  if (word) {
    try {
      window.sessionStorage.setItem(OUTCOME_STORAGE_KEY, word);
    } catch {
      // The new page then says nothing of it.
    }
  }
  stopTimer();
  load = next;
  window.dispatchEvent(new Event(PRIVATE_DATA_ENDED));
}

function overStays(): boolean {
  return over !== "" && readableSession().account === over;
}

// Also for the reader's own press, which always tries: a browser can say wrongly that there is no network.
// The cookies of an account that is over go first. The page's server takes them away, because scripts cannot see them all,
// and only if they are still the same ones: another tab can have signed in. As long as they stay, a new page would end too.
export function loadAnew(): void {
  if (load === "pending") {
    return;
  }
  setLoad("pending");
  const attempt = setTimeout(() => setLoad("late"), LOAD_LATE_MS);
  timer = attempt;
  if (!overStays()) {
    reload();
    return;
  }
  const headers = { [AUTH_CSRF_HEADER]: decodeURIComponent(over.slice(AUTH_CSRF_COOKIE_NAME.length + 1)) };
  void fetch("/auth/end-session", { method: "POST", headers, cache: "no-store" }).catch(() => null).then(() => {
    // An answer after the end of the wait starts nothing: the button is there.
    if (timer === attempt) {
      if (overStays()) {
        setLoad("late");
      } else {
        reload();
      }
    }
  });
}

function reload(): void {
  try {
    window.location.reload();
  } catch {
    setLoad("late");
  }
}

// The load of an ended page waits for the answer of an account action, whose word it takes along, and for the network:
// without one the browser would leave the page for its own error page.
function loadWhenPossible(): void {
  if (!retired || (load !== "none" && load !== "checking")) {
    return;
  }
  if (running > 0) {
    if (load === "none") {
      timer ??= setTimeout(() => setLoad("checking"), CHECKING_MS);
    }
  } else if (navigator.onLine === false && !over) {
    setLoad("waiting");
  } else {
    loadAnew();
  }
}

// Ends all data of the learner before, at once and as often as it is called, also while an account action runs. Only an
// action of this tab is told to the others, so two tabs never tell each other without end. keepQuestion: the learner may be
// the same one, so a tutor question saved for a retry stays. It has its own check of the owner.
function endPrivateData({ tell = false, keepQuestion = false } = {}): void {
  if (!retired) {
    retired = true;
    // Hidden first, because the browser paints the old page while the new one is on its way.
    document.documentElement.hidden = true;
  }
  if (keepQuestion) {
    endShownConversation();
  } else {
    clearTutorSession();
  }
  window.dispatchEvent(new Event(PRIVATE_DATA_ENDED));
  if (tell) {
    tellOtherTabs();
  }
  loadWhenPossible();
}

// For the moments at which a change made in another tab may not have been told here yet, or never will be, such as each
// answer of the API. True means that what this page holds, sends or gets belongs to nobody any more.
export function endIfChanged(): boolean {
  if (!retired) {
    if (!changedElsewhere()) {
      return false;
    }
    endPrivateData();
  }
  return true;
}

// Watches for what happens outside this page, as long as the page is open.
export function watchSession(): () => void {
  const lookedAt = () => {
    if (document.visibilityState === "visible") {
      endIfChanged();
    }
  };
  // A page asks for its load by itself only once. A step back inside the site gives that load up, and so does a page that goes
  // away, also when the browser keeps it for the Back button. After that there is the button.
  const steppedBack = () => {
    if (load === "pending") {
      setLoad("late");
    }
  };
  const networkBack = () => {
    setTimeout(() => {
      if (load === "waiting") {
        load = "none";
        loadWhenPossible();
      }
    }, NETWORK_BACK_MS);
  };
  const gone = () => {
    load = load === "pending" || load === "late" ? "late" : "none";
    stopTimer();
  };
  // The browser shows a page again as it was left (its back/forward cache). Nothing here can say for sure who is signed in
  // now, so its data always ends.
  const shownAgain = (event: PageTransitionEvent) => {
    if (event.persisted) {
      endPrivateData({ keepQuestion: !changedElsewhere() });
    }
  };
  const messages = channel();
  if (messages) {
    messages.onmessage = () => endPrivateData();
  }
  window.addEventListener("storage", endIfChanged);
  window.addEventListener("focus", lookedAt);
  document.addEventListener("visibilitychange", lookedAt);
  window.addEventListener("popstate", steppedBack);
  window.addEventListener("online", networkBack);
  window.addEventListener("pagehide", gone);
  window.addEventListener("pageshow", shownAgain);
  // What has changed before anybody listened.
  endIfChanged();
  return () => {
    window.removeEventListener("storage", endIfChanged);
    window.removeEventListener("focus", lookedAt);
    document.removeEventListener("visibilitychange", lookedAt);
    window.removeEventListener("popstate", steppedBack);
    window.removeEventListener("online", networkBack);
    window.removeEventListener("pagehide", gone);
    window.removeEventListener("pageshow", shownAgain);
    messages?.close();
    otherTabs = null;
  };
}

// Runs a sign-in, a new account, a sign-out or a delete. done is what it comes to when it works.
export async function changeSession<T>(action: () => Promise<T>, done: Outcome): Promise<T> {
  // An ended page sends nothing, and it keeps the word that it has.
  if (retired) {
    throw nothingSent();
  }
  running += 1;
  try {
    // At the press itself. lib/api.ts compares once more right before it sends, and sends nothing on an ended page.
    endIfChanged();
    const result = await action();
    outcome = done;
    endPrivateData({ tell: true });
    return result;
  } catch (error) {
    const refused = (error instanceof ApiError && error.status < 500) || (error instanceof SessionChangedError && !error.sent);
    outcome = refused ? "refused" : "unconfirmed";
    // A sign-in that has worked brings a new cookie, also when the rest of its answer is lost. Without one the browser has
    // the same session as before. A sign-out may have ended the session on the server without a sign here, unless it was
    // refused. After a refusal new cookies are the work of another tab, and that tab has told the others.
    if (changedElsewhere() || (!refused && (done === "signed-out" || done === "deleted"))) {
      endPrivateData({ tell: !refused });
    }
    throw error;
  } finally {
    running -= 1;
    loadWhenPossible();
  }
}

export function nothingSent(): SessionChangedError {
  return new SessionChangedError("The session in this browser has changed, so nothing was sent.", false);
}

export function answerUnused(): SessionChangedError {
  return new SessionChangedError("The session in this browser has changed, so the answer is not used.", true);
}

// Whether an account cookie is here, and with it the need to ask whose an answer is.
export function hasAccountCookie(): boolean {
  return !retired && dataOf.account !== "";
}

// What the API says of who is signed in: null is nobody. The session can end on the server while its cookies stay, and the API
// then answers for the guest of the browser. One account cookie is one session, and an ended one never comes back. So as
// long as the same account is named, everything that was read before was read for it, and any other word is the end.
export function accountNamed(user: Learner | null): void {
  if (endIfChanged()) {
    throw answerUnused();
  }
  if (dataOf.account) {
    if (isGuestUser(user) || (account !== undefined && account !== user?.user_id)) {
      over = dataOf.account;
      endPrivateData();
      throw answerUnused();
    }
    account = user?.user_id;
  }
}
