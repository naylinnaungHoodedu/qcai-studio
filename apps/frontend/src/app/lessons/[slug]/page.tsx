import type { Metadata } from "next";
import { headers } from "next/headers";
import Link from "next/link";
import { notFound } from "next/navigation";

import { Breadcrumbs } from "@/components/breadcrumbs";
import { NotesPanel } from "@/components/notes-panel";
import { QAPanel } from "@/components/qa-panel";
import { StructuredData } from "@/components/structured-data";
import { VideoPanel } from "@/components/video-panel";
import { fetchCourseOverview, fetchLesson, getClientApiBaseUrl } from "@/lib/api";
import {
  LESSON_COURSE_OVERVIEW_GRACE_MS,
  LESSON_SLUG_PATTERN,
  coursePathCopy,
  nullIfNotFound,
  readBySlug,
  settleWithin,
} from "@/lib/lesson-reads";
import { LESSON_MEDIA_EMPTY_NOTE, assetKindLabel, groupLessonMedia } from "@/lib/course-media";
import { mediaDisclosure, primarySourceReferences, shaPrefix } from "@/lib/media-disclosure";
import { getModuleLabel } from "@/lib/module-labels";
import { buildPageMetadata } from "@/lib/metadata";
import { answerNotStored } from "@/lib/page-answer";
import { SITE_URL } from "@/lib/site";

type LessonPageProps = {
  params: Promise<{ slug: string }>;
};

// After a failed read Next.js answers with the error page and builds the metadata again in the same request. The failure is
// remembered, so that the lesson is not read, and waited for, a second time.
const failedReads = new WeakSet<object>();

async function requestKey(): Promise<object> {
  try {
    return await headers();
  } catch {
    return {}; // Outside a request (a test) nothing is remembered.
  }
}

export async function generateMetadata({ params }: LessonPageProps): Promise<Metadata> {
  const { slug } = await params;
  // null is a missing lesson; undefined is a failed read, which the page throws on and which is never "noindex" (FE-02).
  const request = await requestKey();
  const lesson = failedReads.has(request)
    ? undefined
    : await readBySlug(slug, fetchLesson).catch(() => {
        failedReads.add(request);
        return undefined;
      });

  if (!lesson) {
    return buildPageMetadata({
      title: "Lesson unavailable",
      description: "The requested QC+AI lesson could not be loaded.",
      path: `/lessons/${slug}`,
      index: lesson === undefined,
    });
  }

  return buildPageMetadata({
    title: lesson.title,
    description: lesson.summary,
    path: `/lessons/${lesson.slug}`,
    type: "article",
  });
}

