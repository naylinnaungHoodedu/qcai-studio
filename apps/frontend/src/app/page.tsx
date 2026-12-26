import type { Metadata } from "next";
import Link from "next/link";
import { cache, Suspense } from "react";

import { LearningModesGuide } from "@/components/learning-modes-guide";
import { ModuleCard } from "@/components/module-card";
import { ListPlaceholder, PageErrorState, PageLoadingState } from "@/components/page-state";
import { StructuredData } from "@/components/structured-data";
import { fetchCourseOverview } from "@/lib/api";
import { courseFootprintNote } from "@/lib/course-media";
import { CORE_CONCEPTS } from "@/lib/glossary";
import { OVERVIEW_COURSE_REFERENCES } from "@/lib/course-references";
import { buildPageMetadata } from "@/lib/metadata";
import { SHELL_HOLD_MS, shownRead } from "@/lib/page-answer";
import { FEATURE_AVAILABILITY } from "@/lib/public-status";
import { COURSE_SCOPE_NOTE, GUEST_MODE_NOTES } from "@/lib/public-course";
import { SITE_URL } from "@/lib/site";

export const metadata: Metadata = buildPageMetadata({
  title: "Quantum Computing and AI Course",
  description:
    "Hardware-constrained quantum computing and AI learning, grounded in local proceedings, lesson scaffolds, and industry use cases.",
  path: "/",
});

// L81-2: the page component does not wait for the API, so a hard load paints the hero, its LCP element, from the shell.
// Each part that shows the course overview is an async component inside its own Suspense boundary and streams in when
// the API answers; the overview is read once per request. A part in the hero keeps its frame while it waits.
const loadCourseOverview = cache(() => shownRead(fetchCourseOverview(), SHELL_HOLD_MS).catch(() => null));

function StartCourseLink({ href }: { href: string }) {
  return (
    <Link className="primary-button" href={href}>
      Start the course
    </Link>
  );
}

async function StartCourse() {
  const course = await loadCourseOverview();
  return <StartCourseLink href={course?.modules[0] ? `/modules/${course.modules[0].slug}` : "/modules"} />;
}

function FootprintPanel({ heading, note }: { heading: string; note: string }) {
  return (
    <div className="hero-panel">
      <p className="eyebrow">Course footprint</p>
      <h2>{heading}</h2>
      <p className="muted">{note}</p>
    </div>
  );
}

async function CourseFootprint() {
  const course = await loadCourseOverview();
  if (!course) {
    return null;
  }
  const totalLessons = course.modules.reduce((count, module) => count + module.lesson_slugs.length, 0);
  return <FootprintPanel heading={`${course.modules.length} modules, ${totalLessons} lessons`} note={courseFootprintNote(course.source_assets)} />;
}

async function CourseArchitecture() {
  const course = await loadCourseOverview();
  if (!course) {
    return (
      <PageErrorState
        level="section"
        title="Course overview is temporarily unavailable"
        detail="The public course data API did not respond cleanly for the homepage."
      />
    );
  }
  const structuredData = {
    "@context": "https://schema.org",
    "@type": "Course",
    name: course.title,
    description: course.summary,
    provider: {
      "@type": "Organization",
      name: "QC+AI Studio",
      url: SITE_URL,
    },
    educationalCredentialAwarded: "Course completion is currently portfolio-based; no certificate is issued yet.",
    numberOfCredits: 0,
    hasCourseInstance: {
      "@type": "CourseInstance",
      courseMode: "online",
      url: SITE_URL,
    },
  };
  return (
    <section className="section-block">
      <StructuredData data={structuredData} id="home-course-jsonld" />
      <div className="section-heading">
        <p className="eyebrow">Course Architecture</p>
        <h2>{course.title}</h2>
        <p>{course.summary}</p>
      </div>
      <div className="curriculum-card-grid">
        {course.modules.map((module, index) => (
          <ModuleCard key={module.slug} module={module} moduleNumber={index + 1} />
        ))}
      </div>
      <div className="button-row">
        <Link className="secondary-button" href="/modules">
          Open curriculum hub
        </Link>
        <Link className="secondary-button" href="/syllabus">
          View syllabus
        </Link>
      </div>
    </section>
  );
}

