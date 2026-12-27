"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore, useTransition } from "react";

import { actionError, ignoreHeldKey, LiveStatus, useKeptFocus } from "@/components/live-status";
import { ListPlaceholder } from "@/components/page-state";
import { deleteAccount, fetchMe, loginAccount, logoutAccount, registerAccount } from "@/lib/api";
import { ApiError } from "@/lib/api-errors";
import { isGuestUser } from "@/lib/auth";
import { endIfChanged, OUTCOMES, takeOutcome } from "@/lib/session-change";
import type { UserProfile } from "@/lib/types";


type AccountConsoleProps = {
  auth0Configured: boolean;
  // The word of ?auth= in the address.
  authStatus: string | null;
};

// checked is false when the read failed, so nobody knows who is signed in.
type Session = { user: UserProfile | null; checked: boolean };

// The address keeps the outcome of an earlier sign-in or sign-out, so it can be old or wrong by now. It is shown only when
// the session that was just read agrees. While the session is unknown, only a failure is shown: it claims no session.
function describeAuthStatus(status: string | null, { user, checked }: Session): { text: string; failed: boolean } | null {
  const signedIn = !isGuestUser(user);
  if (status === "signed-in" && signedIn) {
    return { text: "You are now connected to an authenticated account session.", failed: false };
  }
  if (status === "signed-out" && checked && !signedIn) {
    return { text: "The current account session was signed out.", failed: false };
  }
  if (status === "failed" && !signedIn) {
    return { text: "The external sign-in was not completed. You can try again.", failed: true };
  }
  if (status === "unavailable" && !signedIn) {
    return { text: "External sign-in is not available here. You can use an account with an email and a password.", failed: true };
  }
  return null;
}

function describeIdentity(user: UserProfile | null): string {
  if (!user) {
    return "No authenticated or guest identity was resolved for this request.";
  }
  if (isGuestUser(user)) {
    return "Guest session in this browser";
  }
  if (user.auth_provider === "auth0") {
    return "External identity provider session";
  }
  if (user.auth_provider === "local") {
    return "Local QC+AI Studio account";
  }
  return "Authenticated learner session";
}

const EMPTY_FIELDS = { registerEmail: "", registerPassword: "", loginEmail: "", loginPassword: "", deletePassword: "" };

function onConnectionChange(run: () => void): () => void {
  window.addEventListener("online", run);
  window.addEventListener("offline", run);
  return () => {
    window.removeEventListener("online", run);
    window.removeEventListener("offline", run);
  };
}

// The outcome that a new page starts with gets the focus, so that a screen reader says it before anything else. A focus that
// the reader has already set stays.
function focusAtStart(banner: HTMLDivElement | null) {
  if (!document.activeElement || document.activeElement === document.body) {
    banner?.focus();
  }
}

