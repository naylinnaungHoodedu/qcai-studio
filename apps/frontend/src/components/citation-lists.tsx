// Phase 11 slice 11-C (plan C9; F8): the tutor's and the Q&A's citations as named lists. The content, order and count
// of the citations are unchanged: each list renders exactly the citations it is given, in their order, and nothing when
// there are none. A tutor citation's visible [n] stays its position in the answer. "Provisional citation" stays text,
// never colour alone.

import type { QAResponse } from "@/lib/types";

export const SOURCES_LIST_LABEL = "Sources for this answer";

type Citation = QAResponse["citations"][number];

// The source line under a citation's title: the source, its time where it has one, and the provisional marker.
export function citationSourceLine(citation: Pick<Citation, "source_title" | "timestamp_label" | "provisional">): string {
  return `${citation.source_title}${citation.timestamp_label ? ` | ${citation.timestamp_label}` : ""}${
    citation.provisional ? " | Provisional citation" : ""
  }`;
}

// The tutor's sources under an answer: an ordered list whose visible [n] is the position. The list style is removed
// in CSS; no role is set, so the list keeps its native semantics.
export function AssistantCitationList({ citations, keyPrefix }: { citations?: Citation[] | null; keyPrefix: string }) {
  if (!citations?.length) {
    return null;
  }
  return (
    <ol aria-label={SOURCES_LIST_LABEL} className="assistant-citation-list">
      {citations.map((citation, index) => (
        <li className="assistant-citation" key={`${keyPrefix}-${citation.chunk_id}`}>
          <strong>{`[${index + 1}] ${citation.section_title}`}</strong>
          <span>{citationSourceLine(citation)}</span>
        </li>
      ))}
    </ol>
  );
}

// The Q&A's sources under an answer: one card per citation, with its excerpt.
export function QACitationList({ citations }: { citations?: Citation[] | null }) {
  if (!citations?.length) {
    return null;
  }
  return (
    <ul aria-label={SOURCES_LIST_LABEL} className="stack citation-list">
      {citations.map((citation) => (
        <li className="citation-card" key={citation.chunk_id}>
          <strong>{citation.section_title}</strong>
          <p className="muted">{citationSourceLine(citation)}</p>
          <p>{citation.excerpt}</p>
        </li>
      ))}
    </ul>
  );
}
