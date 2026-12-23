# Runbook: service-outage

Outage: the API or frontend /ready check fails. Alert definition: `infra/monitoring/alerts/events.json` (`service-outage`; plan 13.8 SEV-1 (outage); infra/monitoring/uptime/checks.json). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The API `/ready` uptime check (`api-ready`) or the frontend `/ready` check (`frontend-ready`) has failed for 5 minutes (`infra/monitoring/uptime/checks.json`).

## Severity

SEV-1. An outage is SEV-1 (plan 13.8). It pages (`sev1-page`).

## First 15 minutes

1. Probe both hosts by hand: `/health` and `/ready` on the API and on the frontend.
2. Check the billing and the database first (INC-2026-11-03): the project's billing state and the Cloud SQL instance state, read-only.
3. Check the serving revision, its digest and its `startup` line. For a revision that does not start, [deployment.md](../deployment.md), section 2, says how to read its log.

## Mitigate

- A bad revision: roll the API back by revision name, the frontend by name or by digest ([deployment.md](../deployment.md), Rollback).
- A suspended or stopped database: never delete it; restore service by fixing its cause (billing, quota) and follow the disaster-recovery runbook only for data loss.

## Verify

- Both uptime checks pass for 30 minutes; `/ready` reports `ready` with the expected commit.

## Record

- The start and end times in UTC, the hosts affected and the cause.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
