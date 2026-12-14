// Phase 11 slice 11-C (plan C8, F14): scrolling that honours reduced motion. The CSS reduced-motion block sets
// scroll-behavior to auto, but a script's scrollTo({ behavior: "smooth" }) overrides CSS, so every script scroll asks
// this helper instead of naming a behaviour.

export const REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)";

type MatchMedia = (query: string) => { matches: boolean };

function browserMatchMedia(): MatchMedia | null {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return null;
  }
  return (query) => window.matchMedia(query);
}

// "auto" (an instant jump) when the reader asked for reduced motion or the preference cannot be read; otherwise
// "smooth".
export function scrollBehavior(matchMedia: MatchMedia | null = browserMatchMedia()): ScrollBehavior {
  if (!matchMedia) {
    return "auto";
  }
  return matchMedia(REDUCED_MOTION_QUERY).matches ? "auto" : "smooth";
}
