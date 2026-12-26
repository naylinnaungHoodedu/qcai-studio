// The Cache-Control header of a public page's document (next.config.ts, src/lib/page-answer.ts).
export const PUBLIC_PAGE = "public, max-age=0, s-maxage=300, stale-while-revalidate=86400";
// A public page that shows a read of the API starts with this one, so nothing is stored unless page-answer.ts makes the
// document public. The text differs from Next.js's own header for private pages, which never become public.
export const WAITING_PAGE = "private, no-store";
