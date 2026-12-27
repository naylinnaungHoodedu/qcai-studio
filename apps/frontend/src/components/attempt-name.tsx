import { LocalTime } from "@/components/local-time";
import { Attempt } from "@/lib/attempts";

export function SentTime({ run }: { run: Attempt<unknown, unknown> }) {
  return (
    <>
      Sent <LocalTime value={new Date(run.sentAt).toISOString()} />
    </>
  );
}

// Several attempts can have the same title, so each is named by its time and by how its text begins.
export function AttemptName({ run, text }: { run: Attempt<unknown, unknown>; text: string }) {
  const start = text.trim().slice(0, 60);
  return (
    <>
      <SentTime run={run} />
      {run.mark || !start ? "" : `: "${start}${start.length < text.trim().length ? "..." : ""}"`}
    </>
  );
}
