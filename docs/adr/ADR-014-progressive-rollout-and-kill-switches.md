# ADR-014: Progressive rollout and kill switches

## Status

Accepted for engineering on 2026-12-24 (Phase 12 slice 12-4). The numbers below are provisional engineering parameters or
operator-set values; their ratification is open under DI-402. The Phase 12 exit is open under DI-400. This record states
mechanisms; it is no evidence for any acceptance criterion.

## Context

- The API and the website are two Cloud Run services with their own images, revisions and histories. A healthy answer of
  one service does not show which image of the other one runs (PD-252).
- Percentage traffic splits are assumed platform behaviour (PD-254). There is no staging environment, and its absence
  refuses no stage (PD-251).
- Traffic is low (PD-255), so a short canary can end without enough requests to judge anything.
- No cloud write runs without the owner's approval, and every Phase 12 tool only plans (PD-266).
- With the tutor off, no answer of the public routes comes from a model. With it on, a Claude answer is delivered without
  a verifier's acceptance, as a separate owner-approved exception.

## Decision

1. **One ladder per service** (PD-252). The stages are shadow, internal, opt-in cohort, canary and production, in this
   order, for the API and the website separately. Shadow, internal and cohort hold 0% of the public traffic.
2. **The held cohort** (PD-253, DI-407). The cohort stage runs in development on synthetic learners only. Elsewhere it is
   recorded as held and never counts as passed. An opt-in is no research consent.
3. **One canary step** (PD-254, PD-255). The candidate gets 10% and the incumbent 90%. The step ends after at least 24
   hours and at least 200 answer requests, whichever comes later. After 7 days without enough requests the candidate goes
   back.
4. **A closed list of triggers** (PD-256, PD-257, PD-260). A stop-the-line event, a CUSUM alarm, a missed service level, a
   failed smoke, the sample deadline or the operator's own decision sends a candidate back. Two misses hold instead: an operational target (OT)
   that both revisions miss in the same window, and an escalation share above its limit. An evidence gate (EG) sends
   the candidate back also when both miss it. A missing measurement holds and is never read as a pass. Each cause for going back comes before a
   missing measurement and before a shared OT miss.
5. **"Automatic" means one printed command that a person runs** (DI-404). The decision tool names the recorded incumbent
   and prints at most one traffic command. It never runs it.
6. **The API goes back by revision name.** Two revisions can share one image and still differ in settings, so a digest
   does not name the target.
7. **The freeze** (PD-258). After 2 consecutive canary rollbacks of one service no canary of that service starts until the
   Platform Owner clears it in a dated file. A rollback, a kill switch to its safe value and a fix-forward plan are never
   refused.
8. **Kill switches are settings with a safe side** (PD-250, PD-259). The V2 panel, the providers, retrieval and the Claude
   tutor each have one. The safe value is accepted in every environment without an exit check. The way back to normal is an
   operator's settings change on a new revision.
9. **The tools only plan** (PD-266). They read exports, start no process and open no connection. The operator makes the
   exports, asks the smoke questions and changes the traffic.
10. **Append-only version-4 records** (PD-265). Each stage leaves one record in `deploy/records/` with both sides, the
    measurements and the reason. A record is judged by the configuration package that it names, so a later package does not
    change an old verdict.
11. **Checks after a release** (PD-260, PD-261, PD-263). The smoke uses fixed public questions and requires abstention on
    out-of-scope questions. Each quarter, someone who neither wrote nor approved a release audits the X6 draw.
    A corpus refresh requires two approvers, a rights review of each changed item and a check of the citations stored in
    answers and tutor turns. The report names the stores that it leaves out in `not_covered` (P2-12-D-55).
12. **Limits of a grounded stage.** A stage or smoke with the Claude tutor on needs the recorded owner decision P2-12-D-29
    and its daily limit. Claude answers stay outside re-commissioning, CUSUM and the X6 draw and give no evidence for
    AC-12-4 or AC-12-5 (DI-409).

## Consequences

- A person is needed for every change of traffic. The time from a trigger to the way back depends on that person (DI-404).
- At low traffic a canary can last several days, and a deadline can end a healthy one.
- The website writes no log line that names its version. Its canary is judged from the platform's request log, which counts
  server errors for each revision and does not judge a page that is missing (PD-268, DI-426).
- A switch acts only after a new revision serves. Work that is already running is not interrupted (DI-417).
- Two approver keys, two roles and an owner's statement show what was stated. They do not prove two people.
- Real stages, smokes, audits and refreshes stay deferred: DI-403, DI-412, DI-406 and DI-410.

## Alternatives considered

- **An unattended executor** that returns traffic without a person: refused now. It needs cloud write rights and alert
  paths that no one has approved (DI-404).
- **A switch in the database**, read for each request: faster than a new revision, but a new table, a new read on every
  answer path and a new privileged writer (DI-417).
- **A freeze of both services** once one of them has two consecutive canary rollbacks: more protective than PD-258. It
  would also block the repair of the healthy service. The choice is left to ratification under DI-402.
- **Staging first**: the plan's five environments are not ratified, and no staging environment exists. The candidate's
  tagged address with 0% of the traffic takes that place (PD-251, DI-405).

## Residuals

- The percentage, the soak, the deadline and the freeze are not measured optima. DI-402 lists them.
- The behaviour of a traffic split on the platform is not verified here (DI-401).
- A consistently false export or statement is not detected by any of these tools.
