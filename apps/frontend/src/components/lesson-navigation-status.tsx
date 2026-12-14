"use client";

import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";

// R81-03 (P2-12-D-47; DI-199): the lesson is the one page with no loading state. It renders in one go, so its first
// response carries its heading and a missing lesson answers 404; every other page keeps the generic loading state from
// the shell's boundary, keyed by its top-level folder (route-loading-boundary.tsx), and the modules hub its own.
export const LESSON_ROUTE_PREFIX = "/lessons/";

type ClickLike = Pick<MouseEvent, "button" | "metaKey" | "ctrlKey" | "shiftKey" | "altKey">;
type AnchorLike = { href: string; target: string; hasAttribute(name: string): boolean };

// The URL a plain primary click on a link opens in this tab and this origin, or null: a modified click, another
// target, a download or another origin is not one.
function sameTabUrl(click: ClickLike, anchor: AnchorLike | null, origin: string): URL | null {
  if (!anchor || click.button !== 0 || click.metaKey || click.ctrlKey || click.shiftKey || click.altKey) {
    return null;
  }
  if ((anchor.target && anchor.target !== "_self") || anchor.hasAttribute("download")) {
    return null;
  }
  let url: URL;
  try {
    url = new URL(anchor.href, origin);
  } catch {
    return null;
  }
  return url.origin === origin ? url : null;
}

// R81-03 (P2-12-D-47): the path of the lesson a click opens in this tab, or null. Only a plain primary click on a
// same-origin link to another lesson counts: a modified click, another target, a download or the lesson shown does not.
export function lessonNavigationTarget(
  click: ClickLike,
  anchor: AnchorLike | null,
  origin: string,
  pathname: string,
): string | null {
  const url = sameTabUrl(click, anchor, origin);
  if (!url || !url.pathname.startsWith(LESSON_ROUTE_PREFIX) || url.pathname === pathname) {
    return null;
  }
  return url.pathname;
}

// R81-03 review (F2; the writer's sixth round, RT-1 and RT-2): whether a click starts a Next navigation to something
// other than a lesson, which makes Next drop a lesson load still under way: a plain primary click on a same-origin link
// that lessonNavigationTarget does not take, the page shown and its fragments included, whose default was cancelled.
// Next's Link cancels the default of every click it routes. A link Next does not route keeps its default: the browser
// then scrolls to a fragment or starts a download while Next's lesson load goes on, or leaves the document, which ends
// the load with it.
export function otherNavigation(
  click: ClickLike & Pick<MouseEvent, "defaultPrevented">,
  anchor: AnchorLike | null,
  origin: string,
  pathname: string,
): boolean {
  if (!click.defaultPrevented) {
    return false;
  }
  return sameTabUrl(click, anchor, origin) !== null && lessonNavigationTarget(click, anchor, origin, pathname) === null;
}

type ClickTarget = { closest?: (selector: string) => AnchorLike | null } | null;
type NavigationEvent = "click" | "popstate" | "pageshow";
type NavigationSource = {
  addEventListener(type: NavigationEvent, listener: (event: Event) => void): void;
  removeEventListener(type: NavigationEvent, listener: (event: Event) => void): void;
};

// Calls onLesson with the lesson path of each click lessonNavigationTarget takes on the source (the window, which every
// click reaches after the page's own handlers), and onClear for each click otherNavigation takes, for each history step
// that Next handles, for a page shown again from the back/forward cache, and when the returned function removes the
// three listeners it added: the path moved on, so no lesson load of this page is under way. Next's Link cancels the
// default of the clicks it routes, so a cancelled click still counts.
export function watchLessonClicks(
  source: NavigationSource,
  origin: string,
  pathname: string,
  onLesson: (to: string) => void,
  onClear: () => void,
): () => void {
  function onClick(event: Event) {
    const click = event as MouseEvent;
    const element = click.target as ClickTarget;
    const anchor = typeof element?.closest === "function" ? element.closest("a[href]") : null;
    const to = lessonNavigationTarget(click, anchor, origin, pathname);
    if (to) {
      onLesson(to);
    } else if (otherNavigation(click, anchor, origin, pathname)) {
      onClear();
    }
  }
  // The sixth round (RT-1): Next traverses a history entry that has a state, or reloads the page for one it did not
  // write; a step with no state (a fragment, or history moved outside Next) leaves its lesson load running.
  function onHistory(event: Event) {
    if ((event as PopStateEvent).state != null) {
      onClear();
    }
  }
  // The sixth round (RT-3): a lesson load that ended in a document navigation leaves this page in the back/forward
  // cache as it was; shown again, it loads nothing.
  function onShow(event: Event) {
    if ((event as PageTransitionEvent).persisted) {
      onClear();
    }
  }
  source.addEventListener("click", onClick);
  source.addEventListener("popstate", onHistory);
  source.addEventListener("pageshow", onShow);
  return () => {
    source.removeEventListener("click", onClick);
    source.removeEventListener("popstate", onHistory);
    source.removeEventListener("pageshow", onShow);
    onClear();
  };
}

export const LESSON_NAVIGATION_LIMIT_MS = 15_000;

type LimitTimers = { setTimeout(handler: () => void, ms: number): number; clearTimeout(id: number): void };

// The sixth round (TS-1): the limit of a lesson load the bar shows. It is armed only while the bar shows, ends the bar
// after LESSON_NAVIGATION_LIMIT_MS, and the function it returns cancels it.
export function armLessonLimit(active: boolean, timers: LimitTimers, onLimit: () => void): (() => void) | undefined {
  if (!active) {
    return undefined;
  }
  const timer = timers.setTimeout(onLimit, LESSON_NAVIGATION_LIMIT_MS);
  return () => timers.clearTimeout(timer);
}

// A lesson has no loading state (it renders in one go), so a click to one keeps the current page until the lesson is
// ready. This bar shows at once that the click was taken, and the status line says so to a screen reader. The bar is
// fixed and out of the flow, so nothing moves. It clears when the path changes, on another navigation Next starts (a
// link or a history step) or a page shown again from the back/forward cache, or after LESSON_NAVIGATION_LIMIT_MS.
export function LessonNavigationStatus() {
  const pathname = usePathname();
  const [pending, setPending] = useState<{ from: string; to: string } | null>(null);
  const active = pending !== null && pending.from === pathname;

  useEffect(
    () =>
      watchLessonClicks(
        window,
        window.location.origin,
        pathname,
        (to) => setPending({ from: pathname, to }),
        () => setPending(null),
      ),
    [pathname],
  );

  // The limit restarts with each lesson click (a new pending) and goes with the bar.
  useEffect(() => armLessonLimit(active, window, () => setPending(null)), [active, pending]);

  return (
    <>
      <div aria-hidden="true" className={active ? "navigation-progress is-active" : "navigation-progress"} />
      <p className="sr-only" role="status">
        {active ? "Loading the lesson." : ""}
      </p>
    </>
  );
}
