"use client";

import type { UseQueryResult } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import type { KeyboardEvent, RefObject } from "react";

import { ApiError } from "@/lib/api-errors";

// A screen reader announces a text only when it arrives in a live region that is already on the page. So the region is
// always rendered, out of the layout, and never changes its place: an element that leaves or joins the layout switches off
// the browser's scroll anchoring, and the page then jumps under the reader. The visible copy is hidden from screen readers.
export function LiveStatus({ children }: { children: string | null }) {
  return (
    <>
      <div aria-atomic="true" aria-live="polite" className="sr-only">
        {children}
      </div>
      {children ? (
        <p aria-hidden="true" className="muted">
          {children}
        </p>
      ) : null}
    </>
  );
}

// A busy button here keeps the focus, so a held Enter key would press it again as soon as the answer is there, and send
// once per answer. On a form it also covers the text fields, where Enter submits. A line break in a textarea stays free.
export function ignoreHeldKey(event: KeyboardEvent<HTMLElement>) {
  if (event.repeat && event.key === "Enter" && (event.target as HTMLElement).tagName !== "TEXTAREA") {
    event.preventDefault();
  }
}

// Runs a mutation once at a time. The ref also covers the short time between a press and the render that shows the run.
export function useSingleRun<Value = void>(
  mutate: (value: Value, options: { onSettled: () => void }) => void,
): (value: Value) => void {
  const running = useRef(false);
  return (value) => {
    if (!running.current) {
      running.current = true;
      mutate(value, {
        onSettled: () => {
          running.current = false;
        },
      });
    }
  };
}

// What a learner reads after a failed action. The API's own text only when the API refused the request (4xx). After a
// server error or a lost connection nobody knows if the action was done, so the fallback must not claim either.
export function actionError(error: unknown, fallback: string): string {
  return error instanceof ApiError && error.status < 500 ? error.message : fallback;
}

// When the control that a learner has used leaves the page, the browser drops the focus to the body. It then goes to the
// control's card, or to the place (a heading) when the card is gone too. A focus that is elsewhere is never moved, and a
// control that the focus had already left, for something outside its card, gives no reason to move one.
// The page does not scroll to the new place: the reader may be reading another part of it.
export function useKeptFocus<T extends HTMLElement>(): [place: RefObject<T | null>, remember: () => void] {
  const place = useRef<T>(null);
  const used = useRef<{ control: Element; card: HTMLElement | null; left: boolean } | null>(null);
  useEffect(() => {
    const follow = ({ target }: FocusEvent) => {
      if (used.current) {
        const { control, card } = used.current;
        used.current.left = target !== control && !card?.contains(target as Node);
      }
    };
    document.addEventListener("focusin", follow);
    return () => document.removeEventListener("focusin", follow);
  }, []);
  // After every render: any of them can take the control away.
  useEffect(() => {
    if (!used.current || used.current.control.isConnected) {
      return;
    }
    const { card, left } = used.current;
    used.current = null;
    if (left) {
      return;
    }
    if (!document.activeElement || document.activeElement === document.body) {
      (card?.isConnected ? card : place.current)?.focus({ preventScroll: true });
    }
  });
  const remember = () => {
    const control = document.activeElement;
    used.current = control && control !== document.body ? { control, card: control.closest("article"), left: false } : null;
  };
  return [place, remember];
}

// The note of a failed read, with Try again. Data that the page already has stays on it beside the note. The button stays
// while the new read runs, also when there is no data and the query starts from "pending", so a new failure keeps the
// focus. It is not disabled meanwhile, because a disabled button loses the focus.
export function ReadFailure({
  query,
  text,
  remember,
}: {
  query: Pick<UseQueryResult, "errorUpdateCount" | "isError" | "isFetching" | "isPending" | "refetch">;
  text: string;
  remember: () => void;
}) {
  const failed = query.isError || (query.isPending && query.errorUpdateCount > 0);
  const isRetrying = failed && query.isFetching;
  return (
    <>
      <LiveStatus>{failed ? (isRetrying ? "Trying again..." : text) : null}</LiveStatus>
      {failed ? (
        <div className="button-row">
          <button
            aria-disabled={isRetrying}
            className="secondary-button"
            onClick={() => {
              if (!isRetrying) {
                remember();
                void query.refetch({ cancelRefetch: false });
              }
            }}
            onKeyDown={ignoreHeldKey}
            type="button"
          >
            Try again
          </button>
        </div>
      ) : null}
    </>
  );
}
