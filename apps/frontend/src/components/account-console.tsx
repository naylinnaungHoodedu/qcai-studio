"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState, useTransition } from "react";

import { actionError, ignoreHeldKey, LiveStatus, useKeptFocus } from "@/components/live-status";
import { deleteAccount, loginAccount, logoutAccount, registerAccount } from "@/lib/api";
import type { UserProfile } from "@/lib/types";


type AccountConsoleProps = {
  initialUser: UserProfile | null;
  // False when the session check itself failed: then nobody knows if the learner is signed in.
  sessionChecked: boolean;
  auth0Configured: boolean;
  statusMessage: string | null;
  // True when statusMessage tells of a failure.
  statusFailed?: boolean;
};

function isGuestUser(user: UserProfile | null): boolean {
  return Boolean(
    !user ||
      user.auth_provider === "guest" ||
      user.user_id.startsWith("guest-") ||
      user.user_id === "demo-learner",
  );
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

export function AccountConsole({ initialUser, sessionChecked, auth0Configured, statusMessage, statusFailed = false }: AccountConsoleProps) {
  const router = useRouter();
  const [registerEmail, setRegisterEmail] = useState("");
  const [registerPassword, setRegisterPassword] = useState("");
  const [loginEmail, setLoginEmail] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [deletePassword, setDeletePassword] = useState("");
  const [message, setMessage] = useState(statusFailed ? "" : (statusMessage ?? ""));
  const [errorMessage, setErrorMessage] = useState(statusFailed ? (statusMessage ?? "") : "");
  const [isPending, startTransition] = useTransition();
  const running = useRef(false);
  const [isChecking, startChecking] = useTransition();
  const [headingRef, rememberFocus] = useKeptFocus<HTMLHeadingElement>();

  const guestUser = isGuestUser(initialUser);
  const localUser = initialUser?.auth_provider === "local";

  function refreshPage(nextMessage: string) {
    setMessage(nextMessage);
    setErrorMessage("");
    router.refresh();
  }

  // One action at a time, until its result is on the screen. The ref also covers the short time between a press and the
  // render that shows the run.
  function runAction(action: () => Promise<string>) {
    if (running.current || isPending) {
      return;
    }
    running.current = true;
    rememberFocus();
    setMessage("");
    setErrorMessage("");
    startTransition(async () => {
      try {
        const nextMessage = await action();
        refreshPage(nextMessage);
      } catch (error) {
        setErrorMessage(actionError(error, "We could not confirm that this worked. You can try again."));
      } finally {
        running.current = false;
      }
    });
  }

  // The transition lasts until the new answer is on the screen, a failed check again included.
  function checkAgain() {
    if (!isChecking) {
      rememberFocus();
      startChecking(() => router.refresh());
    }
  }

  return (
    <div className="page-stack">
      {/* As LiveStatus: the live region is always on the page, and the banner is its visible copy. */}
      <div aria-live="polite" className="sr-only" role="status">
        {errorMessage || message}
      </div>
      {message ? (
        <div aria-hidden="true" className="success-banner">
          {message}
        </div>
      ) : null}
      {errorMessage ? (
        <div aria-hidden="true" className="error-banner">
          {errorMessage}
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
              {sessionChecked
                ? null
                : isChecking
                  ? "Checking again..."
                  : "We could not check if you are signed in. You may still be signed in."}
            </LiveStatus>
            {sessionChecked ? (
              <article className="citation-card">
                <strong>{describeIdentity(initialUser)}</strong>
                <p className="muted">{initialUser?.email ?? initialUser?.user_id ?? "Anonymous request"}</p>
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
                    onClick={() =>
                      runAction(async () => {
                        await logoutAccount();
                        return "You signed out of the local account session.";
                      })
                    }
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
                    runAction(async () => {
                      await deleteAccount(deletePassword);
                      setDeletePassword("");
                      return "Your account and learner records were deleted from this deployment.";
                    });
                  }}
                >
                  <label>
                    <span>Confirm password to delete this account</span>
                    <input
                      autoComplete="current-password"
                      minLength={1}
                      onChange={(event) => setDeletePassword(event.target.value)}
                      required
                      type="password"
                      value={deletePassword}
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
          {!sessionChecked ? (
            <p className="muted">These options appear here after a successful check.</p>
          ) : guestUser ? (
            <div className="stack">
              <form
                className="account-form"
                onKeyDown={ignoreHeldKey}
                onSubmit={(event) => {
                  event.preventDefault();
                  runAction(async () => {
                    await registerAccount(registerEmail, registerPassword);
                    setRegisterEmail("");
                    setRegisterPassword("");
                    return "Your account was created and this browser is now signed in.";
                  });
                }}
              >
                <label>
                  <span>Create account with email</span>
                  <input
                    autoComplete="email"
                    onChange={(event) => setRegisterEmail(event.target.value)}
                    required
                    type="email"
                    value={registerEmail}
                  />
                </label>
                <label>
                  <span>Password</span>
                  <input
                    autoComplete="new-password"
                    minLength={10}
                    onChange={(event) => setRegisterPassword(event.target.value)}
                    required
                    type="password"
                    value={registerPassword}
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
                  runAction(async () => {
                    await loginAccount(loginEmail, loginPassword);
                    setLoginEmail("");
                    setLoginPassword("");
                    return "You are now signed in with a persistent account session.";
                  });
                }}
              >
                <label>
                  <span>Sign in email</span>
                  <input
                    autoComplete="email"
                    onChange={(event) => setLoginEmail(event.target.value)}
                    required
                    type="email"
                    value={loginEmail}
                  />
                </label>
                <label>
                  <span>Password</span>
                  <input
                    autoComplete="current-password"
                    onChange={(event) => setLoginPassword(event.target.value)}
                    required
                    type="password"
                    value={loginPassword}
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
                <p className="muted">{initialUser?.auth_provider ?? "unknown"}</p>
                <p>
                  {localUser
                    ? "This browser is signed in through the local QC+AI Studio account system backed by a server-side session."
                    : "This browser is using an external identity provider session. Sign-out remains available, but deletion is handled by the upstream provider."}
                </p>
              </article>
              {!localUser ? (
                <div className="button-row">
                  <a className="secondary-button" href="/auth/logout">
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
