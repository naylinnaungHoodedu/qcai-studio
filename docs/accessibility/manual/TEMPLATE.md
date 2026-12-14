# Human keyboard and assistive-technology record: template

Phase 11 slice 11-C (plan C12; design E10; DI-185). This file is the fixed checklist a person fills in. It is never a
record itself, and the repository holds no filled record until a person has done the checks.

To make a record, copy this file to `docs/accessibility/manual/YYYY-MM-DD_<sha7>.md`, where the date is the day of
the checks and `<sha7>` is the first seven characters of the commit checked. Fill in every field below and every row of
the table, then commit the file. A file with an empty field, a missing row or a row without its result is refused.

Write no name and no e-mail address anywhere in the record: the tester is named by role only.

## Fields

- Tester role:
- Device:
- Browser:
- Date:
- Commit:

The date is YYYY-MM-DD and the commit is the full 40-character id of the build checked.

## Severity rule (design E10)

A row's result is `works` or `fails`. A failing row names its severity:

- `critical`: a WCAG 2.1 AA failure that blocks a core task for a keyboard or screen-reader user (for example focus
  contrast, SC 1.4.11; focus order, SC 2.4.3; captions, SC 1.2.x);
- `serious`, `moderate` or `minor`: a failure that does not block a core task, by how much it hinders one.

A working row has `-` as its severity. Notes say what was done and seen, in plain words; never page text copied from
the site beyond a control's name.

## Checks

| Check | Result | Severity | Notes |
|---|---|---|---|
| Skip link | | | |
| Site navigation | | | |
| Theme toggle | | | |
| Lesson page | | | |
| Video controls | | | |
| Outline seek | | | |
| Chat open, type and close on desktop | | | |
| Chat open, type and close on phone | | | |
| Quiz | | | |
| Builder | | | |
| Support form errors | | | |
| Zoom 200% reflow | | | |
| Zoom 400% reflow | | | |
| Reduced motion | | | |
| NVDA | | | |
| VoiceOver | | | |
| TalkBack | | | |
