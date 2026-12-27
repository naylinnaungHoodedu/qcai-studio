"use client";

import Link from "next/link";
import { FormEvent, useRef, useState } from "react";

import { ignoreHeldKey } from "@/components/live-status";
import { postAnalyticsEvent, searchContent } from "@/lib/api";
import { ApiError } from "@/lib/api-errors";
import { SearchResult } from "@/lib/types";

// The API does not accept this query. Its rule is a length of 1 to 500 characters, and the page sends no empty one.
function isRefused(error: unknown): boolean {
  return error instanceof ApiError && error.status === 422;
}

// What the reader can do about a failed search. The API's own words are shown only for too many requests: for a refused
// query they are a validator's. Any other failure has no known cause here.
function searchFailureHint(error: unknown): string {
  if (isRefused(error)) {
    return "It was not accepted. A search can have at most 500 characters.";
  }
  return error instanceof ApiError && error.status === 429 ? error.message : "Please try again.";
}

const SHOWN_QUERY_LENGTH = 80;

// A query inside a sentence of the page: one line, cut to a readable length, and set apart from the sentence's own
// direction of writing.
function QueryName({ query }: { query: string }) {
  const characters = Array.from(query.replace(/\s+/g, " "));
  const shown =
    characters.length > SHOWN_QUERY_LENGTH ? `${characters.slice(0, SHOWN_QUERY_LENGTH).join("")}…` : characters.join("");
  return <bdi>“{shown}”</bdi>;
}

// Starter queries so a first-time visitor is never staring at a blank box.
const EXAMPLE_QUERIES = [
  "NISQ constraints",
  "QUBO logistics",
  "quantum vision",
  "few-shot learning",
  "quantum finance",
];

export function SearchPageView() {
  const [query, setQuery] = useState("QUBO logistics");
  // The last search that was answered, the last one that failed since, and the one that is running.
  const [answer, setAnswer] = useState<{ query: string; results: SearchResult[] } | null>(null);
  const [failure, setFailure] = useState<{ query: string; hint: string; refused: boolean } | null>(null);
  const [runningQuery, setRunningQuery] = useState<string | null>(null);
  // The buttons are not disabled while a search runs, because a disabled button loses the focus; this stops a second one.
  const isRunning = useRef(false);
  const retryButton = useRef<HTMLButtonElement>(null);
  const resultsHeading = useRef<HTMLHeadingElement>(null);
  const queryBox = useRef<HTMLTextAreaElement>(null);
  const loading = runningQuery !== null;
  const results = answer?.results ?? [];

  async function runSearch(rawQuery: string) {
    const trimmed = rawQuery.trim();
    if (!trimmed || isRunning.current) {
      return;
    }
    isRunning.current = true;
    setRunningQuery(trimmed);
    try {
      const nextResults = await searchContent(trimmed);
      // The "Try again" button leaves with the failure, so the focus moves on to what it brought.
      if (retryButton.current && document.activeElement === retryButton.current) {
        resultsHeading.current?.focus({ preventScroll: true });
      }
      setAnswer({ query: trimmed, results: nextResults });
      setFailure(null);
      void postAnalyticsEvent("course_search_ran", undefined, {
        query: trimmed,
        result_count: nextResults.length,
      }).catch(() => null);
    } catch (error) {
      // A refused query has no "Try again" either. The query itself has to change, so the focus goes there.
      if (isRefused(error) && retryButton.current && document.activeElement === retryButton.current) {
        queryBox.current?.focus({ preventScroll: true });
      }
      setFailure({ query: trimmed, hint: searchFailureHint(error), refused: isRefused(error) });
    } finally {
      isRunning.current = false;
      setRunningQuery(null);
    }
  }

  function handleSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runSearch(query);
  }

  function applyExample(example: string) {
    if (isRunning.current) {
      return;
    }
    setQuery(example);
    void runSearch(example);
  }

  // Until a new answer is there, the results below are those of the last one.
  const earlierResults = answer?.results.length ? (
    <> The results below are from your search for <QueryName query={answer.query} />.</>
  ) : null;

  // Empty until the first search, so a first visit announces nothing.
  let status = null;
  if (runningQuery !== null) {
    status = (
      <>
        Searching for <QueryName query={runningQuery} />...{earlierResults}
      </>
    );
  } else if (failure) {
    status = (
      <>
        The search for <QueryName query={failure.query} /> did not finish. {failure.hint}
        {earlierResults}
      </>
    );
  } else if (answer?.results.length) {
    status = <>{answer.results.length} {answer.results.length === 1 ? "result" : "results"} for <QueryName query={answer.query} />.</>;
  } else if (answer) {
    status = <>Nothing found for <QueryName query={answer.query} />. Try other words, or one of the examples.</>;
  }

  return (
    <div className="page-stack">
      <section className="section-block">
        <p className="eyebrow">Grounded Search</p>
        <h1>Search the local QC+AI materials</h1>
        <p className="hero-text">
          Search by concept, application area, or algorithm name. Results are grounded in indexed document sections and
          lesson-authored scaffolding where the course adds prerequisite framing. Videos are not indexed.
        </p>
        <form autoComplete="off" className="stack" onSubmit={handleSearch}>
          <textarea
            aria-label="Search query"
            className="note-input"
            onChange={(event) => setQuery(event.target.value)}
            ref={queryBox}
            rows={3}
            value={query}
          />
          <button aria-disabled={loading} className="primary-button" onKeyDown={ignoreHeldKey} type="submit">
            {loading ? "Searching..." : "Search"}
          </button>
        </form>
        <div className="prompt-pills" role="group" aria-label="Example searches">
          <span className="eyebrow">Try an example</span>
          {EXAMPLE_QUERIES.map((example) => (
            <button
              aria-disabled={loading}
              className="prompt-pill"
              key={example}
              onClick={() => applyExample(example)}
              onKeyDown={ignoreHeldKey}
              type="button"
            >
              {example}
            </button>
          ))}
        </div>
      </section>
      <section className="section-block">
        <h2 className="sr-only" ref={resultsHeading} tabIndex={-1}>
          Search results
        </h2>
        {status ? null : <p className="muted">Run a search to surface source-grounded evidence.</p>}
        {/* One live region, kept in every state: what arrives inside it is announced. */}
        <p className={status ? "muted" : "sr-only"} role="status" style={{ overflowWrap: "anywhere" }}>
          {/* A new sentence is a new element, so none of its words count as moved. */}
          <span key={loading ? "running" : failure ? "failed" : "answered"}>{status}</span>
        </p>
        {/* The same refused query would be refused again. */}
        {failure && !failure.refused ? (
          <div className="button-row" style={{ marginBottom: 16 }}>
            <button
              aria-disabled={loading}
              className="secondary-button"
              onClick={() => void runSearch(failure.query)}
              onKeyDown={ignoreHeldKey}
              ref={retryButton}
              type="button"
            >
              Try again
            </button>
          </div>
        ) : null}
        <div className="lesson-list">
          {results.map((result) => (
            <article className="citation-card" key={result.chunk_id}>
              <strong>{result.title}</strong>
              <p className="muted">
                {result.source_title}
                {result.timestamp_label ? ` | ${result.timestamp_label}` : ""} | score {result.score}
              </p>
              <p>{result.excerpt}</p>
              {result.lesson_slug ? (
                <div className="button-row">
                  <Link className="secondary-button" href={`/lessons/${result.lesson_slug}`}>
                    Open lesson
                  </Link>
                </div>
              ) : null}
            </article>
          ))}
        </div>
      </section>
    </div>
  );
}
