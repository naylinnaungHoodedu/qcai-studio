// Phase 11 slice 11-C (plan C9; F8): the tutor's and the Q&A's citations as named lists. The content, order and count
// of the citations are unchanged: each list renders exactly the citations it is given, in their order, and nothing when
// there are none. A live citation's visible [n] is its position in the answer, which the API's [n] in the text follows; a
// saved answer's sources carry the API's number. "Provisional citation" stays text, never colour alone.

import { withheldLine, type SourceView } from "@/lib/stored-sources";
import type { AnswerCitation as Citation } from "@/lib/types";

export const SOURCES_LIST_LABEL = "Sources for this answer";
const UNVERIFIED_LABEL = "Unverified historical reference";

// The source line under a citation's title: the source, its time where it has one, and the provisional marker.
export function citationSourceLine(citation: Pick<Citation, "source_title" | "timestamp_label" | "provisional">): string {
  return `${citation.source_title}${citation.timestamp_label ? ` | ${citation.timestamp_label}` : ""}${
    citation.provisional ? " | Provisional citation" : ""
  }`;
}

type Row = Exclude<SourceView, { state: "withheld" }> | { state: "withheld"; numbers: Array<number | null> };

// The sources in their order, with neighbouring withheld ones as one row. Entries with and without a number stay apart.
function sourceRows(sources: SourceView[]): Row[] {
  const rows: Row[] = [];
  for (const source of sources) {
    const last = rows.at(-1);
    if (source.state !== "withheld") {
      rows.push(source);
    } else if (last?.state === "withheld" && (last.numbers[0] === null) === (source.number === null)) {
      last.numbers.push(source.number);
    } else {
      rows.push({ state: "withheld", numbers: [source.number] });
    }
  }
  return rows;
}

// The tutor's sources under an answer: an ordered list whose visible [n] is the source's number. The list style is
// removed in CSS; no role is set, so the list keeps its native semantics.
export function AssistantSourceList({ sources, keyPrefix }: { sources: SourceView[]; keyPrefix: string }) {
  if (!sources.length) {
    return null;
  }
  return (
    <ol aria-label={SOURCES_LIST_LABEL} className="assistant-citation-list">
      {sourceRows(sources).map((row, index) =>
        row.state === "withheld" ? (
          <li className="assistant-citation-withheld" key={`${keyPrefix}-${index}`}>
            {withheldLine(row.numbers)}
          </li>
        ) : (
          <li className="assistant-citation" key={`${keyPrefix}-${index}`}>
            <strong>{`[${row.number}] ${row.citation.section_title}`}</strong>
            <span>{citationSourceLine(row.citation)}</span>
            {row.state === "unresolved" ? <span className="citation-state">{UNVERIFIED_LABEL}</span> : null}
          </li>
        ),
      )}
    </ol>
  );
}

// A live answer's citations: the number is the position.
export function AssistantCitationList({ citations, keyPrefix }: { citations?: Citation[] | null; keyPrefix: string }) {
  const sources = (citations ?? []).map((citation, index): SourceView => ({ number: index + 1, state: "shown", citation }));
  return <AssistantSourceList keyPrefix={keyPrefix} sources={sources} />;
}

function QACitationCard({ citation, number, unverified }: { citation: Citation; number: number; unverified?: boolean }) {
  return (
    <li className="citation-card">
      <strong>{`[${number}] ${citation.section_title}`}</strong>
      <p className="muted">{citationSourceLine(citation)}</p>
      {unverified ? <p className="citation-state">{UNVERIFIED_LABEL}</p> : null}
      <p>{citation.excerpt}</p>
    </li>
  );
}

// The Q&A's sources under a live answer: one card per citation, with its excerpt and its position as the number.
export function QACitationList({ citations }: { citations?: Citation[] | null }) {
  if (!citations?.length) {
    return null;
  }
  return (
    <ul aria-label={SOURCES_LIST_LABEL} className="stack citation-list">
      {citations.map((citation, index) => (
        <QACitationCard citation={citation} key={index} number={index + 1} />
      ))}
    </ul>
  );
}

// The same cards under a saved Q&A answer, with the API's numbers.
export function QASourceList({ sources }: { sources: SourceView[] }) {
  if (!sources.length) {
    return null;
  }
  return (
    <ul aria-label={SOURCES_LIST_LABEL} className="stack citation-list">
      {sourceRows(sources).map((row, index) =>
        row.state === "withheld" ? (
          <li className="muted" key={index}>
            {withheldLine(row.numbers)}
          </li>
        ) : (
          <QACitationCard citation={row.citation} key={index} number={row.number} unverified={row.state === "unresolved"} />
        ),
      )}
    </ul>
  );
}
