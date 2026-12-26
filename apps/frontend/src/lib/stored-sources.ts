import type { AnswerCitation } from "@/lib/types";

// The sources of a saved answer, as the tutor thread and the Q&A history send them. The API numbers them, and only its
// number is shown: a position in the list is never used in its place. A withheld source has no content to show. An
// unknown state or a broken entry counts as withheld, so one bad entry never hides the answer.

export type SourceView =
  | { number: number; state: "shown" | "unresolved"; citation: AnswerCitation }
  // null: the entry has no usable number, and none is guessed.
  | { number: number | null; state: "withheld" };

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

const optionalText = (value: unknown) => (typeof value === "string" ? value : null);

// The parts of a citation that a card shows; null when a part it needs is missing.
function readCitation(value: unknown): AnswerCitation | null {
  if (!isObject(value)) {
    return null;
  }
  const { chunk_id, source_title, source_kind, section_title, excerpt } = value;
  if (typeof source_title !== "string" || typeof section_title !== "string" || typeof excerpt !== "string") {
    return null;
  }
  return {
    chunk_id: optionalText(chunk_id) ?? "",
    source_title,
    source_kind: optionalText(source_kind) ?? "",
    section_title,
    excerpt,
    timestamp_label: optionalText(value.timestamp_label),
    provisional: value.provisional === true,
  };
}

function readSource(entry: unknown): SourceView {
  if (!isObject(entry) || !Number.isInteger(entry.number) || (entry.number as number) < 1) {
    return { number: null, state: "withheld" };
  }
  const number = entry.number as number;
  const citation = readCitation(entry.citation);
  return (entry.state === "shown" || entry.state === "unresolved") && citation
    ? { number, state: entry.state, citation }
    : { number, state: "withheld" };
}

// Empty for a withdrawn answer and for an API that does not send the field.
export function storedSources(answer: { withdrawn?: boolean; sources?: unknown }): SourceView[] {
  return !answer.withdrawn && Array.isArray(answer.sources) ? answer.sources.map(readSource) : [];
}

// One line for neighbouring withheld sources, in their place in the list.
export function withheldLine(numbers: Array<number | null>): string {
  const known = [...new Set(numbers.filter((number) => number !== null))];
  if (!known.length) {
    return numbers.length === 1 ? "A source is no longer available." : "Some sources are no longer available.";
  }
  return known.length === 1
    ? `Source ${known[0]} is no longer available.`
    : `Sources ${known.slice(0, -1).join(", ")} and ${known.at(-1)} are no longer available.`;
}
