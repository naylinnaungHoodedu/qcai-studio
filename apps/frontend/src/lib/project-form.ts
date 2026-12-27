import { hasNewerEntries, keepNewerEntries } from "@/lib/newer-entries";
import { ProjectBrief } from "@/lib/types";

// The form of a project submission in the project studio, and what becomes of it when an outcome arrives.
export type ProjectForm = {
  form_number: number;
  project_slug: string;
  project_title: string;
  title: string;
  solution_summary: string;
  implementation_notes: string;
  confidence_level: number;
};

// Every new form gets its own number, also for the same project and on a later visit. So a form and what was sent from it
// can be recognised as the same one, whatever the learner has changed since.
let lastFormNumber = 0;

export function newFormNumber(): number {
  lastFormNumber += 1;
  return lastFormNumber;
}

export function emptySubmission(
  project: Pick<ProjectBrief, "slug" | "title"> | undefined,
  formNumber = newFormNumber(),
): ProjectForm {
  return {
    form_number: formNumber,
    project_slug: project?.slug ?? "",
    project_title: project?.title ?? "",
    title: project ? `${project.title} submission` : "",
    solution_summary: "",
    implementation_notes: "",
    confidence_level: 3,
  };
}

// The same form as it was at its start.
export function emptied(form: ProjectForm): ProjectForm {
  return emptySubmission({ slug: form.project_slug, title: form.project_title }, form.form_number);
}

export function isEmpty(form: ProjectForm): boolean {
  return !hasNewerEntries(form, emptied(form));
}

// What the learner has written, without the number of the form.
export function projectEntries(form: ProjectForm): object {
  return { ...form, form_number: 0 };
}

// The form of a project at the moment when its submission fails. An empty form takes the sent text back. A form that was
// changed while the submission ran is a newer text, with its own number: the page then keeps both.
export function afterFailure(current: ProjectForm, sent: ProjectForm): ProjectForm {
  if (isEmpty(current)) {
    return sent;
  }
  return hasNewerEntries(current, sent) ? { ...current, form_number: newFormNumber() } : current;
}

// The form when the learner has found `sent` in the list. What was sent goes and newer entries stay, as at a success. But
// a form that was itself sent since then stays whole: an entry that both have in common is a part of that text too.
export function afterListed(current: ProjectForm, sent: ProjectForm, isLatest: boolean): ProjectForm {
  return isLatest || !hasNewerEntries(projectEntries(current), projectEntries(sent))
    ? keepNewerEntries(current, sent, emptied(sent))
    : current;
}

export function draftOf(form: ProjectForm): string {
  return `${form.solution_summary}\n${form.implementation_notes}`;
}

export function projectText(form: ProjectForm): string {
  return [form.title, form.solution_summary, form.implementation_notes].filter(Boolean).join("\n\n");
}
