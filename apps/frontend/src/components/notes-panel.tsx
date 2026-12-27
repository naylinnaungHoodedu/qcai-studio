"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";

import { actionError, ignoreHeldKey, LiveStatus, ReadFailure, useKeptFocus, useSingleRun } from "@/components/live-status";
import { LocalTime } from "@/components/local-time";
import { ListPlaceholder } from "@/components/page-state";
import { ReadWaiting } from "@/components/read-waiting";
import { createLessonNote, fetchLessonNotes, postAnalyticsEvent } from "@/lib/api";

export function NotesPanel({ lessonSlug }: { lessonSlug: string }) {
  const [value, setValue] = useState("");
  const [headingRef, rememberFocus] = useKeptFocus<HTMLHeadingElement>();
  const queryClient = useQueryClient();
  const notesQuery = useQuery({
    queryKey: ["notes", lessonSlug],
    queryFn: () => fetchLessonNotes(lessonSlug),
  });

  const mutation = useMutation({
    mutationFn: (body: string) => createLessonNote(lessonSlug, body),
    onSuccess: (_, body) => {
      // Only the text that was sent goes. A text that the learner has changed meanwhile stays.
      setValue((current) => (current.trim() === body ? "" : current));
      void queryClient.invalidateQueries({ queryKey: ["notes", lessonSlug] });
      void postAnalyticsEvent("lesson_note_created", lessonSlug, {
        note_length: body.length,
      }).catch(() => null);
    },
  });

  const saveNote = useSingleRun(mutation.mutate);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!value.trim()) {
      return;
    }
    saveNote(value.trim());
  }

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <p className="eyebrow">Notes</p>
          <h2 ref={headingRef} tabIndex={-1}>
            Linked lesson notes
          </h2>
        </div>
      </div>
      <form autoComplete="off" className="stack" onKeyDown={ignoreHeldKey} onSubmit={handleSubmit}>
        <textarea
          aria-label="Lesson note"
          className="note-input"
          value={value}
          onChange={(event) => {
            setValue(event.target.value);
            if (mutation.isSuccess) {
              mutation.reset();
            }
          }}
          placeholder="Capture a hardware bottleneck, architectural pattern, or question you want to revisit."
          rows={5}
        />
        <button className="primary-button" type="submit" aria-disabled={mutation.isPending}>
          {mutation.isPending ? "Saving..." : "Save note"}
        </button>
        <LiveStatus>
          {mutation.isSuccess
            ? value
              ? "Your note was saved as you sent it. The text that is here now is not saved yet."
              : "Note saved."
            : mutation.isError
              ? actionError(mutation.error, "Your note may not be saved. Your text is still here, so you can try again.")
              : null}
        </LiveStatus>
      </form>
      <div className="stack">
        {/* Above the placeholder, so that Try again stays in its place while the notes load again. */}
        <ReadFailure
          query={notesQuery}
          remember={rememberFocus}
          text={
            notesQuery.data?.length
              ? "Your notes could not be refreshed. The last known list is shown."
              : "Your notes could not be loaded."
          }
        />
        <ReadWaiting query={notesQuery} what="your notes" />
        {notesQuery.isLoading ? <ListPlaceholder label="Loading saved notes..." /> : null}
        {(notesQuery.data ?? []).map((note) => (
          <article key={note.id} className="note-card">
            <p>{note.body}</p>
            <span><LocalTime value={note.created_at} /></span>
          </article>
        ))}
        {/* Not while a new read runs or waits: a note may have been saved since the last one. */}
        {notesQuery.data?.length === 0 && !notesQuery.isError && notesQuery.fetchStatus === "idle" ? (
          <p className="muted">No notes yet. Save one as you study the lesson.</p>
        ) : null}
      </div>
    </section>
  );
}
