import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { FlashcardDeck } from "@/components/flashcard-deck";
import { fetchLesson } from "@/lib/api";
import { readBySlug } from "@/lib/lesson-reads";
import { buildPageMetadata } from "@/lib/metadata";
import { pageOf } from "@/lib/page-answer";

type FlashcardsPageProps = {
  params: Promise<{ lessonSlug: string }>;
};

export async function generateMetadata({ params }: FlashcardsPageProps): Promise<Metadata> {
  const { lessonSlug } = await params;
  // FE-02: null is a missing page; undefined is a failed read, which the page throws on and which is never "noindex".
  const lesson = await readBySlug(lessonSlug, fetchLesson).catch(() => undefined);
  if (!lesson) {
    return buildPageMetadata({
      title: "Flashcards unavailable",
      description: "The requested QC+AI flashcard deck could not be loaded.",
      path: `/flashcards/${lessonSlug}`,
      index: lesson === undefined,
    });
  }

  return buildPageMetadata({
    title: `${lesson.title} Flashcards`,
    description: `Review flashcards for ${lesson.title} across definitions, workflows, and hardware constraints.`,
    path: `/flashcards/${lesson.slug}`,
  });
}

export default async function FlashcardsPage({ params }: FlashcardsPageProps) {
  const { lessonSlug } = await params;
  const lesson = await pageOf(readBySlug(lessonSlug, fetchLesson));
  if (!lesson) {
    notFound();
  }

  return (
    <div className="page-stack">
      <section className="section-block">
        <p className="eyebrow">Flashcards</p>
        <h1>{lesson.title}</h1>
        <p className="hero-text">Use these cards to rehearse definitions, architectural patterns, and application constraints.</p>
      </section>
      <FlashcardDeck cards={lesson.flashcards} />
    </div>
  );
}
