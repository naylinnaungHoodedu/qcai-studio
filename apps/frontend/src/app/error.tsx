"use client";

import { useEffect, useTransition } from "react";

import { PageErrorState } from "@/components/page-state";

// Retry is Next's `retry`, which asks the server for the page again and then clears the error. `reset` only clears it, so
// after a failed server read it shows the same failed answer. The transition lasts until the new answer is on the screen,
// an error again included. The button is not disabled meanwhile: a server that never answers must not lock it.
export default function GlobalError({
  error,
  retry,
}: {
  error: Error & { digest?: string };
  retry: () => void;
}) {
  const [isRetrying, startRetry] = useTransition();

  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <div className="page-stack">
      <PageErrorState
        title="The page could not be loaded"
        detail="A rendering or data-loading error interrupted this view. Retry the page to request fresh data."
      />
      <section className="section-block">
        <div className="button-row">
          <button className="primary-button" onClick={() => startRetry(() => retry())} type="button">
            Retry
          </button>
          <p className="muted" role="status">
            {isRetrying ? "Loading the page again…" : null}
          </p>
        </div>
      </section>
    </div>
  );
}
