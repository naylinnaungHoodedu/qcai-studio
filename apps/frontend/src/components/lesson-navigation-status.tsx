"use client";

import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";

// R81-03 (P2-12-D-47; DI-199): the lesson is the one page with no loading state. It renders in one go, so its first
// response carries its heading and a missing lesson answers 404; the home page and every other top-level route folder
// keep a loading.tsx of their own.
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

// R81-03 review (F2): whether a click opens something other than a lesson in this tab, so that Next drops a lesson
// load still under way: a plain same-origin link that lessonNavigationTarget does not take, the page shown included.
// A link to a fragment of the page shown moves nothing and is not one.
export function otherNavigation(click: ClickLike, anchor: AnchorLike | null, origin: string, pathname: string): boolean {
  const url = sameTabUrl(click, anchor, origin);
  if (!url || lessonNavigationTarget(click, anchor, origin, pathname) !== null) {
    return false;
  }
  return !(url.hash !== "" && url.pathname === pathname);
}

type ClickTarget = { closest?: (selector: string) => AnchorLike | null } | null;
type NavigationSource = {
  addEventListener(type: "click" | "popstate", listener: (event: Event) => void): void;
  removeEventListener(type: "click" | "popstate", listener: (event: Event) => void): void;
};

// Calls onLesson with the lesson path of each click lessonNavigationTarget takes on the source (the window, which every
// click reaches), and onClear for each click otherNavigation takes, each history step (popstate) and when the returned
// function removes the two listeners it added: the path moved on, so no lesson load of this page is under way. Next's
// Link cancels the default of the clicks it routes, so a cancelled click still counts.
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
  function onHistory() {
    onClear();
  }
  source.addEventListener("click", onClick);
  source.addEventListener("popstate", onHistory);
  return () => {
    source.removeEventListener("click", onClick);
    source.removeEventListener("popstate", onHistory);
    onClear();
  };
}

export const LESSON_NAVIGATION_LIMIT_MS = 15_000;

// A lesson has no loading state (it renders in one go), so a click to one keeps the current page until the lesson is
// ready. This bar shows at once that the click was taken, and the status line says so to a screen reader. The bar is
// fixed and out of the flow, so nothing moves. It clears when the path changes, on a history step or another link, or
// after LESSON_NAVIGATION_LIMIT_MS.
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

  useEffect(() => {
    if (!active) {
      return;
    }
    const timer = window.setTimeout(() => setPending(null), LESSON_NAVIGATION_LIMIT_MS);
    return () => window.clearTimeout(timer);
  }, [active, pending]);

  return (
    <>
      <div aria-hidden="true" className={active ? "navigation-progress is-active" : "navigation-progress"} />
      <p className="sr-only" role="status">
        {active ? "Loading the lesson." : ""}
      </p>
    </>
  );
}
