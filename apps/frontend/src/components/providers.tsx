"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ReactNode, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";

import { ApiError } from "@/lib/api-errors";
import { isFinalStatus, TimedOutError } from "@/lib/unanswered";
import { loadAnew, loadInstead, onPrivateDataEnd, OUTCOMES, waitingOutcome, watchSession } from "@/lib/session-change";

function timedOut(error: unknown): boolean {
  return error instanceof TimedOutError || (error instanceof ApiError && error.status === 504);
}

function newQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        // As often as the library does it itself, but not after an answer that stays the same, and only once after a wait
        // that has already been long.
        retry: (failures, error) => failures < (timedOut(error) ? 1 : 3) && !(error instanceof ApiError && isFinalStatus(error.status)),
      },
    },
  });
}

// Takes the place of everything on a page whose data has ended. It stays hidden for the usual short time until the new page
// is here, and appears when that has to wait or does not come. There is nothing to press while an account action has no answer
// yet. Else the button is always there: the browser can be wrong about the network.
function LoadAgain({ load }: { load: ReturnType<typeof loadInstead> }) {
  const button = useRef<HTMLButtonElement>(null);
  const text = useRef<HTMLParagraphElement>(null);
  const checking = load === "checking";
  useLayoutEffect(() => {
    if (load === "checking" || load === "waiting" || load === "late") {
      document.documentElement.hidden = false;
      // The focus was lost with the old page. A screen reader reads out what gets it, also when a live region was hidden.
      (button.current ?? text.current)?.focus();
    }
  }, [load]);
  const outcome = waitingOutcome();
  return (
    <main className="section-block">
      {checking ? (
        <p ref={text} role="status" tabIndex={-1}>
          Your session changed. Checking what happened…
        </p>
      ) : (
        <>
          <p id="load-again">
            {outcome ? `${OUTCOMES[outcome]} ` : null}
            {load === "waiting"
              ? "This page has to be loaded again. It waits for a connection and then loads by itself."
              : "This page has to be loaded again."}
          </p>
          <button aria-describedby="load-again" className="primary-button" onClick={loadAnew} ref={button} type="button">
            Load the page
          </button>
        </>
      )}
    </main>
  );
}

export function Providers({ children }: { children: ReactNode }) {
  const [queryClient] = useState(newQueryClient);
  const load = useSyncExternalStore(onPrivateDataEnd, loadInstead, () => "" as const);

  useEffect(() => onPrivateDataEnd(() => queryClient.clear()), [queryClient]);
  useEffect(watchSession, []);

  if (load) {
    return <LoadAgain load={load} />;
  }
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}
