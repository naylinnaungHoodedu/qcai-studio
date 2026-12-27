import { ReactNode, useId } from "react";

// A text of the learner that no form holds any more. A read-only field keeps its line breaks when it is copied, and the
// keyboard reaches it. The note belongs to the field, because two texts can have the same title.
export function KeptText({ title, text, note, onRemove }: { title: string; text: string; note: ReactNode; onRemove?: () => void }) {
  const noteId = useId();
  return (
    <div className="citation-card">
      <strong>{title}</strong>
      <p className="muted" id={noteId}>
        Copy it if you want to keep it. {note}
      </p>
      <textarea autoComplete="off" aria-describedby={noteId} aria-label={title} className="note-input" readOnly rows={4} value={text} />
      {onRemove ? (
        <button aria-describedby={noteId} className="secondary-button" onClick={onRemove} type="button">
          Remove this text
        </button>
      ) : null}
    </div>
  );
}