export function AccountConsole({ auth0Configured, authStatus }: AccountConsoleProps) {
  const [fields, setFields] = useState(EMPTY_FIELDS);
  const isOnline = useSyncExternalStore(onConnectionChange, () => navigator.onLine, () => true);
  // null until this page has read it for the first time.
  const [session, setSession] = useState<Session | null>(null);
  const sessionChecked = session?.checked ?? false;
  const user = session?.user ?? null;
  // The outcome of the last action. When the session has changed, the page is loaded anew and starts with it. Until there is
  // one, the text for the address counts.
  const [outcome, setOutcome] = useState<{ text: string; failed: boolean; atStart?: boolean } | null>(null);
  const { text, failed, atStart } = outcome ?? { atStart: false, ...((session && describeAuthStatus(authStatus, session)) ?? { text: "", failed: false }) };
  const [isPending, startTransition] = useTransition();
  const running = useRef(false);
  const reading = useRef(false);
  const [isChecking, startChecking] = useTransition();
  const [headingRef, rememberFocus] = useKeptFocus<HTMLHeadingElement>();

  const guestUser = isGuestUser(user);
  const localUser = user?.auth_provider === "local";

  function setField(name: keyof typeof EMPTY_FIELDS, value: string) {
    setFields((current) => ({ ...current, [name]: value }));
  }

  // Who is signed in, and with the first answer what the page before this load has left to say. One read at a time, so that an
  // older answer never takes the place of a newer one. After an end of the data this page is on its way out.
  const readSession = useCallback(async () => {
    if (reading.current) {
      return;
    }
    reading.current = true;
    const next: Session = await fetchMe().then(
      (found) => ({ user: found, checked: true }),
      // Only a 401 is an answer that nobody is signed in.
      (error: unknown) => ({ user: null, checked: error instanceof ApiError && error.status === 401 }),
    );
    reading.current = false;
    const word = takeOutcome(next.checked);
    if (word) {
      // A browser may not keep the session of a sign-in that has worked.
      const lost = (word === "signed-in" || word === "registered") && isGuestUser(next.user);
      const said = lost ? "unconfirmed" : word;
      setOutcome({ text: OUTCOMES[said], failed: said === "refused" || said === "unconfirmed", atStart: true });
    }
    setSession(next);
  }, []);
  const readAgain = useCallback(() => startChecking(readSession), [readSession]);

  useEffect(readAgain, [readAgain]);

  // While nobody knows who is signed in, each return of the connection starts a read. A failed read alone starts none.
  useEffect(() => {
    if (!sessionChecked) {
      window.addEventListener("online", readAgain);
      return () => window.removeEventListener("online", readAgain);
    }
  }, [sessionChecked, readAgain]);

  // One action at a time, until its result is on the screen. The ref also covers the short time between a press and the
  // render that shows the run.
  function runAction(action: () => Promise<unknown>) {
    if (running.current || isPending) {
      return;
    }
    running.current = true;
    rememberFocus();
    setOutcome({ text: "", failed: false });
    startTransition(async () => {
      try {
        // One that works changes the session, so the page is on its way out and the new one says the outcome.
        await action();
      } catch (error) {
        setOutcome({ text: actionError(error, "We could not confirm that this worked. You can try again."), failed: true });
        // Also after a refusal: the session may have run out before it.
        if (!endIfChanged()) {
          await readSession();
        }
      } finally {
        running.current = false;
      }
    });
  }

  function checkAgain() {
    if (!isChecking) {
      rememberFocus();
      readAgain();
    }
  }

  return (
    <div className="page-stack">
      {/* As LiveStatus: the live region is always on the page, and the banner is its visible copy. */}
      <div aria-live="polite" className="sr-only" role="status">
        {atStart ? null : text}
      </div>
      {text ? (
        <div
          aria-hidden={!atStart}
          className={failed ? "error-banner" : "success-banner"}
          ref={atStart ? focusAtStart : undefined}
          tabIndex={atStart ? -1 : undefined}
        >
          {text}
        </div>
      ) : null}

      <div className="two-column-grid account-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Current session</p>
              <h2 ref={headingRef} tabIndex={-1}>
                Identity and controls
              </h2>
            </div>
          </div>
          <div className="stack">
            <LiveStatus>
              {!session || sessionChecked
                ? null
                : isChecking
                  ? "Checking again..."
                  : !isOnline
                    ? "Waiting for a connection to check if you are signed in."
                    : "We could not check if you are signed in. You may still be signed in."}
            </LiveStatus>
            {!session ? (
              <ListPlaceholder label="Loading the current session..." />
            ) : sessionChecked ? (
              <article className="citation-card">
                <strong>{describeIdentity(user)}</strong>
                <p className="muted">{user?.email ?? user?.user_id ?? "Anonymous request"}</p>
                <p>
                  {guestUser
                    ? "Guest activity is browser-bound. Create an account or sign in to keep a reusable identity."
                    : "Your learner activity now resolves against a stable account identity for this browser session."}
                </p>
              </article>
            ) : (
              <div className="button-row">
                <button
                  aria-disabled={isChecking}
                  className="primary-button"
                  onClick={checkAgain}
                  onKeyDown={ignoreHeldKey}
                  type="button"
                >
                  Try again
                </button>
              </div>
            )}

            {!sessionChecked ? null : localUser ? (
              <div className="stack">
                <div className="button-row">
                  <button
                    className="secondary-button"
                    aria-disabled={isPending}
                    onKeyDown={ignoreHeldKey}
                    onClick={() => runAction(logoutAccount)}
                    type="button"
                  >
                    Sign out
                  </button>
                  <Link className="secondary-button" href="/dashboard">
                    Open dashboard
                  </Link>
                </div>

                <form
                  className="account-form danger-panel"
                  onKeyDown={ignoreHeldKey}
                  onSubmit={(event) => {
                    event.preventDefault();
                    runAction(() => deleteAccount(fields.deletePassword));
                  }}
                >
                  <label>
                    <span>Confirm password to delete this account</span>
                    <input
                      autoComplete="current-password"
                      minLength={1}
                      onChange={(event) => setField("deletePassword", event.target.value)}
                      required
                      type="password"
                      value={fields.deletePassword}
                    />
                  </label>
                  <button className="secondary-button destructive-button" aria-disabled={isPending} type="submit">
                    Delete user account
                  </button>
                </form>
              </div>
            ) : (
              <div className="button-row">
                <Link className="secondary-button" href="/dashboard">
                  Continue studying
                </Link>
                {auth0Configured ? (
                  <a className="secondary-button" href="/auth/login?returnTo=/account">
                    External sign-in
                  </a>
                ) : null}
              </div>
            )}
          </div>
        </section>

        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Account system</p>
              <h2>
                {!sessionChecked ? "Account options" : guestUser ? "Create or access an account" : "Provider details"}
              </h2>
            </div>
          </div>
          {!session ? (
            <ListPlaceholder label="Loading the account options..." />
          ) : !sessionChecked ? (
            <p className="muted">These options appear here after a successful check.</p>
          ) : guestUser ? (
            <div className="stack">
              <form
                className="account-form"
                onKeyDown={ignoreHeldKey}
                onSubmit={(event) => {
                  event.preventDefault();
                  runAction(() => registerAccount(fields.registerEmail, fields.registerPassword));
                }}
              >
                <label>
                  <span>Create account with email</span>
                  <input
                    autoComplete="email"
                    onChange={(event) => setField("registerEmail", event.target.value)}
                    required
                    type="email"
                    value={fields.registerEmail}
                  />
                </label>
                <label>
                  <span>Password</span>
                  <input
                    autoComplete="new-password"
                    minLength={10}
                    onChange={(event) => setField("registerPassword", event.target.value)}
                    required
                    type="password"
                    value={fields.registerPassword}
                  />
                </label>
                <button className="primary-button" aria-disabled={isPending} type="submit">
                  Create account
                </button>
              </form>

              <form
                className="account-form"
                onKeyDown={ignoreHeldKey}
                onSubmit={(event) => {
                  event.preventDefault();
                  runAction(() => loginAccount(fields.loginEmail, fields.loginPassword));
                }}
              >
                <label>
                  <span>Sign in email</span>
                  <input
                    autoComplete="email"
                    onChange={(event) => setField("loginEmail", event.target.value)}
                    required
                    type="email"
                    value={fields.loginEmail}
                  />
                </label>
                <label>
                  <span>Password</span>
                  <input
                    autoComplete="current-password"
                    onChange={(event) => setField("loginPassword", event.target.value)}
                    required
                    type="password"
                    value={fields.loginPassword}
                  />
                </label>
                <button className="secondary-button" aria-disabled={isPending} type="submit">
                  Sign in
                </button>
              </form>

              {auth0Configured ? (
                <article className="citation-card">
                  <strong>External provider is also available</strong>
                  <p className="muted">
                    Auth0 remains optional for deployments that need delegated identity instead of local email and
                    password management.
                  </p>
                  <div className="button-row">
                    <a className="secondary-button" href="/auth/login?returnTo=/account">
                      Sign in with Auth0
                    </a>
                  </div>
                </article>
              ) : null}
            </div>
          ) : (
            <div className="stack">
              <article className="citation-card">
                <strong>Provider</strong>
                <p className="muted">{user?.auth_provider ?? "unknown"}</p>
                <p>
                  {localUser
                    ? "This browser is signed in through the local QC+AI Studio account system backed by a server-side session."
                    : "This browser is using an external identity provider session. Sign-out remains available, but deletion is handled by the upstream provider."}
                </p>
              </article>
              {!localUser ? (
                <div className="button-row">
                  <a
                    className="secondary-button"
                    href="/auth/logout"
                    onClick={(event) => {
                      // Not the session of somebody else.
                      if (endIfChanged()) {
                        event.preventDefault();
                      }
                    }}
                  >
                    Sign out
                  </a>
                </div>
              ) : null}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
