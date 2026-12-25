# Incident process (Phase 11; plan 13.8)

**Provisional.** This process is filed for exit P ("SLOs, runbooks, RACI filed"). It binds once D-18 assigns the roles. Until then, one person holds every role (A-9; `docs/operations/raci.md`).

## Severities

Plan 13.8 (L2412-2413) defines the severities. Quoted verbatim:

> SEV-1 unverified or licensed content delivered, data exposure, outage; SEV-2 SLO breach; SEV-3 single-learner defect; SEV-1/2 post-mortems go in the tracked log [Decision D-13].

A stop-the-line trigger (plan L2380-2381; `infra/monitoring/stop-the-line.md`) is always a SEV-1. A privacy incident is declared as a SEV-1 (plan L2405, privacy incidents 0).

## Routing

The routing is set for one maintainer (plan L1792 residual, "alert fatigue with one maintainer"; `infra/monitoring/notification-channels.md`):

| Severity | Notification | Response |
|---|---|---|
| SEV-1 | `sev1-page` pages the Platform Owner. A privacy incident, a red main and licensed text in logs have no policy that pages (a secret in logs has one): a person notices and declares them (`infra/monitoring/stop-the-line.md`) | Start the runbook at once. Hold every release and promotion until the trigger is cleared. |
| SEV-2 | `sev2-daily-digest`: an e-mail. The Platform Owner lists the day's SEV-2 alerts in one GitHub issue, by hand | Triage each alert that working day, using its runbook. |
| SEV-3 | `sev3-ticket`: an e-mail. The Platform Owner opens one GitHub issue per alert, by hand | Fix it in the normal flow. |

The planned channels are e-mail channels, and no part of the monitoring plan writes a GitHub issue (`infra/monitoring/notification-channels.md`).

The burn policies in the configuration package decide which SLO alerts page. A fast burn uses the page policy (SEV-1) and a slow burn uses the ticket policy (SEV-3). A breach of the objective is a SEV-2 (`docs/operations/slo.md`). No burn row has an enabled SEV-2 alert for that breach today; `docs/operations/slo.md`, "Alert thresholds", lists what each row has. The plan also prints the page policies that count log lines disabled until D-06 fixes a minimum number of learner requests. Until then a full failure of one of these rows opens at most a SEV-3 ticket, unless a `/ready` check fails too (`infra/monitoring/README.md`).

## Steps

1. **Declare.** Give the incident an id `INC-YYYY-MM-DD` (the UTC date it started; add a suffix for a second incident on the same day). Add a row to `docs/operations/incidents/INDEX.md` with the severity and status `open`.
2. **Respond.** Follow the runbook of the alert that fired (`infra/cloudrun/runbooks/<alert-id>.md`). An incident that no alert caught uses the runbook nearest to it, and the record notes that no alert caught it.
3. **Change production only under the freeze.** While the deployment freeze holds, a production change is either a remediation release under `infra/cloudrun/FREEZE.md` or an emergency change by the project owner. An emergency change is recorded there as a dated entry, with a SEV-1 incident record, within 24 hours (`infra/cloudrun/FREEZE.md`, emergency changes). Roll the API back by revision name, the frontend by name or by digest (`infra/cloudrun/deployment.md`, Rollback).
4. **Record.** A SEV-1 incident record is filed within 24 hours of the start, matching FREEZE.md. Every SEV-1 and SEV-2 incident gets a post-mortem, which goes in the tracked log (`docs/operations/incidents/INDEX.md`; D-13). The record names the trigger, the timeline in UTC, the impact, the cause, the change made (with its commit, digest and revision), the verification and the corrective actions. It never contains a learner identifier, an email address, a secret or licensed text: the same rule as the logs (design E18).
5. **Close.** Close the incident once its runbook's Verify step holds, and set its row in the index to `resolved` with the time. Open corrective actions stay listed in the row until they are done.

## What this process does not claim

None of the alert policies, uptime checks and notification channels defined in `infra/monitoring/` exists yet, because each is a cloud write under D-05 (`infra/monitoring/README.md`). One separate alert was made by hand on 2026-12-01. It covers only failed executions of the retention job and is configured to notify the Platform Owner through one e-mail channel. Until the defined ones are created, any other incident is found by the daily domain monitor, by the CI run status of main, by a probe run by hand, or by a report.
