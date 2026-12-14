"use client";

import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";

// R81-03 (P2-12-D-47; DI-199): the one route with no loading state. A lesson renders in one go, so its first response
// carries its heading and a missing lesson answers 404; every other top-level route has its own loading.tsx.
export const LESSON_ROUTE_PREFIX = "/lessons/";

type ClickLike = Pick<MouseEvent, "button" | "metaKey" | "ctrlKey" | "shiftKey" | "altKey">;
type AnchorLike = { href: string; target: string; hasAttribute(name: string): boolean };

// R81-03 (P2-12-D-47): the path of the lesson a click opens in this tab, or null. Only a plain primary click on a
// same-origin link to another lesson counts: a modified click, another target, a download or the lesson shown does not.
export function lessonNavigationTarget(
  click: ClickLike,
  anchor: AnchorLike | null,
  origin: string,
  pathname: string,
): string | null {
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
  if (url.origin !== origin || !url.pathname.startsWith(LESSON_ROUTE_PREFIX) || url.pathname === pathname) {
    return null;
  }
  return url.pathname;
}

export const LESSON_NAVIGATION_LIMIT_MS = 15_000;

// A lesson has no loading state (it renders in one go), so a click to one keeps the current page until the lesson is
// ready. This bar shows at once that the click was taken, and the status line says so to a screen reader. The bar is
// fixed and out of the flow, so nothing moves. It clears when the path changes, or after LESSON_NAVIGATION_LIMIT_MS.
export function LessonNavigationStatus() {
  const pathname = usePathname();
  const [pending, setPending] = useState<{ from: string; to: string } | null>(null);
  const active = pending !== null && pending.from === pathname;

  useEffect(() => {
    function onClick(event: MouseEvent) {
      const anchor = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>("a[href]") : null;
      const to = lessonNavigationTarget(event, anchor, window.location.origin, pathname);
      if (to) {
        setPending({ from: pathname, to });
      }
    }
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, [pathname]);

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
