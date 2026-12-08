type PageErrorStateProps = {
  title: string;
  detail: string;
  // L81-2: "section" when the error stands for one part of a page that keeps its own h1 (inside the part's Suspense
  // boundary): a section heading, announced when it streams in. The default is the error as the page itself.
  level?: "page" | "section";
};

export function PageErrorState({ title, detail, level = "page" }: PageErrorStateProps) {
  if (level === "section") {
    return (
      <section className="section-block" role="alert">
        <p className="eyebrow">Unavailable</p>
        <h2>{title}</h2>
        <p className="hero-text">{detail}</p>
      </section>
    );
  }
  return (
    <section className="section-block">
      <p className="eyebrow">Unavailable</p>
      <h1>{title}</h1>
      <p className="hero-text">{detail}</p>
    </section>
  );
}

// Phase 11 slice 11-C (plan C7; F12): one loading state with named variants. Each variant's first block has the geometry
// of the page's own first block (the same container class and padding), so the content that streams in replaces the
// skeleton in place; #main-content's minimum height keeps the footer out of the first view meanwhile.
export const PAGE_LOADING_VARIANTS = Object.freeze(["page", "lesson", "modules"] as const);
export type PageLoadingVariant = (typeof PAGE_LOADING_VARIANTS)[number];

function GenericSkeleton() {
  return (
    <>
      <section className="section-block loading-shell">
        <div className="loading-line loading-line-wide" />
        <div className="loading-line" />
        <div className="loading-line loading-line-short" />
      </section>
      <section className="section-block loading-shell">
        <div className="loading-grid">
          <div className="loading-card" />
          <div className="loading-card" />
          <div className="loading-card" />
        </div>
      </section>
    </>
  );
}

// The lesson page: its header block (breadcrumbs, pills, eyebrow, title, summary, links), then the two-column grid whose
// first column starts with the video panel.
function LessonSkeleton() {
  return (
    <>
      <section className="section-block loading-shell">
        <div className="loading-line loading-line-short" />
        <div className="loading-line loading-line-pill" />
        <div className="loading-line loading-line-short" />
        <div className="loading-line loading-line-title" />
        <div className="loading-line loading-line-wide" />
        <div className="loading-line" />
        <div className="loading-line loading-line-button" />
      </section>
      <div className="lesson-layout-grid">
        <section className="panel loading-shell">
          <div className="loading-line loading-line-short" />
          <div className="loading-card loading-card-video" />
        </section>
        <section className="panel loading-shell">
          <div className="loading-line loading-line-short" />
          <div className="loading-card" />
        </section>
      </div>
    </>
  );
}

// The modules hub: its hero (copy column beside a panel), then the stage cards.
function ModulesSkeleton() {
  return (
    <>
      <section className="hero about-hero loading-shell">
        <div className="hero-copy">
          <div className="loading-line loading-line-short" />
          <div className="loading-line loading-line-short" />
          <div className="loading-line loading-line-title" />
          <div className="loading-line loading-line-wide" />
          <div className="loading-line" />
        </div>
        <div className="loading-card" />
      </section>
      <section className="section-block loading-shell">
        <div className="loading-grid">
          <div className="loading-card" />
          <div className="loading-card" />
          <div className="loading-card" />
        </div>
      </section>
    </>
  );
}

export function PageLoadingState({ variant = "page" }: { variant?: PageLoadingVariant }) {
  return (
    <div className={`page-stack page-loading page-loading--${variant}`} aria-busy="true" aria-live="polite" role="status">
      <span className="sr-only">Loading page content.</span>
      {variant === "lesson" ? <LessonSkeleton /> : variant === "modules" ? <ModulesSkeleton /> : <GenericSkeleton />}
    </div>
  );
}

// Plan C7 (F13): the space a client-filled list keeps while its query has no data. It is rendered instead of the list,
// never beside it, so the arriving items replace it rather than push the content after it down.
export function ListPlaceholder({ label }: { label: string }) {
  return (
    <div className="list-placeholder">
      <p className="muted">{label}</p>
    </div>
  );
}
