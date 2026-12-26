import { ApiError } from "@/lib/api-errors";

// Phase 11 slice 11-C, R81-03 (Codex's delta review of 2d0135d; the owner's P2-12-D-47; DI-199): the reads of a page
// that renders in one go, the lesson page, and what it says when one of them is missing. They live apart from
// lib/api.ts, whose exports Phase 8 pins.

// R81-03 review (SSR-2; the sixth round, RT-4): a lesson slug is one URL segment of unreserved characters. Next decodes
// the segment and hands the page its encodeURIComponent form, so an encoded "/" arrives as %2F, which the API decodes
// into another of its routes (the lesson's notes, for one), and a dot or a dash first arrives as it is. The page
// answers 404 for any other slug without reading anything. (Next resolves an encoded ".." alone as a dot segment, so it
// never reaches the page.)
export const LESSON_SLUG_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$/;

// R81-03 (P2-12-D-47): a page that renders in one go answers 404 only when the API says the item is missing. Any other
// failure is thrown on, so an outage answers 500 and never tells a crawler that the page is gone.
export function nullIfNotFound(error: unknown): null {
  if (error instanceof ApiError && error.status === 404) {
    return null;
  }
  throw error;
}

// FE-02: a page's read of the item its slug names: null when the item does not exist (a slug that cannot be one of the
// course's, which is not read, or the API's 404). Any other failure is thrown on, so an outage reaches the error page.
export async function readBySlug<T>(slug: string, read: (slug: string) => Promise<T>): Promise<T | null> {
  return LESSON_SLUG_PATTERN.test(slug) ? read(slug).catch(nullIfNotFound) : null;
}

// R81-03 (P2-12-D-47): how long the lesson page waits, once it has the lesson, for the course overview it reads beside it.
// The overview is cached for every page alike, so it is nearly always there first; this bounds a slow read of it.
export const LESSON_COURSE_OVERVIEW_GRACE_MS = 200;

// The promise's value if it settles within `ms`, else null. The promise runs on either way; a rejection is passed on.
export function settleWithin<T>(promise: Promise<T>, ms: number): Promise<T | null> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), ms);
  });
  return Promise.race([promise, deadline]).finally(() => clearTimeout(timer));
}

type CoursePathCard = { heading: string; text: string };

// R81-03 review (SSR-3): what the lesson page's two course-path cards say, from the lesson's place in the course
// ordering (index -1 when the course overview is missing, failed or past the grace, or does not list the lesson) and
// the ordering's length. With the place unknown, neither card claims the start or the end of the sequence.
export function coursePathCopy(index: number, count: number): { previous: CoursePathCard; next: CoursePathCard } {
  if (index < 0) {
    return {
      previous: {
        heading: "The course path is not available just now",
        text: "Open the modules to find this lesson's place in the course ordering.",
      },
      next: {
        heading: "Choose where to go next",
        text: "Return to the curriculum hub or projects to choose the next study surface.",
      },
    };
  }
  return {
    previous:
      index > 0
        ? {
            heading: "Return to the previous lesson",
            text: "Revisit the earlier lesson if you want to reinforce the prerequisite idea before moving on.",
          }
        : { heading: "You are at the start of the sequence", text: "There is no earlier lesson in the current public ordering." },
    next:
      index < count - 1
        ? { heading: "Advance to the next lesson", text: "Continue directly into the next lesson in the course ordering." }
        : {
            heading: "You reached the end of the current sequence",
            text: "Return to the curriculum hub or projects to choose the next study surface.",
          },
  };
}
