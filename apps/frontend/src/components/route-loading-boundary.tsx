"use client";

import { Suspense, type ReactNode } from "react";
import { usePathname } from "next/navigation";

import { PageLoadingState } from "@/components/page-state";

// R81-03 (P2-12-D-47; Codex's D-47 navigation recheck of 2026-12-14): a lesson's path, the one page with no loading state.
const LESSON_PATH = /^\/lessons\/[^/]+\/?$/;

// The key of the loading boundary for a path, or null for a lesson: a lesson renders in one go, so nothing is sent
// before its status and heading are known. Any other path is keyed by its top-level folder, as Next keyed the boundary
// of app/loading.tsx by the root's child segment.
export function routeLoadingKey(pathname: string): string | null {
  return LESSON_PATH.test(pathname) ? null : `/${pathname.split("/")[1] ?? ""}`;
}

// The loading state of every page but a lesson, in the shell's main region where app/loading.tsx used to give it. A
// click to another top-level folder mounts a new boundary, which shows the generic loading state while the new page
// loads, whether or not the link was prefetched; a click within a folder keeps the page until the next is ready, as the
// root boundary did. A folder's own loading.tsx (the modules hub's) still shows inside it.
export function RouteLoadingBoundary({ children }: { children: ReactNode }) {
  const key = routeLoadingKey(usePathname());
  if (key === null) {
    return children;
  }
  return (
    <Suspense key={key} fallback={<PageLoadingState />}>
      {children}
    </Suspense>
  );
}