export default function HomePage() {
  return (
    <div className="page-stack">
      <section className="hero">
        <div className="hero-copy">
          <p className="eyebrow">Quantum Hardware Perspective</p>
          <h1>Learn QC+AI through the realities of superconducting hardware and hybrid system design.</h1>
          <p className="hero-text">
            This course is built from the local QC+AI research and industry-use-case materials. It treats routing, noise, qubit scarcity,
            optimization reformulation, hybrid orchestration, application-specific evidence, and commercialization context as first-class teaching objects.
          </p>
          <p className="hero-text">{COURSE_SCOPE_NOTE}</p>
          <div className="button-row">
            <Suspense fallback={<StartCourseLink href="/modules" />}>
              <StartCourse />
            </Suspense>
            <Link className="secondary-button" href="/modules">
              Browse modules
            </Link>
            <Link className="secondary-button" href="/simulations">
              Explore simulations
            </Link>
          </div>
        </div>
        <div className="hero-grid">
          <Suspense fallback={<FootprintPanel heading="– modules, – lessons" note="Counting the published source documents and companion videos." />}>
            <CourseFootprint />
          </Suspense>
          <div className="hero-panel">
            <p className="eyebrow">Public access</p>
            <h2>What you can try right now</h2>
            <ul className="goal-list">
              {GUEST_MODE_NOTES.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          </div>
        </div>
      </section>

      {/* L81-2: React writes a finished boundary into the shell only while the shell stays under 12,800 bytes; a larger
          one is sent after the shell and shown by a script. The sections after the hero are a boundary of their own, so
          the route's loading boundary holds only the hero and is written into the shell, LCP element and all. They are
          finished as the hero is: on a hard load they are sent in the same response and shown by the first frame. */}
      <Suspense fallback={<PageLoadingState />}>
        <section className="section-block">
          <div className="section-heading">
            <p className="eyebrow">New to QC+AI?</p>
            <h2>The whole course in plain language</h2>
            <p>
              You do not need to already speak the jargon. Here are the few ideas everything else builds on, explained in everyday terms. Technical detail comes later, one lesson at a time.
            </p>
          </div>
          <div className="module-grid">
            {CORE_CONCEPTS.map((concept) => (
              <article className="panel" key={concept.term}>
                <p className="eyebrow">In plain terms</p>
                <h3>{concept.term}</h3>
                <p>{concept.plain}</p>
              </article>
            ))}
          </div>
        </section>

        <Suspense
          fallback={
            <section className="section-block">
              <div className="section-heading">
                <p className="eyebrow">Course Architecture</p>
              </div>
              <ListPlaceholder label="Loading the course modules..." />
            </section>
          }
        >
          <CourseArchitecture />
        </Suspense>

        <section className="section-block">
          <div className="section-heading">
            <p className="eyebrow">Primary sources</p>
            <h2>Grounded in curated research</h2>
            <p>
              The curriculum is grounded in the three primary sources listed below: the edited volume on industry use cases and the QC+AI 2025 and 2026 proceedings. References remain visible so learners and evaluators can check the lessons against them. The AI-generated companion videos are learning resources, not sources.
            </p>
          </div>
          <ol className="reference-list">
            {OVERVIEW_COURSE_REFERENCES.map((reference, index) => (
              <li key={reference} className="reference-item">
                <span className="eyebrow">Reference {index + 1}</span>
                <p>{reference}</p>
              </li>
            ))}
          </ol>
        </section>

        <section className="section-block">
          <div className="section-heading">
            <p className="eyebrow">Adaptive Learning</p>
            <h2>Analytics, study feedback, and applied project work</h2>
            <p>
              The platform extends beyond lesson reading. Learners can monitor progress, submit portfolio-style work, and stress-test recall through interactive study surfaces.
            </p>
          </div>
          <div className="lesson-list">
            <article className="lesson-card">
              <div>
                <p className="eyebrow">Dashboard</p>
                <h3>Powerful analytics dashboard</h3>
                <p>Track momentum, focus, motivation, readiness for target roles, and the next adaptive steps.</p>
              </div>
              <div className="lesson-actions">
                <Link className="primary-button" href="/dashboard">
                  View insights
                </Link>
              </div>
            </article>
            <article className="lesson-card">
              <div>
                <p className="eyebrow">Projects</p>
                <h3>Hands-on projects and peer review</h3>
                <p>Build practical QC+AI deliverables, get automatic draft feedback, and review peers against explicit technical rubrics.</p>
              </div>
              <div className="lesson-actions">
                <Link className="primary-button" href="/projects">
                  Open project studio
                </Link>
              </div>
            </article>
          </div>
        </section>

        <section className="section-block analytics-hero">
          <div className="section-heading">
            <p className="eyebrow">Platform status</p>
            <h2>Feature availability is explicit on the public site</h2>
            <p>
              The live deployment now distinguishes what is available immediately, what runs in guest mode, and what is offline for now.
            </p>
          </div>
          <div className="module-grid">
            {FEATURE_AVAILABILITY.map((item) => (
              <article className="panel" key={item.title}>
                <div className="panel-header">
                  <div className="stack">
                    <p className="eyebrow">Availability</p>
                    <h2>{item.title}</h2>
                  </div>
                  <span className="status-pill">{item.status}</span>
                </div>
                <p>{item.detail}</p>
              </article>
            ))}
          </div>
        </section>

        <LearningModesGuide />
      </Suspense>
    </div>
  );
}
