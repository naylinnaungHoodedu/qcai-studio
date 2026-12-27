import type { Metadata } from "next";
import Link from "next/link";

import { AccountConsole } from "@/components/account-console";
import { isAuth0Configured } from "@/lib/auth";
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

// The page reads nothing of the session: the learner can change while it is on its way. It is the same for everybody, and only
// a read of the open page (AccountConsole) names somebody or brings a control. It waits for no API either, so a hard load paints
// the safety section, its LCP element, at once (L81-2).
export default async function AccountPage({ searchParams }: AccountPageProps) {
  const { auth } = await searchParams;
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

      <noscript>
        <div className="error-banner">
          <p>
            This page cannot check if you are signed in, because scripts are turned off. Turn them on, then{" "}
            <Link href="/account">try again</Link>.
          </p>
        </div>
      </noscript>
      <AccountConsole auth0Configured={isAuth0Configured()} authStatus={auth ?? null} />
    </div>
  );
}