export default async function LessonPage({ params }: LessonPageProps) {
  const { slug } = await params;
  // R81-03 review (SSR-2): a slug that cannot be a lesson's answers 404 before either read.
  if (!LESSON_SLUG_PATTERN.test(slug)) {
    notFound();
  }
  // R81-03 (P2-12-D-47; DI-199): the lesson renders in one go, with no loading boundary above it, so its first response
  // carries its heading and a missing lesson answers 404 (nullIfNotFound: only the API's 404 is a missing lesson; any
  // other failure is thrown, and answers 500). The course overview (the module context and the course path) is read
  // beside the lesson and waited for at most LESSON_COURSE_OVERVIEW_GRACE_MS after it; past that, the page renders as
  // it does when that read fails.
  const coursePromise = fetchCourseOverview().catch(() => null);
  const lesson = await fetchLesson(slug).catch(nullIfNotFound);

  if (!lesson) {
    notFound();
  }

  const course = await settleWithin(coursePromise, LESSON_COURSE_OVERVIEW_GRACE_MS);
  if (course === null) {
    answerNotStored(); // The lesson is shown without its place in the course.
  }

  const assetBaseUrl = getClientApiBaseUrl();
  const lessonMedia = groupLessonMedia(lesson.source_assets);
  const moduleSummary = course?.modules.find((item) => item.slug === lesson.module_slug) ?? null;
  const moduleLabel = moduleSummary ? getModuleLabel(moduleSummary.slug) : null;
  const orderedLessons = course?.modules.flatMap((module) => module.lesson_slugs) ?? [];
  const currentLessonIndex = orderedLessons.indexOf(lesson.slug);
  const previousLessonSlug = currentLessonIndex > 0 ? orderedLessons[currentLessonIndex - 1] : null;
  const nextLessonSlug =
    currentLessonIndex >= 0 && currentLessonIndex < orderedLessons.length - 1
      ? orderedLessons[currentLessonIndex + 1]
      : null;
  const pathCopy = coursePathCopy(currentLessonIndex, orderedLessons.length);
  const structuredData = [
    {
      "@context": "https://schema.org",
      "@type": "BreadcrumbList",
      itemListElement: [
        { "@type": "ListItem", position: 1, name: "Home", item: SITE_URL },
        { "@type": "ListItem", position: 2, name: "Modules", item: `${SITE_URL}/modules` },
        ...(moduleSummary
          ? [
              {
                "@type": "ListItem",
                position: 3,
                name: moduleSummary.title,
                item: `${SITE_URL}/modules/${lesson.module_slug}`,
              },
            ]
          : []),
        {
          "@type": "ListItem",
          position: moduleSummary ? 4 : 3,
          name: lesson.title,
          item: `${SITE_URL}/lessons/${lesson.slug}`,
        },
      ],
    },
    {
      "@context": "https://schema.org",
      "@type": "Article",
      headline: lesson.title,
      description: lesson.summary,
      url: `${SITE_URL}/lessons/${lesson.slug}`,
    },
  ];

  return (
    <div className="page-stack">
      <StructuredData data={structuredData} id={`lesson-${lesson.slug}-jsonld`} />
      <section className="section-block">
        <Breadcrumbs
          items={[
            { label: "Home", href: "/" },
            { label: "Modules", href: "/modules" },
            ...(moduleSummary ? [{ label: moduleSummary.title, href: `/modules/${lesson.module_slug}` }] : []),
            { label: lesson.title },
          ]}
        />
        <div className="button-row">
          {moduleLabel ? <span className="status-pill in_progress">{moduleLabel}</span> : null}
          {moduleSummary ? <span className="status-pill">{moduleSummary.title}</span> : null}
        </div>
        <p className="eyebrow">{moduleLabel ? `${moduleLabel} lesson` : "Lesson"}</p>
        <h1>{lesson.title}</h1>
        <p className="hero-text">{lesson.summary}</p>
        <div className="button-row">
          {moduleSummary ? (
            <Link className="secondary-button" href={`/modules/${lesson.module_slug}`}>
              Back to module
            </Link>
          ) : null}
          <Link className="secondary-button" href={`/flashcards/${lesson.slug}`}>
            Review flashcards
          </Link>
          <Link className="secondary-button" href={`/quiz/${lesson.slug}`}>
            Take quiz
          </Link>
        </div>
      </section>

      <div className="lesson-layout-grid">
        <div className="stack">
          {lesson.video_asset || !lesson.companion_videos?.length ? (
            <VideoPanel chapters={lesson.chapters} videoAsset={lesson.video_asset} />
          ) : null}
          {(lesson.companion_videos ?? []).map((companion) => (
            <VideoPanel chapters={lesson.companion_chapters?.[companion.id] ?? []} eyebrow="Documentary" key={companion.id} videoAsset={companion} />
          ))}
        </div>
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Key ideas</p>
              <h2>What this lesson teaches</h2>
            </div>
          </div>
          <ul className="goal-list">
            {lesson.key_ideas.map((idea) => (
              <li key={idea}>{idea}</li>
            ))}
          </ul>
          <h3>Key notes</h3>
          <ul className="goal-list">
            {lesson.key_notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
          <h3>Formulas and diagrams to emphasize</h3>
          <ul className="goal-list">
            {lesson.formulas.map((formula) => (
              <li key={formula}>{formula}</li>
            ))}
          </ul>
        </section>
      </div>

      <div className="lesson-layout-grid">
        <section className="panel">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Source-grounded sections</p>
              <h2 id="lesson-document-sections">Document sections used in this lesson</h2>
            </div>
          </div>
          {/* Plan C9 (F8): the sections are a list named by the panel's heading, each card headed by an h3. */}
          {lesson.sections.length ? (
            <ul aria-labelledby="lesson-document-sections" className="stack citation-list">
              {lesson.sections.map((section) => (
                <li className="citation-card" key={section.id}>
                  <h3>{section.heading}</h3>
                  <p className="muted">{section.source_title}</p>
                  <p>{section.summary}</p>
                  <p className="muted">{section.excerpt}</p>
                </li>
              ))}
            </ul>
          ) : (
            <div className="stack">
              <article className="citation-card">
                <strong>No matched source excerpts</strong>
                <p className="muted">
                  This lesson currently relies on authored scaffolding rather than directly matched source-document sections.
                </p>
              </article>
            </div>
          )}
        </section>
        <QAPanel lessonSlug={lesson.slug} seedQuestions={lesson.learner_questions} />
      </div>

      <div className="lesson-layout-grid">
        <NotesPanel lessonSlug={lesson.slug} />
        <div className="stack">
          <section className="panel">
            <div className="panel-header">
              <div>
                {/* V1-R2-01: the AI-generated videos are companion learning resources, never sources, so the panel
                    lists source documents and companion videos under separate headings. */}
                <p className="eyebrow">Course media and references</p>
                <h2>Downloads and references</h2>
              </div>
            </div>
            {lessonMedia.groups.length ? (
              lessonMedia.groups.map((group) => (
                <div key={group.kind}>
                  <h3>{group.heading}</h3>
                  <ul className="source-list compact">
                    {group.assets.map((asset) => {
                      // V-1 (G5.2): a video's AI-generation label, SHA-256 prefix and primary-source references in the
                      // source panel too.
                      const disclosure = mediaDisclosure(asset);
                      const sha = shaPrefix(asset);
                      const primary = primarySourceReferences(asset);
                      return (
                        <li key={asset.id}>
                          <span>{assetKindLabel(asset)}</span>
                          <a href={`${assetBaseUrl}${asset.download_url}`}>
                            {asset.title}
                          </a>
                          {disclosure ? <p className="media-disclosure">{disclosure}</p> : null}
                          {sha ? <p className="muted">SHA-256 {sha}…</p> : null}
                          {primary ? (
                            <div className="media-primary-sources">
                              <p className="muted">{primary.heading}:</p>
                              <ul>
                                {primary.references.map((reference) => (
                                  <li key={reference}>{reference}</li>
                                ))}
                              </ul>
                              <p className="muted">
                                <Link href="/syllabus">Full bibliography</Link>
                              </p>
                            </div>
                          ) : null}
                        </li>
                      );
                    })}
                  </ul>
                </div>
              ))
            ) : (
              <p className="muted">{LESSON_MEDIA_EMPTY_NOTE}</p>
            )}
          </section>

          <section className="panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">Related lessons</p>
                <h2>Cross-module reinforcement</h2>
              </div>
            </div>
            <div className="stack">
              {lesson.related_lessons.map((item) => (
                <article className="citation-card" key={item.slug}>
                  <strong>{item.title}</strong>
                  <p>{item.summary}</p>
                  <p className="muted">{item.reason}</p>
                  <Link className="secondary-button inline-action" href={`/lessons/${item.slug}`}>
                    Open related lesson
                  </Link>
                </article>
              ))}
              {lesson.related_lessons.length === 0 ? (
                <p className="muted">No adjacent lessons were identified yet for this module.</p>
              ) : null}
            </div>
          </section>
        </div>
      </div>

      <section className="section-block">
        <div className="section-heading">
          <p className="eyebrow">Continue learning</p>
          <h2>Move through the course path</h2>
          <p>
            Lessons are ordered intentionally. Use the navigation below to return to the parent module or continue to the next lesson without breaking study flow.
          </p>
        </div>
        <div className="lesson-list">
          <article className="lesson-card">
            <div>
              <p className="eyebrow">Previous</p>
              <h3>{pathCopy.previous.heading}</h3>
              <p>{pathCopy.previous.text}</p>
            </div>
            <div className="lesson-actions">
              {previousLessonSlug ? (
                <Link className="secondary-button" href={`/lessons/${previousLessonSlug}`}>
                  Previous lesson
                </Link>
              ) : (
                <Link className="secondary-button" href="/modules">
                  Open modules
                </Link>
              )}
            </div>
          </article>
          <article className="lesson-card">
            <div>
              <p className="eyebrow">Next</p>
              <h3>{pathCopy.next.heading}</h3>
              <p>{pathCopy.next.text}</p>
            </div>
            <div className="lesson-actions">
              {nextLessonSlug ? (
                <Link className="primary-button" href={`/lessons/${nextLessonSlug}`}>
                  Next lesson
                </Link>
              ) : (
                <Link className="primary-button" href="/projects">
                  Open projects
                </Link>
              )}
            </div>
          </article>
        </div>
      </section>
    </div>
  );
}
