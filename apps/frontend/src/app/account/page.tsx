import type { Metadata } from "next";
import { Suspense } from "react";

import { AccountConsole } from "@/components/account-console";
import { ListPlaceholder } from "@/components/page-state";
import { isAuth0Configured } from "@/lib/auth";
import { fetchMe } from "@/lib/api";
import { ApiError } from "@/lib/api-errors";
import { buildPageMetadata } from "@/lib/metadata";


export const metadata: Metadata = buildPageMetadata({
  title: "Account",
  description:
    "Create a local QC+AI Studio account, sign in, sign out, inspect the current session, or delete the active user account.",
  path: "/account",
  index: false,
});

type AccountPageProps = {
  searchParams: Promise<{ auth?: string }>;
};

function describeAuthState(status: string | null): string | null {
  if (status === "signed-in") {
    return "You are now connected to an authenticated account session.";
  }
  if (status === "signed-out") {
    return "The current account session was signed out.";
  }
  if (status === "failed") {
    return "The external sign-in was not completed. You can try again.";
  }
  if (status === "unavailable") {
    return "External sign-in is not available here. You can use an account with an email and a password.";
  }
  return null;
}

// L81-2: the page component does not wait for the API, so a hard load paints the safety section, its LCP element, from
// the shell. The console needs the session (the API) and the sign-in status (the query string): it streams in inside its
// own Suspense boundary, in place of a placeholder of its two panels. Nothing of the page follows it.
async function AccountConsoleData({ searchParams }: AccountPageProps) {
  const { auth } = await searchParams;
  const statusMessage = describeAuthState(auth ?? null);
  // Only a 401 is an answer that nobody is signed in. After any other failure the state is unknown.
  const session = await fetchMe().then(
    (user) => ({ user, checked: true }),
    (error: unknown) => ({ user: null, checked: error instanceof ApiError && error.status === 401 }),
  );
  return (
    <AccountConsole
      auth0Configured={isAuth0Configured()}
      initialUser={session.user}
      sessionChecked={session.checked}
      statusFailed={auth === "failed" || auth === "unavailable"}
      statusMessage={statusMessage}
    />
  );
}

function AccountConsoleFallback() {
  return (
    <div className="two-column-grid account-grid">
      <section className="panel">
        <div className="panel-header">
          <div>
            <p className="eyebrow">Current session</p>
            <h2>Identity and controls</h2>
          </div>
        </div>
        <ListPlaceholder label="Loading the current session..." />
      </section>
      <section className="panel">
        <div className="panel-header">
          <div>
            <p className="eyebrow">Account system</p>
          </div>
        </div>
        <ListPlaceholder label="Loading the account options..." />
      </section>
    </div>
  );
}

export default function AccountPage({ searchParams }: AccountPageProps) {
  return (
    <div className="page-stack">
      <section className="section-block">
        <div className="section-heading">
          <p className="eyebrow">Design posture</p>
          <h1>How account safety is handled</h1>
          <p>
            Local account actions continue to use server-side sessions, same-origin CSRF protections, and the same
            public-study boundary that keeps guest browsing separate from reusable account identity.
          </p>
        </div>
        <div className="module-grid">
          <article className="panel">
            <div className="stack">
              <strong>Secure session cookies</strong>
              <p className="muted">
                Local accounts use HTTP-only session cookies instead of exposing raw tokens to the browser.
              </p>
            </div>
          </article>
          <article className="panel">
            <div className="stack">
              <strong>CSRF protection</strong>
              <p className="muted">
                Mutating account actions require the same-origin CSRF flow already used by the guest path.
              </p>
            </div>
          </article>
          <article className="panel">
            <div className="stack">
              <strong>Optional external provider</strong>
              <p className="muted">
                Auth0 remains available as an optional identity layer when deployment configuration enables it.
              </p>
            </div>
          </article>
        </div>
      </section>

      <Suspense fallback={<AccountConsoleFallback />}>
        <AccountConsoleData searchParams={searchParams} />
      </Suspense>
    </div>
  );
}
